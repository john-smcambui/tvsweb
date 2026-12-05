# TV'sWEB — Operação

TV'sWEB é a aplicação das **TVs Roku das lojas**: pareamento, configuração, **mosaico de
câmeras ao vivo** (os DVRs vêm do DVRweb) e **MediaWeb** (imagens e vídeos em tela cheia, um
por vez). Guia para quem monta os anúncios: [GUIA_MEDIAWEB.md](GUIA_MEDIAWEB.md). Até 2026-11 este módulo morava dentro do DVRweb; a mudança está descrita no fim deste
arquivo.

| Ambiente | Pasta | Painel | API / streamer (só local) | Banco |
| --- | --- | --- | --- | --- |
| Teste (staging) | `/srv/inova-tech/tvsweb-staging` | `http://IP:8088/tv/` | `127.0.0.1:59010` / `:59011` | `tvsweb` no `dvr_staging_db` |
| Produção (desde 2026-11-04) | `/srv/inova-tech/tvsweb` (clone do staging, `git pull --ff-only`) | `http://IP/tv/` | `127.0.0.1:8010` / `:8011` | `tvsweb` no `dvr_monitor_db` |

## Serviços e recursos

- **`tvsweb-api`**: painel (frontend estático), administração das TVs, rotas do app e a fila de
  conversão da MediaWeb. Um worker uvicorn; as tarefas periódicas (catálogo do DVRweb a cada
  5 min, limpeza de pareamentos, fila da MediaWeb) rodam em background no mesmo processo, sem
  container de worker. Limites: 768 MB (o ffmpeg da conversão roda aqui), 1 CPU
  (`TVSWEB_API_CPUS`), GPU (`/dev/dri`) para o encode dos vídeos. Arquivos no volume
  `<projeto>_midia` (disco grande, `/var`), montado em `/data/tvsweb/midia`.
- **`tvsweb-streamer`**: ffmpeg do mosaico e o HLS. 1,5 CPU (`TV_STREAMER_CPUS`), 768 MB,
  segmentos em tmpfs de 128 MB (só RAM), VAAPI pela `/dev/dri`.
- **Banco:** o banco `tvsweb`, com usuário próprio (sem superusuário), mora **no Postgres do
  DVRweb do mesmo ambiente**: o servidor tem 3,2 GB de RAM e swap em uso, e outro Postgres
  custaria uns 30–40 MB parado. O usuário `tvsweb` não conecta no banco do DVRweb
  (`REVOKE CONNECT ... FROM PUBLIC`). Contrapartida: o TV'sWEB depende do container de banco do
  DVRweb estar no ar, e entra na rede Docker dele (`DVRWEB_DOCKER_NETWORK`).

## Configuração (.env)

Tudo vem do `.env` ao lado do `docker-compose.yml` (modelo em `.env.example`, permissão 600,
fora do git). O compose e o código **não têm nenhuma senha ou chave**: sem o `.env`, o compose
para dizendo qual variável falta, e a API não sobe sem `POSTGRES_PASSWORD`,
`TVSWEB_SECRET_KEY` e `DVRWEB_INTERNAL_TOKEN` (mínimo de 16 caracteres).

| Variável | Para quê |
| --- | --- |
| `COMPOSE_PROJECT_NAME`, `TVSWEB_IMAGE`, `TVSWEB_CONTAINER_PREFIX`, `TVSWEB_API_PORT`, `TVSWEB_STREAMER_PORT` | Nomes e portas do ambiente (teste: `tvsweb-staging`, 59010/59011) |
| `DVRWEB_DOCKER_NETWORK` | Rede Docker do DVRweb (teste: `dvr-staging_default`; produção: `backend_default`) |
| `POSTGRES_HOST/PORT/DB/USER/PASSWORD` | Banco `tvsweb` |
| `TVSWEB_SECRET_KEY` | Chave Fernet: criptografa segredos guardados no banco (token temporário do pareamento; depois, a senha de desenvolvedor das TVs) e deriva o token interno do streamer. Trocar a chave só invalida pareamentos em andamento |
| `DVRWEB_INTERNAL_URL`, `DVRWEB_INTERNAL_TOKEN` | API interna do DVRweb. O token é o mesmo `INTERNAL_API_TOKEN` do `.env` do DVRweb |
| `TV_*` | Limites do mosaico (ver "Mosaico ao vivo") |
| `TVSWEB_TEMA` | Visual do painel, escolhido no build da imagem: `rack` (padrão, staging: `frontend/styles.css`) ou `producao` (`frontend/styles.producao.css`, o visual do DVRweb da produção, enquanto o "Sala de rack" não for aprovado) |

Segredos novos: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"` (senhas e
tokens) e `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
(chave Fernet).

## Integração com o DVRweb (API interna)

O TV'sWEB não lê o banco do DVRweb. Ele usa a API interna do DVRweb, só pela rede do Docker:

| Rota (no DVRweb) | Devolve |
| --- | --- |
| `GET /internal/v1/dvrs` | Catálogo sem segredos: id, nome, loja, IP, ativo e canais cadastrados. O TV'sWEB guarda em memória e atualiza a cada 5 min |
| `GET /internal/v1/dvrs/{id}/canais-ao-vivo` | Nome real das câmeras (ISAPI), para o editor de mosaico |
| `GET /internal/v1/dvrs/{id}/rtsp?canal=N&qualidade=main\|sub` | URL RTSP **com usuário e senha**, pedida só pelo streamer ao iniciar um mosaico |

Proteção: cabeçalho `X-Internal-Token` (comparação em tempo constante); requisição que chegou
pelo gateway (tem `X-Forwarded-For`/`X-Forwarded-Prefix`) recebe `404` mesmo com o token; e o
gateway devolve `404` para `/dvr/internal/`. A senha do DVR nunca é gravada no banco do TV'sWEB
nem aparece em log.

## Subir, atualizar e rollback (staging)

```bash
cd /srv/inova-tech/tvsweb-staging
docker tag tvsweb-staging-api:latest tvsweb-staging-api:pre-<versão>   # antes de atualizar
docker compose build && docker compose up -d
docker compose logs -f tvsweb-api tvsweb-streamer
```

Rollback do app: `docker tag tvsweb-staging-api:pre-<versão> tvsweb-staging-api:latest &&
docker compose up -d --no-build`. O gateway tem rollback automático próprio
(`gateway/gateway-nginx-staging/deploy.sh`).

**Produção** (`/srv/inova-tech/tvsweb`, imagem `tvsweb-api`, containers `tvsweb-api` e
`tvsweb-streamer`): o código chega do staging por git, nunca editado direto.

```bash
cd /srv/inova-tech/tvsweb-staging && git commit ...           # depois de testar no staging
cd /srv/inova-tech/tvsweb
docker tag tvsweb-api:latest tvsweb-api:pre-<versão>
git pull --ff-only ../tvsweb-staging main
docker compose build && docker compose up -d
```

Rollback: `git reset --hard <commit anterior>`, `docker tag tvsweb-api:pre-<versão> tvsweb-api:latest`
e `docker compose up -d --no-build`. Rollback da publicação inicial (2026-11-04):
`inova-tech/prod-rollback/deploy_20261104_0827/`.

Testes (dentro da imagem):

```bash
docker run --rm -v "$PWD":/code -w /code/backend tvsweb-staging-api sh -c \
  "pip install -q pytest==8.3.3 && python -m pytest -p no:cacheprovider -q tests"
