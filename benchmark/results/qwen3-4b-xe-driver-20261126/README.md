# Benchmark Qwen3B-4B-int4-ov — driver `xe` (post-reboot) vs `i915` (base)

Servidor: OVMS :8006, iGPU Arc 130T/140T (Arrow Lake-P 8086:7d51), DRM device card0.
Tras un GPU HANG bajo carga (n=8 + prompt largo), se reinició el host y el binding
del iGPU pasó de `i915` a `xe` (lsmod: xe 72 refs, i915 0; lspci: "Kernel driver in use: xe").

## Decode (prompt corto, non-streaming, max_tokens=300, temperature=0)
- Base (i915, pre-hang, mediana de 3): 21.5 tok/s
- xe (3 pasadas): 22.8 / 22.8 / 22.0 → mediana 22.8 tok/s

=> +6% respecto a i915. Estable (no ruido). El decode del 4B no está limitado por
banda de DDR5 (modelo pequeño), así que la mejora viene del driver.

## Prefill (prompt 225 tok, max_tokens=1)
- run 0 frío: 1269 tok/s (TTFT 0.177s)
- run 1-2: hits de prefix-cache (3424 / 4995 tok/s)
Nota: no coral con el 1543 base (ese prompt era de 1220 tok). Prefill con prompt
corto domina latencia de arranque; para comparar coral habría que re-mesurar con
el prompt de 1220 tok.

## Concurrencia
Sin re-mesurar post-xe (ya se hizo en i915: ~lineal hasta n=6, 85.7 aggr tok/s a n=6;
el driver no cambia el batching de OVMS). Preferible no estresar el iGPU con n=8 de
nuevo (causó el hang).

## Conclusión / recomendación
- Ganancia real de `xe`: +6% decode (21.5 -> 22.8 tok/s), estable en 3 pasadas.
- El único hang registrado bajo carga fue con `i915` (pre-reboot, dmesg "i915 GPU HANG"),
  no con `xe`; el dmesg del boot actual con xe está limpio (0 errores engine / 0 resets).
- Sin evidencia de que xe sea más inestable; dato con una sola muestra.
- Factor de riesgo real = concurrencia alta (n=8) + contexto largo, no el driver.
  Límite operativo: no pasar de ~n=6 de concurrencia al LLM en la iGPU.

=> Recomendación: mantener `xe`, cap de concurrencia ~6.

## Config observada
Contenedor localai-ovms-ocr corre `--config_path /config.json --rest_port 8000`
(no los flags de compose); el Qwen3B se sirve vía config recargado.
