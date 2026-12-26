# ninfer-volta en producción (V100 :8090) — DFlash2 K=7 + KV FP8 (contexto 800k)

Motor servido en `:8090`: **`drcain1/ninfer-volta`** (rama `volta`, commit `cf03234`,
binario compilado con CUDA 12.8 sm_70 en `~/workspace/ninfer-volta/build/v100-release`),
modelo `qwen4-35b-a3b` (alias de `qwen4_35b_a3b_unbound.ninfer`,
`drcain/Qwen4-35B-A3B-Unbound-NInfer-V100`, 31,86 GiB, texto+visión+MTP 1207+DFlash2).

## Contenedor

Imagen local `ninfer-volta:local` (Dockerfile en este directorio: base
`nvidia/cuda:12.8.1-devel-ubuntu24.04` + libs de runtime; el binario y sus `.so` se
montan read-only desde el build publicado en `/home/arkantu/modelos-local/ninfer-volta/builds/<sha>`
a través del symlink `/home/arkantu/modelos-local/ninfer-volta/current`). Política
`--restart unless-stopped` (arranca solo tras reboot). Comando de creación:

```bash
docker run -d --name ninfer-volta --restart unless-stopped \
  --gpus all --network host -e TZ=Europe/Madrid --ulimit memlock=-1 --security-opt seccomp=unconfined \
  -v /home/arkantu/modelos-local/ninfer-volta/current:/opt/ninfer:ro \
  -v /mnt/data/modelos/ninfer/qwen4-unbound-volta-v2:/models:ro \
  ninfer-volta:local /opt/ninfer/apps/ninfer-serve /models/qwen4_35b_a3b_unbound.ninfer \
  --host 0.0.0.0 --port 8090 --model-id qwen4-35b-a3b \
  --max-context 800000 --context-capacity auto \
  --kv-dtype fp8 --linear-state-dtype fp32 \
  --ple-placement auto --host-cache-capacity 0B --memory-headroom 512MiB \
  --prefill-chunk 8192 --max-concurrency 4 \
  --spec dflash2 --draft-tokens 7 --proposal-head optimized \
  --cuda-graph --prefix-reuse --checkpoint-interval 4096 --no-thinking \
  --vision --vision-memory-budget 1GiB --gpu-timing
```

La imagen lleva `tzdata` y el contenedor `-e TZ=Europe/Madrid` para que los logs del motor vayan en hora local (los timestamps de `docker logs` los parsers de Conky los dan por locales).

Verificado al arrancar: `context | device 9.08 GiB | KV ~873,949 tokens | ~1.1 x
800000-token contexts`; `speculative | dflash2 | draft window 7`; `history on |
checkpoint interval 4096 tokens`; modelo `max_model_len: 800000`; tool-calling
(`finish_reason: tool_calls`) y chat OK.

`--kv-dtype fp8` da ~874k tokens de KV (cubre 800k y sobra) y decodifica ~30 % más
rápido que la variante `int4` (~1,5M), que se descartó por velocidad. El modelo y las
4 vías (`--max-concurrency 4`) comparten ese KV. PLE (10,7 GiB) en RAM de host; VRAM
de pesos ~20,5 GiB + runtime 10,4 GiB.

## Optimización para Hermes Agent
- `--prefix-reuse` + `--checkpoint-interval 4096`: en turnos de agente que growing
  historial, el prefijo se reutiliza (~99,8 % cache en la prueba de 10k tokens;
  TTFT 44 ms vs 2,2 s en frío).
- `--no-thinking`: llamadas a herramientas directas, sin gastar tokens en razonamiento.
- Hermes (perfiles `default` y `localai`): `context_window`/`context_length` de
  `qwen4-35b-a3b` y alias `auto` = 800000, para que el agente use la ventana real.
- `compression.threshold_tokens: 100000` en ambos perfiles: con la ventana en 800k la
  compaction por ratio dispararía a 320-400k tokens; el tope absoluto mantiene los turnos
  de agente por debajo de 100k (antes ~105-131k con ventana 262k) y deja los 800k para
  peticiones largas puntuales. La compaction sigue en el modelo principal (V100): probado
  el resumen de 25k tokens en V100 14,7 s frente a ~404 s en la RX480 (27× más lento);
  en la Arc sería aún peor, así que NO conviene moverla a las gráficas secundarias.
- Auto router `:18092`: prompts con `tools` o >16k tokens SIEMPRE van a V100
  (calidad 35B, ventana 800k); las peticiones ligeras sin tools se reparten entre
  RX480 y Arc Qwen3-4B.

## Cambio respecto a la producción anterior

- Antes: unidad de usuario `ninfer-v100.service` (NInfer-all `2026-12-25.13`, router con
  `qwen4-35b-a3b` y `mistral5-nano`), ahora **parada y deshabilitada** (el archivo de la
  unidad se conserva).
- Consecuencia: `mistral5-nano` ya no se sirve en `:8090`; `qwen4-35b-a3b` sí (mismo id,
  mismo puerto, sin api-key: Hermes y Neuralsplice no cambian).
- El cron antiguo `actualizacion-diaria-ninfer-v100` se sustituye por `actualizacion-diaria-ninfer-volta`.

## Actualización automática (cron)

El job de Hermes `actualizacion-diaria-ninfer-volta` (03:30, Europe/Madrid) revisa cada día
la rama `volta` de `drcain1/ninfer-volta`. Si hay commit nuevo, compila en un contenedor
builder, publica el build en `/home/arkantu/modelos-local/ninfer-volta/builds/<sha12>` y
solo tras probar chat + tool_calls + DFlash2 en `:8097` repunta el symlink atómico
`current` y recrea el contenedor de producción; conserva el build anterior para rollback
y actualiza `state.json`. Si no hay commit nuevo, no toca nada.

## Rollback

```bash
docker stop ninfer-volta && docker rm ninfer-volta
systemctl --user enable --now ninfer-v100
docker restart neuralsplice   # para que el front door redescubra :8090
```