```

## TVs Roku

### Fluxo de pareamento

1. A TV chama `POST /api/v1/app/pair/start` e mostra na tela o **código de 6 caracteres**
   (letras maiúsculas e números, sem 0/O/1/I). Ele vale **10 minutos**.
2. A TV consulta `GET /api/v1/app/pair/status?pair_id=...` a cada poucos segundos (`aguardando`).
3. Na aba **TVs**, alguém com nível Administrador ou Diretor clica em **+ Parear TV** e digita o
   código, o nome e a loja (`POST /api/v1/tvs/claim`). A TV é criada nesse momento.
4. A próxima consulta de status da TV devolve `pareado` **com o token**. O token é entregue
   **uma única vez**: as consultas seguintes devolvem `pareado` sem token. O banco guarda só o
   sha256 do token (`tvs.token_hash`). O token puro fica em `tv_pareamentos.token_temporario`
   apenas até essa primeira leitura.
5. Daqui em diante, a TV manda o token no cabeçalho `X-TV-Token`: lê a configuração em
   `GET /api/v1/app/me/config` e envia `POST /api/v1/app/me/heartbeat` periodicamente. O
   heartbeat devolve `config_version`. Se esse número mudou, a TV recarrega a config.

**Revogar** (botão na aba TVs) apaga o hash do token: a TV recebe `401` e volta para a tela de
pareamento. Token inválido, revogado ou TV desativada (`ativo = false`) recebem `401`.
Pedidos de pareamento vencidos são apagados por uma tarefa em background da API (a cada 5 min).

### Endpoints do app da TV (`/api/v1/app`; também em `/api/v1/tv`, o caminho antigo)

| Método | Rota | Autenticação | Resposta |
| --- | --- | --- | --- |
| POST | `/pair/start` `{device_id, modelo, serial}` | nenhuma | `{pair_id, codigo, expira_em}` |
| GET | `/pair/status?pair_id=` | nenhuma | `{status: aguardando\|pareado\|expirado, token}` |
| GET | `/me/config` | `X-TV-Token` | `{tv_id, nome, loja, modo, qualidade_mosaico, perfil_latencia, config_version, mosaico: {layout: "2x2", tiles: [{posicao, dvr_id, canal, dvr_nome}]}, propaganda: null}` |
| POST | `/me/heartbeat` `{ip_local, app_version, estado}` | `X-TV-Token` | `{config_version}` |
| GET | `/me/stream[?perfil=normal]` | `X-TV-Token` | `{sid, url, qualidade_efetiva, perfil_efetivo}`: inicia ou reaproveita o mosaico ao vivo. `perfil` sobrepõe o da TV só neste pedido (o app usa no fallback de latência). `409` = nada para tocar (propaganda ou mosaico vazio); `503` = servidor de vídeo fora do ar ou no limite |
| GET | `/hls/<sid>/index.m3u8`, `/hls/<sid>/seg_N.ts` | nenhuma (o `sid` aleatório é a credencial) | playlist e segmentos, servidos pelo **tvsweb-streamer** (também em `/api/v1/tv/hls/...`, caminho antigo) |

O campo `estado` do heartbeat (até 40 caracteres, ex.: `mosaico:playing`) fica em `tvs.estado`.
`fallback_latencia` quer dizer que o app desistiu do perfil **baixa** e está tocando o
**normal** (ver "Perfis de latência").

### Endpoints de administração (`/api/v1/tvs`)

Leitura liberada para qualquer usuário logado no login central; escrita só para
**Administrador e Diretor** (`require_tv_manager` em `backend/app/core/access.py`, `403` para
os demais). Toda alteração de configuração soma 1 em `config_version`. Um `PUT` que não muda
nada não soma.

| Método | Rota | O que faz |
| --- | --- | --- |
| GET | `/` | Lista as TVs, com `online` (último contato há menos de 2 min), `token_ativo`, `estado` e `fallback_latencia` (online e no fallback) |
| GET | `/{id}` | Uma TV, com as posições do mosaico |
| PUT | `/{id}` | Altera `nome`, `loja`, `modo`, `qualidade_mosaico` (`main`/`sub`), `perfil_latencia` (`baixa`/`normal`), `ativo`. Qualquer mudança também encerra o fallback de latência (`estado` volta a vazio) |
| DELETE | `/{id}` | Exclui a TV. O token deixa de valer |
| POST | `/claim` `{codigo, nome, loja}` | Reivindica um pareamento pendente e cria a TV (`201`) |
| POST | `/claim` `{codigo, tv_id}` | **Re-pareamento** (botão "Parear novamente"): liga o código à TV existente. Ela mantém nome, loja, modo e mosaico, ganha token novo (o anterior deixa de valer), atualiza modelo/serial e soma 1 em `config_version` (`200`) |
| PUT | `/{id}/mosaico` `{tiles: [{posicao 0-3, dvr_id, canal}]}` | Substitui o mosaico. No máximo 4 posições, sem repetir, e o DVR precisa estar no catálogo do DVRweb (`503` se o catálogo ainda não carregou) |
| POST | `/{id}/mosaico/importar` | Recebe o `.json` exportado pela aba **Exportar/Importar Planos** do DVRweb e usa as 4 primeiras câmeras válidas (DVR existente e com canal), nas posições 0-3 |
| POST | `/{id}/revogar-token` | Invalida o token atual |
| GET | `/streams` | Mosaicos no ar: sid, câmeras, qualidade, perfil, TVs, uptime, CPU/RAM, `speed` do ffmpeg e `bitrate_kbps` real (aba **Transmissões**) |
| GET | `/api/v1/dvrs`, `/api/v1/dvrs/{id}/canais` | Catálogo de DVRs (do DVRweb, sem senhas) e câmeras de um DVR, para o editor de mosaico |
| GET | `/api/v1/eu` | Nível do usuário (do login central) e versão do TV'sWEB |

Tabelas (banco `tvsweb`): `tvs`, `tv_mosaico_tiles` (unique `tv_id + posicao`; apagar a TV
apaga as posições; `dvr_id` é o id do DVR no DVRweb, sem FK) e `tv_pareamentos` (o token
temporário fica **criptografado** com a `TVSWEB_SECRET_KEY`). Todas são criadas pelo
`create_all` do startup, sob um advisory lock do Postgres.

### Gateway (rotas do app sem login)

A TV não tem sessão no login central. O arquivo `tv-app.conf` do gateway (incluído no
`server {}` do nginx.conf) libera **só as rotas do app** (`pair/start`, `pair/status`,
`me/config`, `me/heartbeat`, `me/stream`) sem `auth_request`, em dois caminhos:

| Caminho público | Vai para | Para quê |
| --- | --- | --- |
| `/tv/api/v1/app/<rota>` | API do TV'sWEB (`/api/v1/app/<rota>`) | app TV'sWEB (1.3.0+) |
| `/tv/api/v1/app/hls/<sid>/(index.m3u8\|seg_N.ts)` | tvsweb-streamer | vídeo do app TV'sWEB |
| `/dvr/api/v1/tv/<rota>` | API do TV'sWEB (`/api/v1/tv/<rota>`) | TVs com o app antigo (Exemplo TV 1.x), durante a transição |
| `/dvr/api/v1/tv/hls/<sid>/...` | tvsweb-streamer | vídeo do app antigo |
| `/tv/api/v1/app/midia/<sha256>.(jpg\|png\|mp4)` | API do TV'sWEB | arquivos da MediaWeb (só GET/HEAD, Range, cache longo) |
| `/tv/api/v1/kiosk/(pair/start\|pair/status\|me/config\|me/heartbeat\|me/mosaico\|me/stream-evento)` | API do TV'sWEB (`/api/v1/kiosk/<rota>`) | agente dos quiosques e o visualizador de mosaico (só GET/POST; ver [Quiosques](#quiosques-pcs-em-modo-quiosque)) |

O vídeo usa regex estrita (`sid` hexadecimal de 16 a 64 caracteres, só GET,
`proxy_buffering off`). O gateway zera `X-Auth-Role`, `Cookie` e `X-TV-Token` vindos do cliente.
Qualquer outra rota em `/tv/` (painel, `/tv/api/v1/tvs`, ...) exige login central, e
`/tv/internal/` e `/dvr/internal/` respondem `404`. O `deploy.sh` do gateway confere tudo isso
no healthcheck, inclusive tentativas de path traversal. A porta 8088 do gateway de teste é
liberada para a rede local (`192.168.0.0/16`) pelo `gateway/ufw-lojas.sh`.

O app Roku está em [`roku-app/`](../roku-app/README.md).

### Mosaico ao vivo (serviço tvsweb-streamer)

As TVs em modo `mosaico` tocam **um único vídeo HLS 1920x1080**, com as 4 câmeras já
compostas no servidor (cada uma em 960x540, `xstack`). Ninguém decodifica 4 streams na TV.

- **Serviço próprio:** `tvsweb-streamer` no `docker-compose.yml`. Usa a mesma imagem e roda
  `uvicorn app.streamer.main:app`. Fica separado da API, para a carga de vídeo não derrubar o
  painel. Ele é limitado a 1,5 CPU (`TV_STREAMER_CPUS`) e 768 MB, e os segmentos ficam num tmpfs
  de 128 MB (`/hls`, só RAM).
- **Sessão:** cada combinação de 4 posições + qualidade + perfil de latência vira uma sessão, com
  `sid` aleatório. TVs com o mesmo mosaico, qualidade e perfil usam o mesmo ffmpeg. A sessão nasce em `GET /app/me/stream` (a resposta
  espera o primeiro segmento, até 20 s) e acaba quando ninguém busca o playlist por 60 s.
- **ffmpeg por sessão:** RTSP com as mesmas flags de baixa latência do Ao Vivo do DVRweb. A URL
  RTSP (com usuário e senha) vem da **API interna do DVRweb** só ao iniciar a sessão e nunca é
  gravada no banco do TV'sWEB. Se o DVRweb não entregar a URL de uma posição, ela entra como
  "Câmera indisponível" e é pedida de novo no reteste. O canal usa `canal*100+1`
  (main) ou `+2` (sub). A saída é H.264 sem áudio em HLS com segmentos `.ts`; tamanho do
  segmento, GOP, janela e `#EXT-X-START` dependem do perfil de latência (abaixo). Rótulo
  "DVR – Canal N" no canto de cada quadro (`TV_MOSAICO_ROTULOS`).
