# V100 — NInfer Qwen4-35B-A3B (`ninfer-v100.service`)

Motor de producción del perfil Hermes `localai` desde el 13-dic-2026. Sustituye a
`rs-serve` (RustingStrata), que sigue instalado y parado.

## Router de varios modelos en :8090 (desde 2026-12-21)

`ninfer-v100.service` ya **no** pincha un artefacto en el ExecStart: arranca `ninfer-serve`
del build **2026-12-21.1** en **modo router** (`--models-preset ~/modelos-local/ninfer/ninfer-router.ini
--models-max 1`). El ini declara un `[id]` por modelo (= lo que ve `/v1/models` y el desplegable
de Hermes) con sus flags propios:

| id | artefacto | flags clave | carga en frío |
|---|---|---|---:|
| `qwen4-35b-a3b` | Qwen4-35B-A3B UD-Q4_K_M v3 + tabla n-gram | ctx 262144, chunk 4096, prefill-cublas, mtp 3, no-thinking, concluye, conc 4 | ~57 s |
| `mistral5-nano` | NemoChonk-Nano-95B-A7B MXFP4 v4 | ctx 65536 (mínimo Hermes), host experts, mtp 2, conc 1 | ~2 m 38 s |

`--models-max 1`: un solo modelo residente (32 GiB de VRAM). La primera petición a un modelo no
cargado descarga el LRU y carga el pedido **dentro de la misma petición** (en Hermes el timeout
de stream local es 900 s, sobra). El motor, en este modo, no carga nada al arrancar: `/v1/models`
lista los dos ids `unloaded`. Matiz: `no-thinking = true` se aplica en qwen4; en Nano el template
de Mistral ignora el flag (sale `thinking template default`, como en el bench).

La unidad arranca además con **`--structured-output`** (global): obliga a los tool calls strictos
a cumplir su JSON Schema (las gramáticas XGrammar impiden el `[TOOL_CALLS]` con JSON malformado que
Mistral 5 Nano emitía como texto en delegate_task) y hace funcionar `response_format` (la
generación de títulos de Hermes dejaba de fallar con `HTTP 400 response_format_not_supported`).
Verificado 2026-12-23: `response_format` json_schema OK y tool call anidado con 2 tasks parseado
por Hermes (`tool_calls=1`, args JSON válido).

Para añadir un modelo: nueva sección `[id]` en el ini + `systemctl --user restart ninfer-v100`
(no hay que tocar la unit). La unit `ninfer-mistral5-nano.service` queda como alternativa manual
deshabilitada (misma porta, `Conflicts=`).

## Servicio

| | |
|---|---|
| Unidad | `~/.config/systemd/user/ninfer-v100.service` (systemd **user**, `enabled`, linger activo) |
| Estado | `systemctl --user status ninfer-v100` |
| API | `http://0.0.0.0:8090/v1` (OpenAI-compatible), bearer `ninfer` |
| Salud/stats | `http://127.0.0.1:8091/health`, `/stats`, `/metrics` |
| WebUI | `http://127.0.0.1:8090/` |
| Logs | `journalctl --user -u ninfer-v100 -f` |
| Reinicio | `systemctl --user restart ninfer-v100` (~40 s: recarga 21,4 GiB del NVMe) |

`Restart=always`, `RestartSec=5`, `StartLimitBurst=7` cada 300 s.

## Artefactos (todo en NVMe, nada en el disco USB)

Directorio `~/modelos-local/ninfer/qwen4-q4km-v3/`:

| Fichero | Bytes | sha256 |
|---|---:|---|
| `Qwen4-35B-A3B-UD-Q4_K_M-ninfer-v3.ninfer` | 24.811.153.152 | `735754a7…` |
| `Qwen4-35B-A3B-ngram-table-IQ4_NL-ninfer-v3.ninfer` | 11.520.262.144 | `3e80ff27…` |
| `Qwen4-35B-A3B-UD-Q4_K_M-ninfer-v3.ninfer.conversion.json` | — | — |
| `SHA256SUMS` | — | — |

Binario: `~/modelos-local/ninfer/bin/ninfer-all-2026-12-13/` (build `2026-12-13.5+beb43bf`,
CUDA 12.9, sm_60-89, layout shared-runtime-v1). Release del 13-dic 17:58 UTC; el paquete es
`ninfer-linux-x64-cuda12.9-sm60-61-70-75-80-86-89` (sha256 del tar `384248b1…`).
Sustituye a `ninfer-all-2026-12-04` (se conserva para revertir).
**El binario del fork asha 0.23.0 NO arranca en el host** (`libavformat.so.60`); este sí, sin
librerías faltantes.

