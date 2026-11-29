# TV'sWEB

Plataforma das **TVs Roku** de uma rede de lojas: **mosaico de câmeras ao vivo** (DVRs do DVRweb) e
**MediaWeb**, imagens e vídeos em tela cheia, um por vez, montados no painel. Também gerencia
**Quiosques**: PCs em modo quiosque, pareados como as TVs, que mantêm aberta a Aplicação (web
ou programa) enviada pelo painel, inclusive um **mosaico de câmeras ao vivo** tocado direto
dos DVRs (ver [docs/OPERACAO.md](docs/OPERACAO.md#quiosques-pcs-em-modo-quiosque) e
[kiosk-mosaic/README.md](kiosk-mosaic/README.md)).

- Operação, deploy, `.env`, rotas e o mosaico: [docs/OPERACAO.md](docs/OPERACAO.md)
- Código e regras para mexer: [docs/DESENVOLVEDOR.md](docs/DESENVOLVEDOR.md)
- App Roku: [roku-app/README.md](roku-app/README.md)
- Guia rápido do RH/Marketing (MediaWeb): [docs/GUIA_MEDIAWEB.md](docs/GUIA_MEDIAWEB.md)

## Requisitos

- Docker com `docker compose`; GPU Intel (`/dev/dri`, VAAPI) recomendada para o mosaico e a
  conversão de vídeos (sem ela: `TV_STREAM_HWACCEL=none`).
- Um **PostgreSQL** já existente numa rede Docker (`DVRWEB_DOCKER_NETWORK`), com banco e
  usuário próprios para o TV'sWEB (o compose não sobe Postgres: foi feito para dividir o do
  DVRweb num servidor com pouca RAM).
- O **DVRweb** (repositório irmão) para o catálogo de DVRs/câmeras (API interna) e os mosaicos
  das telas de inibição.
- Um gateway que faça o login e publique só as rotas públicas do app e do agente (exemplo de
  regras em [docs/OPERACAO.md](docs/OPERACAO.md#gateway-rotas-do-app-sem-login)).

Peças que rodam fora do servidor:

- `roku-app/`: canal Roku (BrightScript), instalado em modo desenvolvedor.
- `kiosk-agent/` e `kiosk-mosaic/`: agente e player dos PCs em modo quiosque; vão prontos na
  imagem **Inova Tech OS**.

## Início rápido

```bash
cp .env.example .env && chmod 600 .env   # preencha (ver docs/OPERACAO.md)
docker compose build && docker compose up -d
```

## Segurança

Encontrou uma falha? Não abra issue pública: escreva para o autor pelo perfil do GitHub.
Nunca publique `.env`, a pasta de segredos nem dumps do banco.

## Licença

[GNU AGPL-3.0](LICENSE). Você pode usar, estudar, modificar e redistribuir; quem oferecer uma
versão modificada como serviço na rede precisa publicar o código dessa versão sob a mesma
licença.

Autor: John Lucky (Inova Tech). Projeto criado para a operação de uma rede de supermercados;
nomes de empresa, lojas, DVRs e endereços nesta versão pública são exemplos.