- **Câmera fora do ar no início:** antes de iniciar, cada RTSP é testado (até 6 s, com duas
  tentativas). A que não responde entra como quadro preto "Câmera indisponível".
- **Câmera que cai durante a transmissão:** cada RTSP tem timeout de leitura de 3 s
  (`-timeout`). Quando uma câmera para de mandar dados, só a entrada dela termina. O `xstack`
  repete o último quadro dela e escreve por cima "Câmera sem sinal (imagem congelada)", e as
  outras câmeras seguem ao vivo, sem reiniciar o ffmpeg. Durante a detecção, o mosaico inteiro
  pausa ~7 s (medido), e depois volta.
- **Volta da câmera:** a cada `TV_MOSAICO_RECHECK_SECONDS` (padrão **10 min**), as câmeras sem
  sinal são testadas de novo. A sessão reinicia com elas quando alguma responde.
- **Ffmpeg que cai ou trava:** se o ffmpeg cair, ele reinicia com backoff de 2 s, 5 s, 10 s e
  30 s, com o motivo no log (`docker logs tvsweb-staging-streamer`). Se o vídeo inteiro parar de
  avançar por 15 s (ffmpeg travado), ele é reiniciado também.
- **Aceleração:** `TV_STREAM_HWACCEL=auto` testa a GPU no startup e usa VAAPI se ela codificar
  de verdade. Se o encoder de hardware cair nos primeiros 15 s de uma sessão, a sessão passa
  para software (libx264). `qsv` e `nvenc` estão implementados, mas **não foram testados**:
  este servidor não tem esse hardware. A imagem inclui `i965-va-driver` (VAAPI da Intel Bay
  Trail) e `fonts-dejavu-core` (rótulos).
- **Proteção:** no máximo `TV_MOSAICO_MAX_SESSOES` mosaicos. No limite, um pedido `main`
  aproveita a sessão `sub` do mesmo mosaico, se ela existir. Fora isso, a API responde `503` com
  mensagem clara e a TV tenta de novo. `TV_MOSAICO_QUALIDADE_MAX=sub` força todo mosaico para o
  sub-stream.
- **Segredo interno:** as rotas `/internal/*` do streamer, que só a API chama, exigem um token
  derivado da `TVSWEB_SECRET_KEY` (HMAC). Não há variável nova.
- **Senha do DVR fora dos logs:** toda saída do ffmpeg/ffprobe (comando logado, stderr guardado,
  `ultimo_erro` e aviso de câmera caída) passa por `app.core.security.redact`. Ela troca o
  userinfo de URLs rtsp/http por `***:***`, mesmo com `@` na senha sem escapar, e apaga a senha
  tirada da própria URL RTSP (`secrets_from_url`, pura e url-encoded) em qualquer ponto do
  texto. Os testes ficam em `backend/tests/test_redacao.py`.

