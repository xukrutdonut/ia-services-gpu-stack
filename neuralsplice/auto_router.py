#!/usr/bin/env python3
"""neuralsplice-auto — enrutador heurístico `model: "auto"` para el front door de NeuralSplice.

Escucha en 127.0.0.1:18096 y reenvía todo a `splice-engine-door` (127.0.0.1:18093),
excepto /v1/embeddings que ya intercepta nginx (-> NPU :8012).

Con model="auto" elige motor según:
  - tamaño estimado del prompt (chars/4, incluyendo tools/messages) y del contexto de cada motor
  - peticiones en vuelo por motor (capacidades: v100 ninfer 4 slots, rx480 4, ovms 8, lfm 8)
  - tareas triviales cortas -> LFM2.5-350M (Arc)
Prioridad general: V100 (qwen4-35b-a3b) > RX480 (qwen3-4b-rx480) > Arc OVMS
(Qwen3-4B-64k-int4-ov) > Arc LFM. Los modelos explícitos pasan sin tocar (solo se cuentan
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
    {"name": "arc", "model": "Qwen3-4B-64k-int4-ov", "cap": 8, "soft": 4, "ctx": 65536},
    {"name": "lfm", "model": "LFM2.5-350M-int8-ov", "cap": 8, "soft": 2, "ctx": 16384},
    {"name": "rx480-17", "model": "qwen3-1.7b-rx480", "cap": 4, "soft": 3, "ctx": 16384},
    {"name": "arc-17", "model": "Qwen3-1.7B-int4-ov", "cap": 8, "soft": 4, "ctx": 32768},
]
BY_MODEL = {e["model"]: e for e in ENGINES}
AUTO_MODEL = "auto"

_lock = threading.Lock()
_inflight: dict[str, int] = {e["name"]: 0 for e in ENGINES}
_rr_lock = threading.Lock()
_rr = 0          # alternancia RX480 <-> Arc para peticiones ligeras sin tools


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
    # Tareas ligeras sin herramientas: reparto real entre RX480 y Arc Qwen3-4B
    # (alterno; LFM para las mas triviales). Los prompts de agente (con tools) y
    # los largos van a V100; si V100 ya tiene 1 peticion en vuelo, la siguiente
    # se reparte a RX480/Arc segun contexto (soft=1).
    if not has_tools and pt <= 2048 and mt <= 512:
        if pt <= 64 and mt <= 32 and load["lfm"] < 2:
            e = next((x for x in fits if x["name"] == "lfm"), None)
            if e:
                return e["model"], e["name"], f"short-task pt={pt} mt={mt}"
        # Ligeras sin tools: Qwen3-1.7B en RX480 (rapida: ~2x la 4B); si esta ocupada,
        # Qwen3-4B en RX480, luego Qwen3-1.7B en Arc (OVMS) y por ultimo Qwen3-4B en Arc.
        for nm in ("rx480-17", "rx480", "arc-17", "arc"):
            e = next((x for x in fits if x["name"] == nm and load[x["name"]] < x["soft"]), None)
            if e:
                return e["model"], e["name"], f"light pt={pt} mt={mt} load={load[e['name']]}"
    # Prompts de agente (con tools) o largos: SIEMPRE V100 (calidad 35B y contexto
    # 800k); no se desvian a un 4B aunque V100 este ocupada (se encolan).
    v100 = next((x for x in fits if x["name"] == "v100"), None)
    if v100 and (has_tools or pt > 16000):
        return v100["model"], "v100", f"{'tools' if has_tools else 'long-ctx'} pt={pt} mt={mt} load={load['v100']}"
    # Prompt enorme que no cabe en V100: resto por contexto/hueco
    if pt > 16000:
        order = sorted(fits, key=lambda e: ENGINES.index(e))
        for e in order:
            if load[e["name"]] < e["soft"]:
                return e["model"], e["name"], f"long-ctx pt={pt}"
        e = order[0]
        return e["model"], e["name"], f"long-ctx pt={pt} (queued)"
    # General: V100 primero (soft=1), luego RX480, luego Arc (Qwen3-4B), luego LFM
    for e in fits:
        if load[e["name"]] < e["soft"]:
            return e["model"], e["name"], f"pt={pt} mt={mt} load={load[e['name']]}"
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
