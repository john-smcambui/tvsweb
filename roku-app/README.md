# TV'sWEB (app Roku)

App das TVs das lojas, em BrightScript + SceneGraph (versão 1.4.0). Ele se pareia com o
TV'sWEB e mostra o mosaico de câmeras ao vivo em tela cheia. A MediaWeb (carrossel de anúncios)
virá numa etapa futura. O fluxo do servidor está em [docs/OPERACAO.md](../docs/OPERACAO.md).

**Mudança do 1.2 para o 1.3 (TV'sWEB):** nome, ícones e splash novos, cor laranja, rotas
`/api/v1/app/...` (antes `/api/v1/tv/...`) e URL padrão `http://192.168.10.5:8088/tv`. Na
primeira abertura, se a URL salva terminar em `/dvr` (app antigo), ela vira `/tv` sozinha e o
token continua valendo: a TV não precisa parear de novo. O registry continua na seção `exemplo`
(nome antigo mantido de propósito, para não perder URL e token).

```
roku-app/
├── manifest              título, versão, FHD, ícones e splash
├── source/
│   ├── main.brs          ponto de entrada (só cria a tela)
│   └── config.brs        URL sugerida no primeiro uso, intervalos e timeout
├── components/
│   ├── MainScene.xml     layout (vídeo, pareamento, status, overlays)
│   ├── MainScene.brs     fluxo: URL -> pareamento -> mosaico + heartbeat
│   └── ApiTask.xml/.brs  chamadas HTTP (Task node, fora da render thread)
├── images/               ícones, splash e a seta da tela de pareamento
├── fonts/                Barlow Condensed (a fonte do painel; licença SIL OFL)
├── tools/gen_assets.py   gera as imagens de images/
├── build.sh              gera out/tvsweb.zip
└── deploy.sh             build + instalação na TV
```

## O que o app faz

1. **Primeiro uso:** pede a URL base do servidor. O valor sugerido vem de `source/config.brs`.
   Para o ambiente de teste, use `http://192.168.10.5:8088/tv`. A URL fica salva no
   registry da TV (seção `exemplo`).
2. **Pareamento:** mostra um código de 6 caracteres bem grande. No painel, vá em
   **aba TVs → + Parear TV** (TV nova) ou **Parear novamente** (TV já cadastrada) e digite o
   código. O app consulta o servidor a cada 3 s. Se o código vencer (10 min), ele gera outro
   sozinho. Quando o pareamento é feito, o token fica salvo no registry.
3. **Mosaico (modo `mosaico`):** o app pede `GET /api/v1/app/me/stream` e toca o HLS em tela cheia
   (Video node 1920x1080, `enableUI = false`, sem barra nem trickplay). O vídeo já vem montado
   do servidor: 4 câmeras em 2x2, cada uma com o rótulo "DVR – Canal N".
4. **MediaWeb (modo `mediaweb`; `propaganda` é o nome antigo, 1.4.0):** imagens e vídeos em tela
   cheia, um por vez. Imagem em `Poster` (já vem girada e no tamanho da tela; o app não gira
   nada), com **fade** de 0,6 s entre imagens; vídeo num `Video` próprio, sem controles, até o fim
   (a imagem anterior fica na tela até o vídeo começar: sem tela preta). As imagens são baixadas
   para `cachefs:` **antes** de entrar (`components/DownloadTask`); vídeo toca direto do servidor
   (HTTP com Range). Vídeo com erro ou que trava passa para o próximo e manda
   `estado: "erro_video:<id>"` no heartbeat. Playlist nova (`playlist_version` do heartbeat
   diferente da que está na tela) é baixada e só entra na **próxima troca de item**; aí o app
   manda a versão nova no heartbeat na hora (o painel fica verde). Sem servidor, o app segue com
   a última playlist guardada no registry (`mw_playlist`). O heartbeat leva também
   `tocando_agora` e `resolucao` (da interface da Roku).
5. **Mosaico vazio:** mostra a mensagem do servidor e espera o painel mudar a configuração.
6. **Heartbeat a cada 60 s.** Se a versão da configuração mudar (outro mosaico, modo ou
   qualidade), o app recarrega a configuração e pede o vídeo de novo. Se a sessão continuar a
   mesma, o vídeo não é interrompido.
7. **Recuperação sem ninguém tocar:** em erro do player, vídeo "finished", buffering acima de
   15 s ou `503` do servidor, aparece no canto a faixa "Reconectando câmeras..." e o app tenta
   de novo em 3 s, 10 s e 30 s (e depois a cada 30 s). Ao voltar a tocar, a faixa some e o
   backoff recomeça.
8. **Perfil de latência:** vem do painel (`perfil_latencia` em `/me/config`: `baixa` ou
   `normal`). No **baixa**, mais de **3 travadas em 2 min** (buffering depois de já ter tocado,
   ou erro do player) ligam o **fallback**. O app passa a pedir `/me/stream?perfil=normal`,
   manda `estado: "fallback_latencia"` no heartbeat na mesma hora, e o painel mostra um aviso
   nessa TV. O fallback dura até a próxima troca de configuração (versão nova = volta ao perfil
   do painel). Os limites ficam em `source/config.brs` (`RebufferMax`, `RebufferWindowSeconds`).
9. **Token revogado ou TV excluída/desativada (401):** o app apaga o token e volta para o pareamento.
10. **Sem rede ou servidor fora do ar** (configuração/heartbeat): a faixa vermelha "Sem conexão
   com o servidor, tentando novamente..." aparece, e o app tenta de novo a cada 10 s.

### Botões

| Botão | Onde | O que faz |
| --- | --- | --- |
| OK (toque curto) | vídeo | mostra por 5 s nome da TV, loja, qualidade e latência no ar, IP e versão |
| OK (segurar 2 s) | vídeo | liga/desliga o **relógio de medição** (canto inferior esquerdo) |
| \* | vídeo / propaganda | abre a tela de status (configuração, 4 posições, IP, último heartbeat) |
| \* | status ou pareamento | troca a URL do servidor |
| Back | status | volta ao vídeo |

### Latência: o que a Roku permite

Pela documentação oficial do Video node e dos metadados de conteúdo (developer.roku.com):

- **Ponto de partida:** se o app não define `PlayStart` nem `seek`, a Roku começa onde o
  playlist manda (`EXT-X-START`). O tvsweb-streamer escreve `#EXT-X-START:TIME-OFFSET=-2` no perfil
  normal (2 segmentos de 1 s) e `-1.5` no baixa (3 segmentos de 0,5 s). `PlayStart` negativo (Roku OS 8+) é a outra alavanca
  documentada, mas a documentação não define a referência dele, então não foi usado.
- **`Live = true`** no ContentNode só muda a interface (mostra "Live"). Não muda o buffer nem o
  ponto de partida.
- **Buffer inicial:** **não é configurável.** Não existe campo documentado de tamanho ou de
  buffer mínimo. Só existem `control = "prebuffer"` e o status em `bufferingStatus`.
- **Voltar ao ao vivo:** não existe comando "ir para o ao vivo". O app compara `position` com
  `duration` (a janela do HLS) a cada segundo. Se ficar atrás mais que 6 s (normal) ou 3 s
  (baixa), faz `seek = duration - 2` (normal) ou `duration - 1.5` (baixa), com 10 s de carência
  entre um pulo e outro. O buffering que o pulo provoca não conta como travada no fallback. A documentação não detalha o significado de `position`/`duration` em
  stream ao vivo, então essa correção é **de melhor esforço** e precisa ser conferida na TV pelo
  log (`s atrás do ao vivo`).
- **LL-HLS (HLS de baixa latência):** a Roku não documenta suporte, e o ffmpeg do servidor não
  gera o LL-HLS da Apple (testado em 2026-11-04, ver docs/OPERACAO.md). O servidor usa HLS
  comum, com segmentos de 0,5 s (baixa) ou 1 s (normal).
- **Latência esperada:** baixa ~2 a 4 s, normal ~3 a 6 s (`EXT-X-START` + o buffer interno da
  Roku + captura e encode). **Ainda não foi medida numa TV.** Use o relógio de medição abaixo.

### Relógio de medição (latência de ponta a ponta)

Segure **OK por 2 s** com o vídeo na tela. Aparece um relógio grande com
`hora:min:seg.milissegundo` do relógio da TV (`roDateTime`, que a Roku acerta por NTP),
redesenhado a cada ~33 ms. Numa foto da TV, compare esse relógio com o OSD de data/hora de uma
câmera: **latência ≈ relógio da TV − relógio da câmera** (corrigindo pelo erro do relógio do
DVR). O passo a passo está em [docs/OPERACAO.md](../docs/OPERACAO.md), seção "Medir a latência na TV".

## Ativar o modo desenvolvedor na TV (uma vez por TV)

1. No controle remoto, aperte em sequência: **Home 3x, Cima 2x, Direita, Esquerda, Direita,
   Esquerda, Direita**.
2. Na tela que abrir, anote o IP mostrado, aceite os termos e defina uma **senha** (o usuário é
   sempre `rokudev`). A TV reinicia.
3. A TV precisa estar na mesma rede do computador que faz a instalação.

## Instalar

**Pelo script** (Linux/macOS, precisa de `curl` e `python3`):

```bash
cd roku-app
./deploy.sh IP_DA_TV SENHA
```

Ele roda o `build.sh` e envia `out/tvsweb.zip` para a TV. No final, mostra
"Install Success" ou a mensagem de erro da TV. Só o build: `./build.sh`.

**Pelo navegador:** abra `http://IP_DA_TV`, entre com `rokudev` e a senha, clique em
**Upload**, escolha `out/tvsweb.zip` e depois **Install with zip**.

O app aparece na tela inicial como **TV'sWEB**. Instalar de novo substitui a versão anterior
(inclusive o antigo "Exemplo TV": é o mesmo canal de desenvolvedor).
O registry (URL e token) é mantido.

## Ver os logs

```bash
telnet IP_DA_TV 8085
```

Cada etapa imprime uma linha começando com `[tvsweb]`: URL, código gerado, pareamento,
cada requisição HTTP com o código de resposta, heartbeat, recarga de configuração, 401 e
novas tentativas. Erros de compilação também aparecem aí.

## Trocar a URL do servidor

Com o app aberto, aperte o botão **\*** (options) do controle, em qualquer tela. Edite a URL e
escolha **Salvar**. O app recomeça com a URL nova. Um token de outro servidor recebe 401, e o
app volta sozinho para o pareamento.

## Notas

- **Rede:** a TV precisa alcançar o gateway. No ambiente de teste, é a porta 8088 do servidor,
  liberada para a rede local pela regra do `gateway/ufw-lojas.sh`. As rotas da TV
  (`/tv/api/v1/app/...`) não passam pelo login central; o painel do TV'sWEB exige login.
- **Roku OS 10 ou mais novo:** o diálogo de URL usa `StandardKeyboardDialog`.
- **Proteção de tela:** com o vídeo tocando, a Roku não liga a proteção de tela. Nas telas
  paradas (propaganda, mosaico vazio, status) ela pode entrar depois de alguns minutos.
- **Versão:** `major_version`/`minor_version`/`build_version` no `manifest`. O app manda essa
  versão no heartbeat, e ela aparece na coluna "Versão do app" da aba TVs.
- **Imagens:** depois de mudar `tools/gen_assets.py`, rode `python3 tools/gen_assets.py`
  (precisa de Pillow).
- **Validação:** o código passa no compilador BrighterScript sem erros nem avisos:
  `npx -p brighterscript bsc --rootDir . --files manifest "source/**/*" "components/**/*" "images/**/*" "fonts/**/*" --createPackage false`
  (apague depois a pasta `out/.roku-deploy-staging` que ele cria). A 1.1.0 roda na TV "Sala T.I"
  do staging. A **1.2.0** (perfis, fallback e relógio), a **1.3.0** (TV'sWEB) e a **1.4.0**
  (player MediaWeb) **ainda não foram instaladas numa TV**: o player só foi validado no
  BrighterScript e o lado do servidor foi testado simulando a TV.
- **Registry:** a playlist guardada fica no registry (limite da Roku: 16 KB por app). Cabe
  com folga uns 60 itens; playlists muito maiores deixam de ser guardadas para uso sem servidor.

## Segurança

Encontrou uma falha? Não abra issue pública: escreva para o autor pelo perfil do GitHub.
Nunca publique `.env`, a pasta de segredos nem dumps do banco.

## Licença

[GNU AGPL-3.0](LICENSE). Você pode usar, estudar, modificar e redistribuir; quem oferecer uma
versão modificada como serviço na rede precisa publicar o código dessa versão sob a mesma
licença.

Autor: John Lucky (Inova Tech). Projeto criado para a operação de uma rede de supermercados;
nomes de empresa, lojas, DVRs e endereços nesta versão pública são exemplos.