| Variável | Padrão | Staging (medido) |
| --- | --- | --- |
| `TV_STREAM_HWACCEL` | `auto` | `auto` (detecta VAAPI) |
| `TV_MOSAICO_QUALIDADE_MAX` | `main` | `main`: vale a escolha de cada TV (Editar TV → Stream das câmeras). `sub` força tudo para sub |
| `TV_MOSAICO_MAX_SESSOES` | `2` | `2` |
| `TV_MOSAICO_FPS` | `15` | `15` |
| `TV_MOSAICO_BITRATE` | `4000k` | **`2500k`** |
| `TV_MOSAICO_ROTULOS` | `true` | `true` |
| `TV_MOSAICO_RECHECK_SECONDS` | `600` (10 min) | `600` |
| `TV_MOSAICO_HW_DECODE` | `4` | **`2`**: no main, 2 câmeras decodificam na GPU e 2 na CPU (a divisão mais rápida medida) |
| `TV_MOSAICO_SEGMENTO_S` | `1` | `1`: segmento do perfil **normal** (o **baixa** usa 0,5 s fixo) |

#### Perfis de latência (etapa 2.1)

Cada TV tem `perfil_latencia` (**Editar TV → Latência do vídeo**, padrão `baixa`). Mudar o campo
soma 1 em `config_version`. Os perfis ficam em `PERFIS` (`streamer/sessions.py`):

| | `normal` | `baixa` |
| --- | --- | --- |
| Segmento (`-hls_time`) | `TV_MOSAICO_SEGMENTO_S` (1 s) | 0,5 s |
| GOP | 1 s (`-g fps`) | 0,5 s: `-g`/`-keyint_min` = fps/2 (8 em 15 fps), `-sc_threshold 0`, `-force_key_frames expr:gte(t,n_forced*0.5)` |
| Janela (`-hls_list_size`) | 6 | 4 |
| `-flush_packets 1` | não | sim |
| `#EXT-X-START:TIME-OFFSET` | -2 (2 segmentos) | -1,5 (3 segmentos) |
| App: "atrasado demais" | > 6 s → pula para a borda − 2 s | > 3 s → pula para a borda − 1,5 s |

A entrada RTSP usa as mesmas flags de baixa latência nos dois perfis. Em 15 fps o GOP de 0,5 s
cai em 7,5 quadros: o `force_key_frames` crava o keyframe no tempo e os segmentos saem
alternando 0,533 s e 0,467 s (conferido com ffprobe: 1 keyframe no início de cada segmento).
O `EXT-X-START` do baixa fica em 3 segmentos: com 2 (1 s), meio segundo de atraso na rede já
esvazia o buffer da Roku. O fallback cobre a loja em que nem assim aguenta:

- **Fallback automático (app):** no perfil baixa, mais de **3 travadas (buffering depois de já
  ter tocado, ou erro do player) em 2 min** fazem o app pedir `/me/stream?perfil=normal` e mandar
  `estado: "fallback_latencia"` no heartbeat (na hora, sem esperar os 60 s). O buffering que vem
  logo depois do pulo para o ao vivo não conta. O fallback dura até a próxima troca de
  configuração: a API limpa o `estado` ao subir `config_version`, e o app volta ao perfil
  configurado ao receber a versão nova.
- **Aviso no painel:** a TV em fallback mostra "Latência baixa falhou · usando normal" na coluna
  Status da aba TVs.

**LL-HLS (experimento, 2026-11-04): não virou perfil.** A Roku não documenta suporte a LL-HLS
(só há uma pergunta sem resposta oficial no fórum de desenvolvedores). O ffmpeg 7.1 do
container gera, com `-f dash -strict experimental -ldash 1 -lhls 1 -streaming 1
-hls_playlist 1 -seg_duration 0.5 -format_options movflags=cmaf`, um playlist HLS v6 válido
com segmentos CMAF (`EXT-X-MAP` + `.m4s` de 0,53 s). Mas ele **não tem as tags do LL-HLS da
Apple** (`EXT-X-PART`, `EXT-X-PRELOAD-HINT`, `EXT-X-SERVER-CONTROL`). O `-lhls` do ffmpeg é o
LHLS comunitário (`EXT-X-PREFETCH`), e essa tag nem apareceu nos playlists capturados. Aos 6 s
de encode, o playlist ainda listava os 4 primeiros pedaços (atrasado em relação ao encoder). Na
Roku isso tocaria como HLS comum, sem ganho sobre o perfil baixa, e exigiria servir `.m4s`,
init e master no tvsweb-streamer e no gateway. Fica registrado aqui, sem código.

**Relógio dos DVRs** (consultado em 2026-11-04 via `GET /ISAPI/System/time`, só leitura):
o único DVR do staging, DVR 74, estava **0,9 s adiantado** em relação ao servidor (que é
sincronizado por NTP), com `timeMode` **manual** (sem servidor NTP configurado). Está abaixo de
1 s, mas em modo manual ele deriva. Isso entra direto na medição com o relógio da TV: o OSD da
câmera vem do relógio do DVR.

#### Medir a latência na TV (app 1.2.0 ou mais novo)

1. Na aba TVs, confira o perfil da TV (Editar TV → Latência do vídeo) e espere a TV trocar de
   vídeo (até 1 min).
2. Na TV, **segure OK por 2 s**: aparece no canto inferior esquerdo o relógio da TV
   (`hora:min:seg.ms`, `roDateTime`, sincronizado por NTP pela própria Roku). Segurar de novo
   desliga. Toque curto em OK continua mostrando nome, loja, qualidade, latência e IP.
3. Fotografe a TV com o relógio e o OSD de data/hora de uma câmera visíveis na mesma foto (de
   preferência com a câmera mostrando os segundos). Tire umas 5 fotos em momentos diferentes.
4. Latência ≈ relógio da TV − relógio do OSD da câmera. Corrija pelo erro do relógio do DVR:
   com o DVR **adiantado** 0,9 s, some 0,9 s ao resultado.
5. Precisão: o OSD da câmera só mostra segundos inteiros (trunca), então cada foto erra até
   1 s **para mais**: a latência real fica entre (diferença − 1 s) e a diferença. Com várias
   fotos, a **menor** diferença é a que mais se aproxima da latência real (foto tirada logo
   depois de o segundo do OSD virar). O relógio da TV é redesenhado a cada ~33 ms, o que soma
   no máximo uns 50 ms.

#### Tempos dos ciclos de verificação

Valores fixos no código. Os do servidor estão em `streamer/sessions.py`, os do app
em `roku-app/source/config.brs` e `components/MainScene.*`.

**Servidor (tvsweb-streamer), por sessão de mosaico**