## Flags y por qué

```
--ngram-table <tabla IQ4_NL>   Obligatorio: el artefacto no lleva la tabla dentro.
--max-context 262144           Ventana por petición.
--prefill-chunk 4096           Ganador del barrido (8192/16384 empatan o pierden).
--prefill-cublas               GEMMs de prefill a cuBLAS: es la palanca del 2,3k tok/s.
--spec mtp --draft-tokens 3    Bloque MTP del artefacto: decode 85-131 tok/s.
--no-thinking                  Sin esto todo el presupuesto se va a reasoning_content.
--reasoning-loop conclude      Antiloop: cada 512 tokens de pensamiento comprueba repetición.
--stats-port 8091              /health, /metrics.
--max-concurrency 4            Hasta 4 chats decodificando a la vez (ver abajo).
```

Con `--spec mtp` el lookup n-gram queda inactivo ("copy proposals are not available for it");
la tabla solo trabaja en `--spec none`.

## Rendimiento medido (13-dic, esta V100 PCIe a 120 W)

- Prefill (`--spec none`): 1.698-1.734 tok/s a 5k · 2.261-2.350 a 21k · 2.313-2.345 a 84k
  (RustingStrata: 1.535 / 1.552 / 936).
- **MTP cuesta ~10 % de prefill**: con `--spec mtp 3` a 84k son 2.02-2.07k frente a 2.32k sin spec.
- Decode con MTP 3 (build 2026-12-13.5): 94,7 / 111,8 / 120,3 / 136,4 tok/s (prosa1, prosa2,
  código1, código2). El 2026-12-04.2 daba 84,7 / 93,0 / 116,7 / 131,0 con los mismos flags.
- 75-77 °C, 63-66 W en prefill; 29.9 GiB de VRAM.

Bench completo: `~/workspace/proyectos/v100-benchmarks/rustingstrata/qwen4-ninfer-vs-rs-prefill.md`
(repo `xukrutdonut/v100-benchmarks`).

## Concurrencia (`--max-concurrency 4`, probado el 13-dic)

Sin flag, el motor queda en `--max-concurrency 1`: decodifica una petición a la vez y el resto
espera en cola (`waiting`). Con `--max-concurrency 4` (máximo 8 con `--spec`) se corren 4 de
verdad en paralelo. Test con 4 peticiones lanzadas a la vez, 200 tokens cada una:

| | wall K=4 | tok/s por chat | agregado |
|---|---|---|---|
| `--max-concurrency 1` | 10,1 s | 20→88 | **79 tok/s** |
| `--max-concurrency 4` | 5,3 s | 38-40 c/u (parejos) | **152 tok/s** |
| `--max-concurrency 4`, K=8 | 10,7 s | 4 corren + 4 esperan | 150 tok/s |

- **~2× agregado** y mitad del wall con 4 chats. Con K=8 el agregado no sube (150): 4 lanes es
  el punto dulce, más solo encola.
- **Un solo chat no se penaliza**: en solitario sigue a ~87 tok/s. La concurrencia es un techo,
  no un reparto fijo.
- **Coste en VRAM despreciable**: 31.522 vs 31.416 MiB (+106 MiB). El motor dimensiona la KV como
  `max_context × max_concurrency` (`kv_capacity_tokens` 262144 → 1048576, host KV 8 GiB): con 4
  lanes y ventanas de 262k llenas a la vez ese presupuesto se reparte, así que para 4 chats
  largos en paralelo conviene vigilarlo o bajar `--max-context`.
- **`--spec mtp` + concurrencia > 1 funciona** (MTP aceptando 47-65 %, `running 4 | batch ~3.9`,
  sin errores), antes sin probar.

Los números de un solo stream en la tabla están medidos con tráfico ajeno vivo en :8090 (el
gateway de Hermes manda prompts de 35k), así que son suelo, no techo.

## Cliente Hermes (perfil `localai`)

`~/.hermes/profiles/localai/config.yaml`: alias `qwen4` y `model.default` →
`provider: ninfer-v100`, `base_url: http://127.0.0.1:8090/v1`, `model: qwen4-35b-a3b`,
`context_length: 262144`, `api_key: ninfer`. `qwen4-35b-a3b` figura también en
`providers.ninfer-v100.models`.

Verificación rápida: `HERMES_PROFILE=localai hermes -z "Responde OK"`.

## Revertir a RustingStrata

```sh
systemctl --user disable --now ninfer-v100
docker start rs-serve          # CMD con --mtp 2 --spec-type suffix + antiloop
# y devolver el alias qwen4 a provider rustingstrata / :8080 / Qwen4-35B-A3B-Q4_K_M
```

