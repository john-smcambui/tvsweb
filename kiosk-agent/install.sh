#!/usr/bin/env bash
# =============================================================================
# Instala o agente do quiosque do Inova Tech OS (como root).
#
#   ./install.sh               só os arquivos (o build da ISO e um PC já preparado)
#   ./install.sh --pacotes     também instala openbox, unclutter, python3 e o
#                              Google Chrome (repositório oficial do Google)
#
# Pode rodar de novo: atualiza os arquivos e mantém agent.conf e o token.
# Usado pelo inovatech-SO/build-iso.sh dentro do chroot da ISO.
# =============================================================================
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "rode como root (sudo $0 $*)" >&2; exit 1; }
SRC="$(cd "$(dirname "$0")" && pwd)"
USUARIO=quiosque   # criado por sistema/criar-usuario

if [ "${1:-}" = "--pacotes" ]; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y --no-install-recommends openbox unclutter x11-xserver-utils python3 curl ca-certificates gnupg
    if ! command -v google-chrome-stable >/dev/null; then
        install -d -m 0755 /etc/apt/keyrings
        curl -fsSL https://dl.google.com/linux/linux_signing_key.pub | gpg --dearmor -o /etc/apt/keyrings/google-chrome.gpg
        echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/google-chrome.gpg] https://dl.google.com/linux/chrome/deb/ stable main" \
            > /etc/apt/sources.list.d/google-chrome.list
        apt-get update
        apt-get install -y google-chrome-stable   # o pacote passa a cuidar da própria lista/chave (atualiza pelo apt)
    fi
fi

# agente + tela
install -d -m 0755 /opt/inovatech/kiosk-agent/tela/fonts
install -m 0755 "$SRC/inovatech_agent.py" /opt/inovatech/kiosk-agent/
install -m 0644 "$SRC/tela/index.html" /opt/inovatech/kiosk-agent/tela/
install -m 0644 "$SRC"/tela/fonts/*.woff2 /opt/inovatech/kiosk-agent/tela/fonts/
ln -sfn /opt/inovatech/kiosk-agent/inovatech_agent.py /usr/local/bin/inovatech-kiosk-agent

# /etc/inovatech: pasta do root; o quiosque só escreve dentro do arquivo do token
install -d -m 0755 /etc/inovatech
[ -f /etc/inovatech/agent.conf ] || install -m 0644 "$SRC/sistema/agent.conf" /etc/inovatech/agent.conf
install -m 0644 "$SRC/sistema/openbox-rc.xml" /etc/inovatech/openbox-rc.xml

# sessão do quiosque, serviço do usuário e autologin
install -d -m 0755 /usr/lib/inovatech /usr/share/xsessions /usr/lib/systemd/user
install -m 0755 "$SRC/sistema/kiosk-session" "$SRC/sistema/kiosk-startup" "$SRC/sistema/autologin" "$SRC/sistema/criar-usuario" /usr/lib/inovatech/
install -m 0644 "$SRC/sistema/inovatech-kiosk.desktop" /usr/share/xsessions/
install -m 0644 "$SRC/sistema/inovatech-kiosk-agent.service" /usr/lib/systemd/user/
install -m 0644 "$SRC/sistema/inovatech-autologin.service" /etc/systemd/system/
systemctl enable inovatech-autologin.service

# políticas do navegador (Chrome e Chromium): sem login, sync, senhas, DevTools, downloads, extensões
for d in /etc/opt/chrome/policies/managed /etc/chromium/policies/managed; do
    install -d -m 0755 "$d"
    install -m 0644 "$SRC/sistema/chrome-policy.json" "$d/inovatech.json"
done

# usuário quiosque (sem senha, sem sudo) + token 0600. Na ISO (SEM_USUARIO=1) ele é criado no
# 1º boot pelo inovatech-autologin: ver o comentário em sistema/criar-usuario.
[ -n "${SEM_USUARIO:-}" ] || /usr/lib/inovatech/criar-usuario

echo "Agente do quiosque instalado. Servidor: $(sed -n 's/^servidor *= *//p' /etc/inovatech/agent.conf)"
echo "No próximo boot o PC entra direto no usuário $USUARIO (sessão do quiosque)."