| Ciclo | Tempo | O que acontece |
| --- | --- | --- |
| Teste das câmeras ao iniciar | até **6 s** por tentativa, **2 tentativas**, todas em paralelo | Cada RTSP é testado com ffprobe antes de subir o ffmpeg. A que não responde vira "Câmera indisponível" (preto) |
| Câmera que cai no meio | **3 s** sem dados (`-timeout` do RTSP) | Só o quadro dela congela, com "Câmera sem sinal (imagem congelada)". As outras seguem ao vivo. O mosaico todo pausa ~7 s na detecção |
| Reteste das sem sinal | a cada **10 min** (`TV_MOSAICO_RECHECK_SECONDS`, padrão 600) | Vale para as indisponíveis no início e para as que caíram depois. Se alguma voltar, o mosaico reinicia com ela |
| Vigia de vídeo parado | **15 s** sem segmento novo | O ffmpeg travou inteiro: é reiniciado (com backoff) |
| Verificação de ociosidade e uso | a cada **5 s** | Encerra a sessão sem acesso ao playlist há mais de **60 s** e mede CPU/RAM do ffmpeg |
| Velocidade do ffmpeg (`speed`) | a cada **2 s** | Atualizada pelo próprio ffmpeg (`-stats_period 2`) e mostrada no card da aba TVs |
| Reinício se o ffmpeg cair | **2 s, 5 s, 10 s, 30 s** (depois a cada 30 s) | O backoff recomeça se a sessão tinha ficado mais de **60 s** no ar. A cada reinício, as câmeras são testadas de novo |
| Queda do encoder de hardware | nos primeiros **15 s** | A sessão passa para software (libx264). Só com `TV_STREAM_HWACCEL=auto` |
| Espera do 1º segmento | até **20 s** | O `/me/stream` responde quando o vídeo já tem o 1º segmento (no benchmark: 6 a 7 s em sub) |
| Segmentos HLS | **normal:** 1 s, janela de 6. **baixa:** 0,5 s, janela de 4 | O playlist muda a cada segmento |
| Bitrate real | a cada **5 s** | Bytes dos segmentos do playlist / soma dos `EXTINF` (aba Transmissões) |

**App da TV**

| Ciclo | Tempo | O que acontece |
| --- | --- | --- |
| Heartbeat | a cada **60 s** | Envia IP, versão e estado. Se a configuração mudou, recarrega e troca o vídeo |
| Vigia do player | a cada **1 s** | Buffering há mais de **15 s** reconecta. Atrás do ao vivo mais que **3 s** (baixa) ou **6 s** (normal) faz seek para a borda, com 10 s de carência entre um pulo e outro |
| Fallback de latência | janela de **2 min** | Mais de **3** travadas no perfil baixa: passa a pedir o normal até a próxima configuração |
| Relógio de medição | segurar OK **2 s**, atualiza a cada **33 ms** | Liga/desliga o relógio da TV no canto da tela |
| Reconexão do vídeo | **3 s, 10 s, 30 s** (depois a cada 30 s) | Em erro, "finished", buffering longo ou `503`. Volta ao começo quando o vídeo toca |
| Sem conexão (config/heartbeat/pareamento) | a cada **10 s** | Faixa "Sem conexão com o servidor" até responder |
| Consulta do pareamento | a cada **3 s** | Até o código ser digitado no painel (o código vale **10 min**) |
| Timeout de cada requisição HTTP | **10 s** | |
| Overlay do botão OK | **5 s** | |

**Painel do TV'sWEB**

| Ciclo | Tempo | O que acontece |
| --- | --- | --- |
| Lista de TVs / aba Transmissões | a cada **1,5 min** | Só com a aba aberta. "Online" = contato há menos de **2 min** |
| Catálogo de DVRs (do DVRweb) | a cada **5 min** (`DVR_CATALOGO_SEGUNDOS`) | Tarefa em background da API. Se o DVRweb cair, fica o último catálogo |
| Limpeza dos pareamentos vencidos | a cada **5 min** | Tarefa em background da API |

**Teste de queda de câmera** (2026-11-03). Um proxy RTSP colocado na frente do canal 5 foi
travado no meio da sessão (a conexão fica aberta, mas sem dados, como uma câmera que cai):

| Momento | Câmeras no ar (1 a 4) | O que se viu |
| --- | --- | --- |
| Antes da queda | sim, sim, sim, sim | 4 quadros ao vivo |
| Durante a queda | sim, sim, **não**, sim | Só o canal 5 congelou, com o aviso. As outras seguiram ao vivo, sem reiniciar o ffmpeg. Log: `[in#2/rtsp] Error during demuxing: Connection timed out` |
| Detecção | — | O mosaico inteiro ficou **6,7 s** sem segmento novo (eram 10,7 s com timeout de 5 s, por isso ficou 3 s) |
| Câmera de volta | sim, sim, sim, sim | Voltou no reteste seguinte (no teste, com o reteste em 30 s) e o aviso sumiu |

**Benchmark** (`tools/bench_mosaico.sh`, 2026-11-03, 60 s por fase, DVR DVR 74, VAAPI). O
servidor é um Celeron J1800 (2 núcleos), compartilhado com a produção. Câmeras: main 1920x1080 a
25 fps, sub 352x240.

| Fase | CPU ffmpeg média | RAM | speed mín / média | 1º segmento | CPU do servidor |
| --- | --- | --- | --- | --- | --- |
| 1x main | 26% | 166 MB | 0,12x / 0,53x | 20,4 s | 40% |
| 1x sub | 38% | 115 MB | 0,99x / 1,00x | 6,0 s | 45% |
| 2x sub | 84% | 240 MB | 0,98x / 1,00x | 7,0 s | 71% |

(CPU do ffmpeg: 100% = 1 núcleo.) O **main não acompanha o tempo real**: a GPU não decodifica 4
streams 1080p25 a tempo, e por software é pior ainda. Por isso o staging fica em `sub`. Duas
sessões sub levam o servidor a ~71% de CPU, contando todo o resto. Uma terceira deixaria a
produção sem folga. Com 2500k, o uso de CPU é o mesmo de 4000k (o encode é na GPU) e o tráfego
até a loja cai ~40%. Para usar o main, este servidor não serve: precisa de uma máquina com GPU
mais nova, ou de menos câmeras por mosaico.

**Teste do main-stream com o servidor livre** (2026-11-03, 17:01–17:16). A produção e o Parque
de teste foram parados, e o tvsweb-streamer usou os 2 núcleos inteiros. As câmeras eram as do
mosaico da TV "Sala T.I": canais 8, 11, 13 e 12, em 1080p a 30, 30, 25 e 6 fps (91 quadros
1080p por segundo para decodificar).

| Decode do main | Velocidade média | CPU ffmpeg |
| --- | --- | --- |
| 4 câmeras na GPU | 0,70x | 38% |
| **2 na GPU + 2 na CPU** | **0,80x** (0,90x com segmento de 0,5 s, na TV real) | 81% a 107% |
| 4 câmeras na CPU | 0,65x | 105% |

Nenhuma divisão chega a 1,0x. O gargalo é decodificar 4 câmeras 1080p a 25–30 fps neste
servidor. Em main, a imagem é mais nítida, mas o vídeo vai atrasando aos poucos. Para o main
acompanhar o tempo real aqui, o caminho é baixar no DVR o FPS do main dessas câmeras para 12–15
(a TV usa 15). Isso também muda as gravações. A outra saída é uma máquina com GPU mais nova.

**Benchmark dos perfis de latência** (`tools/bench_mosaico.sh`, 2026-11-04 madrugada, 60 s por
fase, DVR DVR 74, VAAPI, 15 fps, 2500k pedidos). As fases de 2 sessões e o main foram
repetidos com o servidor sem outra carga minha. Na primeira rodada, o "2x sub normal" deu
0,52x de mínimo com 87% de CPU no servidor, e era interferência de outros testes rodando ao
mesmo tempo.

