# Inferencia directa

No hay gateway central ni orquestador. Cada cliente configura el proveedor
OpenAI-compatible, su **ID real** de modelo y autenticación solo si ese proveedor
la requiere. Hermes usa la configuración de su home: [integración](hermes-webui/README.md).

## Proveedores

| Proveedor | Base desde el host | Modelos publicados por `/v1/models` |
|---|---|---|
| RX480 llama.cpp Vulkan | `http://127.0.0.1:8081/v1` | `qwen3-4b-rx480` (Qwen3-4B-Instruct-2507 Q4_K_M, 4 slots, ctx 98304 unificado) |
| RX480 llama.cpp Vulkan (LFM) | `http://127.0.0.1:8083/v1` | `lfm2.5-350m-rx480` (4 slots, ctx 16384) |
| ninfer (V100, en el stack) | `http://127.0.0.1:8090/v1` | IDs configurados en `ninfer/ninfer-router.ini` |
| Hailo externo | `http://192.168.0.80:8089/v1` | `ocr-hailo-8l`, `clip-resnet-50x4-hailo` |
| NPU externa | `http://127.0.0.1:8012/v1` | `qwen3-embedding-0.6b-int4-ov` |

## Paralelismo por motor (medido 2026-12-22)

| Motor | Modelo | n=1 | n=2 | n=4 | Límite útil |
|---|---|---:|---:|---:|---|
| RX480 `:8081` (`--parallel 4 --kv-unified`) | Qwen3-4B Q4_K_M | 46 tok/s | 69 tok/s (36/req) | 80-83 tok/s (22/req) | **4 subagentes** (n=8 no sube agregado: 82 tok/s, 11 tok/s/req) |
| NPU `:8012` (estático 1×512, serializado) | qwen3-embedding-0.6b int4 | 0,70 s/texto | — | 4 en 2,65 s (0,66 s/texto) | 1 petición a la vez (cola) |

Valores agregados = tokens de salida del lote / wall time del lote. Hermes (perfil
`localai`) delega a la RX480 con `max_concurrent_children: 4`; la iGPU Arc se
liberó de los motores el 2026-12-26 (alias `rx480-4b` en `localai` => `qwen3-4b-rx480`). Regla:
si cambia el número de slots del llama-server, ajustar `max_concurrent_children`
al mismo valor.

El KV de la RX480 va unificado (`--kv-unified`): un pool de 98304 tokens compartido
por los 4 slots, 6,4/8,6 GiB de VRAM (~2,2 GiB libres). Sin `--kv-unified`, `-c` se
divide entre slots (16384 cada uno) y los prompts largos de subagente fallan.

La NPU (`:8012`) responde sin autenticación. No confundir su modelo de embeddings
con CLIP (imagen-imagen). La iGPU Arc quedó libre de motores (ver más abajo).

Comprobar siempre `/v1/models` **y** una generación real: el listado no prueba
inferencia.

## ninfer en la V100 (`:8090`)

`ninfer-server` pertenece al Compose principal y ejecuta el router como proceso
principal. Monta el preset desde `ninfer/ninfer-router.ini` y los modelos desde
`/mnt/data/modelos/ninfer`. Tras reiniciar el contenedor el motor vuelve a arrancar;
una unidad de usuario reintenta el arranque si DATA o Docker aún no están listos.
El modelo se carga bajo demanda. El servicio requiere la GPU CDI: si la eGPU no
está enumerada, el `up` del stack puede fallar al iniciarlo.

```bash
docker compose up -d ninfer-server
./ninfer/ninfer-mgr.sh status
./ninfer/ninfer-mgr.sh load qwen3.8-35b-a3b
curl --fail http://127.0.0.1:8090/v1/models
```

Para aplicar cambios al preset: `./ninfer/ninfer-router.sh restart`.

La [migración](docs/retirada-openwebui-litellm.md) explica la retirada de
contenedores, datos y clientes externos. Las mediciones y procedimientos previos
se preservan en el [archivo histórico no operativo](docs/history/inference-before-hermes.md).

## NeuralSplice (front door unificado, `:18092`)

`neuralsplice-front` (nginx en `:18092`) delante de `neuralsplice`
(`splice-engine-door` en `:18093`) publica **un solo endpoint OpenAI-compatible**
para todo el host: chat/completions a los LLM y embeddings a la NPU.

