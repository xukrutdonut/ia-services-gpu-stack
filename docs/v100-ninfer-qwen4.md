# V100 — NInfer Qwen4-35B-A3B (`ninfer-qwen4.service`)

Motor de producción del perfil Hermes `localai` desde el 13-dic-2026. Sustituye a
`rs-serve` (RustingStrata), que sigue instalado y parado.

## Servicio

| | |
|---|---|
| Unidad | `~/.config/systemd/user/ninfer-qwen4.service` (systemd **user**, `enabled`, linger activo) |
| Estado | `systemctl --user status ninfer-qwen4` |
| API | `http://0.0.0.0:8090/v1` (OpenAI-compatible), bearer `ninfer` |
| Salud/stats | `http://127.0.0.1:8091/health`, `/stats`, `/metrics` |
| WebUI | `http://127.0.0.1:8090/` |
| Logs | `journalctl --user -u ninfer-qwen4 -f` |
| Reinicio | `systemctl --user restart ninfer-qwen4` (~40 s: recarga 21,4 GiB del NVMe) |

`Restart=always`, `RestartSec=5`, `StartLimitBurst=7` cada 300 s.

## Artefactos (todo en NVMe, nada en el disco USB)

Directorio `~/modelos-local/ninfer/qwen4-q4km-v3/`:

| Fichero | Bytes | sha256 |
|---|---:|---|
| `Qwen4-35B-A3B-UD-Q4_K_M-ninfer-v3.ninfer` | 24.811.153.152 | `735754a7…` |
| `Qwen4-35B-A3B-ngram-table-IQ4_NL-ninfer-v3.ninfer` | 11.520.262.144 | `3e80ff27…` |
| `Qwen4-35B-A3B-UD-Q4_K_M-ninfer-v3.ninfer.conversion.json` | — | — |
| `SHA256SUMS` | — | — |

Binario: `~/modelos-local/ninfer/bin/ninfer-all-2026-12-04/` (build `2026-12-04.2+e626020`,
CUDA 12.9, sm_70-89, layout shared-runtime-v1). **El binario del fork asha 0.23.0 NO arranca en
el host** (`libavformat.so.60`); este sí, sin librerías faltantes.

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
```

Con `--spec mtp` el lookup n-gram queda inactivo ("copy proposals are not available for it");
la tabla solo trabaja en `--spec none`.

## Rendimiento medido (13-dic, esta V100 PCIe a 120 W)

- Prefill: 1.698-1.734 tok/s a 5k · 2.261-2.350 a 21k · 2.313-2.345 a 84k
  (RustingStrata: 1.535 / 1.552 / 936).
- Decode con MTP 3: 84,7 prosa corta · 93,0 prosa · 116,7 código · 131,0 código largo.
- 75-77 °C, 63-66 W en prefill; 29.9 GiB de VRAM.

Bench completo: `~/workspace/proyectos/v100-benchmarks/rustingstrata/qwen4-ninfer-vs-rs-prefill.md`
(repo `xukrutdonut/v100-benchmarks`).

## Cliente Hermes (perfil `localai`)

`~/.hermes/profiles/localai/config.yaml`: alias `qwen4` y `model.default` →
`provider: ninfer-v100`, `base_url: http://127.0.0.1:8090/v1`, `model: qwen4-35b-a3b`,
`context_length: 262144`, `api_key: ninfer`. `qwen4-35b-a3b` figura también en
`providers.ninfer-v100.models`.

Verificación rápida: `HERMES_PROFILE=localai hermes -z "Responde OK"`.

## Revertir a RustingStrata

```sh
systemctl --user disable --now ninfer-qwen4
docker start rs-serve          # CMD con --mtp 2 --spec-type suffix + antiloop
# y devolver el alias qwen4 a provider rustingstrata / :8080 / Qwen4-35B-A3B-Q4_K_M
```

## Límites conocidos

- DFlash2 **no aplica** a este artefacto (componentes `text, ngram, vision, mtp`); el build lo
  reserva a Flash-Next e Inkling 2 con drafter propio.
- El "285 tok/s decode / 4.500 prefill" del vídeo no se reproduce aquí: techo medido 131 decode
  y 2.345 prefill. Posibles causas: artefacto NVFP4 con drafter propio y/o V100-SXM2 a 300 W.
- `--spec mtp` y `--max-concurrency > 1` no se han probado juntos.
