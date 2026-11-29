"""Sessões de mosaico ao vivo das TVs (serviço tvsweb-streamer).

Uma sessão = um ffmpeg que junta as 4 câmeras de um mosaico (2x2, 1920x1080)
e grava HLS em `TV_HLS_DIR/<sid>/` (tmpfs: só RAM). TVs com o mesmo mosaico, a
mesma qualidade e o mesmo perfil de latência (PERFIS) compartilham a sessão. Ela nasce sob demanda (`acquire`,
chamado pela API em GET /tv/me/stream) e morre quando ninguém busca o
playlist por IDLE_SECONDS.

Câmera que não responde ao probe entra como quadro preto "Câmera
indisponível". Câmera que cai DURANTE a sessão (RTSP sem dados por
RTSP_IO_TIMEOUT_US) encerra só a entrada dela: o xstack repete o último quadro
e as outras seguem ao vivo, com "Câmera sem sinal" escrito por cima. A cada
TV_MOSAICO_RECHECK_SECONDS as sem sinal são testadas de novo e a sessão
reinicia quando alguma volta. Se o ffmpeg cair ou o vídeo inteiro parar de
avançar por STALL_SECONDS, reinicia com backoff.
"""
from __future__ import annotations

import asyncio
import collections
import hashlib
import logging
import os
import re
import secrets
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from app.core.config import settings
from app.core.security import redact as _redact_text
from app.core.security import secrets_from_url
from app.services import dvrweb

logger = logging.getLogger("tv_streamer")

# Entrada RTSP de baixa latência: as mesmas flags do Ao Vivo do DVRweb
# (isapi._LIVE_LOW_LATENCY_INPUT_ARGS). nobuffer/low_delay desligam a fila
# interna do ffmpeg; probesize/analyzeduration mínimos cortam a análise inicial.
_LIVE_LOW_LATENCY_INPUT_ARGS = [
    "-rtsp_transport", "tcp",
    "-fflags", "nobuffer",
    "-flags", "low_delay",
    "-probesize", "32",
    "-analyzeduration", "0",
    "-max_delay", "0",
]

TILE_W, TILE_H = 960, 540
IDLE_SECONDS = 60
PROBE_TIMEOUT = 6.0          # por tentativa (medido: 1,7 s com 4 probes em paralelo; passou de 5 s com o DVR ocupado)
PROBE_ATTEMPTS = 2
RTSP_IO_TIMEOUT_US = 3_000_000  # RTSP sem dados por 3 s: a entrada termina (só aquela câmera congela)
STALL_SECONDS = 15           # playlist parado por mais que isso: o ffmpeg travou inteiro, reinicia
RESTART_BACKOFF = (2, 5, 10, 30)
STABLE_SECONDS = 60          # rodou mais que isso antes de cair: o backoff recomeça
HW_FALLBACK_SECONDS = 15     # encoder de hardware caiu logo no início: tenta em software
READY_TIMEOUT = 20.0         # quanto acquire espera pelo primeiro segmento
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
DROPPED_TEXT = "Câmera sem sinal\n(imagem congelada)"
# ffmpeg 7: "[in#2/rtsp @ 0x...] Error during demuxing: Connection timed out" e afins
INPUT_END_RE = re.compile(r"\[in#(\d+)/[^\]]*\].*(error|timed out|end of file|eof|i/o)", re.IGNORECASE)
RENDER_NODE = "/dev/dri/renderD128"
CLK_TCK = os.sysconf("SC_CLK_TCK")


@dataclass(frozen=True)
class Perfil:
    """Perfil de latência do HLS. Atraso do mosaico ~= EXT-X-START (start_segmentos
    x segmento) + o que a Roku segura de buffer + captura/encode."""
    nome: str
    segmento: Optional[float]   # None = TV_MOSAICO_SEGMENTO_S (o "normal" de antes, 1 s)
    list_size: int              # segmentos no playlist
    start_segmentos: int        # EXT-X-START: quantos segmentos antes da borda ao vivo
    forcar_keyframes: bool      # keyframe exatamente a cada segmento (force_key_frames)
    flush: bool                 # -flush_packets 1: segmento vai para o disco sem esperar o buffer de saída