| Modelo pedido a `:18092` | Motor real |
|---|---|
| `qwen4-35b-a3b` (y el resto de ids de ninfer) | V100 ninfer `:8090` |
| `qwen3-4b-rx480` | RX480 llama.cpp `:8081` vía `rx480-auth-proxy` `:18082` |
| `lfm2.5-350m-rx480` | RX480 llama.cpp `:8083` (modelo rápido) |
| `qwen3-embedding-0.6b-int4-ov` | NPU Intel `:8012` (solo `/v1/embeddings`) |

- El door nativo solo implementa `/v1/chat/completions`, `/v1/completions` y
  `/v1/models`; por eso `neuralsplice-front` intercepta `POST /v1/embeddings`
  y lo manda a la NPU (`:8012`), y todo lo demás al door (`:18093`). El modelo
  de embeddings aparece igualmente en `:18092/v1/models`.
- La NPU Intel (AI Boost) de este equipo **solo compila modelos de embeddings y
  clasificación**: sus `ov_compiled_model` con decodificadores de texto (qwen3-0.6b)
  no pasan del compilador `vcl`, así que no puede actuar de drafter ni de LLM.
- El campo `default_body_fields` de `engine-door` (`neuralsplice/extra-engines.json`)
  inyecta `chat_template_kwargs.enable_thinking=false` en las peticiones a
  `ovms-qwen`: sin eso OVMS gastaba todo el `max_tokens` en `reasoning_content`
  y devolvía `content` vacío (~12,6 s sin respuesta útil); con ello responde en
  ~6,5 s (medido 2026-12-25, ver `neuralsplice/BENCHMARK.md`).
- El `llama-server` de la RX480 exige `--api-key`, y el descubrimiento de
  NeuralSplice no manda `Authorization`; por eso `rx480-auth-proxy`
  (`nginx:alpine`, `neuralsplice/nginx-rx480.conf.template`) inyecta el Bearer
  desde `RX480_API_KEY` del `.env`.
- **Arc/OVMS retirada (2026-12-26)**: la iGPU se liberó de los motores de IA;
  `ia-gpu-intel-openvino` está parado y ya no arranca con `docker compose up`
  (`profiles: ["arc"]` en el compose; solo con
  `docker compose --profile arc up -d ia-gpu-intel-openvino`). Se conservan sus
  modelos y servables en `ia-gpu-intel-openvino/` por si se usan a mano (OCR).
  `extra-engines.json` ya no incluye OVMS; el alias `arc-4b`/proveedor `arc-ovms`
  se sustituyó por `rx480-4b`/`rx480` en `localai`, y la delegación de `zotero`
  pasa a `qwen3-4b-rx480` (`:8081`).
- En este modo es **routing puro** (`engine-door mode=http-proxy`,
  `acceleration=false`): el trial de `splice up` no acepta decode gestionado
  porque los pesos los sirven motores ajenos al contenedor. Para aceleración
  real (Neural Reflex/spec-decode) hay que servir un GGUF con
  `splice up MODEL.gguf` en una GPU libre: aquí la V100 tiene 32/32 GiB con
  ninfer y el GGUF Qwen4-35B-A3B ocupa 33 GB, y la RX480 sirve delegación.
- Estado y ruta renderizada: `./neuralsplice/state/` (volumen del contenedor
  en `/var/lib/neuralsplice`). `bench_gateway.py` mide directo vs `:18092`.
- El build de `neuralsplice` usa como contexto el checkout
  `/home/arkantu/workspace/neuralsplice` (repo `joshuaswarren/neuralsplice`), con
  el Dockerfile en `neuralsplice/Dockerfile`.