| Fase | Perfil | CPU ffmpeg média | RAM | speed mín / média | Bitrate real por sessão | 1º segmento | CPU do servidor |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1x sub | normal | 36% | 113 MB | 0,99x / 1,00x | 2,66 Mb/s | 4,5 s | 38% |
| 1x sub | baixa | 36% | 117 MB | 0,99x / 1,00x | 2,58 Mb/s | 4,5 s | 48% |
| 2x sub | normal | 83% | 241 MB | 0,99x / 1,00x | 2,61 Mb/s | 6,1 s | 63% |
| 2x sub | baixa | 81% | 243 MB | 0,99x / 1,00x | 2,58 Mb/s | 5,2 s | 63% |
| 1x main | baixa | 68% (pico 127%) | 422 MB | 0,21x / 0,58x | 2,58 Mb/s | 20,1 s* | 53% |

\* 20 s é o limite de espera do `/me/stream`: o main não tinha segmento pronto até lá. Na
primeira rodada o main baixa deu 0,73x de média.

O perfil baixa **não custa CPU a mais** neste servidor: o encode é na GPU, e o GOP de 0,5 s só
muda o padrão de keyframes. O bitrate real fica perto dos 2500k pedidos nos dois (o baixa,
~2–3% abaixo). O main continua inviável aqui, em qualquer perfil.

**Sub ou main por TV:** a escolha fica em **Editar TV → Stream das câmeras**. Mudar o campo
soma 1 em `config_version`, e a TV troca de vídeo sozinha no próximo heartbeat (até 1 min).

## MediaWeb

Imagens e vídeos em tela cheia nas TVs, **um item por vez**, na ordem definida no painel (aba
**MediaWeb**, uma linha por TV). Hoje só Administrador e Diretor alteram (a mesma regra das TVs);
o acesso por setor (RH, Marketing, Comercial) fica para a etapa seguinte.

### Status de cada TV (bolinha na linha)

| Status | Quando |
| --- | --- |
| **Offline** (cinza) | sem heartbeat há mais de 2 min |
| **Desatualizada** (amarelo) | o servidor tem `playlist_version` mais nova que a última que a TV confirmou no heartbeat. Mostra "enviando…" e as versões |
| **Atualizada** (verde) | a TV confirmou a `playlist_version` atual |

Na mesma linha: **Forçar atualização** (sobe a `playlist_version`; a TV baixa no próximo
heartbeat, até 1 min, e renditions com erro voltam para a fila), o lápis **Editar**, o progresso
da conversão ("Convertendo 1/2 (40%)"), erros por arquivo, o que está "tocando agora" e as
miniaturas na ordem de reprodução. A lista se atualiza a cada 15 s.

### Editar (modal)

- **Orientação da TV:** Horizontal, Horizontal invertida (180°), Vertical (90°: TV girada 90° no
  sentido horário), Vertical invertida (270°). Se a imagem aparecer de cabeça para baixo numa TV
  em pé, use a outra opção vertical. Fica em `tvs.orientacao`.
- **Importar arquivos:** jpg, png, webp, mp4, mov, até `MEDIAWEB_MAX_UPLOAD_MB` (500 MB) cada,
  com barra de progresso, um por vez. O servidor confere o conteúdo (ffprobe + decodificação da
  miniatura): arquivo com extensão de imagem mas conteúdo qualquer é recusado. O mesmo arquivo
  enviado duas vezes vira uma só mídia (nome = sha256 do conteúdo).
- **Lista:** arrastar para reordenar, excluir, tempo na tela por imagem (padrão 10 s; vídeo toca
  até o fim), formato por item (**Ajustar**: inteiro, com a sobra preenchida pela própria mídia
  desfocada; **Preencher**: ocupa a tela cortando as bordas) e áudio por vídeo (**Silenciado**,
  padrão, gera a versão sem trilha; **Com som**).
- **Formato padrão** da TV e, se ela está no mosaico, a opção de passar para a MediaWeb.
- **Salvar** sobe `config_version` e `playlist_version` e põe as conversões na fila.

### Conversão (renditions)

Feita **uma vez**, no servidor, nunca na exibição: por (arquivo, resolução da tela que a TV
informa no heartbeat, orientação, formato, áudio). Uma rendition pronta é reaproveitada por
qualquer TV com a mesma combinação.

- **Imagem:** no tamanho da tela, já girada, Ajustar/Preencher; JPG (PNG se tiver transparência).
- **Vídeo:** H.264 High em MP4 com `faststart`, já girado (`transpose`) e ajustado, até 1080p
  (`MEDIAWEB_MAX_ALTURA`) e **nunca maior que o original** (a Roku amplia na tela), áudio AAC ou
  sem trilha, até 30 fps. Encode em VAAPI quando a GPU responde (`MEDIAWEB_HWACCEL=auto`), com
  volta automática para libx264.
- **Fila:** em background na API, um item por vez, `nice -n 19`, progresso na linha da TV.
  Rendition que estava "processando" quando a API caiu volta para a fila na subida.
- **Arquivos** (`/data/tvsweb/midia`): `originais/<sha>.<ext>`, `thumbs/<sha>.jpg` e as renditions
  `<sha>.<jpg|png|mp4>` (nome = sha256 do próprio arquivo final). Aviso no painel quando o disco
  passa de `MEDIAWEB_DISCO_ALERTA_PCT` (80%).

**Medido neste servidor (2026-11-04, VAAPI):** vídeo de teste de 30 s em 1080p30 com som
(30 MB): **87 s** para converter em horizontal/Ajustar com som, **95 s** em vertical/Preencher
sem som (cerca de 0,3x o tempo real; o gargalo é decodificar e filtrar o 1080p na CPU). Imagem
1600x1200: 0,6–0,7 s. Disco do teste: original 30 MB + cada versão do vídeo ~22 MB + imagens
~20–40 KB (73 MB no total). Um vídeo de 1 min leva uns 3 min para ficar pronto, e cada
orientação/tela diferente é uma conversão a mais.

### O que a TV recebe (app 1.4.0)

- `GET /me/config` em modo `mediaweb`: `{modo, playlist_version, orientacao, pronta,
  itens: [{id, tipo, url, sha256, duracao_s, formato, com_audio}]}`. Só entram itens com a
  rendition pronta; `pronta: false` = ainda convertendo (a TV segue com o que tem e pergunta de
  novo a cada 15 s).
- `POST /me/heartbeat` agora manda `playlist_version` (o que está na tela), `tocando_agora` (id
  do item) e `resolucao` (da interface da Roku, ex. `1920x1080`). A resposta traz a
  `playlist_version` do servidor; diferente da que a TV tem = ela busca a config de novo.
- Arquivos em `/tv/api/v1/app/midia/<sha256>.<ext>`: sem login (o nome é o hash, imprevisível,
  sem listagem), só renditions prontas (o original não é servido), `Cache-Control: immutable`,
  `Range` para vídeo e `HEAD`.