PERFIS = {
    "normal": Perfil("normal", None, 6, 2, False, False),
    # 3 segmentos de 0,5 s = 1,5 s antes da borda: com 2 (1 s) qualquer atraso de rede de
    # meio segundo esvazia o buffer da Roku; o fallback do app cobre quem nem assim aguenta
    "baixa": Perfil("baixa", 0.5, 4, 3, True, True),
}


def perfil_segmento(perfil: str, padrao: float) -> float:
    return PERFIS[perfil].segmento or padrao


def ext_x_start(perfil: str, padrao: float) -> str:
    """Começar perto da borda ao vivo (sem a tag, a Roku escolhe sozinha e fica uns 3 segmentos atrás)."""
    return f"#EXT-X-START:TIME-OFFSET=-{PERFIS[perfil].start_segmentos * perfil_segmento(perfil, padrao):g}"


def redact(s: "Session", text: str) -> str:
    """Redação do projeto com as senhas dos DVRs desta sessão (pura e url-encoded)."""
    return _redact_text(text, s.secrets)


class CapacityError(Exception):
    """Limite de sessões atingido (a API responde 503)."""


@dataclass
class Source:
    url: str
    label: str


@dataclass
class Session:
    sid: str
    key: str
    tiles: tuple            # ((posicao, dvr_id, canal), ...)
    qualidade: str          # "main" | "sub" (já efetiva)
    hw: str                 # encoder em uso: vaapi | qsv | nvenc | none
    dir: Path
    perfil: str = "normal"  # chave de PERFIS
    created: float = field(default_factory=time.monotonic)
    last_access: float = field(default_factory=time.monotonic)
    tv_ids: set = field(default_factory=set)
    sources: dict = field(default_factory=dict)        # posicao -> Source
    secrets: set = field(default_factory=set)          # senhas dos DVRs (pura e url-encoded): redigidas de todo log
    unavailable: set = field(default_factory=set)      # posições sem resposta no probe
    configured: set = field(default_factory=set)       # posições com câmera no mosaico (resolvida ou não)
    proc: Optional[asyncio.subprocess.Process] = None
    started_at: float = 0.0
    started_wall: float = 0.0
    first_segment_seconds: Optional[float] = None
    speed: Optional[float] = None
    bitrate_kbps: Optional[int] = None   # medido nos segmentos do playlist (não o -b:v pedido)
    cpu_pct: float = 0.0
    rss_mb: float = 0.0
    restarts: int = 0
    last_error: str = ""
    stopping: bool = False
    restart_requested: bool = False
    task: Optional[asyncio.Task] = None
    _cpu_sample: tuple = (0.0, 0)
    _stderr: collections.deque = field(default_factory=lambda: collections.deque(maxlen=15))

    def info(self) -> dict:
        return {
            "sid": self.sid,
            "qualidade": self.qualidade,
            "perfil": self.perfil,
            "hw": self.hw,
            "tiles": [{"posicao": p, "dvr_id": d, "canal": c, "rotulo": self.sources[p].label if p in self.sources else None,
                       "disponivel": p in self.sources and p not in self.unavailable} for p, d, c in self.tiles],
            "tv_ids": sorted(self.tv_ids),
            "uptime_s": round(time.monotonic() - self.created),
            "cpu_pct": round(self.cpu_pct, 1),
            "rss_mb": round(self.rss_mb, 1),
            "speed": self.speed,
            "bitrate_kbps": self.bitrate_kbps,
            "primeiro_segmento_s": self.first_segment_seconds,
            "reinicios": self.restarts,
            "rodando": self.proc is not None and self.proc.returncode is None,
            "ultimo_erro": self.last_error,
        }


def session_key(tiles: tuple, qualidade: str, perfil: str = "normal") -> str:
    return hashlib.sha256(repr((tiles, qualidade, perfil)).encode()).hexdigest()


def _bitrate_k(value: str) -> int:
    match = re.fullmatch(r"\s*(\d+)\s*[kK]?\s*", value)
    return int(match.group(1)) if match else 4000


