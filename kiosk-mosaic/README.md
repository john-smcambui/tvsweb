# kiosk-mosaic: câmeras ao vivo no quiosque

Visualizador nativo do Inova Tech OS: uma grade de câmeras em tela cheia (1x1, 2x2 ou 3x3),
definida no painel do TV'sWEB (**Quiosques → Mosaico**). É o "video wall" do iVMS, só a
parte de que o quiosque precisa: **sem** login local no DVR, playback ou PTZ, e **sem
nenhuma câmera configurada no PC**.

Diferente da TV Roku, o PC toca o RTSP **direto do DVR**: o servidor não recodifica nada
(o tv-streamer não entra) e a latência fica na casa de 1 s.

```
kiosk-mosaic/
├── inovatech_mosaic.py   o visualizador (Python 3, só biblioteca padrão + o binário mpv)
├── install.sh            instala em /opt/inovatech/kiosk-mosaic (--pacotes: mpv + VAAPI)
├── tests/                test_mosaico.py, test_avisos.py, test_pendurada.py: python3 -m unittest discover -s tests
└── README.md
```

## Como funciona

1. No painel, o quiosque recebe a carga **"Mosaico de câmeras (ao vivo)"** (Aplicação
   `nativo`, alvo `/usr/local/bin/inovatech-mosaico`, opções
   `{"mosaico": true, "recarga_propria": true}`; ela entra sozinha no catálogo).
2. O agente abre o programa e passa `INOVATECH_SERVIDOR` e `INOVATECH_TOKEN` **no ambiente**,
   nunca na linha de comando (que qualquer usuário vê no `ps`). Os logs vão para o journald do
   agente: `journalctl --user -u inovatech-kiosk-agent -f` (como `quiosque`).
3. O visualizador chama `GET /tv/api/v1/kiosk/me/mosaico` (header `X-Kiosk-Token`) e recebe
   `{layout, qualidade, config_version, tiles: [{posicao, dvr_nome, canal, rtsp, erro}]}`.
   As URLs RTSP são pedidas ao DVRweb na hora (cache de 10 s no servidor). O PC não guarda
   senha: a URL só fica na memória do processo.
4. Um **mpv por câmera**, sem borda, na sua posição da grade (regra `class="mpv"` no
   `openbox-rc.xml` da sessão do quiosque): `--rtsp-transport=tcp --profile=low-latency
   --hwdec=auto --no-osc --no-input-default-bindings --loop-file=inf --no-audio`. A URL vai
   pelo socket de controle do mpv (`loadfile`, pasta 0700 em `$XDG_RUNTIME_DIR`), nunca pelo
   argv. Main = canal×100+1, sub = canal×100+2 (montado pelo DVRweb).
5. **Câmera fora do ar:** tile preto com "Câmera indisponível" e nova tentativa a cada **15 s**.
   Se o DVR responder **401** (senha errada ou canal que não existe: o Hikvision responde 401
   nos dois casos), a próxima tentativa é só em **5 min**, para não acionar o bloqueio por login
   inválido do DVR. Imagem parada por 15 s com a câmera "tocando": reabre.
6. **mpv que morre:** reabre com espera de 3, 10 e 30 s (zera depois de 60 s estável).
7. **A cada 30 s** confere o `config_version` (`GET /kiosk/me/config`, leve). Mudou: busca o
   mosaico e remonta **só os tiles que mudaram**. Câmera trocada na mesma posição recarrega
   na mesma janela, e mudar a grade refaz tudo. Tile falhando há mais de 60 s: pede as URLs
   de novo (a senha do DVR pode ter mudado no DVRweb). O agente não reinicia o programa
   quando a versão muda (`recarga_propria`), só quando a carga troca.
8. **Encerramento:** o agente manda SIGTERM ao trocar de Aplicação; o visualizador fecha
   todos os mpv e sai.
9. Logs sempre com `rtsp://***:***@` no lugar de usuário e senha (inclusive o que o mpv/ffmpeg
   escreve no stderr).

## Instalar num PC já instalado (sem refazer a ISO)

```bash
sudo ./install.sh --pacotes      # mpv, intel-media-va-driver, i965-va-driver, mesa-va-drivers, vainfo
# e atualize o agente (1.1.0 passa servidor/token no ambiente) e a regra do Openbox:
cd ../kiosk-agent && sudo ./install.sh
```

A ISO do Inova Tech OS (`inovatech-SO/build-iso.sh`) já vem com tudo isso.

4. **Mosaico do DVRweb v2** (telas de inibição): o quiosque pode apontar para um mosaico
   criado no DVRweb v2 (até 4 câmeras, main). Mesma rota, mesmo formato, com `camera_id` e
   `camera_nome` em cada posição. Editar o mosaico lá muda o `config_version` e o player
   remonta só o que mudou.
5. **Aviso de queda (1.1.x):** posição sem imagem por mais de 60 s, inclusive a conexão presa
   em "Conectando…" sem erro (1.1.1), manda `POST /kiosk/me/stream-evento` (`caiu`, e
   `voltou` quando a imagem volta). No v2 isso abre o incidente `stream_caido_tela`.

