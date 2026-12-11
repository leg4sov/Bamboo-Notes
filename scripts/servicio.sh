#!/usr/bin/env bash
# Servicio de Bamboo Notes en el PC (systemd --user: sin sudo y sin tocar el sistema).
#   scripts/servicio.sh verificar   comprueba la unidad sin instalar nada
#   scripts/servicio.sh instalar    la copia a ~/.config/systemd/user/, la activa y la arranca ahora
#   scripts/servicio.sh quitar      la para, la desactiva y la borra
#   scripts/servicio.sh estado      estado y respuesta de /healthz   (logs: journalctl --user -u bamboo -f)
set -euo pipefail

raiz=$(cd "$(dirname "$0")/.." && pwd)
unidad="$HOME/.config/systemd/user/bamboo.service"
uv=$(command -v uv) || { echo "No encuentro uv en el PATH." >&2; exit 1; }
generar() { sed -e "s|@PROYECTO@|$raiz|g" -e "s|@UV@|$uv|g" "$raiz/packaging/bamboo.service"; }

case "${1:-}" in
  verificar)
    tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
    generar > "$tmp/bamboo.service"
    systemd-analyze --user verify "$tmp/bamboo.service" && echo "Unidad correcta."
    ;;
  instalar)
    # Con un servidor lanzado a mano, el del servicio no arrancaría (data/servidor.lock): mejor avisar antes.
    if ! systemctl --user is-active --quiet bamboo && ! flock -n "$raiz/data/servidor.lock" true; then
      echo "Hay un servidor de Bamboo Notes en marcha (lanzado a mano). Páralo con Ctrl+C y vuelve a ejecutar esto." >&2
      exit 1
    fi
    mkdir -p "$(dirname "$unidad")"
    generar > "$unidad"
    systemctl --user daemon-reload
    systemctl --user enable --now bamboo
    echo "Instalado. Desde ahora arranca al iniciar sesión. Estado: scripts/servicio.sh estado"
    ;;
  quitar)
    systemctl --user disable --now bamboo || true
    rm -f "$unidad"
    systemctl --user daemon-reload
    echo "Quitado."
    ;;
  estado)
    systemctl --user status bamboo --no-pager || true
    echo; curl -s -m 3 http://127.0.0.1:8001/healthz || echo "(el servidor no responde)"; echo
    ;;
  *) sed -n '2,6p' "$0"; exit 1 ;;
esac
