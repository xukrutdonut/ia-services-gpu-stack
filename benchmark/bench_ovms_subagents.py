#!/usr/bin/env python3
"""Benchmark Qwen3-4B en dos OVMS: TTFT, decode y throughput concurrente.

Sin dependencias externas. Los prompts fríos son únicos desde el primer token para
no medir la prefix cache como si fuera prefill. Cada lote frío se repite después
byte por byte para medir el caso caliente. El decode excluye el TTFT y usa los
contadores `usage` del propio OVMS.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

MODEL = "Qwen3B-4B-int4-ov"
ENDPOINTS = {
    "ovms-a": "http://127.0.0.1:8006",
    "ovms-b": "http://127.0.0.1:8016",
}
SCENARIOS = {
    "single-a": ["ovms-a"],
    "single-b": ["ovms-b"],
    "same-a-n2": ["ovms-a", "ovms-a"],
    "dual-n2": ["ovms-a", "ovms-b"],
}
WORDS = (
    "arc cache gpu local agente tokens prueba inference openvino qwen sistema "
    "memoria calculo paralelo contexto herramienta datos modelo velocidad "
    "neuronal pipeline batch prefijo salida entrada latencia hardware software "
    "valencia servidor router tensor kernel driver silicon benchmark ejecucion"
).split()


def make_prompt(scenario: str, rep: int, worker: int, words: int) -> str:
    rng = random.Random(f"{scenario}:{rep}:{worker}:{words}:qwen4b-v1")
    # La variación empieza al principio y recorre todo el prompt: no basta con
    # cambiar un sufijo, porque OVMS cachea prefijos compartidos.
    noise = " ".join(rng.choice(WORDS) + str(rng.randrange(100000)) for _ in range(words))
    return (
        f"Prueba independiente {scenario}-{rep}-{worker}. {noise}. "
        "Después del texto anterior, cuenta del 1 al 100 separando los números "
        "por comas y sin añadir explicaciones."
    )


def payload(prompt: str, max_tokens: int) -> dict:
    return {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": "Responde solo lo pedido, sin razonar en voz alta."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0,
        "max_tokens": max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
        "chat_template_kwargs": {"enable_thinking": False},
    }


def completion(endpoint: str, body: dict, timeout: int, metadata: dict) -> dict:
    url = endpoint + "/v1/chat/completions"
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    started = time.monotonic()
    first = None
    last = None
    usage = {}
    finish_reason = None
    delta_count = 0
    text_parts = []
    with urllib.request.urlopen(request, timeout=timeout) as response:
        while True:
            line = response.readline()
            if not line:
                break
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                continue
            event = json.loads(data)
            if event.get("usage"):
                usage = event["usage"]
            for choice in event.get("choices", []):
                finish_reason = choice.get("finish_reason") or finish_reason
                delta = choice.get("delta") or {}
                text = (
                    delta.get("content")
                    or delta.get("reasoning_content")
                    or delta.get("reasoning")
                    or ""
                )
                if text:
                    now = time.monotonic()
                    first = now if first is None else first
                    last = now
                    delta_count += 1
                    text_parts.append(text)
    ended = time.monotonic()
    completion_tokens = usage.get("completion_tokens")
    token_source = "ovms.usage"
    if completion_tokens is None:
        completion_tokens = delta_count
        token_source = "sse_deltas_estimate"
    decode_seconds = max(0.0, (last - first)) if first is not None and last is not None else 0.0
    decode_tps = None
    if decode_seconds > 0 and completion_tokens > 1:
        decode_tps = (completion_tokens - 1) / decode_seconds
    ttft = first - started if first is not None else None
    prompt_tokens = usage.get("prompt_tokens")
    return {
        **metadata,
        "ok": bool(text_parts),
        "wall_s": ended - started,
        "ttft_s": ttft,
        "decode_s": decode_seconds,
        "decode_tps": decode_tps,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "token_source": token_source,
        "prefill_tps_approx": prompt_tokens / ttft if prompt_tokens and ttft else None,
        "finish_reason": finish_reason,
        "usage": usage,
        "output_preview": "".join(text_parts)[:120],
    }


def median(values: list[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return statistics.median(present) if present else None


def run_batch(scenario: str, mode: str, rep: int, bodies: list[dict], timeout: int) -> dict:
    labels = SCENARIOS[scenario]
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=len(labels)) as pool:
        futures = [
            pool.submit(
                completion,
                ENDPOINTS[label],
                body,
                timeout,
                {"scenario": scenario, "mode": mode, "rep": rep, "worker": i, "route": label},
            )
            for i, (label, body) in enumerate(zip(labels, bodies))
        ]
        results = [future.result() for future in futures]
    wall = time.monotonic() - started
    if not all(result["ok"] for result in results):
        raise RuntimeError(f"Respuesta vacía en {scenario}/{mode}/{rep}: {results}")
    return {
        "scenario": scenario,
        "mode": mode,
        "rep": rep,
        "wall_s": wall,
        "requests": results,
        "completion_tokens_total": sum(r["completion_tokens"] for r in results),
        "aggregate_completion_tps": sum(r["completion_tokens"] for r in results) / wall,
        "ttft_median_s": median([r["ttft_s"] for r in results]),
        "decode_tps_median": median([r["decode_tps"] for r in results]),
        "prefill_tps_median_approx": median([r["prefill_tps_approx"] for r in results]),
    }


def mem_available_kib() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1])
    except OSError:
        pass
    return None


def write_report(path: Path, result: dict) -> None:
    lines = [
        "# Benchmark Qwen3-4B: dos contenedores OVMS",
        "",
        f"- Fecha: `{result['timestamp']}`",
        f"- Modelo: `{MODEL}` INT4, `enable_thinking=false`",
        f"- Repeticiones por escenario y temperatura de caché: **{result['config']['reps']}**",
        f"- Salida máxima por petición: **{result['config']['max_tokens']} tokens**",
        f"- Ruido único por prompt frío: **{result['config']['prompt_words']} palabras**",
        "- `prefill_tps` es aproximado: `prompt_tokens / TTFT`, e incluye HTTP y posible cola.",
        "- `decode_tps` usa tokens de `usage` entre el primer y último delta con texto.",
        "- Throughput agregado = tokens de salida del lote / wall time del lote (incluye prefill).",
        "",
        "| Escenario | Caché | Peticiones | Wall (s) | Agregado (tok/s) | TTFT mediana (s) | Decode/petición (tok/s) | Prefill aprox. (tok/s) |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for batch in result["batches"]:
        lines.append(
            f"| {batch['scenario']} | {batch['mode']} | {len(batch['requests'])} | "
            f"{batch['wall_s']:.2f} | {batch['aggregate_completion_tps']:.2f} | "
            f"{batch['ttft_median_s']:.2f} | {batch['decode_tps_median'] or 0:.2f} | "
            f"{batch['prefill_tps_median_approx'] or 0:.1f} |"
        )
    lines += [
        "",
        "## Interpretación",
        "",
        "Comparar `same-a-n2` con `dual-n2`: ambos comparten una única iGPU; dos",
        "contenedores no crean una segunda GPU. `single-a` y `single-b` establecen",
        "la referencia individual. Los casos `warm` miden la repetición byte por byte",
        "del mismo prompt e incluyen el beneficio de la prefix cache.",
        "",
    ]
    path.write_text("\n".join(lines))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--max-tokens", type=int, default=128)
    parser.add_argument("--prompt-words", type=int, default=2500)
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--scenario", choices=list(SCENARIOS), action="append")
    parser.add_argument("--out-dir", type=Path)
    args = parser.parse_args()
    scenarios = args.scenario or list(SCENARIOS)
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    out_dir = args.out_dir or Path(__file__).parent / "results" / (
        "qwen4b-subagents-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    )
    out_dir.mkdir(parents=True, exist_ok=True)

    for label, endpoint in ENDPOINTS.items():
        with urllib.request.urlopen(endpoint + "/v1/models", timeout=10) as response:
            models = [m["id"] for m in json.load(response).get("data", [])]
        if MODEL not in models:
            raise RuntimeError(f"{label} no sirve {MODEL}: {models}")

    result = {
        "timestamp": timestamp,
        "model": MODEL,
        "endpoints": ENDPOINTS,
        "config": {
            "reps": args.reps,
            "max_tokens": args.max_tokens,
            "prompt_words": args.prompt_words,
            "scenarios": scenarios,
        },
        "mem_available_kib_before": mem_available_kib(),
        "batches": [],
    }
    for scenario in scenarios:
        for rep in range(args.reps):
            bodies = [
                payload(make_prompt(scenario, rep, worker, args.prompt_words), args.max_tokens)
                for worker in range(len(SCENARIOS[scenario]))
            ]
            for mode in ("cold", "warm"):
                batch = run_batch(scenario, mode, rep, bodies, args.timeout)
                result["batches"].append(batch)
                print(
                    f"{scenario:10s} {mode:4s} rep={rep} wall={batch['wall_s']:.2f}s "
                    f"agg={batch['aggregate_completion_tps']:.2f} tok/s "
                    f"ttft={batch['ttft_median_s']:.2f}s "
                    f"decode={batch['decode_tps_median'] or 0:.2f} tok/s",
                    flush=True,
                )
                # Guardado incremental: una interrupción no pierde lo ya medido.
                result["mem_available_kib_after"] = mem_available_kib()
                (out_dir / "results.json").write_text(json.dumps(result, indent=2, ensure_ascii=False))
                write_report(out_dir / "report.md", result)
    print(f"\nResultados: {out_dir / 'results.json'}\nInforme: {out_dir / 'report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
