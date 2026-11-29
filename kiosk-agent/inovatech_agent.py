#!/usr/bin/env python3
"""Agente do quiosque do Inova Tech OS (TV'sWEB, aba "Quiosques").

Um processo só, só biblioteca padrão (PC fraco, nada para instalar com pip):

  sem token  -> pareamento: POST /kiosk/pair/start, mostra o código em tela cheia,
                GET /kiosk/pair/status a cada 3 s, guarda o token.
  com token  -> GET /kiosk/me/config e mantém aberta a Aplicação pedida
                (web: Chrome em modo quiosque; nativo: o comando), heartbeat a cada
                30 s; config_version mudou -> busca a config na hora; 401 -> esquece
                o token e volta ao pareamento.

Aplicação nativa recebe INOVATECH_SERVIDOR e INOVATECH_TOKEN no ambiente (nunca na linha
de comando, que qualquer usuário vê no `ps`) e escreve no mesmo journald do agente. Com
`opcoes.recarga_propria` (ex.: o mosaico de câmeras) ela mesma acompanha o config_version:
a mudança de versão não a reinicia (só a troca de Aplicação).

A "tela" (pareamento, espera, sem conexão) é uma página local servida aqui mesmo em
127.0.0.1 e aberta no Chrome em modo quiosque. Um supervisor mantém um único
processo na tela por vez (tela ou app) e o reabre se cair (3/10/30 s).

Logs: stdout -> journald (o agente roda como serviço systemd --user).
"""
from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import logging
import os
import platform
import shlex
import shutil
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

VERSAO = "1.2.0"
CONF_PADRAO = "/etc/inovatech/agent.conf"
TELA_DIR = Path(__file__).resolve().parent / "tela"
BACKOFF_S = (3, 10, 30)          # reabrir app que caiu
ESTAVEL_S = 60                   # rodou isso tudo: zera o backoff
STATUS_PAREAMENTO_S = 3
RETRY_REDE_S = 10
CHROME_CANDIDATOS = ("google-chrome-stable", "google-chrome", "chromium", "chromium-browser")
# flags pedidas para PC fraco + o que evita qualquer janela/aviso por cima do quiosque
CHROME_FLAGS = [
    "--kiosk", "--noerrdialogs", "--disable-session-crashed-bubble", "--disable-infobars", "--incognito",
    "--no-first-run", "--no-default-browser-check", "--password-store=basic",
    "--disable-features=Translate,MediaRouter", "--check-for-update-interval=31536000",
    "--overscroll-history-navigation=0", "--disable-pinch", "--autoplay-policy=no-user-gesture-required",
]

log = logging.getLogger("inovatech-agent")


class NaoAutorizado(Exception):
    """401: token inválido, revogado ou quiosque desativado no painel."""


# ----------------------------------------------------------------- configuração e dados do PC


@dataclass
class Config:
    servidor: str = "http://192.168.10.5:8088/tv"
    token_arquivo: str = "/etc/inovatech/token"
    heartbeat_s: int = 30
    navegador: str = "auto"      # auto ou caminho/nome do binário
    gpu: str = "auto"            # auto (desliga sozinho se o Chrome cair) | ligada | desligada
    porta_tela: int = 47800
    servidor_arquivo: str = "/etc/inovatech/servidor"   # digitado na tela (dono quiosque, 0600)
    servidor_conf: str = ""      # o do agent.conf (para "voltar ao padrão")
    servidor_origem: str = "agent.conf"   # agent.conf | digitado | boot

    @classmethod
    def ler(cls, caminho: str) -> "Config":
        cp = configparser.ConfigParser()
        cp.read(caminho, encoding="utf-8")
        s = cp["agente"] if cp.has_section("agente") else {}
        c = cls()
        c.servidor = s.get("servidor", c.servidor).rstrip("/")
        c.token_arquivo = s.get("token", c.token_arquivo)
        c.heartbeat_s = int(s.get("heartbeat_s", c.heartbeat_s))
        c.navegador = s.get("navegador", c.navegador)
        c.gpu = s.get("gpu", c.gpu)
        c.porta_tela = int(s.get("porta_tela", c.porta_tela))
        c.servidor_arquivo = s.get("servidor_arquivo", c.servidor_arquivo)
        c.servidor_conf = c.servidor
        # digitado na tela de pareamento vence o agent.conf
        try:
            digitado = Path(c.servidor_arquivo).read_text().strip()
            if digitado:
                c.servidor, c.servidor_origem = validar_servidor(digitado), "digitado"
        except (OSError, ValueError):
            pass
        # inovatech.servidor=<URL> no boot (GRUB) vence tudo: testar em outra rede sem refazer a ISO
        try:
            for item in Path("/proc/cmdline").read_text().split():
                if item.startswith("inovatech.servidor="):
                    try:
                        c.servidor, c.servidor_origem = validar_servidor(item.split("=", 1)[1]), "boot"
                    except ValueError:
                        pass
        except OSError:
            pass
        return c


