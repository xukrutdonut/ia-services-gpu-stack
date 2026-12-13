#!/usr/bin/env python3
# bench_gemma_ovms.py — benchmark tok/s de Gemma-4-26B-A4B-it-int4-ov en OVMS :8006.
# Metodologia (skill intel-arc-igpu-llm-tuning):
#   - prefill: prompts UNICOS (un prefijo repetido cae en prefix cache y miente el TTFT).
#   - decode:  tiempo entre el 1er y ultimo delta streamed (el wall total contamina con prefill).
#   - cuenta content + reasoning_content (los modelos hibridos esconden tokens en otras claves).
# Uso: python3 bench_gemma_ovms.py [--max-tokens 256] [--reps 3] [--concurrency 1] [--prompt largo]
import argparse, json, os, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

URL = os.environ.get("OVMS_URL", "http://127.0.0.1:8006")
MODEL = os.environ.get("MODEL", "gemma-4-26b-a4b-it-int4-ov")

SYSTEM = "Eres un asistente tecnico espanol. Responde siempre en prosa continua y detallada, sin listas ni encabezados."
PROMPT = (
    "Explica con detalle como funciona una GPU moderna: arquitectura de shaders, "
    "jerarquia de memoria (VRAM, cache, registros), pipeline de rasterizacion y "
    "modelo de ejecucion SIMT. Desarrolla al menos 250 palabras."
)
LONG_PROMPT = PROMPT * 60   # ~prefill largo (decenas de miles de tokens)

def _sses(body):
    """POST stream y vuelve lista de dicts SSE data (+ timestamps)."""
    req = urllib.request.Request(URL + "/v3/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    chunks = []
    with urllib.request.urlopen(req, timeout=900) as r:
        buf = b""
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.strip()
                if not line.startswith(b"data:"):
                    continue
                d = line[5:].strip()
                if d == b"[DONE]":
                    break
                try:
                    obj = json.loads(d)
                except Exception:
                    continue
                for c in obj.get("choices", []):
                    dl = c.get("delta", {})
                    chunks.append((time.monotonic(), dl))
    return chunks

def run_once(seed, max_tokens, long_prefill):
    prompt = LONG_PROMPT if long_prefill else PROMPT + f" {seed}"
    body = dict(model=MODEL, messages=[
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": prompt},
    ], stream=True, max_tokens=max_tokens)
    chunks = _sses(body)
    # primer timestamp del contenido (TTFT) y tiempo del primer->ultimo delta (decode puro)
    content_ts = [ts for ts, c in chunks if c.get("content") or c.get("reasoning_content")]
    if not content_ts:
        return None
    t0, t1 = content_ts[0], content_ts[-1]
    prefill_toks = sum(len((c.get("content") or c.get("reasoning_content") or "").split()) for _, c in chunks)  # approx
    # contar tokens de salida aproximado por palabras
    out_words = sum(len((c.get("content") or c.get("reasoning_content") or "").split()) for _, c in chunks)
    usage = chunks[-1][1].get("usage", {}) if chunks else {}
    comp_tokens = (usage.get("completion_tokens") if usage else None)
    decode_toks = comp_tokens or out_words or (prefill_toks or 1)
    decode_t0 = content_ts[0]
    # decode window: desde primer delta hasta el ultimo (excluye el TTFT time-to-first)
    decode_span = t1 - decode_t0
    return dict(
        ttft=content_ts[0] - chunks[0][0],
        decode_toks=decode_toks,
        decode_span=decode_span,
        decode_tps=decode_toks / decode_span if decode_span > 0 else 0.0,
        out_words=out_words,
        usage=usage,
    )

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--max-tokens", type=int, default=256)
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--long-prefill", action="store_true", help="usar prompt largo (prefill pesado)")
    args = ap.parse_args()

    # verificar modelo servido
    try:
        with urllib.request.urlopen(URL + "/v1/models", timeout=10) as r:
            served = [m["id"] for m in json.load(r)["data"]]
    except Exception as e:
        served = []
    if MODEL not in served:
        print(f"AVISO: {MODEL} NO esta servido. Servidos: {served}")
        print("  Cargalo con: ovms-model only " + MODEL)
        return 2

    print(f"== {MODEL} @ {URL} — reps={args.reps} max_tok={args.max_tokens} conc={args.concurrency} long_prefill={args.long_prefill}")
    results = []
    t_start = time.monotonic()
    with ThreadPoolExecutor(max_workers=args.concurrency) as ex:
        futs = [ex.submit(run_once, i, args.max_tokens, args.long_prefill)
                for i in range(args.reps * args.concurrency)]
        for f in futs:
            r = f.result()
            if r:
                results.append(r)
    wall = time.monotonic() - t_start

    decodes = [r["decode_tps"] for r in results]
    ttfts = [r["ttft"] for r in results]
    agg = sum(r["decode_toks"] for r in results)
    n = len(decodes)
    if not n:
        print("sin resultados, sin medias"); return 1
    print(f"\n{n} runs en {wall:.1f}s — decode agregado {agg:.0f} tokens ({agg/wall:.1f} tok/s agg)")
    print(f"decode tps  mediana {sorted(decodes)[n//2]:.1f}  media {sum(decodes)/n:.1f}  min {min(decodes):.1f}  max {max(decodes):.1f}")
    print(f"TTFT(s)     mediana {sorted(ttfts)[n//2]:.2f}  media {sum(ttfts)/n:.2f}")
    print(f"decode_toks {decodes[0]:.0f}" if decodes else "")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
