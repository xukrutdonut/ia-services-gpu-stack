#!/bin/sh
# ovms-mgr.sh: carga/descarga de modelos OpenVINO (OVMS :8006, iGPU Arc) desde Hermes.
#
# OVMS sirve VARIOS modelos a la vez por config (mediapipe multi-servable,
# --config_path /models/servables.json). El arbol servido es
# /mnt/data/modelos/openvino/ir (montado como /models); el master historico
# quedo en ~/produccion/openvino-models/.openvino-ir y el gestor solo opera
# contra el arbol servido.
#
# Regla de la casa: dos LLM GRANDES (Qwen3-30B + LFM2-24B) agotan el GTT y wedgean
# el driver xe; el 350M es minusculo y no cuenta. load/only descarga los LLM que
# no se van a servir (escribir config sin el => OVMS lo deja END).
#
# Uso:
#   ovms-mgr.sh list        # modelos en disco del arbol servido
#   ovms-mgr.sh status      # /v1/models (ids servidos) + estados /v1/config
#   ovms-mgr.sh load <modelo|alias>   # solo ese LLM (delega en ovms-model only)
#   ovms-mgr.sh on          # Qwen3B-4B + LFM2.5-350M (ambos residentes)
#   ovms-mgr.sh off         # default: Qwen3B-4B + embeddings? -> solo Qwen3B-4B
#   ovms-mgr.sh reload      # reaplica el config actual
set -u

IR=/mnt/data/modelos/openvino/ir
OVM=~/.local/bin/ovms-model

# ids de LLM en disco (dirs con modelo OpenVINO), excluyendo doc/configs.
on_disk() {
  for d in "$IR"/*/; do
    [ -f "$d/openvino_model.xml" ] || [ -f "$d/openvino_model.bin" ] || continue
    basename "$d"
  done
}

# Resuelve alias/prefix de usuario a un id EXACTO entre los dirs de LLM en disco.
resolve() {
  local want="$1" hits
  hits=$(on_disk | while read -r b; do
    case "$b" in
      "$want"|"$want"*|*"$want"*) echo "$b";;
    esac
  done)
  case "$(printf '%s\n' "$hits" | grep -c .)" in
    1) echo "$hits";;
    0) echo "";;
    *) echo "AMBIGUO:$hits";;
  esac
}

loadable_list() {
  local cur; cur="$({ "$OVM" status 2>/dev/null || true; } | sed 's/^ *//')"
  echo "Modelos OpenVINO (iGPU Arc, :8006, arbol servido $IR):"
  local n=0 mark b
  for d in "$IR"/*/; do
    [ -f "$d/openvino_model.xml" ] || [ -f "$d/openvino_model.bin" ] || continue
    b="$(basename "$d")"
    mark="  "; echo "$cur" | grep -qF "$b" && mark="=>"
    printf '  %s   %s\n' "$mark" "$b"
    n=$((n+1))
  done
  [ "$n" -eq 0 ] && echo "  (ningun LLM en disco)"
}

do_status() {
  echo "== OVMS :8006 =="
  if ! curl -sf --max-time 5 http://127.0.0.1:8006/v1/models >/dev/null 2>&1; then
    echo "  /v1/models NO responde. Contenedor ia-gpu-intel-openvino parado?"; return 1
  fi
  { "$OVM" status; } 2>&1 | sed 's/^/  /'
  echo "  estados /v1/config:"
  curl -sf --max-time 20 http://127.0.0.1:8006/v1/config | python3 -c '
import json,sys
for name,v in json.load(sys.stdin).items():
    st=v["model_version_status"][-1]["state"]
    print(f"    {name:42} {st}")'
}

# Los dos LLM que conviven sin riesgo GTT (Qwen3-4B + 350M son pequenos).
READY_PAIR="Qwen3B-4B-int4-ov LFM2.5-350M-int8-ov"
ready_for_on() {
  local both=1 m
  for m in $READY_PAIR; do
    [ -d "$IR/$m" ] || both=0
  done
  [ "$both" -eq 1 ]
}

case "${1:-}" in
  list)   loadable_list;;
  status) do_status;;
  load)
    [ $# -lt 2 ] && { echo "Uso: ovms-mgr.sh load <modelo|alias>"; exit 1; }
    id=$(resolve "$2")
    case "$id" in
      AMBIGUO:*) echo "ERROR: el prefijo es ambiguo: $id"; echo "  Usa el id completo: `on_disk`"; exit 1;;
      "") echo "ERROR: no hay un LLM '${2}' en disco ($IR). Lista:"
          (cd "$IR" && ls -d */)
          exit 1;;
    esac
    echo "OpenVINO: cargando $id (solo este LLM)..."
    "$OVM" only "$id"
    ;;
  on)
    if ! ready_for_on; then
      echo "ERROR: 'on' necesita Qwen3B-4B-int4-ov + LFM2.5-350M-int8-ov en disco."
      echo "  Alternativa: ovms-mgr.sh load <modelo>"
      exit 1
    fi
    echo "OpenVINO: Qwen3B-4B + LFM2.5-350M (ambos residentes)."
    "$OVM" on
    ;;
  off|unload)
    echo "OpenVINO: volviendo al default (Qwen3B-4B)."
    shift
    "$OVM" off
    ;;
  reload) "$OVM" reload;;
  *) echo "Uso: ovms-mgr.sh {list|status|load <modelo|alias>|on|off|reload}"
     echo "  Alias actual: qwen3b|qwen => Qwen3B-4B-int4-ov | 350m|lfm => LFM2.5-350M-int8-ov";;
esac
