# Benchmark NeuralSplice `:18092` (2026-12-25)

Método: `bench_gateway.py` (mismo prompt, `temperature 0`, `stream: true`,
`max_tokens: 96`), 3 peticiones por ruta; la primera es calentamiento y se
reporta la mediana de las 2 restantes. `tok/s` = eventos SSE con texto / tiempo
total. Gateway = `http://127.0.0.1:18092/v1`; directo = cada motor en su puerto.
Comprobado además que el texto devuelto por el gateway es idéntico byte a byte
al del motor directo en los tres casos.

| Motor (modelo) | Tok/s directo | Tok/s NeuralSplice | TTFT directo | TTFT NeuralSplice | Total directo | Total NeuralSplice |
|---|---:|---:|---:|---:|---:|---:|
| V100 ninfer (`qwen4-35b-a3b`) | 26,57 | 25,34 | 0,096 s | 0,097 s | 1,637 s | 1,741 s |
| RX480 llama.cpp (`qwen3-4b-rx480`) | 39,84 | 40,31 | 0,023 s | 0,025 s | 2,410 s | 2,382 s |
| Arc iGPU OVMS (`Qwen3-4B-64k-int4-ov`) | 12,55 | 11,89 | 0,228 s | 0,272 s | 7,493 s | 7,907 s |

Lectura:

- El front door es **routing puro** (`engine-door mode=http-proxy`,
  `acceleration=false`): no hay spec-decode ni KV splicing en esta ruta, así que
  no se espera ganancia de tok/s; el coste añadido del salto es ~2 ms de TTFT y
  0,1–0,4 s de tiempo total (ruido de carga de las GPUs incluidas).
- Identidad de salida: sí, texto igual en los tres motores con `temperature 0`.
- `model: auto` responde 404 en este modo: el door HTTP enruta solo por id de
  modelo publicado en `/v1/models`.
- Quirk observado: el SSE de OVMS (`:8006`) ya trae líneas en blanco y, a través
  del door, aparecen además tamaños de chunk (`95\r`, `a6\r`) intercalados.
  Clientes que filtran líneas `data:` funcionan igual; un parser SSE estricto
  debe ignorar las líneas que no empiezan por `data:`.
- Coste medido de cada motor (prefill/decode) lo guarda `splice up` en
  `./state/topology.json`; los bench por motor del día: V100 512/2048 tokens
  (medido por `splice up`), OVMS 516/2017 tokens con `splice bench` (11,6 / 10,3
  tok/s de decode).