def validar_servidor(url: str) -> str:
    """http(s)://host[:porta][/caminho], sem query, sem usuário/senha, sem espaço. Devolve sem barra no fim."""
    url = (url or "").strip()
    if not url or len(url) > 200 or any(ch.isspace() or ord(ch) < 32 for ch in url):
        raise ValueError("endereço vazio ou inválido")
    if "://" not in url:
        url = "http://" + url
    try:
        partes = urlsplit(url)
        partes.port  # porta fora de 1..65535 levanta ValueError
    except ValueError:
        raise ValueError("porta inválida") from None
    if partes.scheme not in ("http", "https") or not partes.hostname:
        raise ValueError("use http://endereço[:porta]/caminho")
    if partes.username or partes.password or partes.query or partes.fragment:
        raise ValueError("sem usuário, senha, ? ou # no endereço")
    return url.rstrip("/")


def device_id() -> str:
    """Estável por instalação: deriva do machine-id (o Calamares gera um por PC)."""
    for caminho in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            mid = Path(caminho).read_text().strip()
        except OSError:
            continue
        if mid:
            return hashlib.sha256(f"inovatech-kiosk:{mid}".encode()).hexdigest()[:32]
    return hashlib.sha256(f"inovatech-kiosk:{socket.gethostname()}".encode()).hexdigest()[:32]


def so_versao() -> str:
    nome = platform.system()
    try:
        for linha in Path("/etc/os-release").read_text().splitlines():
            if linha.startswith("PRETTY_NAME="):
                nome = linha.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return f"{nome} · kernel {platform.release()}"[:120]


def hw_resumo() -> str:
    cpu, nucleos, ram_gb = platform.processor() or "CPU", os.cpu_count() or 1, 0.0
    try:
        for linha in Path("/proc/cpuinfo").read_text().splitlines():
            if linha.startswith("model name"):
                cpu = " ".join(linha.split(":", 1)[1].split())
                break
        for linha in Path("/proc/meminfo").read_text().splitlines():
            if linha.startswith("MemTotal:"):
                ram_gb = int(linha.split()[1]) / 1024 / 1024
    except OSError:
        pass
    ram = f" · {ram_gb:.1f} GB RAM".replace(".", ",") if ram_gb else ""
    return f"{cpu} · {nucleos} núcleo{'s' if nucleos > 1 else ''}{ram}"


def ip_local(servidor: str) -> str:
    """IP da interface que fala com o servidor (UDP não manda pacote nenhum)."""
    host = urlsplit(servidor).hostname or "8.8.8.8"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((host, 9))
            return s.getsockname()[0]
    except OSError:
        return ""


def achar_navegador(preferido: str) -> Optional[str]:
    if preferido and preferido != "auto":
        return shutil.which(preferido) or (preferido if os.path.isfile(preferido) else None)
    return next((p for p in map(shutil.which, CHROME_CANDIDATOS) if p), None)


# ----------------------------------------------------------------- token


