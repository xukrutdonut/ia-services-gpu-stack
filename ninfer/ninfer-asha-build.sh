#!/bin/sh
# Updater del motor ashalliants/ninfer-3090 (release prebuilt v100 V100).
# Detecta una release nueva, descarga el binario v100, construye la imagen runtime
# con el binario embebido, la publica en el registry local y recrea el servicio en :8090.
#
# Uso:
#   ninfer-asha-build.sh                compila la imagen desde la VERSION instalada
#   ninfer-asha-build.sh --latest       detecta la release mas reciente de GitHub y la usa
#   ninfer-asha-build.sh 0.21.0         fuerza una version concreta
#   ninfer-asha-build.sh ... --deploy   publica en registry y recrea el servicio ninfer-server
#
# Entorno:
#   ASHA_OWNER = ashalliants        (fork)
#   ASHA_REPO  = ninfer-3090
#   ASHA_VER   = <version>           (override -V)
#   REG        = 192.168.0.101:5555  (registry local)
# El binaro release es "ninfer-v100-linux-x64-<VER>.tar.gz" y solo arranca en una V100 (sm_70).
set -eu

REG="${REG:-192.168.0.101:5555}"
OWNER="${ASHA_OWNER:-ashalliants}"
REPO="${ASHA_REPO:-ninfer-3090}"
BLD="/mnt/data/modelos/ninfer/ashalliants"     # dir de staging del binario
STACK="$HOME/produccion/ia-services-stack"
IMG="ninfer-asha"                               # nombre local de la imagen
SERVICE="ninfer-server"                          # servicio en el compose
PUSH_IMAGE="alsuta"

DEPLOY=0; FORCE_VER=""
for a in "$@"; do
  case "$a" in --deploy) DEPLOY=1;; --latest) FORCE_VER="";; *)
    case "$a" in
      [0-9]*.[0-9]*) FORCE_VER="$a";;
      *) echo "opcion desconocida: $a" >&2; exit 2;;
    esac;;
  esac
done

# 1) Detectar version de la release
if [ -z "$FORCE_VER" ]; then
  echo "== detectando release de $OWNER/$REPO =="
  VER=$(curl -s --max-time 20 "https://api.github.com/repos/$OWNER/$REPO/releases/latest" \
        | sed -n 's/.*"tag_name": *"v\([0-9.]*[^"]*\)".*/\1/p' | head -1)
  [ -n "$VER" ] && [ "$VER" = "null" ] && VER=""
  echo "  ultima release: $VER"
else
  VER="$FORCE_VER"
fi
[ -z "$VER" ] && { echo "no se pudo resolver la version"; exit 1; }

# 2) Descargar el binario v100 si no esta (o forzando)
TGZ="$BLD/ninfer-v100-linux-x64-$VER.tar.gz"
if [ ! -f "$TGZ" ]; then
  echo "== descargando release v$VER =="
  mkdir -p "$BLD"
  URL="https://github.com/$OWNER/$REPO/releases/download/v$VER/ninfer-v100-linux-x64-$VER.tar.gz"
  curl -fsSL --max-time 600 -o "$TGZ" "$URL" || { echo "fallo descarga $URL"; exit 1; }
else
  echo "  ya descargado: $TGZ"
fi

# 3) Localizar y copiar los binarios v100 (el tar incluye la subcarpeta de version)
STAGE="$BLD/stage"; rm -rf "$STAGE"; mkdir -p "$STAGE/bin"
tar xzf "$TGZ" -C "$STAGE" 2>/dev/null
BIN=$(find "$STAGE" -type f -name ninfer-serve | head -1)
[ -n "$BIN" ] && [ -x "$BIN" ] || { echo "binario v100 no hallado"; find "$STAGE" -type f | head; exit 1; }
cp "$BIN" "$STAGE/bin/" && cp "$(dirname $BIN)/ninfer" "$STAGE/bin/" 2>/dev/null \
  && cp "$(dirname $BIN)/ninfer_bench" "$STAGE/bin/" 2>/dev/null
ls -la "$STAGE/bin/" | grep ninfer-serve
echo "  binario: $STAGE/bin/ninfer-serve ($(stat -c%s "$STAGE/bin/ninfer-serve") bytes)"

# 4) Construir la imagen runtime con el binario embebido
echo "== build imagen =="
cat > "$STAGE/Dockerfile" <<'DOCK'
FROM nvidia/cuda:12.8.1-devel-ubuntu24.04
RUN apt-get update -qq && apt-get install -y -qq libavformat60 libavcodec60 libavutil58 \
    libswscale7 libcurl4 libgomp1 2>&1 | tail -1 && rm -rf /var/lib/apt/lists/*
COPY bin/ /opt/ninfer/
ENV PATH=/opt/ninfer:$PATH
DOCK
docker build -t "$IMG:$VER" -f "$STAGE/Dockerfile" "$STAGE" 2>&1 | tail -3
echo "  imagen local: $IMG:$VER"

if [ "$DEPLOY" = 1 ]; then
  # 5) Publicar en registry local
  echo "== push a $REG =="
  docker tag "$IMG:$VER" "$REG/$IMG:$VER"
  docker push "$REG/$IMG:$VER" 2>&1 | tail -2

  # 6) Actualizar el compose y recrear el servicio
  echo "== deploy imagen $VER =="
  sed -i "s|image: ninfer-asha:.*|image: $REG/$IMG:$VER|" "$STACK/docker-compose.yml" 2>/dev/null || true
  cd "$STACK" && docker compose up -d --no-deps --force-recreate "$SERVICE" 2>&1 | tail -4
  sleep 8
  echo "  listo. modelos:"
  curl -s -H "Authorization: Bearer ninfer" http://127.0.0.1:8090/v1/models 2>/dev/null \
    | python3 -c "import sys,json;d=json.load(sys.stdin);print([m['id'] for m in d['data']])" 2>/dev/null || echo "  (revisar :8090)"
fi
echo "hecho: $IMG:$VER"
