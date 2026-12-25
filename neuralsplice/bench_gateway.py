#!/usr/bin/env python3
"""Benchmark directo vs NeuralSplice (:18092) para los 3 motores del homelab."""
import json, statistics, time, urllib.request

# La key del llama-server de la RX480 vive en el .env del stack (no es la de Hermes).
_env = {}
for line in open('/home/arkantu/produccion/ia/ia-services-stack/.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        _env[k] = v
key_rx = _env['RX480_API_KEY']

PROMPT = "Explica en tres frases por qué el cielo es azul, sin tecnicismos."
MAXTOK = 96

TARGETS = [
    ("V100 ninfer", "qwen4-35b-a3b", "http://127.0.0.1:8090/v1", "ninfer"),
    ("RX480 llama.cpp", "qwen3-4b-rx480", "http://127.0.0.1:8081/v1", key_rx),
    ("Arc iGPU OVMS", "Qwen3-4B-64k-int4-ov", "http://127.0.0.1:8006/v1", None),
]
GATEWAY = "http://127.0.0.1:18092/v1"


def stream(base, model, key, max_tokens=MAXTOK, prompt=PROMPT):
    body = json.dumps({"model": model, "prompt": prompt, "max_tokens": max_tokens,
                       "temperature": 0, "stream": True}).encode()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    t0 = time.perf_counter()
    ttft = None
    text = []
    usage = None
    finish = None
    junk = 0
    req = urllib.request.Request(f"{base}/completions", data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=300) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                if line and line != "\r":
                    junk += 1
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                d = json.loads(payload)
            except json.JSONDecodeError:
                continue
            ch = (d.get("choices") or [{}])[0]
            piece = ch.get("text") or ""
            if piece and ttft is None:
                ttft = time.perf_counter() - t0
            text.append(piece)
            if ch.get("finish_reason"):
                finish = ch["finish_reason"]
            if d.get("usage"):
                usage = d["usage"]
            if d.get("timings"):
                usage = {**(usage or {}), **{k: d["timings"].get(k) for k in ("predicted_n", "prompt_n")}}
    total = time.perf_counter() - t0
    out = "".join(text)
    n = sum(1 for p in text if p)  # un evento SSE por token en estos tres motores
    return {"ttft_s": ttft, "total_s": total, "tokens": n, "tok_s": n / total if total > 0 else 0,
            "text": out, "finish": finish, "junk": junk}


def med(xs):
    return statistics.median(xs)


results = {}
for name, model, base, key in TARGETS:
    runs_d, runs_g = [], []
    for i in range(3):
        rd = stream(base, model, key)
        rg = stream(GATEWAY, model, None)
        if i > 0:  # la primera es calentamiento
            runs_d.append(rd); runs_g.append(rg)
    same = runs_d[-1]["text"] == runs_g[-1]["text"]
    row = {
        "directo": {"ttft_s": round(med([r["ttft_s"] for r in runs_d]), 3),
                     "total_s": round(med([r["total_s"] for r in runs_d]), 3),
                     "tok_s": round(med([r["tok_s"] for r in runs_d]), 2),
                     "tokens": runs_d[-1]["tokens"]},
        "neuralsplice": {"ttft_s": round(med([r["ttft_s"] for r in runs_g]), 3),
                          "total_s": round(med([r["total_s"] for r in runs_g]), 3),
                          "tok_s": round(med([r["tok_s"] for r in runs_g]), 2),
                          "tokens": runs_g[-1]["tokens"]},
        "overhead_total_s": round(med([r["total_s"] for r in runs_g]) - med([r["total_s"] for r in runs_d]), 3),
        "overhead_ttft_s": round(med([r["ttft_s"] for r in runs_g]) - med([r["ttft_s"] for r in runs_d]), 3),
        "texto_igual": same,
        "junk_directo": runs_d[-1]["junk"],
        "junk_gateway": runs_g[-1]["junk"],
        "texto": runs_g[-1]["text"][:90],
    }
    results[name] = row

# `model: auto` no existe en engine-door (http-proxy): comprobar que responde 404 claro
try:
    auto = stream(GATEWAY, "auto", None, max_tokens=8, prompt="2+2=")
    auto_rec = {"auto_ok": bool(auto["text"].strip())}
except Exception as exc:  # noqa: BLE001
    auto_rec = {"auto_ok": False, "auto_error": f"{type(exc).__name__}: {exc}"}
print(json.dumps({"results": results, **auto_rec}, indent=2, ensure_ascii=False))