def build_command(s: Session, fps: int, bitrate: str, rotulos: bool, hw_decode_max: int = 4,
                  segmento: float = 1.0) -> list[str]:
    """Monta o ffmpeg da sessão. Separado para ser testável sem ffmpeg.
    main com VAAPI: as `hw_decode_max` primeiras câmeras ao vivo decodificam na GPU, as outras na CPU
    (a GPU do servidor sozinha não decodifica 4x 1080p a tempo).
    `segmento` é o do perfil "normal"; os outros perfis têm o seu (PERFIS)."""
    perfil = PERFIS[s.perfil]
    segmento = perfil_segmento(s.perfil, segmento)
    gpu_slots = hw_decode_max if s.hw == "vaapi" and s.qualidade == "main" else 0
    args = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "warning", "-stats", "-stats_period", "2"]
    if s.hw == "vaapi":
        args += ["-init_hw_device", f"vaapi=va:{RENDER_NODE}", "-filter_hw_device", "va"]
    elif s.hw == "qsv":
        args += ["-init_hw_device", "qsv=hw", "-filter_hw_device", "hw"]

    chains = []
    for pos in range(4):
        src = s.sources.get(pos)
        if src and pos not in s.unavailable:
            hw_decode = gpu_slots > 0
            gpu_slots -= 1
            if hw_decode:
                args += ["-hwaccel", "vaapi", "-hwaccel_device", "va", "-hwaccel_output_format", "vaapi"]
            args += _LIVE_LOW_LATENCY_INPUT_ARGS + ["-timeout", str(RTSP_IO_TIMEOUT_US), "-i", src.url]
            scale = (f"scale_vaapi=w={TILE_W}:h={TILE_H},hwdownload,format=nv12" if hw_decode
                     else f"scale={TILE_W}:{TILE_H}")
            chain = f"[{pos}:v]fps={fps},{scale},format=yuv420p,setsar=1"
            if rotulos:
                chain += "," + _drawtext(s.dir / f"label_{pos}.txt", "x=14:y=14", 24)
        else:
            args += ["-f", "lavfi", "-i", f"color=c=black:s={TILE_W}x{TILE_H}:r={fps}"]
            chain = f"[{pos}:v]format=yuv420p"
            if src or pos in s.configured:  # câmera configurada mas sem resposta (ou DVRweb sem a URL)
                chain += "," + _drawtext(s.dir / "offline.txt", "x=(w-text_w)/2:y=(h-text_h)/2", 40)
                if rotulos:
                    chain += "," + _drawtext(s.dir / f"label_{pos}.txt", "x=14:y=14", 24)
        chains.append(f"{chain}[v{pos}]")
    graph = ";".join(chains) + ";[v0][v1][v2][v3]xstack=inputs=4:layout=0_0|w0_0|0_h0|w0_h0[m]"
    # status de cada câmera ao vivo, relido 1x por segundo: vazio normalmente, "sem sinal"
    # quando a entrada dela termina no meio da sessão (o quadro congelado fica embaixo)
    tail = [
        _drawtext(s.dir / f"status_{pos}.txt",
                  f"x={pos % 2 * TILE_W}+({TILE_W}-text_w)/2:y={pos // 2 * TILE_H}+({TILE_H}-text_h)/2", 40, reload=fps)
        for pos in range(4) if s.sources.get(pos) and pos not in s.unavailable
    ]
    tail.append("format=nv12,hwupload" if s.hw in ("vaapi", "qsv") else "null")
    graph += ";[m]" + ",".join(tail) + "[out]"

    k = _bitrate_k(bitrate)
    rate = ["-b:v", f"{k}k", "-maxrate", f"{k}k", "-bufsize", f"{2 * k}k"]
    gop_frames = str(max(1, round(fps * segmento)))    # um keyframe por segmento
    gop = ["-g", gop_frames, "-keyint_min", gop_frames, "-sc_threshold", "0"]
    if perfil.forcar_keyframes:
        # com GOP de 0,5 s em 15 fps (7,5 quadros) o -g sozinho arredonda; isto crava o keyframe no tempo
        gop += ["-force_key_frames", f"expr:gte(t,n_forced*{segmento:g})"]
    encoder = {
        "vaapi": ["-c:v", "h264_vaapi", "-profile:v", "main", "-bf", "0"],
        "qsv": ["-c:v", "h264_qsv", "-preset", "veryfast"],
        "nvenc": ["-c:v", "h264_nvenc", "-preset", "p3", "-tune", "ll", "-bf", "0"],
    }.get(s.hw, ["-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency", "-pix_fmt", "yuv420p"])

    args += ["-filter_complex", graph, "-map", "[out]", "-an"] + encoder + rate + gop
    if perfil.flush:
        args += ["-flush_packets", "1"]
    args += [
        "-f", "hls", "-hls_time", f"{segmento:g}", "-hls_list_size", str(perfil.list_size),
        "-hls_flags", "delete_segments+independent_segments+omit_endlist",
        "-hls_segment_type", "mpegts",
        "-hls_segment_filename", str(s.dir / "seg_%d.ts"),
        str(s.dir / "index.m3u8"),
    ]
    return args


