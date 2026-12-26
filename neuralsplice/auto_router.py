#!/usr/bin/env python3
"""neuralsplice-auto — enrutador heurístico `model: "auto"` para el front door de NeuralSplice.

Escucha en 127.0.0.1:18096 y reenvía todo a `splice-engine-door` (127.0.0.1:18093),
excepto /v1/embeddings que ya intercepta nginx (-> NPU :8012).

Con model="auto" elige motor según:
  - tamaño estimado del prompt (chars/4, incluyendo tools/messages) y del contexto de cada motor
  - peticiones en vuelo por motor (capacidades: v100 ninfer 4 slots, rx480 4)
  - tareas triviales cortas -> LFM2.5-350M (RX480)
Prioridad general: V100 (qwen4-35b-a3b) > RX480 (qwen3-4b-rx480) > LFM2.5-350M (RX480).
La iGPU Arc (OVMS) quedó liberada el 2026-12-26 y ya no es motor. Los modelos explícitos pasan sin tocar (solo se cuentan
para la carga). Añade la cabecera X-NeuralSplice-Route: <motor> (<modelo>) <motivo>.
"""
from __future__ import annotations

import argparse
import http.client
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

ENGINES = [
    {"name": "v100", "model": "qwen4-35b-a3b", "cap": 4, "soft": 1, "ctx": 800000},
    {"name": "rx480", "model": "qwen3-4b-rx480", "cap": 4, "soft": 3, "ctx": 98304},
    {"name": "rx480-lfm", "model": "lfm2.5-350m-rx480", "cap": 4, "soft": 3, "ctx": 16384},
]
BY_MODEL = {e["model"]: e for e in ENGINES}
AUTO_MODEL = "auto"
DOOR = ("127.0.0.1", 18093)

_health_lock = threading.Lock()
_health = {"at": 0.0, "models": None}   # None = sin dato todavia (se asume sano)


def _healthy_models(ttl: float = 5.0) -> set[str] | None:
    """Modelos que el door sirve ahora mismo (sondea /v1/models con cache TTL)."""
    now = time.monotonic()
    with _health_lock:
        if _health["models"] is not None and now - _health["at"] < ttl:
            return _health["models"]
    ids = None
    try:
        conn = http.client.HTTPConnection(DOOR[0], DOOR[1], timeout=2.0)
        conn.request("GET", "/v1/models")
        r = conn.getresponse()
        data = r.read()
        conn.close()
        if r.status != 200:
            raise RuntimeError(r.status)
        ids = {m.get("id") for m in json.loads(data).get("data", [])}
    except Exception:  # noqa: BLE001
        ids = None
    with _health_lock:
        _health["at"] = now
        _health["models"] = ids
    return ids

_lock = threading.Lock()
_inflight: dict[str, int] = {e["name"]: 0 for e in ENGINES}
_rr_lock = threading.Lock()
_rr = 0          # (heredado; ya no hay alternancia con la Arc)


def _text_of(messages) -> str:
    if not isinstance(messages, list):
        return ""
    out = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        c = m.get("content")
        if isinstance(c, str):
            out.append(c)
        elif isinstance(c, list):
            for part in c:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    out.append(part["text"])
    return "\n".join(out)


def _est_tokens(body: dict) -> int:
    text = _text_of(body.get("messages"))
    if "prompt" in body:
        p = body["prompt"]
        text += p if isinstance(p, str) else json.dumps(p)
    extra = body.get("tools")
    if extra:
        text += json.dumps(extra)
    return len(text) // 4 + 16


