# Benchmark Qwen3-4B: dos contenedores OVMS

- Fecha: `2026-11-23T18:04:18+01:00`
- Modelo: `Qwen3B-4B-int4-ov` INT4, `enable_thinking=false`
- Repeticiones por escenario y temperatura de caché: **3**
- Salida máxima por petición: **128 tokens**
- Ruido único por prompt frío: **2500 palabras**
- `prefill_tps` es aproximado: `prompt_tokens / TTFT`, e incluye HTTP y posible cola.
- `decode_tps` usa tokens de `usage` entre el primer y último delta con texto.
- Throughput agregado = tokens de salida del lote / wall time del lote (incluye prefill).

| Escenario | Caché | Peticiones | Wall (s) | Agregado (tok/s) | TTFT mediana (s) | Decode/petición (tok/s) | Prefill aprox. (tok/s) |
|---|---|---:|---:|---:|---:|---:|---:|
| single-a | cold | 1 | 44.70 | 2.86 | 37.43 | 17.48 | 416.0 |

## Interpretación

Comparar `same-a-n2` con `dual-n2`: ambos comparten una única iGPU; dos
contenedores no crean una segunda GPU. `single-a` y `single-b` establecen
la referencia individual. Los casos `warm` miden la repetición byte por byte
del mismo prompt e incluyen el beneficio de la prefix cache.