## Versiones del motor

| Release | Uso |
|---|---|
| `2026-12-13.5` (beb43bf) | **en producción** |
| `2026-12-04.2` (e626020) | conservado para revertir (mismo `--spec mtp 3`) |

A/B verificado el 13-dic: prefill empata (1.497/2.075/2.068 vs 1.591/2.053/2.022) y decode sube
en las cuatro tareas. Repos con versiones: `iamwavecut/ninfer-all` (el que usamos),
`ashalliants/ninfer-3090` (v0.25.0) y los forks de V100 (`JimmyMax`, `geoffwatts`), parados en
noviembre.

## Límites conocidos

- DFlash2 **no aplica** a este artefacto (componentes `text, ngram, vision, mtp`); el build lo
  reserva a Flash-Next e Inkling 2 con drafter propio.
- El "285 tok/s decode / 4.500 prefill" del vídeo no se reproduce aquí: techo medido 131 decode
  y 2.345 prefill. Posibles causas: artefacto NVFP4 con drafter propio y/o V100-SXM2 a 300 W.
- Lanzar el servidor por `terminal(background=true)` lo mata el OOM: Hermes lo mete en un scope
  con `MemoryMax` (~4 GiB) y el modelo necesita ~26 GiB. Para pruebas sueltas, `systemd-run --user
  --unit=ninfer-test --collect` (así nace sin tope, `MemoryMax=infinity`), no un fork de shell.

## Límite de potencia y prueba térmica (2026-12-23)

`v100-thermal-guard.service` (`/opt/v100-fan/thermal-guard.py`) aplica `nvidia-smi -pl` al
arranque y lo ajusta cada 5 s. El 2026-12-23 se probó el Noctua con el codo nuevo subiendo `PL_NORMAL`/`PL_HOT` a **250 W**; tras el
barrido se dejó en **140/140 W** (decisión del usuario, 2026-12-23; en carga queda ~81 °C).

Prueba con 10 prefills seguidos de qwen4-35b-a3b (20.631 tokens de prompt, ~9,3 s cada uno, 95 s
de carga continua, monitor 2 s en `/home/arkantu/.hermes/cache/scratch/v100_TEST_thermal2.csv`):

| Magnitud | Medido (250 W, carga sostenida) |
|---|---|
| Potencia | picos 223–224 W, media 145–160 W en carga |
| Temperatura GPU / VRAM | 82–83 °C / 80–84 °C sostenido |
| Ventilador | duty 100 % (≈8040 rpm) casi todo el rato |
| Throttle | `0x20` SW Thermal Slowdown en ~17/45 muestras; SM 1147–1380 MHz (media 1250) |
| Rendimiento | prefill 2,65 k tok/s, decode ~112 tok/s (con throttle incluido) |
| Enfriamiento tras carga | 83 → 70 °C en ~12 s |

### Barrido de límite de potencia (carga: 10 prefills de 20.631 tok de qwen4)

| PL | prefill | TTFT | decode | GPU máx / media | VRAM máx | Throttle | Duty fan |
|---|---|---|---|---|---|---|---|
| **120 W** | 2,08 k tok/s | 9,97 s | 107,5 tok/s | **80,0 / 78,2 °C** | 83 °C | PwrCap | 40–77 % |
| 160 W | 2,48 k tok/s | 8,39 s | 114,6 tok/s | 83,0 / 78,0 °C | 84 °C | PwrCap + SW Térmico | 100 % |
| 250 W | 2,69 k tok/s | 7,72 s | 111,5 tok/s | 83,0 / 75,9 °C | 84 °C | PwrCap + SW Térmico | 100 % |

Conclusión: para **máximo 80 °C en la GPU** el cap óptimo medido es **120 W** (PL_NORMAL=PL_HOT=120);
finalmente el usuario eligió **140 W** (~81 °C en carga, más prefill).
a costa de ~23 % de prefill frente a 250 W y ~16 % frente a 160 W. Cualquier cap ≥160 W deja que
la GPU boostee hasta su objetivo térmico de 82–83 °C con throttle intermitente y fan al 100 %.
La VRAM marca ~3 °C más que la GPU (83 °C ya a 120 W). No se cayó del bus durante este barrido.
Ojo: el 2026-12-23 a las 10:17 la tarjeta sí se cayó del bus (Xid 79, `Unknown header type 7f`) al
subir a 250 W, justo durante la primera petición a mistral5-nano (tráfico de expertos por OCuLink);
solo revivió con reinicio completo del host. Si se repite, bajar el límite.
