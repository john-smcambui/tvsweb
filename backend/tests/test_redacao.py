"""Nada de senha de DVR em log ou mensagem de erro do ffmpeg/ffprobe do streamer."""
from pathlib import Path

from app.core.security import redact, secrets_from_url
from streamer import sessions as st

SENHA = "S3n@:ha/1%"  # @, :, / e % de propósito
URL = "rtsp://admin:S3n%40%3Aha%2F1%25@10.0.0.7:554/Streaming/Channels/302"   # como o DVRweb devolve


def test_userinfo_some_de_qualquer_url():
    assert "S3n" not in redact(f"[in#0/rtsp @ 0x55] Opening '{URL}' failed: 401")
    assert redact("rtsp://admin:p@ss@10.0.0.7/x") == "rtsp://***:***@10.0.0.7/x"   # "@" sem escapar
    assert redact("a rtsp://u:x@h1/1 b http://u:y@h2/2 c") == "a rtsp://***:***@h1/1 b http://***:***@h2/2 c"


def test_senha_tirada_da_url_cobre_texto_solto():
    segredos = secrets_from_url(URL)
    assert SENHA in segredos and "S3n%40%3Aha%2F1%25" in segredos
    for texto in (f"auth failed for admin/{SENHA}", "pass=S3n%40%3Aha%2F1%25"):
        assert "S3n" not in redact(texto, segredos)
    assert secrets_from_url("rtsp://10.0.0.7/sem-senha") == ()


def test_streamer_redige_comando_stderr_e_queda(tmp_path, caplog):
    s = st.Session(sid="cd" * 16, key="k", tiles=((0, 1, 1),), qualidade="sub", hw="none", dir=tmp_path)
    s.secrets.update(secrets_from_url(URL))
    s.sources = {0: st.Source(URL, "DVR Teste – Canal 3")}
    cmd = " ".join(st.build_command(s, fps=15, bitrate="2500k", rotulos=False))
    assert "S3n%40" in cmd and "S3n" not in st.redact(s, cmd)
    assert st.redact(s, f"erro com {SENHA} em texto puro") == "erro com *** em texto puro"
    with caplog.at_level("WARNING", logger="tv_streamer"):
        st.SessionManager()._mark_dropped(s, 0, f"[in#0/rtsp @ 0x1] Error during demuxing: Connection timed out {SENHA}")
    assert "caiu" in caplog.text and "S3n" not in caplog.text
    assert Path(tmp_path / "status_0.txt").exists()