- Modo `propaganda` (nome antigo) virou `mediaweb` no banco e ainda é aceito na entrada.

### Testar na TV "Sala T.I" (horizontal e vertical)

1. Instale o app 1.4.0: `cd roku-app && ./deploy.sh 192.168.20.133 SENHA_DEV`. Ela segue no
   mosaico, sem parear de novo.
2. No painel (`http://IP:8088/tv/`, aba **MediaWeb**), na linha da Sala T.I, clique no **lápis**.
3. Orientação **Horizontal**; importe 2 imagens e 1 vídeo curto; deixe um vídeo "Com som";
   marque **Exibir a MediaWeb nesta TV**; **Salvar**.
4. A linha mostra "Convertendo…". Quando terminar, em até 1 min a TV troca para a MediaWeb e a
   linha fica **Atualizada** (verde), com "tocando agora". Confira: fade entre imagens, vídeo até
   o fim, ordem certa.
5. Gire a TV fisicamente 90° no sentido horário, abra o lápis, escolha **Vertical (90°)** e salve.
   Depois da conversão, a imagem deve aparecer de pé. Se ficar de cabeça para baixo, use
   **Vertical invertida (270°)**.
6. Tire o cabo de rede da TV: ela continua passando o que já tem (imagens do cache). Volte o cabo
   e use **Forçar atualização**: a linha passa por "enviando…" e volta a verde.
7. Para voltar ao mosaico: aba **TVs → Editar → Modo: Mosaico**.

## Quiosques (PCs em modo quiosque)

Aba **Quiosques** (teste desde 2026-11-05, **produção desde 2026-11-29**). Mesmo padrão das
TVs: o agente instalado no PC se pareia com um código de 6 caracteres, recebe um token fixo
uma única vez e passa a perguntar qual **Aplicação** deve manter aberta (a "carga").

- **Catálogo de Aplicações** (subaba *Aplicações*): nome, tipo `web` (o `alvo` é uma URL
  http/https, o agente abre o navegador em modo quiosque) ou `nativo` (o `alvo` é o comando ou
  pacote), `opcoes` em JSON livre (ex.: `{"flags": ["--kiosk"]}`, `{"args": [...]}`) e ícone
  (emoji ou URL de imagem). Salvar uma Aplicação em uso faz os quiosques que estão com ela
  recarregarem. Desativada, ela some da config deles (`aplicacao: null`) e não pode ser enviada.
  Uma Aplicação em uso não pode ser excluída (409).
- **Enviar carga:** um quiosque (botão na linha) ou vários (caixas de seleção → *Enviar carga
  aos selecionados*). Pela API também dá por loja inteira. Toda carga soma 1 em
  `config_version`, mesmo repetindo a mesma Aplicação (serve para "reabrir").
- **Status (bolinha):** *Offline* = sem heartbeat há mais de 2 min; *Erro* = o agente mandou
  `estado` começando com `erro` (o texto aparece embaixo); *Sem carga* = online sem Aplicação;
  *Rodando* = online com Aplicação. Antes disso: *Token revogado* e *Inativo*, como nas TVs.
- Escrita só para Administrador/Diretor (`require_kiosk_manager`, mesmos níveis das TVs).
  A lista atualiza a cada 15 s.

### Endpoints do agente (`/api/v1/kiosk`; pelo gateway: `/tv/api/v1/kiosk/...`, sem login)

| Método e rota | Corpo / cabeçalho | Resposta |
| --- | --- | --- |
| `POST /pair/start` | `{device_id, hostname, so_versao, hw_resumo}` | `201 {pair_id, codigo, expira_em}` (10 min) |
| `GET /pair/status?pair_id=` | — | `{status: aguardando\|pareado\|expirado, token}`; o token vem **só na 1ª leitura** depois do claim |
| `GET /me/config` | `X-Kiosk-Token` | `{quiosque_id, nome, config_version, aplicacao: null \| {tipo, alvo, opcoes}}` |
| `POST /me/heartbeat` | `X-Kiosk-Token`; `{ip_local, versao_agente, app_rodando, estado}` (todos opcionais) | `{config_version}`: mudou → o agente pede `/me/config` de novo |
| `GET /me/mosaico` | `X-Kiosk-Token` | `{layout: 1x1\|2x2\|3x3, qualidade: main\|sub, config_version, tiles: [{posicao, dvr_nome, canal, rtsp, erro}]}`; `409` se a carga do quiosque não é o mosaico. `rtsp` nulo = câmera indisponível agora (com `erro`) |

Token inválido, revogado ou quiosque inativo → `401` (o agente volta para o pareamento). O
token de quiosque não vale nas rotas da TV, nem o da TV nas de quiosque. Só o sha256 do token
fica em `quiosques.token_hash`; o token puro fica cifrado (Fernet) em
`quiosque_pareamentos.token_temporario` até a 1ª leitura do status, e pedidos vencidos são
apagados pela mesma limpeza dos pareamentos de TV.

### Endpoints de administração (`/api/v1/quiosques`, login central)

| Rota | O que faz |
| --- | --- |
| `GET /`, `GET /{id}` | lista / um quiosque (com `status`, `online`, `token_ativo`, `aplicacao_nome`) |
| `POST /claim` `{codigo, nome, loja}` | pareia um quiosque novo (`201`) |
| `POST /claim` `{codigo, quiosque_id}` | **re-pareamento**: mantém nome, loja e carga, troca o token e os dados do PC (`200`) |
| `PUT /{id}` `{nome, loja, aplicacao_id, ativo}` | edição; `aplicacao_id: null` enviado = tirar a carga; campo ausente = não mexe |
| `DELETE /{id}` | exclui (o agente perde o acesso) |
| `POST /{id}/revogar-token` | o agente volta para o pareamento |
| `POST /{id}/carga` `{aplicacao_id \| null}` | define a carga e sobe `config_version` |
| `POST /carga` `{aplicacao_id, quiosque_ids: [...]}` ou `{aplicacao_id, loja}` | carga em lote (lista **ou** loja inteira) |
| `GET/POST /aplicacoes`, `PUT/DELETE /aplicacoes/{id}` | catálogo |
| `PUT /{id}/mosaico` `{layout, qualidade, tiles: [{posicao, dvr_id, canal}]}` | mosaico de câmeras do quiosque (troca tudo, sobe `config_version`; posição de 0 a lado²−1; DVR precisa estar no catálogo) |

Tabelas: `aplicacoes`, `quiosques` (+ `mosaico_layout`, `mosaico_qualidade`),
`quiosque_pareamentos`, `quiosque_mosaico_tiles` (criadas/alteradas no startup).

### Mosaico de câmeras no quiosque (visualizador nativo; produção desde 2026-11-29)

O "video wall" do iVMS no quiosque Linux: grade de câmeras ao vivo em tela cheia, definida
no painel (**Quiosques → Mosaico**: grade 1x1/2x2/3x3, qualidade main/sub e Loja → DVR →
Canal por posição, o mesmo editor das TVs). O PC toca o RTSP **direto do DVR** (sem o
tv-streamer, sem recodificar). Código e limite de câmeras por PC:
[`kiosk-mosaic/README.md`](../kiosk-mosaic/README.md).

