#!/usr/bin/env python3
"""Visualizador de câmeras ao vivo do quiosque (Inova Tech OS + TV'sWEB, aba "Quiosques").

O "video wall" do iVMS, só a parte que o quiosque precisa: uma grade de câmeras em
tela cheia (1x1, 2x2, 3x3), definida no painel. Nada de login no DVR, playback ou PTZ,
e nenhuma câmera configurada no PC: tudo vem de GET /kiosk/me/mosaico.

  - O agente do quiosque abre este programa como Aplicação "nativo" e passa o servidor
    e o token em INOVATECH_SERVIDOR / INOVATECH_TOKEN (variáveis de ambiente, não
    argumentos: argumento aparece no `ps` de qualquer usuário). Sem elas, lê o
    /etc/inovatech/agent.conf e o arquivo do token, como o agente.
  - Um mpv por câmera, sem borda, na sua posição da grade (sessão Openbox), tocando o
    RTSP direto do DVR (TCP, perfil de baixa latência, VAAPI, sem áudio). A URL (com
    a senha do DVR) vai para o mpv pelo socket de controle dele, nunca pela linha de
    comando, e só fica na memória.
  - Câmera fora do ar: tile preto com "Câmera indisponível" e nova tentativa a cada
    15 s. mpv que morre: reabre com espera de 3, 10 e 30 s.
  - A cada 30 s confere o config_version (GET /kiosk/me/config): mudou -> busca o
    mosaico de novo e remonta só os tiles que mudaram, sem fechar o programa.
  - SIGTERM (o agente trocou de Aplicação): fecha todos os mpv e sai.
  - Logs em stderr (o agente repassa ao journald) sempre sem usuário/senha nas URLs.

Só biblioteca padrão + o binário mpv. `--bench N` mede CPU (ver README).
"""
from __future__ import annotations

import argparse
import configparser
import json
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

VERSAO = "1.1.1"
CONF_AGENTE = "/etc/inovatech/agent.conf"
CONFIG_S = 30            # conferir o config_version
RETRY_CAMERA_S = 15      # câmera indisponível: tentar de novo
RETRY_401_S = 300        # DVR recusou usuário/senha (ou canal inexistente, o Hikvision responde 401):
                         # tentar de 15 em 15 s dispara o bloqueio por login inválido do DVR
BACKOFF_MPV_S = (3, 10, 30)
ESTAVEL_S = 60           # mpv vivo esse tempo: zera o backoff
ALERTA_QUEDA_S = 60      # câmera fora esse tempo: avisa o DVRweb v2 (vira incidente)
TRAVADO_S = 15           # imagem parada esse tempo com a câmera "tocando": reabre
REBUSCAR_URL_S = 60      # tile falhando há esse tempo: pede as URLs de novo (senha trocada no DVRweb)
LAYOUTS = {"1x1": 1, "2x2": 2, "3x3": 3}
# nome/título das janelas. A regra do openbox-rc.xml casa pela classe "mpv": o mpv 0.37 da
# Ubuntu 24.04 ignora o --x11-name e só põe o título depois de mapear a janela.
WM_NOME = "inovatech-mosaico"

log = logging.getLogger("inovatech-mosaico")

# ----------------------------------------------------------------- redação de credenciais

_USERINFO_RE = re.compile(r"\b([a-z][a-z0-9+.-]*)://[^\s/'\"]*@", re.IGNORECASE)


def redact(texto: str, segredos: tuple = ()) -> str:
    """Tira usuário:senha de qualquer URL (rtsp/http) e os segredos conhecidos do texto.
    Guloso até o último "@" antes da barra: senha com "@" sem escapar também some."""
    texto = _USERINFO_RE.sub(lambda m: f"{m.group(1)}://***:***@", str(texto))
    for s in sorted({s for s in segredos if s}, key=len, reverse=True):
        texto = texto.replace(s, "***")
    return texto