def choose(body: dict) -> tuple[str, str, str]:
    """Devuelve (modelo, motor, motivo)."""
    pt = _est_tokens(body)
    mt = body.get("max_tokens") or body.get("max_completion_tokens") or 256
    if not isinstance(mt, int):
        mt = 256
    has_tools = bool(body.get("tools"))
    with _lock:
        load = dict(_inflight)
    need = pt + mt + 512
    fits = [e for e in ENGINES if e["ctx"] >= need]
    if not fits:
        fits = [e for e in ENGINES if e["ctx"] >= pt + 512] or [ENGINES[0]]
    # Motor caido (p.ej. ninfer V100 parado): el door deja de anunciar su modelo;
    # no le mandamos peticiones si queda algun motor sano que admita el prompt.
    healthy = _healthy_models()
    if healthy is not None:
        alive = [e for e in fits if e["model"] in healthy]
        if alive:
            fits = alive
    lf = next((x for x in fits if x["name"] == "rx480-lfm"), None)
    rx = next((x for x in fits if x["name"] == "rx480"), None)
    v = next((x for x in fits if x["name"] == "v100"), None)

    # 1) Triviales sin tools: LFM2.5-350M en RX480 (decode ~300 t/s); si esta
    # lleno, Qwen3-4B en RX480.
    if not has_tools and pt <= 2048 and mt <= 512:
        for e in (lf, rx):
            if e and load[e["name"]] < e["soft"]:
                return e["model"], e["name"], f"light pt={pt} mt={mt} load={load[e['name']]}"

    # 2) Prompts de agente (con tools) o muy largos: V100 de preferencia. Si la
    # V100 ya tiene una peticion en vuelo (soft=1), las peticiones con tools
    # cortas se desvian al Qwen3-4B de la RX480 para no encolar agentes.
    if has_tools or pt > 16000:
        if v and load["v100"] < v["soft"]:
            return v["model"], "v100", f"{'tools' if has_tools else 'long-ctx'} pt={pt} mt={mt} load={load['v100']}"
        if has_tools and rx and pt + mt + 512 <= 16000 and load["rx480"] < rx["soft"]:
            return rx["model"], "rx480", f"tools-spill pt={pt} mt={mt} load={load['rx480']}"
        if v:
            return v["model"], "v100", f"{'tools' if has_tools else 'long-ctx'} pt={pt} mt={mt} load={load['v100']} (queued)"
        if rx and load["rx480"] < rx["soft"]:
            return rx["model"], "rx480", f"long-ctx pt={pt} mt={mt} load={load['rx480']}"
        e = fits[0]
        return e["model"], e["name"], f"long-ctx pt={pt} (queued on {e['name']})"

    # 3) Sin tools y tamano medio (<=16k): RX480 (Qwen3-4B) primero para descargar
    # la V100; la V100 solo actua de desbordamiento.
    if rx and load["rx480"] < rx["soft"]:
        return rx["model"], "rx480", f"medium pt={pt} mt={mt} load={load['rx480']}"
    if v and load["v100"] < v["soft"]:
        return v["model"], "v100", f"medium-spill pt={pt} mt={mt} load={load['v100']}"
    if rx:
        return rx["model"], "rx480", f"medium pt={pt} mt={mt} load={load['rx480']} (queued)"
    # todos cargados: usa el primero que quepa (cola)
    e = fits[0]
    return e["model"], e["name"], f"pt={pt} (queued on {e['name']})"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    upstream_host = "127.0.0.1"
    upstream_port = 18093
    quiet = True

    def log_message(self, fmt, *args):  # minimal log
        sys.stderr.write("[auto] " + fmt % args + "\n")
        sys.stderr.flush()

    def _reply_json(self, code: int, obj: dict):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _upstream_conn(self):
        return http.client.HTTPConnection(self.upstream_host, self.upstream_port, timeout=3600)

    def _fetch_models(self) -> dict:
        conn = self._upstream_conn()
        try:
            conn.request("GET", "/v1/models")
            r = conn.getresponse()
            data = r.read()
            return json.loads(data) if r.status == 200 else {"object": "list", "data": []}
        finally:
            conn.close()

    def do_GET(self):
        if self.path == "/v1/models" or self.path.startswith("/v1/models?"):
            try:
                d = self._fetch_models()
                ids = [m.get("id") for m in d.get("data", [])]
                if AUTO_MODEL not in ids:
                    d.setdefault("data", []).insert(0, {"id": AUTO_MODEL, "object": "model", "owned_by": "neuralsplice-auto"})
                self._reply_json(200, d)
            except Exception as e:  # noqa: BLE001
                self._reply_json(502, {"error": {"message": f"auto router: {e}", "type": "upstream_error"}})
            return
        self._proxy("GET", None)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if self.path.split("?")[0] not in ("/v1/chat/completions", "/v1/completions"):
            self._proxy("POST", raw)
            return
        try:
            body = json.loads(raw)
        except Exception:
            self._proxy("POST", raw)
            return
        route = ""
        model = body.get("model")
        if model == AUTO_MODEL:
            chosen, engine, why = choose(body)
            body["model"] = chosen
            raw = json.dumps(body).encode()
            route = f"{engine} ({chosen}) {why}"
        else:
            engine = (BY_MODEL.get(model) or {}).get("name", "")
            route = f"direct ({model})"
        if engine:
            with _lock:
                _inflight[engine] += 1
        t0 = time.perf_counter()
        try:
            self._proxy("POST", raw, route_header=route, stream=bool(body.get("stream")))
        finally:
            if engine:
                with _lock:
                    _inflight[engine] = max(0, _inflight[engine] - 1)
            sys.stderr.write(f"[auto] {time.perf_counter()-t0:.2f}s model={model} -> {route}\n")
            sys.stderr.flush()

    def _proxy(self, method: str, body: bytes | None, *, route_header: str = "", stream: bool = False):
        conn = self._upstream_conn()
        try:
            headers = {"Connection": "close"}
            if body is not None:
                headers["Content-Type"] = "application/json"
                headers["Content-Length"] = str(len(body))
            t0 = time.perf_counter()
            conn.request(method, self.path, body=body, headers=headers)
            resp = conn.getresponse()
            if stream:
                self.send_response(resp.status)
                ctype = resp.getheader("Content-Type", "text/event-stream")
                self.send_header("Content-Type", ctype)
                if route_header:
                    self.send_header("X-NeuralSplice-Route", route_header)
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                try:
                    while True:
                        chunk = resp.read(2048)
                        if not chunk:
                            break
                        self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    try:
                        self.wfile.write(b"0\r\n\r\n")
                        self.wfile.flush()
                    except OSError:
                        pass
            else:
                data = resp.read()
                self.send_response(resp.status)
                self.send_header("Content-Type", resp.getheader("Content-Type", "application/json"))
                self.send_header("Content-Length", str(len(data)))
                if route_header:
                    self.send_header("X-NeuralSplice-Route", route_header)
                self.end_headers()
                self.wfile.write(data)
        except (http.client.HTTPException, OSError) as e:
            try:
                self._reply_json(502, {"error": {"message": f"auto router upstream: {e}", "type": "upstream_error"}})
            except OSError:
                pass
        finally:
            conn.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--listen", default="127.0.0.1:18096")
    ap.add_argument("--upstream", default="http://127.0.0.1:18093")
    args = ap.parse_args()
    host, _, port = args.listen.rpartition(":")
    u = urlsplit(args.upstream)
    Handler.upstream_host, Handler.upstream_port = u.hostname or "127.0.0.1", u.port or 18093
    srv = ThreadingHTTPServer((host or "127.0.0.1", int(port)), Handler)
    srv.daemon_threads = True
    print(f"[auto] listening on http://{host}:{port} -> {args.upstream} (engines: {[e['model'] for e in ENGINES]})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