Medido em 2026-11-28 numa VM (VirtualBox, pela OpenVPN): atraso de **menos de 1 s** em main,
contra os vários segundos do iVMS/Windows.

## Limite de câmeras por PC (medição)

**O que foi medido (2026-11-07):** só a decodificação (`--vo=null`), num **Core i5-9400** (o
servidor de testes; não é um PC fraco) com as câmeras do DVR "DVR 74" (sub = 352x240,
main = 1920x1080 / 960x480, H.264), 30 s por rodada:

| Qualidade | Decodificação | CPU por câmera (% de 1 núcleo do i5-9400) | Quadros perdidos |
|---|---|---|---|
| sub (352x240) | VAAPI | ~3% | 0 |
| sub (352x240) | software | ~3% | 0 |
| main (1080p) | VAAPI (cópia) | ~6–7% | 0 |
| main (1080p) | software | ~9–10% | 0 |

Ainda **não** medido num PC fraco de verdade. A tabela abaixo é uma **estimativa** feita
escalando pelo desempenho por núcleo (um N4020 tem uns 35–40% do desempenho por núcleo do
i5-9400, um J4125 uns 50%, um N100 uns 90%), somando a exibição (vo=gpu). Confirme no Elgin
com o `--bench` antes de usar como regra:

| Classe de PC | sub | main |
|---|---|---|
| Celeron N4020 / N4000 (2 núcleos, Intel UHD 600) | 3x3 (9) | 2x2 (4), com VAAPI ativo |
| Celeron J4125 / N5105 (4 núcleos) | 3x3 (9) | 2x2 (4); 3x3 main não |
| Intel N100 / Core i3 8ª+ | 3x3 (9) | 3x3 (9) se o DVR aguentar |
| Sem VAAPI (vídeo "llvmpipe", GPU não suportada) | 2x2 (4) | 1x1 (1) |

Regra prática: **sub** para 2x2 e 3x3; **main** só em 1x1, ou em 2x2 num PC de 4 núcleos com
VAAPI funcionando. O DVR também tem limite de conexões simultâneas por canal e de banda: cada
quiosque abre uma conexão por câmera.

### Medir no PC (Elgin)

No quiosque, `Ctrl+Alt+Shift+T` abre um terminal como `quiosque`:

```bash
vainfo | head -5                                   # VAAPI funcionando? (driver iHD ou i965)
systemctl --user stop inovatech-kiosk-agent        # para o mosaico que está na tela
inovatech-mosaico --bench 4 --segundos 60          # 4 câmeras do mosaico configurado no painel
systemctl --user start inovatech-kiosk-agent       # volta o quiosque
```

O `--bench` usa o mosaico configurado no painel (a carga precisa ser o mosaico) e imprime:
CPU dos mpv somados (`cpu_mpv_pct`, % do PC inteiro), CPU do PC (`cpu_pc_pct`), o
decodificador usado por câmera (`hwdec`: `vaapi` = hardware, `no` = software), resolução,
fps e quadros perdidos (`drop`). Rode em 2x2 com **sub** e depois com **main** (troque no
painel). Até ~70% de CPU do PC e `drop` parado = seguro; acima disso, use sub ou menos câmeras.

## Pendência de segurança

> Atualização 2026-11-29: o DVRweb v2 já tem, por DVR, um perfil **só de visualização ao vivo**
> e o mosaico do v2 usa esse perfil. Falta **criar o usuário nos DVRs** e cadastrá-lo no v2;
> enquanto o campo estiver vazio vale o usuário de monitoramento. HTTPS no gateway continua
> pendente. O texto abaixo é o registro original.

As URLs RTSP vêm do DVRweb **com o usuário e a senha do DVR**. O TV'sWEB só as entrega ao
quiosque cuja carga é o mosaico, por HTTP (a rede das lojas), e o PC as mantém só na memória.
Mesmo assim, quem tiver o token do quiosque consegue ler a senha. **Recomendado:** criar em
cada DVR um usuário só de visualização ao vivo (sem playback, configuração ou PTZ) para os
quiosques. Hoje o DVRweb guarda **um** usuário por DVR (o mesmo do monitoramento), então isso
pede um campo novo no DVRweb ("usuário RTSP de visualização"), devolvido pela API interna
`/internal/v1/dvrs/{id}/rtsp` no lugar do principal. Fica como pendência, junto com passar o
gateway a HTTPS.

## Segurança

Encontrou uma falha? Não abra issue pública: escreva para o autor pelo perfil do GitHub.
Nunca publique `.env`, a pasta de segredos nem dumps do banco.

## Licença

[GNU AGPL-3.0](LICENSE). Você pode usar, estudar, modificar e redistribuir; quem oferecer uma
versão modificada como serviço na rede precisa publicar o código dessa versão sob a mesma
licença.

Autor: John Lucky (Inova Tech). Projeto criado para a operação de uma rede de supermercados;
nomes de empresa, lojas, DVRs e endereços nesta versão pública são exemplos.
