"""MediaWeb: status por TV, versões finais (renditions) com ffmpeg de verdade em mídias
pequenas geradas na hora, fluxo painel -> TV e a rota pública de arquivos."""
import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from app.core.config import settings
from app.models.midia import Midia, Rendition
from app.services import midia as mw
from tests.test_tvs import ADMIN, _pair


def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def _probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(path)],
                         check=True, capture_output=True).stdout
    streams = json.loads(out)["streams"]
    v = next(s for s in streams if s["codec_type"] == "video")
    return v["width"], v["height"], v["codec_name"], any(s["codec_type"] == "audio" for s in streams)


def _pixel(path, x, y):
    """Cor (r, g, b) de um pixel da imagem final."""
    w, h, _, _ = _probe(path)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         check=True, capture_output=True).stdout
    i = (y * w + x) * 3
    return tuple(raw[i:i + 3])


@pytest.fixture()
def pasta(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "MEDIAWEB_DIR", str(tmp_path / "midia"))
    mw.preparar_pastas()
    return tmp_path


def _marcada(pasta, nome, tamanho):
    """Cinza com um quadrado vermelho no canto superior esquerdo (marca para conferir o giro)."""
    p = pasta / nome
    _ffmpeg("-f", "lavfi", "-i", f"color=c=gray:s={tamanho}", "-f", "lavfi", "-i", "color=c=red:s=60x60",
            "-filter_complex", "[0][1]overlay=0:0", "-frames:v", "1", str(p))
    return p


@pytest.fixture()
def imagem(pasta):
    return _marcada(pasta, "teste.png", "480x270")          # 16:9, como a tela deitada


@pytest.fixture()
def imagem_em_pe(pasta):
    return _marcada(pasta, "em_pe.png", "270x480")          # 9:16, como a tela em pé


@pytest.fixture()
def video(pasta):
    """2 s, 640x360, com trilha de áudio."""
    p = pasta / "teste.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=s=640x360:r=15", "-f", "lavfi", "-i", "sine=f=440", "-t", "2",
            "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(p))
    return p


def _receber(db, path):
    async def chunks():
        yield path.read_bytes()

    return asyncio.run(mw.receber(db, path.name, chunks(), "administrador"))


def _converter(db, midia, alvo):
    r = Rendition(midia_id=midia.id, chave=alvo.chave, status="processando")
    db.add(r)
    db.commit()
    asyncio.run(mw.Fila().converter(db, r))
    assert r.status == "pronta", r.erro
    return mw.rendition_path(r.sha256, r.ext), r


# ------------------------------------------------------------------ status

def test_status_offline_desatualizada_atualizada():
    assert mw.status_mediaweb(False, 5, 5) == "offline"          # sem heartbeat há mais de 2 min
    assert mw.status_mediaweb(True, 5, None) == "desatualizada"  # nunca confirmou
    assert mw.status_mediaweb(True, 6, 5) == "desatualizada"     # servidor tem versão mais nova
    assert mw.status_mediaweb(True, 6, 6) == "atualizada"


# ------------------------------------------------------------------ renditions

def test_recebe_imagem_e_recusa_conteudo_falso(db_session, imagem, pasta):
    db, _ = db_session
    m = _receber(db, imagem)
    assert (m.tipo, m.largura, m.altura, m.ext) == ("imagem", 480, 270, "png")
    assert mw.original_path(m).exists() and mw.thumb_path(m).exists()
    assert _receber(db, imagem).id == m.id                       # mesmo arquivo de novo: a mesma mídia
    falso = pasta / "virus.jpg"
    falso.write_bytes(b"MZ isto nao e uma imagem")
    with pytest.raises(mw.MidiaInvalida):
        _receber(db, falso)
    with pytest.raises(mw.MidiaInvalida):
        mw.tipo_por_nome("planilha.xlsx")


