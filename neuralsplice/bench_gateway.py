#!/usr/bin/env python3
"""Benchmark directo vs gateway unificado :18092 (NeuralSplice + NPU) via /v1/chat/completions."""
import json, statistics, time, urllib.request

_env = {}
for line in open('/home/arkantu/produccion/ia/ia-services-stack/.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        _env[k] = v
KEY_RX = _env['RX480_API_KEY']
KEY_NINFER = 'ninfer'

PROMPT = "Explica en tres frases por qué el cielo es azul, sin tecnicismos."
MAXTOK = 128
GATEWAY = "http://127.0.0.1:18092/v1"

TARGETS = [
    # nombre, modelo, base directa, key
    ("V100 ninfer", "qwen4-35b-a3b", "http://127.0.0.1:8090/v1", KEY_NINFER),
    ("RX480 llama.cpp", "qwen3-4b-rx480", "http://127.0.0.1:8081/v1", KEY_RX),
    ("Arc OVMS", "Qwen3-4B-64k-int4-ov", "http://127.0.0.1:8006/v1", None),
    ("Arc OVMS LFM", "LFM2.5-350M-int8-ov", "http://127.0.0.1:8006/v1", None),
]


def chat(base, model, key, max_tokens=MAXTOK):
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": PROMPT}],
                       "max_tokens": max_tokens, "temperature": 0, "stream": True}).encode()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    t0 = time.perf_counter()
    ttft = None
    pieces = []
    reasoning = []
    junk = 0
    req = urllib.request.Request(f"{base}/chat/completions", data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=600) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                if line:
                    junk += 1
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                d = json.loads(payload)
            except json.JSONDecodeError:
                continue
            delta = (d.get("choices") or [{}])[0].get("delta") or {}
            piece = delta.get("content") or ""
            think = delta.get("reasoning_content") or ""
            if piece and ttft is None:
                ttft = time.perf_counter() - t0
            if piece:
                pieces.append(piece)
            if think:
                reasoning.append(think)
    total = time.perf_counter() - t0
    n = len(pieces)  # un frame SSE por token en estos motores
    return {"ttft_s": ttft, "total_s": total, "tokens": n, "tok_s": n / total if total else 0,
            "text": "".join(pieces), "reasoning_tokens": len(reasoning), "junk": junk}


def med(xs):
    return statistics.median(xs)


results = {}
for name, model, base, key in TARGETS:
    direct_runs, gw_runs = [], []
    for i in range(3):
        rd = chat(base, model, key)
        rg = chat(GATEWAY, model, None)
        if i > 0:
            direct_runs.append(rd)
            gw_runs.append(rg)
    results[name] = {
        "directo": {
            "ttft_s": round(med([r["ttft_s"] or 0 for r in direct_runs]), 3),
            "total_s": round(med([r["total_s"] for r in direct_runs]), 3),
            "tok_s": round(med([r["tok_s"] for r in direct_runs]), 2),
            "tokens": direct_runs[-1]["tokens"],
            "reasoning_tokens": direct_runs[-1]["reasoning_tokens"],
        },
        "gateway": {
            "ttft_s": round(med([r["ttft_s"] or 0 for r in gw_runs]), 3),
            "total_s": round(med([r["total_s"] for r in gw_runs]), 3),
            "tok_s": round(med([r["tok_s"] for r in gw_runs]), 2),
            "tokens": gw_runs[-1]["tokens"],
            "reasoning_tokens": gw_runs[-1]["reasoning_tokens"],
        },
        "texto_igual": direct_runs[-1]["text"] == gw_runs[-1]["text"],
        "texto_directo": direct_runs[-1]["text"][:120],
        "texto_gateway": gw_runs[-1]["text"][:120],
    }

# embeddings: gateway (:18092 -> NPU :8012) vs directo
def embed(base):
    body = json.dumps({"model": "qwen3-embedding-0.6b-int4-ov", "input": ["hola mundo"]}).encode()
    t0 = time.perf_counter()
    r = urllib.request.urlopen(urllib.request.Request(f"{base}/embeddings", data=body,
                               headers={"Content-Type": "application/json"}), timeout=60)
    d = json.loads(r.read())
    return d["data"][0]["embedding"], time.perf_counter() - t0

e_dir, t_dir = embed("http://127.0.0.1:8012/v1")
e_gw, t_gw = embed("http://127.0.0.1:18092/v1")
maxdiff = max(abs(a - b) for a, b in zip(e_dir, e_gw))
print(json.dumps({"results": results,
                  "embeddings": {"dim": len(e_gw), "iguales": maxdiff < 1e-9,
                                 "max_diff": maxdiff,
                                 "directo_s": round(t_dir, 3), "gateway_s": round(t_gw, 3)}},
                 indent=2, ensure_ascii=False))
