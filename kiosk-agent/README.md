# Agente do quiosque (Inova Tech OS)

Roda no PC do quiosque (Linux) e fala com o TV'sWEB (aba **Quiosques**, rotas
`/tv/api/v1/kiosk/*`). Um arquivo Python só com a biblioteca padrão: nada de pip, cabe em
PC fraco. A imagem pronta do sistema está em
[`inovatech-SO/`](../../inovatech-SO/README.md).

```
kiosk-agent/
├── inovatech_agent.py          o agente (pareamento, reconciliação, heartbeat, supervisor, tela local)
├── tela/index.html, fonts/     tela de pareamento / espera / sem conexão / erro (servida em 127.0.0.1:47800)
├── install.sh                  instala no sistema (root); --pacotes também instala Openbox, unclutter e o Google Chrome
├── sistema/
│   ├── agent.conf              -> /etc/inovatech/agent.conf (servidor padrão, heartbeat, navegador, gpu)
│   ├── inovatech-kiosk-agent.service   serviço systemd --user
│   ├── inovatech-kiosk.desktop, kiosk-session, kiosk-startup   sessão do quiosque (Openbox)
│   ├── openbox-rc.xml          sem menu/atalhos, tudo em tela cheia; Ctrl+Alt+Shift+T = terminal
│   ├── autologin, inovatech-autologin.service   autologin do usuário quiosque a cada boot
│   ├── criar-usuario           cria o usuário quiosque + token e servidor digitado 0600 (no boot e no install.sh)
│   └── chrome-policy.json      políticas do Chrome/Chromium
└── tests/                      test_agente.py, test_servidor.py: python3 -m unittest discover -s tests -v
```

## Como funciona

1. **Sem token** (`/etc/inovatech/token` vazio): `POST /kiosk/pair/start` com `device_id`
   (sha256 do `/etc/machine-id`, estável por instalação), hostname, sistema e CPU/RAM. A tela
   mostra o código grande; `GET /kiosk/pair/status` a cada 3 s; pareou → grava o token.
2. **Com token:** `GET /kiosk/me/config` e reconcilia o que está na tela com a aplicação pedida:
   - `web` → Chrome em quiosque: `--kiosk --noerrdialogs --disable-session-crashed-bubble
     --disable-infobars --incognito` + `--no-first-run --password-store=basic` etc., perfil
     próprio em `~/.cache/inovatech/chrome-app`, e as `opcoes.flags` da Aplicação (só as que
     começam com `--`).
   - `nativo` → o comando (`shlex`), com `opcoes.args`; o Openbox o põe em tela cheia (menos
     janelas do mpv: o mosaico de câmeras posiciona as suas). Recebe `INOVATECH_SERVIDOR` e
     `INOVATECH_TOKEN` **no ambiente** (nunca na linha de comando) e escreve no journald do
     agente. Com `opcoes.recarga_propria` (o [mosaico](../kiosk-mosaic/README.md)) a mudança de
     `config_version` não reinicia o programa; ele mesmo remonta o que mudou.
   - nenhuma → tela de espera local (nome do quiosque + dados do PC).
   - aplicação diferente (ou a mesma reenviada) → fecha a atual (grupo de processos inteiro) e
     abre a nova.
   - caiu → reabre depois de 3, 10 e 30 s (fica nos 30; zera se ficou 60 s no ar). 3 quedas em
     5 min → `estado: "erro: ..."` no heartbeat (bolinha vermelha no painel).
   - Chrome caindo 2 vezes logo ao abrir → passa a usar `--disable-gpu` (`gpu = auto`).
3. **Heartbeat a cada 30 s** (`ip_local`, `versao_agente`, `app_rodando`, `estado`). Se o
   `config_version` devolvido mudou, busca a config na hora. **401** → esvazia o token e volta
   ao pareamento.
4. Servidor fora do ar: se já tem config, a aplicação continua aberta e ele tenta de novo a cada
   10 s; sem config, mostra "Sem conexão com o servidor".

O token fica num arquivo que já existe (dono `quiosque`, 0600) dentro de `/etc/inovatech/`,
que é do root: o agente só escreve dentro do arquivo e "apagar" é esvaziar.

## Instalar num Lubuntu/Ubuntu já instalado

```bash
sudo ./install.sh --pacotes      # cria o usuário quiosque, a sessão e o autologin; instala o Chrome
sudo nano /etc/inovatech/agent.conf   # servidor
sudo reboot
```

## Desenvolver

```bash
python3 -m unittest discover -s tests -v      # TV'sWEB falso + "Chrome" falso (sleep)
python3 inovatech_agent.py --conf sistema/agent.conf --info
```

Os testes cobrem: pareamento completo (token gravado 0600), espera sem carga, carga web com as
flags (e flags estranhas descartadas), reenvio reabre, nativo caindo (3/10/30/30 s e estado de
erro), comando inexistente, 401 volta ao pareamento, Chrome caindo liga `--disable-gpu`, sem
servidor, e a tela local (inclusive path traversal → 404).

## Endereço do servidor (agente 1.2.0)

Na tela de pareamento (ou na de "Sem conexão"), tecle **F2** ou clique em SERVIDOR, digite o endereço do TV'sWEB (ex.: `http://192.168.10.5/tv`) e Enter. O agente testa o endereço antes de salvar (se não responder, oferece "Salvar mesmo assim"); campo vazio volta ao padrão. Só funciona enquanto o quiosque **não está pareado**: pareado, despareie no painel primeiro.

Ordem de prioridade: `inovatech.servidor=` no GRUB > digitado na tela (`/etc/inovatech/servidor`, dono quiosque, 0600) > `agent.conf`.

## Segurança

Encontrou uma falha? Não abra issue pública: escreva para o autor pelo perfil do GitHub.
Nunca publique `.env`, a pasta de segredos nem dumps do banco.

## Licença

[GNU AGPL-3.0](LICENSE). Você pode usar, estudar, modificar e redistribuir; quem oferecer uma
versão modificada como serviço na rede precisa publicar o código dessa versão sob a mesma
licença.

Autor: John Lucky (Inova Tech). Projeto criado para a operação de uma rede de supermercados;
nomes de empresa, lojas, DVRs e endereços nesta versão pública são exemplos.
