# TV'sWEB — Guia do desenvolvedor

```
tvsweb/
├── backend/app/
│   ├── core/config.py      configuração (só .env; segredos sem valor padrão)
│   ├── core/security.py    Fernet (EncryptedText), tokens derivados, hash de token, redação de logs
│   ├── core/access.py      nível do login central (X-Auth-Role): escrita só Administrador/Diretor
│   ├── db/                 engine, create_all + migrate.py com advisory lock
│   ├── models/             tvs, tv_mosaico_tiles (dvr_id sem FK), tv_pareamentos (token cifrado)
│   ├── schemas/tv.py
│   ├── services/tvs.py     código de pareamento, online, limpeza, chamada ao streamer
│   ├── services/dvrweb.py  cliente da API interna do DVRweb (catálogo em cache + RTSP)
│   ├── services/midia.py   MediaWeb: envio, ffprobe, renditions (filtros/giro/áudio), fila, status
│   ├── models/midia.py     midias, tv_midia_itens (playlist), renditions
│   ├── api/v1/app_tv.py    rotas do app (montadas em /api/v1/app e /api/v1/tv)
│   ├── api/v1/tvs.py       administração; dvrs.py catálogo; eu.py nível e versão
│   ├── api/v1/mediaweb.py  aba MediaWeb (lista, forçar, salvar, envio, miniatura, disco)
│   ├── api/v1/quiosques.py aba Quiosques: administração, carga (1 ou lote) e catálogo de Aplicações
│   ├── api/v1/app_kiosk.py rotas do agente do quiosque (/api/v1/kiosk, X-Kiosk-Token)
│   ├── services/dvrweb2.py  cliente da API interna do DVRweb v2 (mosaicos dos quiosques, eventos do player)
│   ├── models/quiosque.py  aplicacoes, quiosques, quiosque_pareamentos (token cifrado); schemas/quiosque.py
│   └── main.py             FastAPI + tarefas em background + frontend estático
├── streamer/               tvsweb-streamer: sessões ffmpeg (sessions.py) e HLS (main.py)
├── frontend/               painel (Tailwind v3 compilado). Dois temas, escolhidos por TVSWEB_TEMA no build:
│                           rack:     npx tailwindcss@3 -i input.css -o styles.css --minify
│                           producao: npx tailwindcss@3 -c tailwind.producao.config.js -i input.producao.css -o styles.producao.css --minify
│                           (classe nova no HTML/JS: compile os dois)
├── roku-app/               app Roku TV'sWEB (build.sh, deploy.sh, README)
├── kiosk-agent/            agente Linux dos quiosques (Python, só stdlib) + instalação; testes: python3 -m unittest discover -s tests
├── kiosk-mosaic/           visualizador de câmeras ao vivo do quiosque (Python + mpv); testes: python3 -m unittest discover -s tests
├── tools/                  bench_mosaico.sh (mede o mosaico: CPU, latência)
└── docs/                   OPERACAO.md (operação) e este guia
```

## Regras

- **Segredos:** nada de senha, token ou chave no código, no compose ou em teste (os testes geram
  os seus na hora). Segredo guardado no banco usa `EncryptedText` (Fernet com
  `TVSWEB_SECRET_KEY`); token de TV só como sha256.
- **Logs:** qualquer texto vindo do ffmpeg/ffprobe ou com URL passa por `redact()` (com as
  senhas da sessão). Erro devolvido pela API também.
- **DVRs:** só pela API interna do DVRweb (`services/dvrweb.py`). Nunca gravar a URL RTSP.
- **Acesso:** rota de escrita do painel usa `Depends(require_tv_manager)`; rota do app usa
  `get_current_tv` (X-TV-Token). Rota nova do app precisa entrar também na regex do
  `tv-app.conf` do gateway, senão cai no login central.
- **Quiosques:** mesmo esquema das TVs, em tabelas e rotas próprias. Escrita usa
  `require_kiosk_manager`; rota do agente usa `get_current_kiosk` (X-Kiosk-Token) e precisa
  entrar na regex `kiosk/(...)` do `tv-app.conf`. Mudança que o agente precisa aplicar (carga,
  edição, Aplicação atribuída editada, mosaico) soma 1 em `config_version`.
- **Mosaico do quiosque:** `PUT /quiosques/{id}/mosaico` (admin) e `GET /kiosk/me/mosaico`
  (agente). A URL RTSP sai do DVRweb na hora (`dvrweb.rtsp_cacheado`, 10 s) e só para o quiosque
  cuja carga tem `opcoes.mosaico`; nunca gravar nem logar a URL.
- **Configuração da TV:** toda mudança soma 1 em `config_version` (`_bump_version` em
  `api/v1/tvs.py`); a TV recarrega no próximo heartbeat.
- **Migrações:** coluna nova = `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` em `db/migrate.py`.

## Testes

SQLite em memória, catálogo de DVRs falso (fixture `catalogo_fake`) e nenhum acesso à rede:

```bash
docker run --rm -v "$PWD":/code -w /code/backend tvsweb-staging-api sh -c \
  "pip install -q pytest==8.3.3 && python -m pytest -p no:cacheprovider -q tests"
```

App Roku: `cd roku-app && npx -p brighterscript bsc --rootDir . --files manifest "source/**/*" "components/**/*" "images/**/*" "fonts/**/*" --createPackage false`
(apague `out/.roku-deploy-staging` depois).

## MediaWeb

- Conversão só em `services/midia.py` (`comando()` monta o ffmpeg; testável sem rodar). Nunca
  converter na hora de servir. Rendition nova = linha `pendente` em `renditions`; a `Fila` pega.
- Rota pública de arquivo: só `^[a-f0-9]{64}\.(jpg|png|mp4)$` de rendition **pronta**. Arquivo
  novo servido para a TV precisa da regex no `tv-app.conf` do gateway.
- Testes com ffmpeg de verdade em mídias pequenas geradas no teste (`tests/test_mediaweb.py`):
  orientação conferida pela posição de uma marca vermelha, Ajustar/Preencher, sem aumentar,
  áudio, faststart, Range e path traversal.