def _drawtext(textfile: Path, position: str, size: int, reload: int = 0) -> str:
    # textfile em vez de text=: nome de DVR com ":" ou "'" não quebra o filtro
    return (f"drawtext=fontfile={FONT}:textfile={textfile}:fontsize={size}:fontcolor=white:"
            f"box=1:boxcolor=black@0.55:boxborderw=8:{position}" + (f":reload={reload}" if reload else ""))


async def _rtsp_ok(url: str) -> bool:
    """Câmera responde? Duas tentativas antes de dizer que não: com o reteste a cada
    10 min, um falso negativo (DVR ocupado, rede lenta) apagaria uma câmera boa por muito tempo."""
    for _ in range(PROBE_ATTEMPTS):
        if await _rtsp_probe_once(url):
            return True
    return False


async def _rtsp_probe_once(url: str) -> bool:
    proc = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-rtsp_transport", "tcp", "-probesize", "32", "-analyzeduration", "0",
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_name", "-of", "csv=p=0", "-i", url,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=PROBE_TIMEOUT)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return False
    return proc.returncode == 0 and bool(stdout.strip())


async def detect_hwaccel() -> str:
    """auto: VAAPI se a GPU codificar de verdade um quadro de teste; senão software."""
    wanted = settings.TV_STREAM_HWACCEL.lower()
    if wanted != "auto":
        return wanted
    if not os.path.exists(RENDER_NODE):
        logger.info("hwaccel auto: %s ausente, usando software (libx264)", RENDER_NODE)
        return "none"
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-init_hw_device", f"vaapi=va:{RENDER_NODE}",
        "-filter_hw_device", "va", "-f", "lavfi", "-i", "color=c=black:s=640x360:r=15", "-t", "1",
        "-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi", "-f", "null", "-",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    )
    _, err = await proc.communicate()
    if proc.returncode == 0:
        logger.info("hwaccel auto: VAAPI funcionando (%s)", RENDER_NODE)
        return "vaapi"
    logger.warning("hwaccel auto: VAAPI falhou, usando software: %s", err.decode(errors="ignore")[-300:])
    return "none"


