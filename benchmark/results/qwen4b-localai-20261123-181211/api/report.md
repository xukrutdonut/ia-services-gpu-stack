# Benchmark Qwen3-4B: dos contenedores OVMS

- Fecha: `2026-11-23T18:12:55+01:00`
- Modelo: `Qwen3B-4B-int4-ov` INT4, `enable_thinking=false`
- Repeticiones por escenario y temperatura de caché: **3**
- Salida máxima por petición: **96 tokens**
- Ruido único por prompt frío: **650 palabras**
- `prefill_tps` es aproximado: `prompt_tokens / TTFT`, e incluye HTTP y posible cola.
- `decode_tps` usa tokens de `usage` entre el primer y último delta con texto.
- Throughput agregado = tokens de salida del lote / wall time del lote (incluye prefill).

| Escenario | Caché | Peticiones | Wall (s) | Agregado (tok/s) | TTFT mediana (s) | Decode/petición (tok/s) | Prefill aprox. (tok/s) |
|---|---|---:|---:|---:|---:|---:|---:|
| single-a | cold | 1 | 8.29 | 11.58 | 3.77 | 21.03 | 1088.5 |
| single-a | warm | 1 | 4.76 | 20.16 | 0.22 | 20.90 | 18957.5 |
| single-a | cold | 1 | 8.28 | 11.59 | 3.73 | 20.86 | 1103.3 |
| single-a | warm | 1 | 4.98 | 19.28 | 0.22 | 19.96 | 18804.9 |
| single-a | cold | 1 | 8.95 | 10.73 | 4.00 | 19.19 | 1024.4 |
| single-a | warm | 1 | 4.83 | 19.86 | 0.20 | 20.52 | 20139.5 |
| single-b | cold | 1 | 8.79 | 10.92 | 4.06 | 20.09 | 1007.6 |
| single-b | warm | 1 | 4.96 | 19.36 | 0.22 | 20.03 | 18845.3 |
| single-b | cold | 1 | 8.72 | 11.00 | 4.04 | 20.30 | 1012.4 |
| single-b | warm | 1 | 5.01 | 19.17 | 0.21 | 19.82 | 19095.0 |
| single-b | cold | 1 | 8.62 | 11.14 | 3.88 | 20.02 | 1063.6 |
| single-b | warm | 1 | 4.96 | 19.34 | 0.21 | 20.00 | 19218.4 |
| same-a-n2 | cold | 2 | 15.60 | 12.31 | 6.58 | 11.74 | 723.6 |
| same-a-n2 | warm | 2 | 6.70 | 28.67 | 0.23 | 14.75 | 18700.5 |
| same-a-n2 | cold | 2 | 13.92 | 13.80 | 5.96 | 13.35 | 795.8 |
| same-a-n2 | warm | 2 | 6.61 | 29.06 | 0.34 | 15.22 | 12311.9 |
| same-a-n2 | cold | 2 | 14.01 | 13.71 | 6.20 | 13.38 | 734.6 |
| same-a-n2 | warm | 2 | 6.81 | 28.19 | 0.33 | 14.72 | 12526.0 |
| dual-n2 | cold | 2 | 18.11 | 10.60 | 7.58 | 9.04 | 538.0 |
| dual-n2 | warm | 2 | 10.14 | 18.94 | 0.43 | 9.85 | 9397.4 |
| dual-n2 | cold | 2 | 17.73 | 10.83 | 7.80 | 9.57 | 527.8 |
| dual-n2 | warm | 2 | 10.75 | 17.85 | 0.46 | 9.24 | 9087.0 |
| dual-n2 | cold | 2 | 17.22 | 11.15 | 7.59 | 9.87 | 540.5 |
| dual-n2 | warm | 2 | 11.20 | 17.15 | 0.38 | 8.79 | 10965.0 |

## Interpretación

Comparar `same-a-n2` con `dual-n2`: ambos comparten una única iGPU; dos
contenedores no crean una segunda GPU. `single-a` y `single-b` establecen
la referencia individual. Los casos `warm` miden la repetición byte por byte
del mismo prompt e incluyen el beneficio de la prefix cache.