def test_imagem_preencher_e_ajustar_no_tamanho_da_tela(db_session, imagem, imagem_em_pe):
    db, _ = db_session
    m = _receber(db, imagem)
    out, _ = _converter(db, m, mw.Alvo(1920, 1080, "horizontal", "preencher", False))
    assert _probe(out)[:2] == (1920, 1080)
    assert _pixel(out, 10, 10)[0] > 200                          # a marca vermelha no canto
    # imagem em pé numa tela deitada: ajustar mostra inteira, com fundo desfocado nas laterais;
    # preencher ocupa a tela cortando em cima e embaixo
    em_pe = _receber(db, imagem_em_pe)
    out, _ = _converter(db, em_pe, mw.Alvo(1920, 1080, "horizontal", "ajustar", False))
    assert _probe(out)[:2] == (1920, 1080)
    r, g, b = _pixel(out, 5, 540)
    assert abs(r - g) < 40 and r > 60                            # lateral: cinza borrado (não preto, não a marca)
    assert _pixel(out, 660, 10)[0] > 200                         # a imagem inteira no centro, com a marca no canto dela
    out, _ = _converter(db, em_pe, mw.Alvo(1920, 1080, "horizontal", "preencher", False))
    assert _pixel(out, 10, 10)[0] < 200                          # cortou o topo: a marca saiu da tela


def test_imagem_girada_conforme_a_orientacao(db_session, imagem, imagem_em_pe):
    db, _ = db_session
    deitada, em_pe = _receber(db, imagem), _receber(db, imagem_em_pe)
    # o quadro final é sempre o da TV deitada (1920x1080); o conteúdo vem girado
    casos = {
        "horizontal_invertida": (deitada, (1910, 1070)),   # canto sup. esq. vai para o inf. dir.
        "vertical": (em_pe, (10, 1070)),                   # TV girada 90° no horário: aparece embaixo à esquerda
        "vertical_invertida": (em_pe, (1910, 10)),         # 270°: em cima à direita
    }
    for orientacao, (m, (x, y)) in casos.items():
        out, _ = _converter(db, m, mw.Alvo(1920, 1080, orientacao, "preencher", False))
        assert _probe(out)[:2] == (1920, 1080), orientacao
        assert _pixel(out, x, y)[0] > 200 and _pixel(out, x, y)[1] < 80, orientacao


def test_video_sem_aumentar_girado_e_com_ou_sem_audio(db_session, video):
    db, _ = db_session
    m = _receber(db, video)
    assert (m.tipo, m.tem_audio, round(m.duracao_s)) == ("video", True, 2)
    out, r = _converter(db, m, mw.Alvo(1920, 1080, "horizontal", "ajustar", False))
    assert _probe(out) == (640, 360, "h264", False)              # nunca maior que o original; silenciado = sem trilha
    assert r.segundos_conversao is not None
    out, _ = _converter(db, m, mw.Alvo(1920, 1080, "vertical", "preencher", True))
    w, h, codec, audio = _probe(out)
    assert (w, h, codec, audio) == (1138, 640, "h264", True)     # quadro deitado com o conteúdo em pé; com som
    with open(out, "rb") as f:
        assert b"moov" in f.read(4096)                           # faststart: índice no começo do arquivo


def test_comando_de_video_com_vaapi_e_nice(db_session, video):
    db, _ = db_session
    m = _receber(db, video)
    alvo = mw.Alvo(1920, 1080, "vertical_invertida", "ajustar", False)
    cmd = mw.comando(alvo, m, Path("/in.mp4"), Path("/out.mp4"), hw="vaapi")
    assert cmd[:3] == ["nice", "-n", "19"] and "h264_vaapi" in cmd and "-an" in cmd
    grafo = cmd[cmd.index("-filter_complex") + 1]
    assert "transpose=clock" in grafo and "boxblur" in grafo and grafo.endswith("format=nv12,hwupload[out]")
    assert "+faststart" in cmd


# ------------------------------------------------------------------ fluxo painel -> TV

