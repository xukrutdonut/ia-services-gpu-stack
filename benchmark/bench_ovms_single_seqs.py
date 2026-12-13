#!/usr/bin/env python3
"""Benchmark de concurrencia (N=1,2,4) en un único contenedor OVMS :8006."""
import argparse
import concurrent.futures
import json
import secrets
import statistics
import time
import urllib.request
from pathlib import Path

URL = 'http://127.0.0.1:8006/v1/chat/completions'
MODEL = 'Qwen3B-4B-int4-ov'
BASE_TEXT = (
    'Contexto de evaluación clínica y técnica para medición de concurrencia en iGPU Intel Arc con OpenVINO Model Server. '
    'Cada secuencia mantiene su propio historial y caché KV mientras comparte ancho de banda de memoria y cómputo. '
) * 80


def one_call(prompt, max_tokens=96, timeout=120):
    payload = json.dumps({
        'model': MODEL,
        'messages': [{'role': 'user', 'content': prompt}],
        'max_tokens': max_tokens,
        'temperature': 0.0,
        'stream': True,
        'stream_options': {'include_usage': True},
        'chat_template_kwargs': {'enable_thinking': False},
    }).encode()
    req = urllib.request.Request(URL, data=payload, headers={'Content-Type': 'application/json'})
    t0 = time.monotonic()
    t_first = None
    usage = None
    chunks = 0
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        for raw in resp:
            line = raw.decode('utf-8', errors='replace').strip()
            if not line.startswith('data:'):
                continue
            data = line[5:].strip()
            if data == '[DONE]':
                break
            obj = json.loads(data)
            if obj.get('usage'):
                usage = obj['usage']
            choices = obj.get('choices') or []
            if choices:
                delta = choices[0].get('delta') or {}
                if delta.get('content'):
                    if t_first is None:
                        t_first = time.monotonic()
                    chunks += 1
    t_end = time.monotonic()
    pt = (usage or {}).get('prompt_tokens', 0)
    ct = (usage or {}).get('completion_tokens', chunks)
    ttft = (t_first - t0) if t_first else (t_end - t0)
    gen_t = max(t_end - (t_first or t0), 1e-6)
    return {
        'wall_s': t_end - t0,
        'ttft_s': ttft,
        'decode_tps': ct / gen_t,
        'prompt_tokens': pt,
        'completion_tokens': ct,
    }


def run_batch(n, warm_prompt=None):
    prompts = [warm_prompt] * n if warm_prompt else [
        f'ID={secrets.token_hex(6)}\n{BASE_TEXT}\nResume en 4 puntos breves qué factores limitan la concurrencia.'
        for _ in range(n)
    ]
    t0 = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=n) as ex:
        res = list(ex.map(one_call, prompts))
    wall = time.monotonic() - t0
    tot_out = sum(r['completion_tokens'] for r in res)
    return {
        'n': n,
        'cache': 'warm' if warm_prompt else 'cold',
        'wall_s': round(wall, 3),
        'agg_tps': round(tot_out / wall, 2),
        'ttft_med_s': round(statistics.median(r['ttft_s'] for r in res), 3),
        'decode_med_tps': round(statistics.median(r['decode_tps'] for r in res), 2),
        'prompt_tokens': [r['prompt_tokens'] for r in res],
        'completion_tokens': [r['completion_tokens'] for r in res],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--label', required=True)
    ap.add_argument('--reps', type=int, default=3)
    ap.add_argument('--out', type=Path, required=True)
    args = ap.parse_args()

    # Calentar modelo y comprobar salud
    one_call('Di OK.', max_tokens=8)

    warm_p = f'WARM={secrets.token_hex(4)}\n{BASE_TEXT}\nEnumera 4 factores clave de rendimiento.'
    # Precalentar prefijo warm
    one_call(warm_p, max_tokens=96)

    rows = []
    for n in (1, 2, 4):
        for cache in ('cold', 'warm'):
            for rep in range(args.reps):
                r = run_batch(n, warm_prompt=warm_p if cache == 'warm' else None)
                r.update({'label': args.label, 'rep': rep})
                rows.append(r)
                print(f"{args.label} n={n} {cache:4s} rep={rep} wall={r['wall_s']:6.2f}s agg={r['agg_tps']:6.2f} ttft={r['ttft_med_s']:5.2f}s dec={r['decode_med_tps']:5.2f}", flush=True)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(rows, indent=2) + '\n')


if __name__ == '__main__':
    main()
