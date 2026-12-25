# Benchmark NeuralSplice `:18092` (2026-12-25, v2)

Método: `bench_gateway.py` vía `/v1/chat/completions` en streaming, prompt
"Explica en tres frases por qué el cielo es azul, sin tecnicismos.",
`temperature 0`, `max_tokens 128`, 3 peticiones por ruta (la primera es
calentamiento, se reporta la mediana de las 2 siguientes). `tok/s` = frames
SSE con `delta.content` / tiempo total. Gateway = `http://127.0.0.1:18092/v1`
(nginx `neuralsplice-front` → `splice-engine-door` `:18093`).

| Motor (modelo) | Tok/s directo | Tok/s gateway | TTFT directo | TTFT gateway | Total directo | Total gateway |
|---|---:|---:|---:|---:|---:|---:|
| V100 ninfer (`qwen4-35b-a3b`) | 29,38 | 29,82 | 0,049 s | 0,048 s | 1,413 s | 1,375 s |
| RX480 llama.cpp (`qwen3-4b-rx480`) | 38,28 | 37,60 | 0,027 s | 0,026 s | 2,299 s | 2,340 s |
| Arc iGPU OVMS (`Qwen3-4B-64k-int4-ov`) | **0** (123 tok de reasoning, `content` vacío) | **10,67** (69 tok de respuesta) | — | 0,350 s | 12,566 s | **6,488 s** |
| Arc iGPU OVMS (`LFM2.5-350M-int8-ov`) | 68,12 | 74,31 | 0,067 s | 0,063 s | 1,409 s | 1,292 s |

Texto idéntico byte a byte entre directo y gateway en V100, RX480 y LFM; en
OVMS el gateway además cambia el resultado: sin `enable_thinking: false` OVMS
llenaba `max_tokens` con `reasoning_content` y devolvía `content` vacío a los
12,6 s; con el `default_body_fields` del gateway responde completo en 6,5 s.

Embeddings (NPU `:8012`, `qwen3-embedding-0.6b-int4-ov`): vía
`http://127.0.0.1:18092/v1/embeddings` vector de 1024 dims **idéntico**
(max_diff 0,0) al directo, 0,747 s vs 0,775 s.

Lectura:

- El front door sigue siendo **routing puro** (`engine-door mode=http-proxy`,
  `acceleration=false`): no hay spec-decode ni KV splicing, por eso el coste del
  salto es ~0 ms en TTFT y ruido (<0,05 s) en total. Las mejoras de esta ronda
  son de configuración: NPU unificada en `:18092`, OVMS sin thinking por
  defecto y LFM2.5-350M expuesto (el LLM más rápido del mesh, ~74 tok/s).
- En la V100 el tok/s depende mucho de la tarea: con texto predecible (p.ej.
  "Cuenta de 1 a 20…") el MTP de ninfer acepta ~92 % de borradores y llega a
  ~112 tok/s; en prosa la aceptación baja y ronda 29 tok/s. Medido con
  `/v1/completions`, 80 tokens: `predicted_per_second 112,6` (58/63 borradores
  aceptados).
- Aceleración real con NeuralSplice (Neural Reflex + draft/verify) requiere que
  el contenedor posea el decode (`splice up MODEL.gguf`): aquí no cabe — V100
  32/32 GiB con ninfer (el GGUF Qwen4-35B-A3B ocupa 33 GB) y RX480 ocupada por
  la delegación de Hermes. La NPU Intel solo compila embeddings/clasificación
  (los decodificadores no pasan del `vcl`), y OVMS no verifica lotes de tokens.
- Coste medido de cada motor (prefill/decode) lo guarda `splice up` en
  `./state/topology.json`; OVMS `Qwen3-4B-64k-int4-ov` medido con `splice bench`
  a 516/2017 tokens (11,6 / 10,3 tok/s de decode).
- Quirk SSE de OVMS: su stream trae líneas en blanco y, a través del door,
  tamaños de chunk intercalados (`95\r`). Los clientes que filtran líneas
  `data:` funcionan igual; un parser estricto debe ignorar las demás.