class Token:
    """O arquivo já existe (dono quiosque, 0600, criado pela instalação) numa pasta
    do root: o agente só escreve dentro dele. "Apagar" = deixar vazio."""

    def __init__(self, caminho: str):
        self.caminho = caminho

    def ler(self) -> Optional[str]:
        try:
            return Path(self.caminho).read_text().strip() or None
        except FileNotFoundError:
            return None

    def gravar(self, valor: str) -> None:
        fd = os.open(self.caminho, os.O_WRONLY | os.O_TRUNC | os.O_CREAT, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(valor)

    def apagar(self) -> None:
        if os.path.exists(self.caminho):
            self.gravar("")


# ----------------------------------------------------------------- API do TV'sWEB


class Api:
    def __init__(self, servidor: str, timeout: float = 10.0):
        self.base = f"{servidor}/api/v1/kiosk"
        self.timeout = timeout

    def _req(self, metodo: str, rota: str, corpo: Optional[dict] = None, token: Optional[str] = None) -> dict:
        dados = json.dumps(corpo).encode() if corpo is not None else None
        req = urllib.request.Request(f"{self.base}{rota}", data=dados, method=metodo)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", f"inovatech-kiosk-agent/{VERSAO}")
        if dados is not None:
            req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("X-Kiosk-Token", token)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise NaoAutorizado() from None
            raise OSError(f"HTTP {exc.code} em {rota}") from None

    def pair_start(self, info: dict) -> dict:
        return self._req("POST", "/pair/start", info)

    def pair_status(self, pair_id: str) -> dict:
        return self._req("GET", f"/pair/status?pair_id={pair_id}")

    def config(self, token: str) -> dict:
        return self._req("GET", "/me/config", token=token)

    def heartbeat(self, token: str, corpo: dict) -> dict:
        return self._req("POST", "/me/heartbeat", corpo, token=token)


# ----------------------------------------------------------------- supervisor de processo


@dataclass
class Spec:
    """O que deve estar na tela. `argv` identifica: argv diferente = trocar."""

    argv: list[str]
    rotulo: str                  # vai no heartbeat como app_rodando ("" = tela do agente)
    chrome: bool = False
    env: Optional[dict] = field(default=None, compare=False, repr=False)   # extra (servidor/token)
    logs: bool = False           # stdout/stderr no journald do agente (nativo)
    recarga_propria: bool = False


@dataclass
class Supervisor:
    """Mantém um processo por vez. Caiu: reabre depois de 3, 10 e 30 s (fica nos 30)."""

    spec: Optional[Spec] = None
    proc: Optional[subprocess.Popen] = None
    inicio: float = 0.0
    proxima: float = 0.0
    passo: int = 0
    quedas: list[float] = field(default_factory=list)
    erro: str = ""

    def querer(self, spec: Optional[Spec], forcar: bool = False) -> None:
        if not forcar and spec is not None and self.spec is not None and spec.argv == self.spec.argv:
            return
        self.parar()
        self.spec, self.passo, self.proxima, self.quedas, self.erro = spec, 0, 0.0, [], ""

    def rodando(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def tick(self, agora: float) -> Optional[float]:
        """Devolve quanto tempo o processo durou quando ele acabou de cair."""
        durou = None
        if self.proc is not None and self.proc.poll() is not None:
            durou = agora - self.inicio
            log.warning("%s fechou (código %s) depois de %.0f s", self.spec.argv[0] if self.spec else "?",
                        self.proc.returncode, durou)
            self.proc = None
            if durou >= ESTAVEL_S:
                self.passo = 0
            self.quedas = [t for t in self.quedas if agora - t < 300] + [agora]
            espera = BACKOFF_S[min(self.passo, len(BACKOFF_S) - 1)]
            self.passo += 1
            self.proxima = agora + espera
            if len(self.quedas) >= 3:
                self.erro = f"{Path(self.spec.argv[0]).name} fechou {len(self.quedas)}x em 5 min"
            log.info("reabrindo em %d s", espera)
        if self.erro and self.rodando() and agora - self.inicio >= ESTAVEL_S:
            log.info("%s estável há %d s: erro limpo", self.spec.argv[0], ESTAVEL_S)
            self.erro, self.quedas, self.passo = "", [], 0
        if self.spec is not None and self.proc is None and agora >= self.proxima:
            self._abrir(agora)
        return durou

    def _abrir(self, agora: float) -> None:
        try:
            saida = None if self.spec.logs else subprocess.DEVNULL   # None = herda (journald)
            env = {**os.environ, **self.spec.env} if self.spec.env else None
            self.proc = subprocess.Popen(self.spec.argv, stdin=subprocess.DEVNULL, stdout=saida,
                                         stderr=saida, start_new_session=True, env=env)
            self.inicio = agora
            log.info("abrindo: %s", " ".join(shlex.quote(a) for a in self.spec.argv))
        except OSError as exc:
            self.erro = f"não abriu {self.spec.argv[0]}: {exc.strerror or exc}"
            self.proxima = agora + BACKOFF_S[-1]
            log.error("%s", self.erro)

    def parar(self) -> None:
        if self.proc is None:
            return
        try:
            os.killpg(self.proc.pid, signal.SIGTERM)
            self.proc.wait(timeout=5)
        except ProcessLookupError:
            pass
        except subprocess.TimeoutExpired:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait()
        self.proc = None


# ----------------------------------------------------------------- tela local (pareamento / espera)


class Tela:
    """Servidor HTTP só em 127.0.0.1: a página e o estado que ela mostra (JSON)."""

    ARQUIVOS = {"/": ("index.html", "text/html; charset=utf-8")}
    FONTES = {p.name for p in (TELA_DIR / "fonts").glob("*.woff2")}

    def __init__(self, porta: int, ao_trocar_servidor=None):
        self.porta = porta
        self._estado: dict = {"modo": "iniciando"}
        self._trava = threading.Lock()
        self.ao_trocar_servidor = ao_trocar_servidor   # (url, forcar) -> str (o endereço em uso)

    def mostrar(self, **estado) -> None:
        with self._trava:
            self._estado = estado

    def estado(self) -> dict:
        with self._trava:
            return dict(self._estado)

    def url(self) -> str:
        return f"http://127.0.0.1:{self.porta}/"

    def iniciar(self) -> None:
        tela = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                caminho = self.path.split("?", 1)[0]
                if caminho == "/estado":
                    return self._enviar(json.dumps(tela.estado()).encode(), "application/json")
                if caminho in tela.ARQUIVOS:
                    nome, tipo = tela.ARQUIVOS[caminho]
                    return self._enviar((TELA_DIR / nome).read_bytes(), tipo)
                if caminho.startswith("/fonts/") and caminho[7:] in tela.FONTES:
                    return self._enviar((TELA_DIR / "fonts" / caminho[7:]).read_bytes(), "font/woff2")
                self.send_error(404)

            def do_POST(self):  # noqa: N802
                # só a própria página: JSON + cabeçalho próprio forçam preflight em outra origem (e nós não respondemos CORS)
                origem = self.headers.get("Origin")
                if (self.path != "/servidor" or tela.ao_trocar_servidor is None
                        or self.headers.get("X-Inovatech-Tela") != "1"
                        or not (self.headers.get("Content-Type") or "").startswith("application/json")
                        or (origem and origem not in (f"http://127.0.0.1:{tela.porta}", f"http://localhost:{tela.porta}"))):
                    return self.send_error(403)
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    if n > 1024:
                        return self.send_error(413)
                    corpo = json.loads(self.rfile.read(n) or b"{}")
                    em_uso = tela.ao_trocar_servidor(str(corpo.get("servidor") or ""), bool(corpo.get("forcar")))
                    resposta, codigo = {"ok": True, "servidor": em_uso}, 200
                except PermissionError as exc:
                    resposta, codigo = {"ok": False, "erro": str(exc)}, 409
                except ValueError as exc:
                    resposta, codigo = {"ok": False, "erro": str(exc)}, 422
                except ConnectionError as exc:   # não respondeu como TV'sWEB: a tela oferece "salvar mesmo assim"
                    resposta, codigo = {"ok": False, "erro": str(exc), "pode_forcar": True}, 422
                except OSError as exc:
                    resposta, codigo = {"ok": False, "erro": f"não consegui gravar: {exc}"}, 500
                corpo = json.dumps(resposta).encode()
                self.send_response(codigo)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(corpo)))
                self.end_headers()
                self.wfile.write(corpo)

            def _enviar(self, corpo: bytes, tipo: str) -> None:
                self.send_response(200)
                self.send_header("Content-Type", tipo)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(corpo)))
                self.end_headers()
                self.wfile.write(corpo)

            def log_message(self, *_):
                pass

        servidor = ThreadingHTTPServer(("127.0.0.1", self.porta), Handler)
        threading.Thread(target=servidor.serve_forever, daemon=True, name="tela").start()