def test_fluxo_salvar_forcar_e_confirmar(client, db_session, imagem, pasta):
    _, TestingSession = db_session
    tv, token = _pair(client)
    h = {"X-TV-Token": token}
    with imagem.open("rb") as f:
        up = client.post("/api/v1/mediaweb/midias", files={"arquivo": ("aviso.png", f, "image/png")}, headers=ADMIN)
    assert up.status_code == 201
    assert client.post("/api/v1/mediaweb/midias", files={"arquivo": ("x.png", b"oi", "image/png")}).status_code == 403

    body = {"orientacao": "vertical", "formato_padrao": "ajustar", "ativar_mediaweb": True,
            "itens": [{"midia_id": up.json()["id"], "duracao_s": 8}]}
    salvo = client.put(f"/api/v1/mediaweb/tvs/{tv['id']}", json=body, headers=ADMIN).json()
    assert salvo["modo"] == "mediaweb" and salvo["playlist_version"] == 1 and salvo["situacao"]["processando"] == 1

    cfg = client.get("/api/v1/app/me/config", headers=h).json()
    assert cfg["modo"] == "mediaweb" and cfg["pronta"] is False and cfg["itens"] == []   # ainda convertendo

    assert asyncio.run(mw.Fila().um(TestingSession)) is True     # a fila converte a imagem
    cfg = client.get("/api/v1/app/me/config", headers={**h, "X-Forwarded-Prefix": "/tv"}).json()
    assert cfg["pronta"] is True and cfg["orientacao"] == "vertical" and cfg["playlist_version"] == 1
    item = cfg["itens"][0]
    assert item["tipo"] == "imagem" and item["duracao_s"] == 8 and item["url"].startswith("/tv/api/v1/app/midia/")

    # status: TV online sem confirmar = desatualizada; confirmou = atualizada; forçar = desatualizada de novo
    def status():
        return next(t for t in client.get("/api/v1/mediaweb/tvs").json()["tvs"] if t["id"] == tv["id"])

    hb = client.post("/api/v1/app/me/heartbeat", headers=h, json={"resolucao": "1920x1080"}).json()
    assert hb["playlist_version"] == 1 and status()["status"] == "desatualizada"
    client.post("/api/v1/app/me/heartbeat", headers=h, json={"playlist_version": 1, "tocando_agora": item["id"]})
    assert status()["status"] == "atualizada" and status()["tocando_agora"] == item["id"]
    assert client.post(f"/api/v1/mediaweb/tvs/{tv['id']}/forcar", headers=ADMIN).json()["playlist_version"] == 2
    assert status()["status"] == "desatualizada"

    # arquivo pela rota pública, com Range
    nome = item["url"].rsplit("/", 1)[1]
    inteiro = client.get(f"/api/v1/app/midia/{nome}")
    assert inteiro.status_code == 200 and "immutable" in inteiro.headers["cache-control"]
    parte = client.get(f"/api/v1/app/midia/{nome}", headers={"Range": "bytes=10-19"})
    assert parte.status_code == 206 and parte.content == inteiro.content[10:20]
    assert parte.headers["content-range"] == f"bytes 10-19/{len(inteiro.content)}"
    assert client.get(f"/api/v1/app/midia/{nome}", headers={"Range": "bytes=999999999-"}).status_code == 416
    assert client.head(f"/api/v1/app/midia/{nome}").headers["content-length"] == str(len(inteiro.content))


def test_rota_de_midia_nao_deixa_escapar(client, db_session, imagem, pasta):
    db, TestingSession = db_session
    m = _receber(db, imagem)
    # o original não é servido (só renditions prontas, pelo hash)
    assert client.get(f"/api/v1/app/midia/{m.sha256}.png").status_code == 404
    for nome in ("../../etc/passwd", "..%2F..%2Fetc%2Fpasswd", f"originais%2F{m.sha256}.png", f"{m.sha256}.png%00.jpg",
                 "a" * 64 + ".exe", "A" * 64 + ".jpg", f"{m.sha256[:63]}.jpg"):
        assert client.get(f"/api/v1/app/midia/{nome}").status_code == 404, nome
    assert client.get(f"/api/v1/app/midia/originais/{m.sha256}.png").status_code == 404


def test_modo_propaganda_vira_mediaweb(client):
    tv, _ = _pair(client)
    r = client.put(f"/api/v1/tvs/{tv['id']}", json={"modo": "propaganda"}, headers=ADMIN)
    assert r.json()["modo"] == "mediaweb"


def test_midia_existente_aparece_com_disco(client, db_session, imagem, pasta):
    db, _ = db_session
    _receber(db, imagem)
    d = client.get("/api/v1/mediaweb/disco").json()
    assert {"uso_pct", "livre_gb", "mediaweb_mb", "alerta"} <= set(d) and isinstance(d["alerta"], bool)
    assert db.query(Midia).count() == 1
