#!/usr/bin/env bash
# Build + instalação na TV em modo desenvolvedor.
# Uso: ./deploy.sh IP_DA_TV SENHA   (SENHA = a definida ao ativar o modo desenvolvedor)
set -euo pipefail
cd "$(dirname "$0")"

if [ $# -ne 2 ]; then
    echo "Uso: $0 IP_DA_TV SENHA" >&2
    exit 1
fi
TV_IP=$1
SENHA=$2

./build.sh
echo "Instalando em http://$TV_IP ..."
resposta=$(curl -sS --max-time 120 --user "rokudev:$SENHA" --digest \
    -F "mysubmit=Install" -F "archive=@out/tvsweb.zip" "http://$TV_IP/plugin_install")

# a página de resposta traz a mensagem do instalador
if grep -q "Install Success" <<< "$resposta"; then
    echo "✅ Install Success: o app foi instalado e aberto na TV."
elif grep -q "Identical to previous version" <<< "$resposta"; then
    echo "✅ O app na TV já é idêntico a este build (nada mudou)."
else
    echo "❌ A instalação falhou. Resposta da TV:" >&2
    sed -e 's/<[^>]*>//g' <<< "$resposta" | grep -v '^\s*$' | tail -20 >&2
    exit 1
fi
