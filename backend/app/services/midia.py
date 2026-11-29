"""MediaWeb no servidor: recebimento dos arquivos, versões finais (renditions) e fila.

O servidor é fraco, então toda conversão acontece UMA vez, no envio/salvamento, numa
fila em background (um item por vez, `nice -n 19`). A TV só baixa arquivos prontos:
imagem já no tamanho da tela e girada; vídeo H.264 MP4 com faststart, girado, até
1080p e nunca acima do original. Arquivos com nome = sha256 do conteúdo.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import redact
from app.models.midia import Midia, Rendition, TvMidiaItem
from app.models.tv import Tv, TvFormato, TvOrientacao

logger = logging.getLogger("tvsweb.mediaweb")

EXT_IMAGEM = {"jpg": "jpg", "jpeg": "jpg", "png": "png", "webp": "webp"}
EXT_VIDEO = {"mp4": "mp4", "mov": "mov"}
CODECS_IMAGEM = {"mjpeg", "png", "webp"}
RESOLUCAO_PADRAO = (1920, 1080)
RENDER_NODE = "/dev/dri/renderD128"
SHA_RE = re.compile(r"^[a-f0-9]{64}$")


class MidiaInvalida(Exception):
    """Arquivo recusado no envio (tipo, tamanho ou conteúdo)."""


# ----------------------------------------------------------------- pastas

def base_dir() -> Path:
    return Path(settings.MEDIAWEB_DIR)


def originais_dir() -> Path:
    return base_dir() / "originais"


def thumbs_dir() -> Path:
    return base_dir() / "thumbs"


def tmp_dir() -> Path:
    return base_dir() / "tmp"


def preparar_pastas() -> None:
    for d in (base_dir(), originais_dir(), thumbs_dir(), tmp_dir()):
        d.mkdir(parents=True, exist_ok=True)
    for sobra in tmp_dir().iterdir():   # restos de envio/conversão interrompidos
        sobra.unlink(missing_ok=True)


def original_path(m: Midia) -> Path:
    return originais_dir() / f"{m.sha256}.{m.ext}"


def thumb_path(m: Midia) -> Path:
    return thumbs_dir() / f"{m.sha256}.jpg"


def rendition_path(sha: str, ext: str) -> Path:
    return base_dir() / f"{sha}.{ext}"


def disco() -> dict:
    uso = shutil.disk_usage(base_dir())
    pct = round(uso.used / uso.total * 100, 1)
    ocupado_mediaweb = sum(f.stat().st_size for f in base_dir().rglob("*") if f.is_file())
    return {"total_gb": round(uso.total / 1e9, 1), "livre_gb": round(uso.free / 1e9, 1), "uso_pct": pct,
            "mediaweb_mb": round(ocupado_mediaweb / 1e6, 1), "alerta": pct >= settings.MEDIAWEB_DISCO_ALERTA_PCT}


# ----------------------------------------------------------------- recebimento

async def _run(*args: str, timeout: float = 60.0) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, b"", b"tempo esgotado"
    return proc.returncode, out, err


async def probe(path: Path) -> dict:
    rc, out, _ = await _run("ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path))
    if rc != 0:
        raise MidiaInvalida("o arquivo não é uma imagem ou vídeo legível")
    return json.loads(out or b"{}")


def _info(tipo: str, meta: dict) -> dict:
    streams = meta.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is None:
        raise MidiaInvalida("nenhuma imagem/vídeo dentro do arquivo")
    if tipo == "imagem" and video.get("codec_name") not in CODECS_IMAGEM:
        raise MidiaInvalida(f"imagem em formato não aceito ({video.get('codec_name')})")
    if tipo == "video" and video.get("codec_name") in CODECS_IMAGEM:
        raise MidiaInvalida("o arquivo é uma imagem, não um vídeo")
    largura, altura = int(video.get("width") or 0), int(video.get("height") or 0)
    if largura <= 0 or altura <= 0:
        raise MidiaInvalida("o arquivo não é uma imagem ou vídeo válido")
    rot = _rotacao_do_arquivo(video)
    if rot in (90, 270):   # vídeo de celular gravado em pé: o ffmpeg já desgira ao decodificar
        largura, altura = altura, largura
    duracao = float(meta.get("format", {}).get("duration") or video.get("duration") or 0) or None
    return {
        "largura": largura, "altura": altura,
        "duracao_s": round(duracao, 2) if tipo == "video" and duracao else None,
        "tem_audio": tipo == "video" and any(s.get("codec_type") == "audio" for s in streams),
        "tem_alfa": tipo == "imagem" and any(c in (video.get("pix_fmt") or "") for c in ("rgba", "ya", "yuva", "argb", "bgra")),
    }


def _rotacao_do_arquivo(video: dict) -> int:
    for sd in video.get("side_data_list", []) or []:
        if "rotation" in sd:
            return abs(int(float(sd["rotation"]))) % 360
    tag = (video.get("tags") or {}).get("rotate")
    return abs(int(tag)) % 360 if tag else 0


def tipo_por_nome(nome: str) -> tuple[str, str]:
    ext = nome.rsplit(".", 1)[-1].lower() if "." in nome else ""
    if ext in EXT_IMAGEM:
        return "imagem", EXT_IMAGEM[ext]
    if ext in EXT_VIDEO:
        return "video", EXT_VIDEO[ext]
    raise MidiaInvalida("tipo não aceito: envie jpg, png, webp, mp4 ou mov")


async def receber(db: Session, nome: str, chunks, enviado_por: Optional[str]) -> Midia:
    """Grava o arquivo (calculando o sha256 no caminho), confere o conteúdo com o ffprobe,
    gera a miniatura e devolve a Midia. O mesmo arquivo enviado duas vezes vira uma só."""
    tipo, ext = tipo_por_nome(nome)
    limite = settings.MEDIAWEB_MAX_UPLOAD_MB * 1024 * 1024
    preparar_dirs_tmp = tmp_dir()
    preparar_dirs_tmp.mkdir(parents=True, exist_ok=True)
    tmp = preparar_dirs_tmp / f"envio_{os.getpid()}_{time.monotonic_ns()}.{ext}"
    h, tamanho = hashlib.sha256(), 0
    try:
        with tmp.open("wb") as f:
            async for chunk in chunks:
                tamanho += len(chunk)
                if tamanho > limite:
                    raise MidiaInvalida(f"arquivo maior que {settings.MEDIAWEB_MAX_UPLOAD_MB} MB")
                h.update(chunk)
                f.write(chunk)
        if tamanho == 0:
            raise MidiaInvalida("arquivo vazio")
        sha = h.hexdigest()
        existente = db.query(Midia).filter(Midia.sha256 == sha).first()
        if existente:
            return existente
        info = _info(tipo, await probe(tmp))
        m = Midia(sha256=sha, nome_original=nome[:255], tipo=tipo, ext=ext, tamanho_bytes=tamanho,
                  enviado_por=enviado_por, **info)
        os.replace(tmp, original_path(m))
        # a miniatura obriga o ffmpeg a decodificar de verdade: arquivo com extensão de
        # imagem mas conteúdo qualquer cai aqui e é recusado
        if not await gerar_thumb(m):
            original_path(m).unlink(missing_ok=True)
            raise MidiaInvalida("o arquivo não pôde ser lido como imagem/vídeo")
        db.add(m)
        db.commit()
        db.refresh(m)
        logger.info("mídia recebida: %s %s (%d KB) por %s", tipo, sha[:12], tamanho // 1024, enviado_por or "?")
        return m
    finally:
        tmp.unlink(missing_ok=True)


async def gerar_thumb(m: Midia) -> bool:
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    if m.tipo == "video":
        args += ["-ss", str(min(1.0, (m.duracao_s or 0) / 2))]
    args += ["-i", str(original_path(m)), "-frames:v", "1", "-vf", "scale=320:320:force_original_aspect_ratio=decrease",
             "-q:v", "4", str(thumb_path(m))]
    rc, _, err = await _run(*args, timeout=60)
    if rc != 0 or not thumb_path(m).exists() or thumb_path(m).stat().st_size == 0:
        logger.warning("miniatura de %s falhou: %s", m.sha256[:12], err.decode(errors="ignore")[-200:])
        thumb_path(m).unlink(missing_ok=True)
        return False
    return True


# ----------------------------------------------------------------- renditions

@dataclass(frozen=True)
class Alvo:
    """Para que tela gerar: resolução física da TV (sempre deitada) + orientação + formato + áudio."""
    largura: int
    altura: int
    orientacao: str
    formato: str
    com_audio: bool

    @property
    def chave(self) -> str:
        return f"{self.largura}x{self.altura}|{self.orientacao}|{self.formato}|{'som' if self.com_audio else 'mudo'}"


def resolucao_da_tv(tv: Tv) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{3,4})x(\d{3,4})", tv.resolucao or "")
    if not m:
        return RESOLUCAO_PADRAO
    w, h = int(m.group(1)), int(m.group(2))
    return (w, h) if w >= h else (h, w)


def alvo_do_item(tv: Tv, item: TvMidiaItem, midia: Midia) -> Alvo:
    w, h = resolucao_da_tv(tv)
    formato = item.formato or tv.formato_padrao or TvFormato.AJUSTAR.value
    com_audio = midia.tipo == "video" and midia.tem_audio and bool(item.com_audio)
    return Alvo(w, h, tv.orientacao or TvOrientacao.HORIZONTAL.value, formato, com_audio)


def _par(n: float) -> int:
    return max(2, int(round(n / 2)) * 2)


def tela_logica(alvo: Alvo, midia: Midia) -> tuple[int, int, int, int]:
    """(largura, altura) do quadro em pé/deitado como o público vê e o quadro final
    (físico, deitado) que a TV recebe. Vídeo: até MEDIAWEB_MAX_ALTURA e nunca maior
    que o original (a Roku amplia na tela)."""
    w, h = alvo.largura, alvo.altura
    if midia.tipo == "video" and h > settings.MEDIAWEB_MAX_ALTURA:
        w, h = _par(w * settings.MEDIAWEB_MAX_ALTURA / h), settings.MEDIAWEB_MAX_ALTURA
    vertical = alvo.orientacao in (TvOrientacao.VERTICAL.value, TvOrientacao.VERTICAL_INVERTIDA.value)
    cw, ch = (h, w) if vertical else (w, h)
    if midia.tipo == "video" and midia.largura and midia.altura:
        f = min(1.0, max(midia.largura / cw, midia.altura / ch))
        cw, ch = _par(cw * f), _par(ch * f)
    fw, fh = (ch, cw) if vertical else (cw, ch)
    return cw, ch, fw, fh


GIRO = {
    TvOrientacao.HORIZONTAL.value: "",
    TvOrientacao.HORIZONTAL_INVERTIDA.value: "hflip,vflip",
    # TV girada 90° no horário: a imagem gira 90° no anti-horário para ficar de pé
    TvOrientacao.VERTICAL.value: "transpose=cclock",
    TvOrientacao.VERTICAL_INVERTIDA.value: "transpose=clock",
}


def filtro(alvo: Alvo, midia: Midia) -> str:
    """filter_complex: [0:v] -> [out] no tamanho final, já girado."""
    cw, ch, _, _ = tela_logica(alvo, midia)
    if alvo.formato == TvFormato.PREENCHER.value:
        cadeia = f"[0:v]scale={cw}:{ch}:force_original_aspect_ratio=increase,crop={cw}:{ch},setsar=1[q]"
    else:
        # fundo: a própria mídia ampliada, cortada e desfocada (desfoque feito em 1/4 do tamanho, mais barato)
        bw, bh = _par(cw / 4), _par(ch / 4)
        cadeia = (f"[0:v]split=2[a][b];"
                  f"[a]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},boxblur=10:2,scale={cw}:{ch},setsar=1[bg];"
                  f"[b]scale={cw}:{ch}:force_original_aspect_ratio=decrease,setsar=1[fg];"
                  f"[bg][fg]overlay=(W-w)/2:(H-h)/2[q]")
    giro = GIRO[alvo.orientacao]
    return cadeia + (f";[q]{giro}[out]" if giro else ";[q]null[out]")


def _bitrate_k(altura_final: int) -> int:
    lado = altura_final
    return 6000 if lado >= 1000 else 4000 if lado >= 700 else 2000


def comando(alvo: Alvo, midia: Midia, entrada: Path, saida: Path, hw: str = "none") -> list[str]:
    """Comando ffmpeg da rendition (separado para teste, sem ffmpeg)."""
    args = ["nice", "-n", "19", "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y"]
    grafo = filtro(alvo, midia)
    if midia.tipo == "imagem":
        args += ["-i", str(entrada), "-filter_complex", grafo, "-map", "[out]", "-frames:v", "1"]
        args += ["-pix_fmt", "rgba"] if saida.suffix == ".png" else ["-q:v", "2"]
        return args + [str(saida)]
    _, _, fw, fh = tela_logica(alvo, midia)
    br = _bitrate_k(min(fw, fh))
    args += ["-progress", "pipe:1", "-stats_period", "2"]
    if hw == "vaapi":
        args += ["-vaapi_device", RENDER_NODE]
        grafo = grafo.replace("[out]", "[sw]") + ";[sw]format=nv12,hwupload[out]"
        video = ["-c:v", "h264_vaapi", "-profile:v", "high", "-b:v", f"{br}k", "-maxrate", f"{br}k"]
    else:
        video = ["-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high", "-crf", "23",
                 "-maxrate", f"{br}k", "-bufsize", f"{2 * br}k", "-pix_fmt", "yuv420p"]
    audio = ["-c:a", "aac", "-b:a", "128k", "-ac", "2", "-map", "0:a:0?"] if alvo.com_audio else ["-an"]
    return args + ["-i", str(entrada), "-filter_complex", grafo, "-map", "[out]", *audio, *video,
                   "-fpsmax", "30", "-movflags", "+faststart", str(saida)]


def ext_da_rendition(midia: Midia) -> str:
    if midia.tipo == "video":
        return "mp4"
    return "png" if midia.tem_alfa else "jpg"


def garantir_renditions(db: Session, tv: Tv, resetar_erros: bool = False) -> int:
    """Põe na fila as renditions que faltam para a playlist da TV. Devolve quantas novas."""
    novas = 0
    for item in tv.midia_itens:
        alvo = alvo_do_item(tv, item, item.midia)
        r = db.query(Rendition).filter(Rendition.midia_id == item.midia_id, Rendition.chave == alvo.chave).first()
        if r is None:
            db.add(Rendition(midia_id=item.midia_id, chave=alvo.chave, status="pendente"))
            novas += 1
        elif resetar_erros and r.status == "erro":
            r.status, r.erro, r.progresso = "pendente", None, 0
            novas += 1
        elif r.status == "pronta" and not rendition_path(r.sha256, r.ext).exists():
            r.status, r.progresso = "pendente", 0   # arquivo sumiu do disco: gera de novo
            novas += 1
    db.flush()
    return novas


def rendition_do_item(db: Session, tv: Tv, item: TvMidiaItem) -> Optional[Rendition]:
    alvo = alvo_do_item(tv, item, item.midia)
    return db.query(Rendition).filter(Rendition.midia_id == item.midia_id, Rendition.chave == alvo.chave).first()


def situacao_playlist(db: Session, tv: Tv) -> dict:
    """Quanto da playlist da TV já está pronto (para o painel e para o /me/config)."""
    total = prontas = erros = 0
    progresso = []
    mensagens = []
    for item in tv.midia_itens:
        total += 1
        r = rendition_do_item(db, tv, item)
        if r is None or r.status in ("pendente", "processando"):
            progresso.append(r.progresso if r else 0)
        elif r.status == "pronta":
            prontas += 1
        else:
            erros += 1
            mensagens.append(f"{item.midia.nome_original}: {r.erro or 'erro'}")
    processando = total - prontas - erros
    return {"total": total, "prontas": prontas, "erros": erros, "processando": processando,
            "progresso": round(sum(progresso) / len(progresso)) if progresso else 100,
            "pronta": processando == 0, "mensagens_erro": mensagens[:3]}


ONLINE = "online"


def status_mediaweb(online: bool, playlist_version: int, playlist_confirmada: Optional[int]) -> str:
    """offline (sem heartbeat há mais de 2 min) | atualizada (a TV confirmou a versão atual)
    | desatualizada (o servidor tem versão mais nova que a confirmada)."""
    if not online:
        return "offline"
    return "atualizada" if playlist_confirmada is not None and playlist_confirmada >= playlist_version else "desatualizada"


# ----------------------------------------------------------------- fila

async def detectar_hw() -> str:
    pedido = settings.MEDIAWEB_HWACCEL.lower()
    if pedido != "auto":
        return pedido
    if not os.path.exists(RENDER_NODE):
        return "none"
    rc, _, _ = await _run("ffmpeg", "-hide_banner", "-loglevel", "error", "-vaapi_device", RENDER_NODE,
                          "-f", "lavfi", "-i", "color=c=black:s=640x360:r=15", "-t", "1",
                          "-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi", "-f", "null", "-", timeout=30)
    return "vaapi" if rc == 0 else "none"


class Fila:
    """Converte uma rendition por vez, na ordem de chegada. Roda dentro da API."""

    def __init__(self) -> None:
        self.hw = "none"
        self.atual: Optional[int] = None

    async def loop(self, session_factory) -> None:
        preparar_pastas()
        self.hw = await detectar_hw()
        logger.info("fila da MediaWeb: encoder de vídeo %s", "VAAPI" if self.hw == "vaapi" else "software (libx264)")
        while True:
            try:
                trabalhou = await self.um(session_factory)
            except Exception:  # noqa: BLE001 — a fila não pode morrer por causa de um arquivo
                logger.exception("fila da MediaWeb: erro inesperado")
                trabalhou = False
            if not trabalhou:
                await asyncio.sleep(2)

    async def um(self, session_factory) -> bool:
        db = session_factory()
        try:
            r = db.query(Rendition).filter(Rendition.status == "pendente").order_by(Rendition.id).first()
            if r is None:
                return False
            r.status, r.progresso, r.erro = "processando", 0, None
            db.commit()
            self.atual = r.id
            await self.converter(db, r)
            return True
        finally:
            self.atual = None
            db.close()

    async def converter(self, db: Session, r: Rendition) -> None:
        midia = r.midia
        w, h = (int(x) for x in r.chave.split("|")[0].split("x"))
        orientacao, formato, audio = r.chave.split("|")[1:]
        alvo = Alvo(w, h, orientacao, formato, audio == "som")
        ext = ext_da_rendition(midia)
        saida = tmp_dir() / f"rend_{r.id}.{ext}"
        inicio = time.monotonic()
        hw = self.hw if midia.tipo == "video" else "none"
        rc, err = await self._ffmpeg(db, r, comando(alvo, midia, original_path(midia), saida, hw), midia)
        if rc != 0 and hw == "vaapi":
            logger.warning("rendition %s: VAAPI falhou, tentando em software: %s", r.id, err[-200:])
            rc, err = await self._ffmpeg(db, r, comando(alvo, midia, original_path(midia), saida, "none"), midia)
        if rc != 0:
            saida.unlink(missing_ok=True)
            r.status, r.erro = "erro", redact(err.strip())[-300:] or f"ffmpeg saiu com código {rc}"
            db.commit()
            logger.warning("rendition %s (%s) falhou: %s", r.id, r.chave, r.erro)
            return
        sha = _sha256(saida)
        destino = rendition_path(sha, ext)
        if destino.exists():
            saida.unlink()
        else:
            os.replace(saida, destino)
        r.status, r.progresso, r.sha256, r.ext = "pronta", 100, sha, ext
        r.tamanho_bytes, r.segundos_conversao = destino.stat().st_size, round(time.monotonic() - inicio, 1)
        db.commit()
        logger.info("rendition %s pronta: %s %s em %.1fs (%d KB)", r.id, midia.tipo, r.chave, r.segundos_conversao,
                    r.tamanho_bytes // 1024)

    async def _ffmpeg(self, db: Session, r: Rendition, args: list[str], midia: Midia) -> tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        duracao_us = (midia.duracao_s or 0) * 1_000_000
        ultimo = 0.0

        async def progresso():
            nonlocal ultimo
            while True:
                linha = await proc.stdout.readline()
                if not linha:
                    return
                m = re.match(rb"out_time_us=(\d+)", linha)
                if m and duracao_us:
                    pct = min(99, int(int(m.group(1)) / duracao_us * 100))
                    if time.monotonic() - ultimo > 2:
                        ultimo = time.monotonic()
                        r.progresso = pct
                        db.commit()

        tarefa = asyncio.create_task(progresso())
        err = await proc.stderr.read()
        rc = await proc.wait()
        await tarefa
        return rc, err.decode(errors="ignore")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for bloco in iter(lambda: f.read(1024 * 1024), b""):
            h.update(bloco)
    return h.hexdigest()


fila = Fila()
