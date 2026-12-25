# Inferencia directa

No hay gateway central ni orquestador. Cada cliente configura el proveedor
OpenAI-compatible, su **ID real** de modelo y autenticación solo si ese proveedor
la requiere. Hermes usa la configuración de su home: [integración](hermes-webui/README.md).

## Proveedores

| Proveedor | Base desde el host | Modelos publicados por `/v1/models` |
|---|---|---|
| OVMS del stack (iGPU Arc) | `http://127.0.0.1:8006/v1` | `Qwen3B-4B-int4-ov` (LLM, ctx 40960), `LFM2.5-350M-int8-ov`, `ocr-db-detect`, `ocr-parseq-rec` |
| RX480 llama.cpp Vulkan | `http://127.0.0.1:8081/v1` | `qwen3-4b-rx480` (Qwen3-4B-Instruct-2507 Q4_K_M, 4 slots, ctx 98304 unificado) |
| ninfer (V100, en el stack) | `http://127.0.0.1:8090/v1` | IDs configurados en `ninfer/ninfer-router.ini` |
| Hailo externo | `http://192.168.0.80:8089/v1` | `ocr-hailo-8l`, `clip-resnet-50x4-hailo` |
| NPU externa | `http://127.0.0.1:8012/v1` | `qwen3-embedding-0.6b-int4-ov` |

## Paralelismo por motor (medido 2026-12-22)

| Motor | Modelo | n=1 | n=2 | n=4 | Límite útil |
|---|---|---:|---:|---:|---|
| RX480 `:8081` (`--parallel 4 --kv-unified`) | Qwen3-4B Q4_K_M | 46 tok/s | 69 tok/s (36/req) | 80-83 tok/s (22/req) | **4 subagentes** (n=8 no sube agregado: 82 tok/s, 11 tok/s/req) |
| Arc iGPU `:8006` (OVMS, cont. batching dinámico) | Qwen3B-4B-int4-ov | 14,7 tok/s | 23,1 tok/s | 42,5 tok/s (10,6/req) | **4 concurrentes**; tool-calling OK (`finish_reason: tool_calls`) |
| NPU `:8012` (estático 1×512, serializado) | qwen3-embedding-0.6b int4 | 0,70 s/texto | — | 4 en 2,65 s (0,66 s/texto) | 1 petición a la vez (cola) |

Valores agregados = tokens de salida del lote / wall time del lote. Hermes (perfil
`localai`) delega a la RX480 con `max_concurrent_children: 4`; la Arc queda como
proveedor `arc-ovms` / alias `arc-4b` para tareas auxiliares y background. Regla:
si cambia el número de slots del llama-server, ajustar `max_concurrent_children`
al mismo valor.

El KV de la RX480 va unificado (`--kv-unified`): un pool de 98304 tokens compartido
por los 4 slots, 6,4/8,6 GiB de VRAM (~2,2 GiB libres). Sin `--kv-unified`, `-c` se
divide entre slots (16384 cada uno) y los prompts largos de subagente fallan.

OVMS responde sin autenticación. Desde el bridge Compose se alcanza por
`http://ia-gpu-intel-openvino:8000/v1`; en clientes con red host, por la URL del
host. No intercambiar índices NPU/OVMS: usan pooling diferente aunque el nombre
del modelo coincida. CLIP es imagen-imagen, no embeddings de texto.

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

`neuralsplice` sirve un único endpoint OpenAI-compatible en loopback `:18092`
con los tres motores del host bajo el mismo puerto y enrutado **por id de
modelo**. En este modo es un proxy HTTP (`engine-door mode=http-proxy`): no
acepta `model: auto` ni decode gestionado; cada petición va al motor cuyo
`/v1/models` publica ese id.

| Modelo pedido a `:18092` | Motor real |
|---|---|
| `qwen4-35b-a3b` (y el resto de ids de ninfer) | V100 ninfer `:8090` |
| `qwen3-4b-rx480` | RX480 llama.cpp `:8081` vía `rx480-auth-proxy` `:18082` |
| `Qwen3-4B-64k-int4-ov` | Arc iGPU OVMS `:8006` |

- El `llama-server` de la RX480 exige `--api-key`, y el descubrimiento de
  NeuralSplice no manda `Authorization`; por eso `rx480-auth-proxy`
  (`nginx:alpine`, `neuralsplice/nginx-rx480.conf.template`) inyecta el Bearer
  desde `RX480_API_KEY` del `.env`.
- OVMS se añade a mano (`neuralsplice/ovms-engines.json` + `ovms-modes.json`):
  el bench automático de NeuralSplice siempre mide `models[0]` y en OVMS ese es
  `ocr-db-detect`, no el LLM. El coste medido de `Qwen3-4B-64k-int4-ov`
  (512/2048 tokens, 2026-12-25) está en ese JSON.
- El front door solo implementa `/v1/completions` y `/v1/chat/completions`
  (más `/v1/models`): los embeddings de la NPU `:8012` no pasan por aquí.
- En este modo es **routing puro** (`engine-door mode=http-proxy`,
  `acceleration=false`): el trial de `splice up` no acepta decode gestionado
  porque los pesos los sirven motores ajenos al contenedor. Para aceleración
  real hay que servir un GGUF con `splice up MODEL.gguf` en la misma máquina.
- Estado y ruta renderizada: `./neuralsplice/state/` (volumen del contenedor
  en `/var/lib/neuralsplice`). `bench_gateway.py` mide directo vs `:18092`.
- El build de `neuralsplice` usa como contexto el checkout
  `/home/arkantu/workspace/neuralsplice` (repo `joshuaswarren/neuralsplice`), con
  el Dockerfile en `neuralsplice/Dockerfile`.
- Resultados del benchmark del 2026-12-25: [neuralsplice/BENCHMARK.md](neuralsplice/BENCHMARK.md).