def segredos_da_url(url: str) -> tuple:
    """Usuário e senha (crus e decodificados) de uma URL, para redigir também o que o
    mpv/ffmpeg repetir decodificado."""
    from urllib.parse import unquote, urlsplit
    try:
        p = urlsplit(url)
    except ValueError:
        return ()
    if "@" not in p.netloc:
        return ()
    userinfo = p.netloc.rsplit("@", 1)[0]
    user, _, senha = userinfo.partition(":")
    return tuple(x for x in {senha, unquote(senha), userinfo, unquote(userinfo)} if len(x) >= 3)


# ----------------------------------------------------------------- servidor


class NaoAutorizado(Exception):
    pass


class NaoEhMosaico(Exception):
    """409: a carga do quiosque mudou (o agente vai fechar este programa)."""


class Api:
    def __init__(self, servidor: str, token: str, timeout: float = 10.0):
        self.base = servidor.rstrip("/") + "/api/v1/kiosk"
        self.token = token
        self.timeout = timeout

    def _get(self, rota: str) -> dict:
        req = urllib.request.Request(self.base + rota, headers={"X-Kiosk-Token": self.token, "Accept": "application/json",
                                                               "User-Agent": f"inovatech-mosaico/{VERSAO}"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise NaoAutorizado() from None
            if exc.code == 409:
                raise NaoEhMosaico() from None
            raise OSError(f"servidor respondeu {exc.code}") from None

    def config_version(self) -> int:
        return int(self._get("/me/config")["config_version"])

    def mosaico(self) -> dict:
        return self._get("/me/mosaico")

    def stream_evento(self, camera_id: int, evento: str, detalhe: str = "") -> None:
        """Avisa o servidor que a câmera caiu/voltou (só mosaicos do DVRweb v2 têm camera_id).
        Roda numa thread: a rede lenta nunca segura o tile."""
        corpo = json.dumps({"camera_id": camera_id, "evento": evento, "detalhe": detalhe[:300] or None}).encode()

        def enviar() -> None:
            req = urllib.request.Request(self.base + "/me/stream-evento", data=corpo, method="POST", headers={
                "X-Kiosk-Token": self.token, "Content-Type": "application/json",
                "User-Agent": f"inovatech-mosaico/{VERSAO}"})
            try:
                with urllib.request.urlopen(req, timeout=self.timeout):
                    pass
                log.info("câmera %s: aviso '%s' enviado ao servidor", camera_id, evento)
            except (OSError, urllib.error.URLError) as exc:
                log.warning("câmera %s: não consegui enviar o aviso '%s': %s", camera_id, evento, exc)

        threading.Thread(target=enviar, name=f"evento-{camera_id}", daemon=True).start()


def credenciais(args) -> tuple[str, str]:
    """Servidor e token: argumento > ambiente (agente) > agent.conf + arquivo do token."""
    servidor = args.servidor or os.environ.get("INOVATECH_SERVIDOR", "")
    token = os.environ.get("INOVATECH_TOKEN", "")
    arquivo = os.environ.get("INOVATECH_TOKEN_ARQUIVO", "")
    if not servidor or not (token or arquivo):
        cp = configparser.ConfigParser()
        cp.read_string("[agente]\n" + (Path(args.conf).read_text(encoding="utf-8") if Path(args.conf).exists() else ""))
        sec = cp["agente"]
        servidor = servidor or sec.get("servidor", "").strip()
        arquivo = arquivo or sec.get("token_arquivo", "/etc/inovatech/token").strip()
    if not token and arquivo:
        try:
            token = Path(arquivo).read_text(encoding="utf-8").strip()
        except OSError:
            token = ""
    return servidor, token


# ----------------------------------------------------------------- tela e grade


def tamanho_tela() -> tuple[int, int]:
    forcado = os.environ.get("INOVATECH_TELA", "")
    if re.fullmatch(r"\d+x\d+", forcado):
        w, h = forcado.split("x")
        return int(w), int(h)
    for cmd, padrao in ((["xrandr", "--current"], r"current (\d+) x (\d+)"),
                        (["xdpyinfo"], r"dimensions:\s+(\d+)x(\d+)")):
        if shutil.which(cmd[0]):
            try:
                saida = subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
            except (OSError, subprocess.TimeoutExpired):
                continue
            m = re.search(padrao, saida)
            if m:
                return int(m.group(1)), int(m.group(2))
    return 1920, 1080


def geometria(posicao: int, lado: int, tela: tuple[int, int]) -> tuple[int, int, int, int]:
    """(x, y, largura, altura) da posição na grade; a última coluna/linha leva a sobra."""
    w, h = tela
    lin, col = divmod(posicao, lado)
    cw, ch = w // lado, h // lado
    x, y = col * cw, lin * ch
    return x, y, (w - x if col == lado - 1 else cw), (h - y if lin == lado - 1 else ch)


def comando_mpv(sock: str, geo: tuple[int, int, int, int], titulo: str, extra: list[str]) -> list[str]:
    x, y, w, h = geo
    return [
        "mpv",
        "--idle=yes", "--force-window=yes",              # janela preta mesmo sem câmera
        "--no-border", f"--geometry={w}x{h}+{x}+{y}", "--keepaspect-window=no", "--autofit-larger=100%x100%",
        f"--x11-name={WM_NOME}", f"--title={titulo}",
        "--profile=low-latency", "--rtsp-transport=tcp", "--hwdec=auto",
        "--network-timeout=8", "--loop-file=inf",
        "--no-audio", "--no-osc", "--no-input-default-bindings", "--input-vo-keyboard=no",
        "--no-input-cursor", "--cursor-autohide=always", "--osd-level=1", "--osd-font-size=36",
        "--osd-align-x=center", "--osd-align-y=center",
        "--osd-border-size=2",
        "--input-terminal=no", "--term-osd=no", "--msg-level=all=error",   # só erros no stderr (vai redigido para o log)
        f"--input-ipc-server={sock}",
        *extra,
    ]


# ----------------------------------------------------------------- um tile = um mpv


@dataclass
class TileCfg:
    posicao: int
    geo: tuple[int, int, int, int]
    nome: str
    url: Optional[str]           # None = câmera indisponível no servidor (DVR fora)
    erro: str = ""
    mensagem: str = ""           # tile "aviso" em tela cheia: só mostra este texto
    camera_id: Optional[int] = None   # mosaico do DVRweb v2: para avisar quedas


class Tile:
    """Um mpv numa posição da grade, controlado pelo socket JSON IPC dele. Uma thread
    por tile cuida de: abrir/reabrir o mpv (backoff), carregar a câmera, mostrar
    "Câmera indisponível" e tentar de novo a cada 15 s, e reabrir se a imagem travar."""

    def __init__(self, cfg: TileCfg, pasta: str, extra: list[str], api: Optional["Api"] = None):
        self.cfg = cfg
        self.api = api
        self.alertado = False        # já avisou o servidor que esta câmera caiu
        self.motivo_queda = ""
        self.conectando_desde: Optional[float] = None   # tentando abrir sem imagem desde (monotônico)
        self.sock = os.path.join(pasta, f"tile-{cfg.posicao}.sock")
        self.extra = extra
        self.proc: Optional[subprocess.Popen] = None
        self.conn: Optional[socket.socket] = None
        self.parar_ev = threading.Event()
        self.lock = threading.Lock()
        self.req_id = 0
        self.respostas: dict[int, dict] = {}
        self.tocando = False
        self.falha_desde: Optional[float] = None    # câmera indisponível desde (monotônico)
        self.proxima_tentativa = 0.0
        self.passo_backoff = 0
        self.ultimo_pos: Optional[float] = None
        self.ultimo_avanco = 0.0
        self.quedas = 0
        self.acesso_negado = False   # o DVR respondeu 401 nesta tentativa
        self.thread = threading.Thread(target=self._rodar, name=f"tile-{cfg.posicao}", daemon=True)

    # --- ciclo de vida
    def iniciar(self) -> None:
        self.thread.start()

    def parar(self) -> None:
        self.parar_ev.set()
        self._matar_mpv()
        self.thread.join(timeout=8)

    def trocar_url(self, url: Optional[str], nome: str, erro: str, camera_id: Optional[int] = None) -> None:
        """Mesmo tile, URL nova (senha trocada no DVRweb): recarrega sem fechar a janela."""
        if camera_id != self.cfg.camera_id:
            self.alertado = False
            self.conectando_desde = None    # outra câmera na posição: o aviso da antiga não vale para a nova
        self.cfg.url, self.cfg.nome, self.cfg.erro, self.cfg.camera_id = url, nome, erro, camera_id
        self.proxima_tentativa = 0.0
        self.tocando = False
        self.acesso_negado = False

    # --- mpv
    def _segredos(self) -> tuple:
        return segredos_da_url(self.cfg.url or "")

    def _abrir_mpv(self) -> bool:
        try:
            os.unlink(self.sock)
        except FileNotFoundError:
            pass
        cmd = comando_mpv(self.sock, self.cfg.geo, f"{WM_NOME}-{self.cfg.posicao}", self.extra)
        try:
            self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                         text=True, errors="replace")
        except OSError as exc:
            log.error("tile %d: não abriu o mpv: %s", self.cfg.posicao, exc.strerror or exc)
            return False
        threading.Thread(target=self._ler_stderr, args=(self.proc,), daemon=True).start()
        fim = time.monotonic() + 10
        while time.monotonic() < fim and self.proc.poll() is None and not self.parar_ev.is_set():
            try:
                c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                c.connect(self.sock)
                self.conn = c
                threading.Thread(target=self._ler_eventos, args=(c,), daemon=True).start()
                self._cmd("observe_property", 1, "core-idle")
                return True
            except OSError:
                c.close()
                time.sleep(0.2)
        log.error("tile %d: mpv não abriu o socket de controle", self.cfg.posicao)
        self._matar_mpv()
        return False

    def _matar_mpv(self) -> None:
        with self.lock:
            conn, self.conn = self.conn, None
            proc, self.proc = self.proc, None
        if proc and proc.poll() is None:   # o mpv primeiro: fechar o socket antes dá "Broken pipe" no log
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        if conn:
            try:
                conn.close()
            except OSError:
                pass
        try:
            os.unlink(self.sock)
        except OSError:
            pass

    def _ler_stderr(self, proc: subprocess.Popen) -> None:
        segredos = self._segredos()
        ultimas: dict[str, float] = {}
        for linha in proc.stderr:
            linha = redact(linha.strip(), segredos)
            if not linha:
                continue
            agora = time.monotonic()
            if "401" in linha and "nauthorized" in linha:
                if not self.acesso_negado:
                    log.warning("tile %d: %s: o DVR recusou o acesso (401: senha errada ou canal inexistente); "
                                "próxima tentativa em %d s para não bloquear o usuário no DVR", self.cfg.posicao, self.cfg.nome, RETRY_401_S)
                    self._cmd("show-text", f"Câmera indisponível\n{self.cfg.nome}\n(acesso negado pelo DVR)", 2**31 - 1)
                self.acesso_negado = True
                self.proxima_tentativa = max(self.proxima_tentativa, agora + RETRY_401_S)
            if agora - ultimas.get(linha, 0) > 60:    # a mesma mensagem no máximo 1x/min
                ultimas[linha] = agora
                log.warning("tile %d (mpv): %s", self.cfg.posicao, linha[:300])

    def _cmd(self, *args, esperar: bool = False, timeout: float = 3.0):
        with self.lock:
            if self.conn is None:
                return None
            self.req_id += 1
            rid = self.req_id
            try:
                self.conn.sendall((json.dumps({"command": list(args), "request_id": rid}) + "\n").encode())
            except OSError:
                return None
        if not esperar:
            return None
        fim = time.monotonic() + timeout
        while time.monotonic() < fim:
            if rid in self.respostas:
                return self.respostas.pop(rid)
            time.sleep(0.05)
        return None

    def _ler_eventos(self, conn: socket.socket) -> None:
        buf = b""
        while True:
            try:
                dados = conn.recv(65536)
            except OSError:
                return
            if not dados:
                return
            buf += dados
            while b"\n" in buf:
                linha, buf = buf.split(b"\n", 1)
                try:
                    msg = json.loads(linha)
                except ValueError:
                    continue
                if "request_id" in msg and "event" not in msg:
                    self.respostas[msg["request_id"]] = msg
                    if len(self.respostas) > 50:
                        self.respostas.clear()
                    continue
                self._evento(msg)

    def _evento(self, msg: dict) -> None:
        ev = msg.get("event")
        if ev == "end-file" and msg.get("reason") == "error":
            self._indisponivel(redact(msg.get("file_error", "erro ao abrir"), self._segredos()))
        elif ev == "playback-restart":
            self.acesso_negado = False
            if not self.tocando:
                log.info("tile %d: %s ao vivo", self.cfg.posicao, self.cfg.nome)
            self.tocando, self.falha_desde, self.conectando_desde = True, None, None
            self.ultimo_avanco = time.monotonic()
            if self.alertado and self.api and self.cfg.camera_id:
                self.api.stream_evento(self.cfg.camera_id, "reconectou")
            self.alertado = False
            self._cmd("show-text", self.cfg.nome, 3000)
        elif ev == "idle" and self.tocando:
            self._indisponivel("a transmissão terminou")

    def _indisponivel(self, motivo: str) -> None:
        if self.cfg.mensagem:   # tela de aviso: só o texto, sem tentar câmera nenhuma
            self.proxima_tentativa = float("inf")
            self._cmd("show-text", self.cfg.mensagem, 2**31 - 1)
            return
        agora = time.monotonic()
        espera = RETRY_401_S if self.acesso_negado else RETRY_CAMERA_S
        if self.acesso_negado:
            motivo = "o DVR recusou o acesso (401: senha errada ou canal inexistente)"
        self.motivo_queda = motivo
        if self.tocando or self.falha_desde is None:
            log.warning("tile %d: %s indisponível (%s); nova tentativa em %d s", self.cfg.posicao, self.cfg.nome, motivo, espera)
        self.tocando = False
        if self.falha_desde is None:
            self.falha_desde = agora
        self.proxima_tentativa = max(self.proxima_tentativa, agora + espera) if self.acesso_negado else agora + espera
        self._cmd("stop")
        extra = "\n(acesso negado pelo DVR)" if self.acesso_negado else ""
        self._cmd("show-text", f"Câmera indisponível\n{self.cfg.nome}{extra}", 2**31 - 1)

    def _carregar(self) -> None:
        self.ultimo_pos, self.ultimo_avanco = None, time.monotonic()
        if not self.cfg.url:
            self._indisponivel(self.cfg.erro or "sem URL do servidor")
            return
        self.proxima_tentativa = time.monotonic() + RETRY_CAMERA_S   # se nada responder, tenta de novo
        if self.conectando_desde is None:
            self.conectando_desde = time.monotonic()
        self._cmd("show-text", f"Conectando...\n{self.cfg.nome}", 2**31 - 1)
        self._cmd("loadfile", self.cfg.url, "replace")

    def _checar_alerta(self, agora: float) -> None:
        """Câmera fora há mais de ALERTA_QUEDA_S: avisa o servidor uma vez (vira incidente
        no DVRweb v2). Quedas curtas, que o próprio tile resolve reconectando, não avisam."""
        if self.alertado or not self.api or not self.cfg.camera_id or self.tocando:
            return
        desde = min(x for x in (self.falha_desde, self.conectando_desde, float("inf")) if x is not None)
        if agora - desde < ALERTA_QUEDA_S:
            return
        if self.falha_desde is None:
            self.motivo_queda = f"sem imagem há {int(agora - desde)} s (conexão com o DVR não completa)"
        if self.acesso_negado:
            evento = "erro_autenticacao"
        elif "imagem parada" in self.motivo_queda:
            evento = "imagem_congelada"
        else:
            evento = "caiu"
        self.alertado = True
        self.api.stream_evento(self.cfg.camera_id, evento, self.motivo_queda)

    def _vigiar_imagem(self, agora: float) -> None:
        """Imagem parada com a câmera "tocando" (DVR travou sem fechar a conexão): reabre."""
        r = self._cmd("get_property", "time-pos", esperar=True, timeout=2)
        pos = r.get("data") if r and r.get("error") == "success" else None
        if pos is not None and pos != self.ultimo_pos:
            self.ultimo_pos, self.ultimo_avanco = pos, agora
        elif agora - self.ultimo_avanco > TRAVADO_S:
            self._indisponivel(f"imagem parada há {TRAVADO_S} s")

    def _rodar(self) -> None:
        proxima_abertura = 0.0
        inicio = 0.0
        while not self.parar_ev.is_set():
            agora = time.monotonic()
            if self.proc is None or self.proc.poll() is not None:
                if self.proc is not None:     # o mpv morreu
                    durou = agora - inicio
                    code = self.proc.returncode
                    self._matar_mpv()
                    if durou >= ESTAVEL_S:
                        self.passo_backoff = 0
                    espera = BACKOFF_MPV_S[min(self.passo_backoff, len(BACKOFF_MPV_S) - 1)]
                    self.passo_backoff += 1
                    self.quedas += 1
                    self.tocando = False
                    log.warning("tile %d: mpv fechou (código %s) depois de %.0f s; reabrindo em %d s", self.cfg.posicao, code, durou, espera)
                    proxima_abertura = agora + espera
                if agora < proxima_abertura:
                    self.parar_ev.wait(0.5)
                    continue
                inicio = time.monotonic()
                if not self._abrir_mpv():
                    proxima_abertura = time.monotonic() + BACKOFF_MPV_S[-1]
                    continue
                self._carregar()
            elif not self.tocando and agora >= self.proxima_tentativa:
                self._carregar()
            elif self.tocando:
                self._vigiar_imagem(agora)
            self._checar_alerta(agora)
            self.parar_ev.wait(1.0 if self.tocando else 0.5)
        self._matar_mpv()


# ----------------------------------------------------------------- o mosaico


class Mosaico:
    def __init__(self, api: Api, extra: list[str]):
        self.api = api
        self.extra = extra
        self.pasta = tempfile.mkdtemp(prefix="inovatech-mosaico-", dir=os.environ.get("XDG_RUNTIME_DIR") or None)
        os.chmod(self.pasta, 0o700)   # os sockets aceitam "loadfile <URL com senha>"
        self.tiles: dict[int, Tile] = {}
        self.aviso: Optional[Tile] = None   # tela inteira com uma mensagem (sem câmeras etc.)
        self.versao: Optional[int] = None
        self.ultima_busca = 0.0
        self.tela = tamanho_tela()
        self.parar_ev = threading.Event()

    def _mensagem(self, texto: Optional[str]) -> None:
        """Uma janela em tela cheia com uma mensagem (None = some)."""
        if self.aviso is not None and (texto is None or self.aviso.cfg.mensagem != texto):
            self.aviso.parar()
            self.aviso = None
        if texto and self.aviso is None:
            self.aviso = Tile(TileCfg(99, (0, 0, *self.tela), "aviso", None, mensagem=texto), self.pasta, self.extra)
            self.aviso.iniciar()

    def aplicar(self, dados: dict) -> None:
        lado = LAYOUTS.get(dados.get("layout"), 2)
        self.versao = int(dados["config_version"])
        self.ultima_busca = time.monotonic()
        novos: dict[int, TileCfg] = {}
        for t in dados.get("tiles", []):
            pos = int(t["posicao"])
            if 0 <= pos < lado * lado:
                nome = t.get("camera_nome") or f'{t.get("dvr_nome") or "DVR"} · canal {t.get("canal")}'
                novos[pos] = TileCfg(pos, geometria(pos, lado, self.tela), nome, t.get("rtsp"), t.get("erro") or "",
                                     camera_id=t.get("camera_id"))
        # remonta só o que mudou de lugar/tamanho; URL nova no mesmo lugar recarrega sem fechar a janela
        for pos in list(self.tiles):
            if pos not in novos or novos[pos].geo != self.tiles[pos].cfg.geo:
                self.tiles.pop(pos).parar()
        for pos, cfg in novos.items():
            tile = self.tiles.get(pos)
            if tile is None:
                tile = self.tiles[pos] = Tile(cfg, self.pasta, self.extra, self.api)
                tile.iniciar()
            elif (cfg.url, cfg.nome, cfg.camera_id) != (tile.cfg.url, tile.cfg.nome, tile.cfg.camera_id):
                tile.trocar_url(cfg.url, cfg.nome, cfg.erro, cfg.camera_id)
        self._mensagem(None if novos else "Nenhuma câmera neste mosaico.\nConfigure no painel: TV'sWEB → Quiosques → Mosaico")
        log.info("mosaico %s (versão %s): %d câmera(s), qualidade %s", dados.get("layout"), self.versao, len(novos), dados.get("qualidade"))

    def buscar(self) -> None:
        self.aplicar(self.api.mosaico())

    def rodar(self) -> None:
        prox_config = 0.0
        while not self.parar_ev.is_set():
            agora = time.monotonic()
            try:
                if self.versao is None:
                    self.buscar()
                    prox_config = agora + CONFIG_S
                elif agora >= prox_config:
                    prox_config = agora + CONFIG_S
                    v = self.api.config_version()
                    if v != self.versao:
                        log.info("config_version %s -> %s: remontando o mosaico", self.versao, v)
                        self.buscar()
                    elif agora - self.ultima_busca >= REBUSCAR_URL_S and any(
                            t.falha_desde is not None and agora - t.falha_desde >= REBUSCAR_URL_S for t in self.tiles.values()):
                        self.buscar()   # pega URL nova se a senha do DVR mudou no DVRweb
            except NaoAutorizado:
                self._mensagem("Quiosque não autorizado no TV'sWEB.\nAguardando o agente parear de novo...")
                self.versao = None
                prox_config = agora + CONFIG_S
            except NaoEhMosaico:
                log.warning("a carga deste quiosque não é mais o mosaico: aguardando o agente trocar de aplicação")
                prox_config = agora + CONFIG_S
            except (OSError, ValueError, KeyError) as exc:
                log.warning("sem conexão com o servidor: %s (mantendo o mosaico atual)", redact(getattr(exc, "reason", None) or exc))
                if self.versao is None and not self.tiles:
                    self._mensagem("Sem conexão com o servidor do TV'sWEB.\nTentando de novo...")
                prox_config = agora + 10
            self.parar_ev.wait(1.0)
        self.fechar()

    def fechar(self) -> None:
        tiles = list(self.tiles.values()) + ([self.aviso] if self.aviso else [])
        for t in tiles:
            t.parar_ev.set()
        for t in tiles:
            t.parar()
        self.tiles, self.aviso = {}, None
        shutil.rmtree(self.pasta, ignore_errors=True)


# ----------------------------------------------------------------- bench


def ler_cpu_proc(pid: int) -> float:
    """utime+stime de um processo, em segundos."""
    with open(f"/proc/{pid}/stat") as f:
        campos = f.read().rsplit(")", 1)[1].split()
    return (int(campos[11]) + int(campos[12])) / os.sysconf("SC_CLK_TCK")


def ler_cpu_total() -> tuple[float, float]:
    with open("/proc/stat") as f:
        v = [int(x) for x in f.readline().split()[1:]]
    ocioso = v[3] + v[4]
    return float(sum(v)), float(ocioso)


def bench(mos: Mosaico, segundos: int, n: int) -> dict:
    """Toca as N primeiras câmeras do mosaico atual e mede o CPU (mpv somados e o PC
    todo), quadros perdidos e o decodificador que o mpv escolheu."""
    dados = mos.api.mosaico()
    dados["tiles"] = [t for t in dados["tiles"] if t.get("rtsp")][:n]
    if len(dados["tiles"]) < n:
        raise SystemExit(f"o mosaico deste quiosque tem só {len(dados['tiles'])} câmera(s) disponível(is); configure {n} no painel")
    mos.aplicar(dados)
    fim_aquecimento = time.monotonic() + 60
    while time.monotonic() < fim_aquecimento and not all(t.tocando for t in mos.tiles.values()):
        time.sleep(0.5)
    time.sleep(5)
    pids = [t.proc.pid for t in mos.tiles.values() if t.proc]
    c0 = {p: ler_cpu_proc(p) for p in pids}
    t0, i0 = ler_cpu_total()
    w0 = time.monotonic()
    time.sleep(segundos)
    dt = time.monotonic() - w0
    c1 = {p: ler_cpu_proc(p) for p in pids if os.path.exists(f"/proc/{p}")}
    t1, i1 = ler_cpu_total()
    info = {}
    for pos, t in sorted(mos.tiles.items()):
        g = lambda prop: (t._cmd("get_property", prop, esperar=True) or {}).get("data")  # noqa: E731
        info[pos] = {"tocando": t.tocando, "hwdec": g("hwdec-current"), "drop": g("frame-drop-count"),
                     "drop_decoder": g("decoder-frame-drop-count"), "fps": g("estimated-vf-fps") or g("container-fps"),
                     "res": f'{g("width")}x{g("height")}'}
    ncpu = os.cpu_count() or 1
    mpv_pct = sum(c1[p] - c0[p] for p in c1) / dt * 100 / ncpu
    pc_pct = (1 - (i1 - i0) / (t1 - t0)) * 100 if t1 > t0 else 0.0
    return {"cameras": n, "qualidade": dados.get("qualidade"), "segundos": round(dt), "cpus": ncpu,
            "cpu_mpv_pct": round(mpv_pct, 1), "cpu_pc_pct": round(pc_pct, 1), "tiles": info}


# ----------------------------------------------------------------- main


def main() -> None:
    ap = argparse.ArgumentParser(description="Mosaico de câmeras ao vivo do quiosque (Inova Tech OS)")
    ap.add_argument("--servidor", help="URL do TV'sWEB (padrão: INOVATECH_SERVIDOR ou o agent.conf)")
    ap.add_argument("--conf", default=os.environ.get("INOVATECH_CONF", CONF_AGENTE))
    ap.add_argument("--bench", type=int, metavar="N", help="mede o CPU tocando N câmeras do mosaico e sai")
    ap.add_argument("--segundos", type=int, default=60, help="duração da medição do --bench")
    ap.add_argument("--versao", action="store_true")
    args = ap.parse_args()
    if args.versao:
        print(VERSAO)
        return
    logging.basicConfig(level=logging.INFO, format="mosaico %(levelname)s %(message)s")
    if not shutil.which("mpv"):
        raise SystemExit("mpv não instalado (apt install mpv)")
    servidor, token = credenciais(args)
    if not servidor or not token:
        raise SystemExit("sem servidor ou token: rode pelo agente do quiosque ou pareie o PC antes")
    extra = os.environ.get("INOVATECH_MPV_EXTRA", "").split()   # testes/bench: ex. --vo=null --hwdec=vaapi-copy
    mos = Mosaico(Api(servidor, token), extra)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: mos.parar_ev.set())
    log.info("Inova Tech OS: mosaico %s, servidor %s, tela %dx%d", VERSAO, servidor, *mos.tela)
    if args.bench:
        try:
            print(json.dumps(bench(mos, args.segundos, args.bench), ensure_ascii=False, indent=2))
        finally:
            mos.fechar()
        return
    mos.rodar()
    log.info("encerrado")


if __name__ == "__main__":
    main()