- Resultados del benchmark del 2026-12-25: [neuralsplice/BENCHMARK.md](neuralsplice/BENCHMARK.md).
- **Experimento decode gestionado con Strata (2026-12-25)**: se construyó `neuralsplice:cuda`
  (CUDA sm_70 + `splice install strata --cuda-arch 70`) y se sirvió el pack Q4Lite
  `strata-engine/Qwen4-35B-A3B-Strata` (Balanced 22,6 GB + PLE-Q4 11,5 GB en RAM + tokenizer) en
  la V100: managed-decode OK (84,4 tok/s decode prosa vs 57,3 de NInfer) pero **prefill ~2,9×
  más lento** (646-688 vs 1942-1998 tok/s) y **sin especulación en sm_70** (el drafter
  `MTP.strata`/DFlash2 exige sm_75: `q4_dflash2: requires NVIDIA sm_75 or newer`). Veredicto:
  NInfer sigue como motor de producción de `qwen4-35b-a3b`; NeuralSplice queda como
  compositor/enrutador. Detalle y scripts:
  [neuralsplice-strata-v100-bench](https://github.com/xukrutdonut/neuralsplice-strata-v100-bench).
- **Ronda 2 (mismo día): DFlash2 sí funciona en sm_70 con el backport de PR #9752** de Strata
  (gate sm_75 relajado a sm_70, fixes Volta, prefill cublasLt con `STRATA_BW_Q4_CUBLASLT=1
  STRATA_Q4_TC_MODE=4 STRATA_Q4_MOE_TC_MODE=4`; pack DF2P `qwen4-dflash2.q4_0-selq4.pack` de
  222,7 MB generado con `dflash2_pack.py`; el `MTP.strata` de Strata es pack STRATA, no DF2P).
  Medido en V100: prosa 80,4 tok/s (aceptación 32,5 %), predecible 165,8 tok/s (84,6 %),
  código 78,9 tok/s (14,3 %); prefill 796-849 tok/s. NInfer sigue ganando (98,4 / 207,7 / 156,6
  tok/s y prefill 1942-1998), así que se queda en producción.

- **Enrutado `model: auto` (2026-12-25)**: `neuralsplice-auto` (:18096, Python stdlib) se sienta entre
  `neuralsplice-front` (:18092) y el door (:18093). Añade el id `auto` a `/v1/models` y, en
  `/v1/chat/completions` y `/v1/completions`, reescribe `model: "auto"` eligiendo motor por tamaño
  estimado del prompt+`tools` (chars/4) y peticiones en vuelo: ligeras sin tools (pt<=2048,
  mt<=512) -> LFM2.5-350M en RX480 o `qwen3-4b-rx480`; prompt grande (>16k tok) -> primer motor
  con contexto y hueco (V100, RX480); general -> V100 `qwen4-35b-a3b` (soft=1), luego RX480
  `qwen3-4b-rx480` (soft=3), luego LFM2.5 de RX480. Sondea cada 5 s los modelos anunciados por
  el door y no manda trabajo a un motor caído si queda otro sano que admita el prompt. Cabecera
  `X-NeuralSplice-Route: <motor> (<modelo>) <motivo>`. Los ids explícitos pasan igual al door.
- **Hermes Agent conectado**: proveedor `neuralsplice` (api `http://127.0.0.1:18092/v1`) y alias
  `auto` en el perfil `default` y en `localai` (`hermes config set ...`); probado con
  `hermes -p localai -m auto -z "..."` (respuesta OK y tool-call `date +%Y` correctos; el router
  manda los prompts del agente, ~7k tok, a V100).

- **Multi-dispositivo llama.cpp (experimento 2026-12-25)**: llama.cpp master `26d4e03` compilado con
  CUDA (sm_70) + Vulkan reparte por capas un mismo GGUF entre V100+RX480+Arc en un proceso
  (`-sm layer -dev CUDA0,Vulkan1,Vulkan0 -ts 84,11,5`). Funciona pero es lento: Qwen4-35B-A3B
  Q4_K_M 26,2 tok/s decode vs 175,5 tok/s en NInfer V100 y 78,2 tok/s en llama.cpp solo V100;
  DFlash2 en 3 dispositivos baja a 20,0 tok/s (en V100 sola sube 78,2→90,5). Flash Attention se
  desactiva en split multi-backend. Sirve para capacidad, no para velocidad. Repo:
  `xukrutdonut/llama-cpp-multidevice-bench`. Binario en `~/workspace/llama.cpp-multi/build-multi/bin`.

- **Producción :8090 en ninfer-volta (26-dic-2026)**: la V100 sirve `qwen4-35b-a3b` con
  `drcain1/ninfer-volta` (commit `cf03234`, build local sm_70) y el artefacto
  `drcain/Qwen4-35B-A3B-Unbound-NInfer-V100`, contenedor `ninfer-volta` (`ninfer-volta:local`,
  `--restart unless-stopped`), DFlash2 K=7, `--kv-dtype int4` y `--max-context 1048576`
  (KV ~1.497.965 tokens, ~1,4 × 1M), chunk 8192, 4 vías. Sustituye a `ninfer-v100.service`
  (NInfer-all 25.13, parado y deshabilitado); `mistral5-nano` ya no se sirve. Detalles y
  rollback en `ninfer-volta/README.md`. Bench: 4.711 tok/s prefill 5k, 231,7 tok/s decode
  código, 123,8 prosa.

- **Ajuste auto router (26-dic-2026, sustituido por la liberación de la Arc el mismo día)**: las peticiones `model: auto` ligeras (sin `tools`,
  pt<=2048, mt<=512) se reparten en alternancia entre **RX480** (`qwen3-4b-rx480`) y **Arc**
  (`Qwen3-4B-64k-int4-ov`), y las triviales (pt<=64, mt<=32) a LFM2.5; los prompts con tools o
  largos siguen en V100 `qwen4-35b-a3b`. V100 con `soft=1`: con una petición suya en vuelo la
  siguiente se desvía a RX480/Arc según contexto. Verificado: 4 secuenciales → arc/rx480/arc/rx480;
  4 en paralelo → 2+2 arc/rx480.

- **FP8 + 800k y optimización agente (26-dic-2026)**: `ninfer-volta` pasa a `--kv-dtype
  fp8 --max-context 800000 --checkpoint-interval 4096` (KV ~873.949 tokens, ~1,1 × 800k;
  max_model_len 800000). Descartado `int4` (~1,5M) porque costaba ~30 % de decode.
  Hermes (`default` y `localai`): `context_length`/`context_window` de `qwen4-35b-a3b` y
  alias `auto` a 800000. Auto router: con tools o >16k → siempre V100; ligeras sin tools
  alternan RX480/Arc. Cron diario `actualizacion-diaria-ninfer-volta` actualizado a estos
  flags.

- **Qwen3-1.7B en RX480 para el `auto` (26-dic-2026)**: segundo llama-server Vulkan en
  `:8083` (`rx480-qwen17.service` de usuario, `qwen3-1.7b-rx480`, Qwen3-1.7B-Q4_K_M,
  ctx 16384, 4 slots, KV q4_0, `--reasoning-budget 0`) conviviendo con la 4B en `:8081`
  (VRAM 8,36/8,59 GB, va justo). Registrado en `extra-engines.json` (openai/8083) y
  descubierto por el door. `auto` manda las ligeras sin tools (pt<=2048, mt<=512) a la
  1.7B (~91 tok/s decode, 597 tok/s prefill; ~2× la 4B) y si está ocupada cae a la 4B
  (`qwen3-4b-rx480`) o Arc; con tools o >16k sigue en V100. `qwen3-4b-rx480` queda para
  delegación y resto. Verificado por `:18092` con cabecera
  `X-NeuralSplice-Route: rx480-17 (qwen3-1.7b-rx480) light ...` (~0,7 s respuestas cortas).

- **Optimización OVMS/Arc y Qwen3-1.7B (26-dic-2026)**: añadido `OpenVINO/Qwen3-1.7B-int4-ov`
  como wrapper mediapipe (`chat_template.jinja` + `graph.pbtxt` clonado de la 4B:
  `PERFORMANCE_HINT=LATENCY`, `dynamic_split_fuse=true`, `max_num_seqs=8`, `cache_size=0`,
  `enable_prefix_caching=true`, `tool_parser=hermes3`, `reasoning_parser=qwen3`, `device=GPU`),
  registrado en `servables.json` (`mediapipe_config_list`) y en `extra-engines.json`
  (`ovms-qwen17`, con `enable_thinking=false` por defecto). Medido directo `:8006`:
  1.7B **29,0 tok/s decode / 947 tok/s prefill** (660 tok, 0,70 s), conc4 82,9 / conc8 162,1
  tok/s agg; 4B 13,2 / 881 tok/s, conc4 44,7 / conc8 92,1 (una corrida anterior dio 16,3 y
  995; la iGPU compartida varía ±20 %). Barrido: `PERFORMANCE_HINT=THROUGHPUT` **crashea**
  OVMS con prompts largos y se revirtió a LATENCY; `max_num_seqs=8` en Qwen queda estable
  pero sin mejora medible; `max_num_batched_tokens=4096` en Qwen **baja el decode**
  (~22 vs 29 tok/s en la 1.7B, 10,4 vs 13,2 en la 4B) y se dejó solo en LFM.
  **LFM2.5-350M**: su crash con prompts >~500 tok se corrige con
  `max_num_batched_tokens=4096` (y `max_num_seqs=4`, `cache_size=1`); desde entonces
  prompt de 1152 tok a 3816-5273 tok/s, decode 77-82 tok/s, conc8 hasta 278-300 tok/s agg,
  0 reinicios en el bench. `auto` añade `arc-17` (`Qwen3-1.7B-int4-ov`, cap 8, soft 4,
  ctx 32768) tras `rx480-17` y `rx480` en las ligeras sin tools; con 8 ligeras simultáneas
  el reparto observado fue rx480-17×3, rx480×3, arc-17×2 (pared 2,58 s) y por `:18092`
  la 1.7B del Arc responde en 0,15 s. Bench reproducible y resultados:
  `/home/arkantu/workspace/ovms-bench/` y repo `xukrutdonut/ovms-arc-bench`.

- **iGPU Arc liberada del servicio (26-dic-2026)**: a petición del usuario se saca la
  Arc de los motores de IA y queda reservada para el enrutador/conductor (Neural
  Conductor del NeuralSplice, que puede usar `--backend igpu` por OpenVINO). Hecho:
  `docker compose stop ia-gpu-intel-openvino` + `profiles: ["arc"]` (no arranca con
  `up`); `extra-engines.json` queda con `npu-embed` y `lfm2.5-350m-rx480` y
  `ovms-modes.json` vacío; `auto_router.py` solo con `v100`, `rx480` y `rx480-lfm`,
  más sondeo de salud (cache 5 s contra `/v1/models` del door) que desvía a la RX480
  si la V100 no está anunciada; `localai` usa alias `rx480-4b`/proveedor `rx480` y
  `zotero` delega en `qwen3-4b-rx480`. Verificado por `:18092`: ligera -> `rx480-lfm`,
  con tools -> `rx480` (200 OK) mientras la V100 está caída. El door queda con 4
  motores: `engine-127.0.0.1-8090` (V100), `llamacpp-127.0.0.1-18082` (RX480),
  `npu-embed` y `lfm2.5-350m-rx480`; `/v1/models` ya no anuncia modelos de OVMS.
  **Incidencia abierta (26-dic-2026)**: la V100 está en sysfs (`/proc/driver/nvidia`
  la ve) pero `nvidia-smi` responde `No devices found`; `ninfer-volta` lleva parado
  desde ~11:20 y `ninfer-serve` quedó defunct, así que `qwen4-35b-a3b` no se sirve.
  Con la Arc también fuera, el único LLM activo es la RX480 (`:8081`/`:8083`).

- **LFM2.5 en el bench y rebalanceo de `auto` (26-dic-2026)**: el LFM de la RX480 (`:8083`,
  `lfm2.5-350m-rx480`) pasa a ser endpoint medido de NeuralSplice (`--endpoints` incluye `:8083`)
  y sale de `extra-engines.json` (que queda solo con `npu-embed`). Bench `discover --bench`: prefill
  0,32 ms/tok (~3.100 tok/s), decode 3,28 ms/tok (~305 tok/s); modos renderizados para los tres
  endpoints (`engine-127.0.0.1-8090`, `llamacpp-127.0.0.1-18082`, `llamacpp-127.0.0.1-8083`).
  `auto_router.py` reordena prioridades para descargar la V100: sin tools <=16k -> RX480
  `qwen3-4b-rx480` (V100 solo desborde); con tools -> V100 y, si la V100 ya tiene una peticion
  en vuelo, los prompts cortos (`pt+mt+512<=16000`) se desvian a la RX480 (`tools-spill`); >16k
  sigue yendo a V100 con desborde a RX480. Verificado por `:18092` (model `auto`): trivial ->
  `rx480-lfm` (0,1 s), 3k tok sin tools -> `rx480` (6,5 s), tools -> `v100`, y dos peticiones
  con tools simultaneas -> `v100` + `rx480 tools-spill`. `splice doctor`: ready true, 4/4 motores.
  Pendiente: los perfiles Hermes `default` y `localai` siguen llamando directo a `:8090`
  (`qwen4-35b-a3b`); apuntarlos a `:18092` con `model: auto` canalizaria todo el trafico por
  el router. **Resuelto (26-dic-2026)**: los tres perfiles (`default`, `localai`, `zotero`)
  tienen `model.default: auto`, proveedor `neuralsplice`, `base_url http://127.0.0.1:18092/v1`
  y `context_length 800000` (backups `config.yaml.bak-*`); verificado con `hermes -p localai -m auto
  -z` y `hermes -z` (ambos responden y el router enruta `model=auto`). Los alias `qwen4` /
  `rx480-4b` siguen disponibles para seleccion directa.
