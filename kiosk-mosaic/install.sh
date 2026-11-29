#!/usr/bin/env bash
# =============================================================================
# Instala o visualizador de mosaico de câmeras do Inova Tech OS (como root).
#
#   ./install.sh               só os arquivos
#   ./install.sh --pacotes     também o mpv e os drivers de vídeo por hardware (VAAPI):
#                              intel-media-va-driver (Intel Broadwell em diante),
#                              i965-va-driver (Intel antigos, Bay Trail/Haswell),
#                              mesa-va-drivers (AMD) e vainfo (diagnóstico)
#
# Usado pelo inovatech-SO/build-iso.sh dentro do chroot da ISO. Pode rodar de novo.
# Comando que o agente abre (Aplicação "nativo" no TV'sWEB): /usr/local/bin/inovatech-mosaico
# =============================================================================
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "rode como root (sudo $0 $*)" >&2; exit 1; }
SRC="$(cd "$(dirname "$0")" && pwd)"

if [ "${1:-}" = "--pacotes" ]; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y --no-install-recommends mpv intel-media-va-driver i965-va-driver mesa-va-drivers vainfo python3
fi

install -d -m 0755 /opt/inovatech/kiosk-mosaic
install -m 0755 "$SRC/inovatech_mosaic.py" /opt/inovatech/kiosk-mosaic/
ln -sfn /opt/inovatech/kiosk-mosaic/inovatech_mosaic.py /usr/local/bin/inovatech-mosaico
echo "Mosaico de câmeras instalado: $(/usr/local/bin/inovatech-mosaico --versao) ($(command -v mpv || echo 'mpv NÃO instalado: rode com --pacotes'))"