# ----------------------------------------------------------------- agente


class Agente:
    def __init__(self, conf: Config, api: Optional[Api] = None):
        self.conf = conf
        self.api = api or Api(conf.servidor)
        self.token = Token(conf.token_arquivo)
        self.tela = Tela(conf.porta_tela, self.pedir_troca_servidor)
        self._troca_trava = threading.Lock()
        self._troca_pendente: Optional[str] = None
        self.sup = Supervisor()
        self.navegador = achar_navegador(conf.navegador)
        self.sem_gpu = conf.gpu == "desligada"
        self.quedas_rapidas_chrome = 0
        self.dispositivo = device_id()
        self.hostname = socket.gethostname()
        # pareamento
        self.pair_id: Optional[str] = None
        self.codigo = ""
        self.pair_expira = 0.0
        self.prox_status = 0.0
        # operação
        self.cfg_versao: Optional[int] = None
        self.cfg: Optional[dict] = None
        self.precisa_config = True
        self.prox_hb = 0.0
        self.prox_rede = 0.0
        self.erro_rede = ""

    # --- o que vai para a tela
    def _chrome(self, url: str, perfil: str, flags_extra: list[str] = ()) -> Optional[Spec]:
        if not self.navegador:
            return None
        dados = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "inovatech" / f"chrome-{perfil}"
        argv = [self.navegador, *CHROME_FLAGS, f"--user-data-dir={dados}"]
        if self.sem_gpu:
            argv.append("--disable-gpu")
        argv += [f for f in flags_extra if f not in argv]
        return Spec(argv + [url], rotulo="" if perfil == "tela" else f"web: {url}", chrome=True)

    def spec_tela(self) -> Optional[Spec]:
        return self._chrome(self.tela.url(), "tela")

    def spec_app(self, app: dict) -> Optional[Spec]:
        opcoes = app.get("opcoes") or {}
        if app.get("tipo") == "web":
            url = str(app.get("alvo", ""))
            if not url.lower().startswith(("http://", "https://")):
                return None
            flags = [str(f) for f in opcoes.get("flags", []) if str(f).startswith("--")]
            return self._chrome(url, "app", flags)
        if app.get("tipo") == "nativo":
            argv = shlex.split(str(app.get("alvo", ""))) + [str(a) for a in opcoes.get("args", [])]
            if not argv:
                return None
            env = {"INOVATECH_SERVIDOR": self.conf.servidor, "INOVATECH_TOKEN": self.token.ler() or ""}
            return Spec(argv, rotulo=f"nativo: {' '.join(argv)}", env=env, logs=True,
                        recarga_propria=bool(opcoes.get("recarga_propria")))
        return None

    def _base_tela(self) -> dict:
        return {"hostname": self.hostname, "dispositivo": self.dispositivo[:8].upper(), "ip": ip_local(self.conf.servidor),
                "servidor": self.conf.servidor, "versao": VERSAO, "erro_rede": self.erro_rede,
                "servidor_origem": self.conf.servidor_origem, "pode_trocar_servidor": self._pode_trocar()}

    # --- troca do servidor pela tela (só sem pareamento)
    def _pode_trocar(self) -> bool:
        return self.conf.servidor_origem != "boot" and not self.token.ler()

    def pedir_troca_servidor(self, url: str, forcar: bool = False) -> str:
        """Chamado pela thread da tela. Vazio = voltar ao do agent.conf. Aplica no próximo tick."""
        if self.conf.servidor_origem == "boot":
            raise PermissionError("o servidor foi definido no boot (inovatech.servidor=): troque no GRUB")
        if self.token.ler():
            raise PermissionError("quiosque já pareado: despareie no painel TV'sWEB para trocar o servidor")
        novo = validar_servidor(url) if url.strip() else (self.conf.servidor_conf or Config.servidor)
        if not forcar:
            try:
                r = Api(novo, timeout=5).pair_status("teste")
                if not isinstance(r, dict) or "status" not in r:
                    raise ValueError
            except NaoAutorizado:
                raise ConnectionError(f"{novo} pediu login: confira o caminho (ex.: .../tv)") from None
            except (OSError, ValueError) as exc:
                motivo = getattr(exc, "reason", None) or exc or "não é o TV'sWEB"
                raise ConnectionError(f"{novo} não respondeu como TV'sWEB ({str(motivo)[:120]})") from None
        fd = os.open(self.conf.servidor_arquivo, os.O_WRONLY | os.O_TRUNC | os.O_CREAT, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(novo if url.strip() else "")
        with self._troca_trava:
            self._troca_pendente = novo
        log.info("servidor trocado pela tela: %s", novo)
        return novo

    def _aplicar_troca_servidor(self) -> None:
        with self._troca_trava:
            novo, self._troca_pendente = self._troca_pendente, None
        if novo is None or self.token.ler():
            return
        self.conf.servidor = novo
        self.conf.servidor_origem = "agent.conf" if novo == self.conf.servidor_conf else "digitado"
        self.api = Api(novo)
        self.pair_id, self.codigo, self.prox_rede, self.erro_rede = None, "", 0.0, ""

    # --- ciclo
    def tick(self, agora: float) -> None:
        self._aplicar_troca_servidor()
        try:
            if agora >= self.prox_rede:
                if self.token.ler():
                    self._operar(agora)
                else:
                    self._parear(agora)
                self.erro_rede = ""
        except NaoAutorizado:
            log.warning("servidor recusou o token (401): voltando ao pareamento")
            self.esquecer_token()
        except (OSError, ValueError) as exc:  # rede fora, servidor fora, JSON ruim
            self.erro_rede = str(getattr(exc, "reason", None) or exc)[:160]
            self.prox_rede = agora + RETRY_REDE_S
            log.warning("sem conexão com %s: %s", self.conf.servidor, self.erro_rede)
            if self.cfg is None and not self.pair_id:
                self.tela.mostrar(modo="conectando", **self._base_tela())
                self.sup.querer(self.spec_tela())
        durou = self.sup.tick(agora)
        if durou is not None and self.sup.spec and self.sup.spec.chrome:
            self._chrome_caiu(durou)

    def _chrome_caiu(self, durou: float) -> None:
        """Chrome caindo logo ao abrir (GPU ruim em PC velho): reabre com --disable-gpu."""
        if durou >= 60 or self.conf.gpu != "auto" or self.sem_gpu:
            return
        self.quedas_rapidas_chrome += 1
        if self.quedas_rapidas_chrome >= 2:
            log.warning("Chrome caiu %d vezes logo ao abrir: passando a usar --disable-gpu", self.quedas_rapidas_chrome)
            self.sem_gpu = True
            self._aplicar(forcar=True)

    def _parear(self, agora: float) -> None:
        if self.pair_id is None or agora >= self.pair_expira:
            r = self.api.pair_start({"device_id": self.dispositivo, "hostname": self.hostname[:120],
                                     "so_versao": so_versao(), "hw_resumo": hw_resumo()[:500]})
            self.pair_id, self.codigo = r["pair_id"], r["codigo"]
            self.pair_expira, self.prox_status = agora + 600, agora + STATUS_PAREAMENTO_S
            log.info("pareamento aberto: código %s", self.codigo)
        elif agora >= self.prox_status:
            r = self.api.pair_status(self.pair_id)
            self.prox_status = agora + STATUS_PAREAMENTO_S
            if r.get("status") == "pareado" and r.get("token"):
                self.token.gravar(r["token"])
                log.info("pareado: token salvo em %s", self.conf.token_arquivo)
                self.pair_id, self.codigo, self.precisa_config, self.prox_hb = None, "", True, agora
                return
            if r.get("status") != "aguardando":   # expirado, ou pareado sem token (lido por outro)
                self.pair_id = None
                return
        self.tela.mostrar(modo="pareando", codigo=self.codigo, expira_s=max(0, int(self.pair_expira - agora)), **self._base_tela())
        self.sup.querer(self.spec_tela())

    def _operar(self, agora: float) -> None:
        token = self.token.ler()
        if self.precisa_config:
            self.cfg = self.api.config(token)
            mudou = self.cfg_versao is not None and self.cfg["config_version"] != self.cfg_versao
            self.cfg_versao = self.cfg["config_version"]
            self.precisa_config = False
            log.info("config %s: %s", self.cfg_versao, self.cfg.get("aplicacao") or "sem carga")
            self._aplicar(forcar=mudou)
            self.prox_hb = agora + 1   # o painel vê a troca já (depois de o supervisor abrir o app)
        if agora >= self.prox_hb:
            r = self.api.heartbeat(token, {"ip_local": ip_local(self.conf.servidor), "versao_agente": VERSAO,
                                           "app_rodando": self.app_rodando(), "estado": self.estado()})
            self.prox_hb = agora + self.conf.heartbeat_s
            if r.get("config_version") != self.cfg_versao:
                self.precisa_config = True   # aplica no próximo tick (meio segundo)

    def _aplicar(self, forcar: bool = False) -> None:
        if self.cfg is None:
            return
        app = self.cfg.get("aplicacao")
        spec = self.spec_app(app) if app else None
        base = self._base_tela() | {"nome": self.cfg.get("nome", "")}
        if app and spec is None:
            motivo = "navegador não encontrado" if app.get("tipo") == "web" and not self.navegador else "aplicação inválida"
            self.tela.mostrar(modo="erro", mensagem=motivo, **base)
            self.sup.querer(self.spec_tela(), forcar=forcar)
            self.sup.erro = motivo
            return
        if spec is None:
            self.tela.mostrar(modo="espera", **base)
            self.sup.querer(self.spec_tela(), forcar=forcar)
        else:
            self.tela.mostrar(modo="app", **base)
            # app que acompanha o config_version sozinha (mosaico): versão nova não a reinicia
            self.sup.querer(spec, forcar=forcar and not spec.recarga_propria)

    def app_rodando(self) -> str:
        return self.sup.spec.rotulo[:500] if self.sup.spec and self.sup.rodando() else ""

    def estado(self) -> str:
        if self.sup.erro:
            return f"erro: {self.sup.erro}"[:80]
        return "ok" if self.cfg and self.cfg.get("aplicacao") else "aguardando carga"

    def esquecer_token(self) -> None:
        self.token.apagar()
        self.cfg, self.cfg_versao, self.precisa_config, self.pair_id = None, None, True, None
        self.sup.querer(None)

    def rodar(self) -> None:
        if not self.navegador:
            log.error("nenhum navegador encontrado (%s): a tela e as aplicações web não abrem", ", ".join(CHROME_CANDIDATOS))
        self.tela.iniciar()
        parar = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: parar.set())
        log.info("Inova Tech OS: agente %s, servidor %s, dispositivo %s", VERSAO, self.conf.servidor, self.dispositivo)
        while not parar.is_set():
            self.tick(time.monotonic())
            parar.wait(0.5)
        self.sup.parar()


def main() -> None:
    ap = argparse.ArgumentParser(description="Agente do quiosque do Inova Tech OS")
    ap.add_argument("--conf", default=os.environ.get("INOVATECH_CONF", CONF_PADRAO))
    ap.add_argument("--info", action="store_true", help="mostra os dados deste PC e sai")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    conf = Config.ler(args.conf)
    if args.info:
        print(json.dumps({"versao": VERSAO, "servidor": conf.servidor, "device_id": device_id(),
                          "hostname": socket.gethostname(), "so_versao": so_versao(), "hw_resumo": hw_resumo(),
                          "ip_local": ip_local(conf.servidor), "navegador": achar_navegador(conf.navegador),
                          "token": "presente" if Token(conf.token_arquivo).ler() else "ausente"},
                         ensure_ascii=False, indent=2))
        return
    Agente(conf).rodar()


if __name__ == "__main__":
    main()
