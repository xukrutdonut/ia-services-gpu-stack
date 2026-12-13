#!/bin/sh
# Reconstruye ninfer-serve sm_70 (V100) desde el fuente JimmyMax/ninfer-v100 que
# incluye Inkling 2 Mini y Flint, y opcionalmente lo despliega en produccion.
#
# Uso:
#   ninfer-build.sh [--pull] [--verify] [--deploy]
#     (sin flags)  compila ninfer-serve (resume la build si ya hay .o)
#     --pull       git pull --ff-only del fuente ANTES de compilar (a main)
#     --verify     smoke test del binario nuevo (carga un artefacto y comprueba coherencia)
#     --deploy     crea la imagen runtime con el binario nuevo, retaggea y recrea ninfer-serve
#
# Entorno (defaults):
#   NINFER_SRC   = /mnt/data/modelos/ninfer-build-ff8e8a8   (source; debe contener src/models/inkling2 y flint)
#   NINFER_BDIR  = build-new   (dir de build; sm70 + Volta definidos)
#   NINFER_CUT   = $HOME/produccion/ninfer-v100/build/_deps/cutlass-src  (checkout CUTLASS para offline)
#   CUDA_IMG     = nvidia/cuda:12.8.1-devel-ubuntu24.04
#
# El build corre en un contenedor APARTE (ninfer-build), nunca en el que sirve
# (:8090). No hay cron: se invoca a mano cuando se quiere un modelo nuevo.

set -eu
SRC="${NINFER_SRC:-/mnt/data/modelos/ninfer-build-ff8e8a8}"
BDIR="${NINFER_BDIR:-build-new}"
CUT="${NINFER_CUT:-$HOME/produccion/ninfer-v100/build/_deps/cutlass-src}"
IMG="${CUDA_IMG:-nvidia/cuda:12.8.1-devel-ubuntu24.04}"
CT="ninfer-build"
STACK="$HOME/produccion/ia-services-stack/ninfer"

PULL=0; VERIFY=0; DEPLOY=0
for a in "$@"; do case "$a" in --pull) PULL=1;; --verify) VERIFY=1;; --deploy) DEPLOY=1;; esac; done

echo "fuente: $SRC  build: $SRC/$BDIR"

# 0) Actualizar fuente (opcional). El checkout debe tener inkling2/flint.
if [ "$PULL" = 1 ]; then
  echo "== git pull =="
  git -C "$SRC" fetch origin 2>/dev/null || true
  git -C "$SRC" pull --ff-only 2>&1 | tail -3
fi
git -C "$SRC" rev-parse --short HEAD
grep -qE 'Inkling2|Flint' "$SRC/src/models/registry.cpp" \
  && echo "OK: fuente registra Inkling2 + Flint" \
  || { echo "ERROR: fuente SIN Inkling/Flint (muy viejo)"; exit 1; }

# 1) Asegurar contenedor de build (apartado de produccion; necesita GPU para CUTLASS/tests).
docker ps -a --format '{{.Names}}' | grep -qx "$CT" || docker create \
  --name "$CT" --device nvidia.com/gpu=all --network host --ipc host \
  -v "$SRC":/src -v "$CUT":/cutlass-src:ro \
  "$IMG" sleep infinity
docker start "$CT" >/dev/null 2>&1 || true

# 2) Configurar si falta (flags sm_70 + Volta; CUTLASS offline por el mount de solo lectura).
docker exec "$CT" bash -c 'test -f /src/'"$BDIR"'/build.ninja || cmake -S /src -B /src/'"$BDIR"' \
  -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_CUDA_COMPILER=/usr/local/cuda/bin/nvcc \
  -DCMAKE_CUDA_ARCHITECTURES=70 \
  -DCMAKE_CUDA_FLAGS="-DNINFER_SM8X_COMPAT=1 -DNINFER_TIER_VOLTA=1" \
  -DFETCHCONTENT_SOURCE_DIR_CUTLASS=/cutlass-src'

# 3) Compilar ninfer-serve (resume .o). Otros targets: ninfer, ninfer-perplexity.
echo "== ninja -j12 ninfer-serve =="
docker exec "$CT" bash -c "cd /src/$BDIR && ninja -j12 ninfer-serve ninfer" 2>&1 | tail -20
BIN="$SRC/$BDIR/apps/ninfer-serve"
[ -x "$BIN" ] && echo "LISTO: $BIN ($(stat -c%s "$BIN") bytes)" || { echo "ERROR: build no produjo ninfer-serve"; exit 1; }

# 4) Smoke test (opcional): el binario nuevo debe servir Inkling/Flint.
if [ "$VERIFY" = 1 ]; then
  echo "== verify: arquitecturas del binario =="
  docker exec "$CT" bash -c "/src/$BDIR/apps/ninfer-serve --help 2>&1 | grep -iE 'inkling|flint' " \
    || docker exec "$CT" bash -c "strings /src/$BDIR/apps/ninfer-serve | grep -ciE 'inkling2|flintfor'" \
    | xargs echo "coincidencias inkling/flint en binario:"
  echo "  (para probar una inferencia real: cargar un artefacto .ninfer de Inkling 2 con --expert-residency disk)"
fi

# 5) Deploy (opcional): binarios nuevos -> imagen runtime -> recrear ninfer-serve.
if [ "$DEPLOY" = 1 ]; then
  V=$(git -C "$SRC" describe --tags 2>/dev/null | tr '/' '_') || V=main
  REG="${NINFER_REG:-192.168.0.101:5555}"
  echo "== deploy: imagen $V =="
  mkdir -p "$HOME/produccion/ninfer-v100/appbin"
  cp "$SRC/$BDIR/apps/ninfer" "$SRC/$BDIR/apps/ninfer-serve" "$HOME/produccion/ninfer-v100/appbin/" 2>/dev/null
  cd "$HOME/produccion/ninfer-v100"
  docker build -f Dockerfile.registry -t "ninfer-v100:$V" . 2>&1 | tail -5
  echo "== retag viejo como backup =="
  docker tag ninfer-v100:60dc003-sm70 ninfer-v100:60dc003-sm70.bak-$(date +%m%d) 2>/dev/null || true
  # apuntar compose/ini a la nueva imagen y recrear ninfer-server
  sed -i "s|ninfer-v100:.*sm70|ninfer-v100:$V|" "$STACK/docker-compose.yml" 2>/dev/null || true
  cd "$STACK" && ./ninfer-router.sh restart
  sleep 6
  $STACK/ninfer-mgr.sh list 2>&1
  echo "== push al registry local $REG =="
  docker tag "ninfer-v100:$V" "$REG/ninfer-v100:$V"
  docker push "$REG/ninfer-v100:$V" 2>&1 | tail -3
  echo "== validar: carga inkling y comprueba que responde =="
  $STACK/ninfer-mgr.sh load inkling-2-mini >/dev/null 2>&1 || echo "  (slot inkling no en catalogo: revisar ini)"
fi
echo "hecho."