class SessionManager:
    def __init__(self) -> None:
        self.sessions: dict[str, Session] = {}
        self.by_key: dict[str, str] = {}
        self.hw = "none"
        self.base = Path(settings.TV_HLS_DIR)
        self._lock = asyncio.Lock()
        self._reaper: Optional[asyncio.Task] = None

    async def start(self) -> None:
        self.base.mkdir(parents=True, exist_ok=True)
        for leftover in self.base.iterdir():  # restos de um processo anterior
            shutil.rmtree(leftover, ignore_errors=True)
        self.hw = await detect_hwaccel()
        self._reaper = asyncio.create_task(self._reap_loop())

    async def shutdown(self) -> None:
        for s in list(self.sessions.values()):
            await self.stop(s)

    def touch(self, sid: str) -> Optional[Session]:
        s = self.sessions.get(sid)
        if s:
            s.last_access = time.monotonic()
        return s

    async def acquire(self, tv_id: int, tiles: list[tuple], qualidade: str, perfil: str = "normal",
                      exata: bool = False) -> tuple[Session, str]:
        """Sessão da TV: reaproveita a do mesmo mosaico/qualidade/perfil ou cria uma (CapacityError
        no limite). `exata` ignora TV_MOSAICO_QUALIDADE_MAX (só o benchmark usa)."""
        if perfil not in PERFIS:
            raise ValueError(f"perfil de latência desconhecido: {perfil}")
        tiles_t = tuple(sorted(tiles))
        if not exata and settings.TV_MOSAICO_QUALIDADE_MAX == "sub":
            qualidade = "sub"
        async with self._lock:
            for other in self.sessions.values():
                other.tv_ids.discard(tv_id)
            s = self._existing(tiles_t, qualidade, perfil)
            if s is None and len(self.sessions) >= settings.TV_MOSAICO_MAX_SESSOES:
                # acima do limite, um pedido main aproveita a sessão sub do mesmo mosaico, se houver
                s = self._existing(tiles_t, "sub", perfil) if qualidade == "main" else None
                if s is None:
                    raise CapacityError(
                        f"limite de {settings.TV_MOSAICO_MAX_SESSOES} mosaicos simultâneos atingido"
                    )
                logger.info("limite de sessões: TV %s em main cai para a sessão sub %s", tv_id, s.sid)
            if s is None:
                s = self._create(tiles_t, qualidade, perfil)
            s.tv_ids.add(tv_id)
            s.last_access = time.monotonic()
        await self._wait_ready(s)
        return s, s.qualidade

    def _existing(self, tiles_t: tuple, qualidade: str, perfil: str) -> Optional[Session]:
        sid = self.by_key.get(session_key(tiles_t, qualidade, perfil))
        return self.sessions.get(sid) if sid else None

    def _create(self, tiles_t: tuple, qualidade: str, perfil: str) -> Session:
        sid = secrets.token_hex(16)
        s = Session(sid=sid, key=session_key(tiles_t, qualidade, perfil), tiles=tiles_t, qualidade=qualidade,
                    hw=self.hw, dir=self.base / sid, perfil=perfil)
        s.dir.mkdir(parents=True)
        (s.dir / "offline.txt").write_text("Câmera indisponível")
        for posicao, dvr_id, canal in tiles_t:
            s.configured.add(posicao)
            # rótulo provisório até o DVRweb devolver o nome (ver _resolve)
            (s.dir / f"label_{posicao}.txt").write_text(f"DVR #{dvr_id} – Canal {canal}")
            (s.dir / f"status_{posicao}.txt").write_text("")
        self.sessions[sid] = s
        self.by_key[s.key] = sid
        s.task = asyncio.create_task(self._supervise(s))
        logger.info("sessão %s criada: %s, perfil %s, %s, %d câmera(s), encoder %s",
                    sid, qualidade, perfil, tiles_t, len(tiles_t), s.hw)
        return s

    async def _resolve(self, s: Session) -> bool:
        """Pede ao DVRweb a URL RTSP das posições que ainda não têm. A senha vem
        dentro da URL: entra em s.secrets na hora, para nenhum log mostrá-la.
        Devolve True se alguma posição nova foi resolvida."""
        pending = [(p, d, c) for p, d, c in s.tiles if p not in s.sources]
        if not pending:
            return False

        async def one(posicao, dvr_id, canal):
            try:
                data = await dvrweb.rtsp(dvr_id, canal, s.qualidade)
            except dvrweb.DvrwebError as exc:
                logger.warning("sessão %s: sem URL RTSP do DVR #%s canal %s (%s), entra como indisponível",
                               s.sid, dvr_id, canal, exc)
                return False
            s.secrets.update(secrets_from_url(data["url"]))
            s.sources[posicao] = Source(data["url"], f"{data['dvr_nome']} – Canal {canal}")
            (s.dir / f"label_{posicao}.txt").write_text(s.sources[posicao].label)
            return True

        return any(await asyncio.gather(*(one(*t) for t in pending)))

    async def _wait_ready(self, s: Session) -> None:
        deadline = time.monotonic() + READY_TIMEOUT
        playlist = s.dir / "index.m3u8"
        while time.monotonic() < deadline and not s.stopping:
            if playlist.exists() and ".ts" in playlist.read_text(errors="ignore"):
                return
            await asyncio.sleep(0.3)

    async def stop(self, s: Session) -> None:
        s.stopping = True
        await self._kill(s)
        if s.task:
            s.task.cancel()
        self.sessions.pop(s.sid, None)
        if self.by_key.get(s.key) == s.sid:
            self.by_key.pop(s.key, None)
        shutil.rmtree(s.dir, ignore_errors=True)
        logger.info("sessão %s encerrada (%ds no ar)", s.sid, time.monotonic() - s.created)

    async def _kill(self, s: Session) -> None:
        proc = s.proc
        if proc is None or proc.returncode is not None:
            return
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=5)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()

    async def _probe(self, s: Session, positions) -> None:
        positions = list(positions)
        results = await asyncio.gather(*(_rtsp_ok(s.sources[p].url) for p in positions))
        for pos, ok in zip(positions, results):
            if ok:
                s.unavailable.discard(pos)
            else:
                s.unavailable.add(pos)
                logger.warning("sessão %s: %s sem resposta RTSP, entra como indisponível", s.sid, s.sources[pos].label)

    async def _supervise(self, s: Session) -> None:
        attempt = 0
        while not s.stopping:
            await self._resolve(s)
            await self._probe(s, s.sources)
            for pos in s.sources:
                (s.dir / f"status_{pos}.txt").write_text("")
            cmd = build_command(s, settings.TV_MOSAICO_FPS, settings.TV_MOSAICO_BITRATE, settings.TV_MOSAICO_ROTULOS,
                                settings.TV_MOSAICO_HW_DECODE, settings.TV_MOSAICO_SEGMENTO_S)
            logger.info("sessão %s: iniciando ffmpeg: %s", s.sid, redact(s, " ".join(cmd)))
            s.started_at = time.monotonic()
            s.started_wall = time.time()
            s.proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            s._cpu_sample = (time.monotonic(), 0)
            readers = [asyncio.create_task(t) for t in (
                self._read_stderr(s), self._watch_first_segment(s), self._recheck(s), self._watch_stall(s))]
            rc = await s.proc.wait()
            for task in readers:
                task.cancel()
            if s.stopping:
                return
            if s.restart_requested:
                s.restart_requested = False
                attempt = 0
                continue
            ran = time.monotonic() - s.started_at
            s.last_error = redact(s, " | ".join(s._stderr))[-500:]
            s.restarts += 1
            if s.hw != "none" and ran < HW_FALLBACK_SECONDS and settings.TV_STREAM_HWACCEL.lower() == "auto":
                logger.warning("sessão %s: encoder %s caiu em %.0fs (código %s): %s — caindo para software",
                               s.sid, s.hw, ran, rc, s.last_error)
                s.hw = "none"
                continue
            if ran > STABLE_SECONDS:
                attempt = 0
            delay = RESTART_BACKOFF[min(attempt, len(RESTART_BACKOFF) - 1)]
            attempt += 1
            logger.warning("sessão %s: ffmpeg saiu (código %s, %.0fs no ar): %s — reiniciando em %ds",
                           s.sid, rc, ran, s.last_error, delay)
            await asyncio.sleep(delay)

    async def _read_stderr(self, s: Session) -> None:
        buf = b""
        while True:
            chunk = await s.proc.stderr.read(4096)
            if not chunk:
                return
            buf += chunk
            *lines, buf = re.split(rb"[\r\n]", buf)
            for raw in lines:
                line = raw.decode(errors="ignore").strip()
                if not line:
                    continue
                match = re.search(r"speed=\s*([\d.]+)x", line)
                if match:
                    s.speed = float(match.group(1))
                    continue
                ended = INPUT_END_RE.search(line)
                if ended:
                    self._mark_dropped(s, int(ended.group(1)), line)
                if not line.startswith("frame="):
                    line = redact(s, line)   # nada do stderr fica guardado ou logado sem redação
                    s._stderr.append(line)
                    logger.debug("sessão %s ffmpeg: %s", s.sid, line)

    def _mark_dropped(self, s: Session, pos: int, line: str) -> None:
        """Entrada `pos` terminou no meio da sessão: só esse quadro congela."""
        if pos not in s.sources or pos in s.unavailable:
            return
        s.unavailable.add(pos)
        (s.dir / f"status_{pos}.txt").write_text(DROPPED_TEXT)
        logger.warning("sessão %s: %s caiu (%s); quadro congelado, as outras seguem. Novo teste em %ds",
                       s.sid, s.sources[pos].label, redact(s, line)[-160:], settings.TV_MOSAICO_RECHECK_SECONDS)

    async def _watch_stall(self, s: Session) -> None:
        """Rede de segurança: se o playlist parar de mudar, o ffmpeg travou inteiro."""
        playlist = s.dir / "index.m3u8"
        while True:
            await asyncio.sleep(2)
            try:
                mtime = playlist.stat().st_mtime
            except OSError:
                continue
            if mtime >= s.started_wall and time.time() - mtime > STALL_SECONDS:
                logger.warning("sessão %s: vídeo parado há mais de %ds, reiniciando o ffmpeg", s.sid, STALL_SECONDS)
                s._stderr.append(f"vídeo parado há mais de {STALL_SECONDS}s")
                await self._kill(s)
                return

    async def _watch_first_segment(self, s: Session) -> None:
        playlist = s.dir / "index.m3u8"
        while s.first_segment_seconds is None:
            if playlist.exists() and ".ts" in playlist.read_text(errors="ignore"):
                s.first_segment_seconds = round(time.monotonic() - s.created, 1)
                logger.info("sessão %s: primeiro segmento em %.1fs", s.sid, s.first_segment_seconds)
                return
            await asyncio.sleep(0.2)

    async def _recheck(self, s: Session) -> None:
        while True:
            await asyncio.sleep(settings.TV_MOSAICO_RECHECK_SECONDS)
            resolved = await self._resolve(s)       # DVRweb voltou a entregar a URL de alguma posição?
            if not s.unavailable and not resolved:
                continue
            before = set(s.unavailable)
            if before:
                await self._probe(s, before)
            if resolved or s.unavailable != before:
                logger.info("sessão %s: câmera voltou, reiniciando o mosaico", s.sid)
                s.restart_requested = True
                await self._kill(s)
                return

    async def _reap_loop(self) -> None:
        while True:
            await asyncio.sleep(5)
            now = time.monotonic()
            for s in list(self.sessions.values()):
                if now - s.last_access > IDLE_SECONDS:
                    logger.info("sessão %s: ninguém buscou o playlist em %ds", s.sid, IDLE_SECONDS)
                    await self.stop(s)
                else:
                    self._sample_usage(s, now)

    def _sample_usage(self, s: Session, now: float) -> None:
        if s.proc is None or s.proc.returncode is not None:
            return
        try:
            stat = Path(f"/proc/{s.proc.pid}/stat").read_text().rsplit(")", 1)[1].split()
            ticks = int(stat[11]) + int(stat[12])        # utime + stime
            rss_pages = int(Path(f"/proc/{s.proc.pid}/statm").read_text().split()[1])
        except (OSError, IndexError, ValueError):
            return
        last_t, last_ticks = s._cpu_sample
        if last_ticks and now > last_t:
            s.cpu_pct = (ticks - last_ticks) / CLK_TCK / (now - last_t) * 100
        s._cpu_sample = (now, ticks)
        s.rss_mb = rss_pages * os.sysconf("SC_PAGE_SIZE") / 1048576
        s.bitrate_kbps = measure_bitrate(s.dir / "index.m3u8") or s.bitrate_kbps


def measure_bitrate(playlist: Path) -> Optional[int]:
    """Bitrate real do que o encoder gerou: bytes dos segmentos do playlist / soma dos EXTINF."""
    try:
        lines = playlist.read_text().splitlines()
    except OSError:
        return None
    bits = seconds = 0.0
    duration = None
    for line in lines:
        if line.startswith("#EXTINF:"):
            duration = float(line[8:].split(",")[0])
        elif duration is not None and line and not line.startswith("#"):
            try:
                bits += (playlist.parent / line).stat().st_size * 8
                seconds += duration
            except OSError:
                pass  # apagado pelo delete_segments entre a leitura e o stat
            duration = None
    return round(bits / seconds / 1000) if seconds > 0 else None


manager = SessionManager()