- A Aplicação **"Mosaico de câmeras (ao vivo)"** (`nativo`, `/usr/local/bin/inovatech-mosaico`,
  `{"mosaico": true, "recarga_propria": true}`) entra sozinha no catálogo (migração do startup).
  Para usar: envie essa carga ao quiosque e monte o mosaico dele.
- `GET /kiosk/me/mosaico` busca as URLs no DVRweb na hora (`/internal/v1/dvrs/{id}/rtsp`,
  cache de 10 s em memória) e só responde ao quiosque cuja carga atual é o mosaico.
  Main = canal×100+1, sub = canal×100+2. Nada de URL no banco nem no log.
- Mesma proteção das outras rotas do agente no gateway: sem login, `X-Auth-Role`/`Cookie`
  apagados, regex exata, só GET/POST.
- **Usuário do DVR na URL:** com o mosaico do DVRweb v2 (abaixo) a URL usa o perfil **só de
  visualização ao vivo** cadastrado no v2 para cada DVR. Falta criar esse usuário nos DVRs:
  enquanto o campo estiver vazio no v2, vale o usuário de monitoramento.

```bash
# conferir pelo gateway (não imprime a senha)
curl -s $GW/kiosk/me/mosaico -H "X-Kiosk-Token: $TOKEN" | sed -E 's#//[^/"]*@#//***:***@#g'
```

### Mosaico do DVRweb v2 (telas de inibição, 2026-11-29)

Em vez de montar a grade no TV'sWEB, o quiosque pode mostrar um **mosaico criado no DVRweb
v2** (até 4 câmeras, main stream). No painel: **Quiosques → Mosaico** (do quiosque) → campo **Mosaico do DVRweb v2**
(lista vinda de `GET /quiosques/dvrweb2/mosaicos`; salvar = `PUT /quiosques/{id}/mosaico-dvrweb2`
`{mosaico_id}` ou `null` para voltar ao mosaico próprio). A carga continua sendo a Aplicação
"Mosaico de câmeras (ao vivo)".

- `GET /kiosk/me/mosaico` passa a vir do v2 (`/internal/v1/mosaicos/{id}`), com as URLs RTSP
  do perfil de visualização e o `camera_id`/`camera_nome` de cada posição.
- **Editar o mosaico no DVRweb recarrega as telas:** o `config_version` do quiosque passa a
  ser `config_version × 1000 + versão do mosaico no v2`.
- **Queda de câmera na tela:** câmera sem imagem (ou presa em "Conectando…") por mais de
  60 s → o player manda `POST /kiosk/me/stream-evento` `{camera_id, evento: "caiu"|"voltou",
  detalhe}`; o TV'sWEB repassa ao v2 (`/internal/v1/stream-eventos`), que abre/fecha o
  incidente `stream_caido_tela`.
- `.env`: `DVRWEB2_INTERNAL_URL` (produção `http://dvrweb_api:8000`, teste
  `http://dvrweb2_api:8000`) e `DVRWEB2_INTERNAL_TOKEN` (= `internal_api_token` dos segredos
  do v2). Sem as duas, a opção some e tudo segue com o mosaico próprio.

### Simular um quiosque com curl (staging)

```bash
GW=http://127.0.0.1:8088/tv/api/v1     # pelo gateway, como o agente faria
API=http://127.0.0.1:59010/api/v1      # API local, só para fazer o papel do painel no claim
J='Content-Type: application/json'

# 1) o agente abre o pareamento e mostra o código
curl -s -X POST $GW/kiosk/pair/start -H "$J" \
  -d '{"device_id":"pc-teste","hostname":"CAIXA-01","so_versao":"Windows 11","hw_resumo":"i3-6100 · 8 GB"}'
# -> {"pair_id":"...","codigo":"RNMF2X",...}

# 2) alguém digita o código no painel (+ Parear quiosque). Sem navegador:
curl -s -X POST $API/quiosques/claim -H "$J" -H 'X-Auth-Role: administrador' \
  -d '{"codigo":"RNMF2X","nome":"Consulta de preços","loja":"001"}'

# 3) o agente pega o token (só na 1ª vez)
curl -s "$GW/kiosk/pair/status?pair_id=<pair_id>"
TOKEN=<token>

# 4) config e heartbeat
curl -s $GW/kiosk/me/config -H "X-Kiosk-Token: $TOKEN"
curl -s -X POST $GW/kiosk/me/heartbeat -H "X-Kiosk-Token: $TOKEN" -H "$J" \
  -d '{"ip_local":"192.168.10.50","versao_agente":"0.1.0","app_rodando":"chromium --kiosk","estado":"ok"}'
```

O `X-Auth-Role` só funciona direto na API local (127.0.0.1): pelo gateway ele é apagado e
`/tv/api/v1/quiosques/*` exige a sessão do login central (o `deploy.sh` testa um claim com
`X-Auth-Role` forjado e espera `401`).

**Agente do PC:** [`kiosk-agent/`](../kiosk-agent/README.md) (Linux, Python só com a biblioteca
padrão), já instalado na imagem **Inova Tech OS** ([`inovatech-SO/`](../../inovatech-SO/README.md)):
pareia, guarda o token, heartbeat a cada 30 s, recarrega a config quando `config_version`
muda, reabre a aplicação que cai (3/10/30 s) e manda `estado: "erro: <motivo>"` quando não
consegue mantê-la aberta. Aplicação nativa recebe `INOVATECH_SERVIDOR`/`INOVATECH_TOKEN` no
ambiente e loga no journald do agente (1.1.0). **Agente 1.2.0 (2026-11-29):** na tela de
pareamento (ou de "Sem conexão") o técnico tecla **F2** e digita o endereço do servidor, sem
refazer a ISO; só sem pareamento. Endereços: teste `http://192.168.10.5:8088/tv`, produção
`http://192.168.10.5/tv` (padrão da ISO: teste).

## Pendências


- **MediaWeb:** acesso por setor (RH, Marketing, Comercial), biblioteca compartilhada com
  busca, campanhas com validade e limpeza de arquivos que nenhuma TV usa ainda não existem. Hoje
  um arquivo excluído da playlist continua no disco. O app 1.4.0 **ainda não rodou numa TV**.
- **Pareamento:** `/app/pair/start` não exige autenticação nem tem limite de chamadas. Os
  pedidos vencem em 10 min e são apagados pela própria API.
- **Rotas antigas** (`/dvr/api/v1/tv/...`): tirar do gateway quando todas as TVs estiverem no
  app TV'sWEB (a coluna "Versão do app" mostra quem falta).

## Visual INOVA-SO (teste, 04/12/2026)

`frontend/inova.css` (barra marinho, topo com linha em degradê, números em cartões) e `/_portal/inova-apps.css` do gateway. A logo do INOVA-SO é o botão de recolher, o perfil fica no rodapé e o Sair volta aos aplicativos. Detalhes no documento do INOVA-SO.
