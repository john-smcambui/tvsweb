import asyncio
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.core.config import settings
from streamer import sessions as st
from tests.test_tvs import ADMIN, _add_dvr, _pair


def _session(hw, qualidade, unavailable=(), perfil="normal"):
    s = st.Session(sid="ab" * 16, key="k", tiles=((0, 1, 1), (1, 1, 2), (3, 1, 4)), qualidade=qualidade,
                   hw=hw, dir=Path("/hls/x"), perfil=perfil)
    s.sources = {p: st.Source(f"rtsp://u:p@10.0.0.1:554/Streaming/Channels/{c}02", f"DVR – Canal {c}") for p, _, c in s.tiles}
    s.unavailable = set(unavailable)
    return s


def test_comando_vaapi_sub_com_camera_offline_e_posicao_vazia():
    cmd = " ".join(st.build_command(_session("vaapi", "sub", unavailable={1}), fps=15, bitrate="2500k", rotulos=True))
    assert cmd.count("-i rtsp://") == 2                       # posição 1 offline e 2 vazia não abrem RTSP
    assert cmd.count("color=c=black:s=960x540:r=15") == 2
    assert "offline.txt" in cmd and "label_1.txt" in cmd       # offline: "Câmera indisponível" + rótulo
    assert "-hwaccel vaapi" not in cmd                          # sub: decode em CPU
    assert "xstack=inputs=4:layout=0_0|w0_0|0_h0|w0_h0" in cmd and "hwupload" in cmd
    assert "-c:v h264_vaapi" in cmd and "-b:v 2500k -maxrate 2500k -bufsize 5000k" in cmd
    assert "-g 15 -keyint_min 15 -sc_threshold 0" in cmd
    assert "-hls_time 1 -hls_list_size 6" in cmd and "delete_segments+independent_segments+omit_endlist" in cmd
    assert "-rtsp_transport tcp" in cmd and " -an " in cmd


def test_comando_main_decodifica_na_gpu_e_software_usa_x264():
    main = " ".join(st.build_command(_session("vaapi", "main"), fps=15, bitrate="4000k", rotulos=False))
    assert main.count("-hwaccel vaapi") == 3 and "scale_vaapi=w=960:h=540" in main
    assert "label_" not in main and "status_0.txt" in main   # sem rótulo, mas o aviso de sem sinal continua
    sw = " ".join(st.build_command(_session("none", "sub"), fps=12, bitrate="4000k", rotulos=True))
    assert "-c:v libx264 -preset veryfast -tune zerolatency" in sw and "hwupload" not in sw and "-g 12" in sw


@pytest.fixture()
def fake_manager(monkeypatch, tmp_path):
    """Manager sem ffmpeg/banco: _create só registra a sessão."""
    m = st.SessionManager()
    m.base = tmp_path

    def fake_create(tiles_t, qualidade, perfil):
        s = st.Session(sid=f"{len(m.sessions):032x}", key=st.session_key(tiles_t, qualidade, perfil), tiles=tiles_t,
                       qualidade=qualidade, hw="vaapi", dir=tmp_path, perfil=perfil)
        m.sessions[s.sid] = s
        m.by_key[s.key] = s.sid
        return s

    async def no_wait(s):
        return None

    monkeypatch.setattr(m, "_create", fake_create)
    monkeypatch.setattr(m, "_wait_ready", no_wait)
    monkeypatch.setattr(settings, "TV_MOSAICO_MAX_SESSOES", 2)
    monkeypatch.setattr(settings, "TV_MOSAICO_QUALIDADE_MAX", "main")
    return m


def test_sessoes_compartilhadas_limite_e_queda_para_sub(fake_manager):
    m = fake_manager
    run = asyncio.run
    a = [(0, 1, 1), (1, 1, 2)]
    s1, q1 = run(m.acquire(1, a, "sub"))
    s2, _ = run(m.acquire(2, list(reversed(a)), "sub"))           # mesmo mosaico, outra ordem: mesma sessão
    assert s1 is s2 and q1 == "sub" and s1.tv_ids == {1, 2}
    s3, _ = run(m.acquire(3, [(0, 1, 9)], "main"))
    assert len(m.sessions) == 2
    s4, q4 = run(m.acquire(4, a, "main"))                           # no limite: main cai para a sessão sub
    assert s4 is s1 and q4 == "sub"
    with pytest.raises(st.CapacityError):
        run(m.acquire(5, [(0, 1, 7)], "sub"))
    run(m.acquire(3, a, "sub"))                                     # TV troca de mosaico: sai da sessão antiga
    assert 3 not in s3.tv_ids and 3 in s1.tv_ids


def test_qualidade_max_sub(fake_manager, monkeypatch):
    monkeypatch.setattr(settings, "TV_MOSAICO_QUALIDADE_MAX", "sub")
    _, q = asyncio.run(fake_manager.acquire(1, [(0, 1, 1)], "main"))
    assert q == "sub"
    _, q = asyncio.run(fake_manager.acquire(2, [(0, 1, 2)], "main", exata=True))
    assert q == "main"


def test_me_stream(client, db_session, monkeypatch):
    db, _ = db_session
    dvr_id = _add_dvr(db)
    tv, token = _pair(client)
    url = "/api/v1/tv/me/stream"
    h = {"X-TV-Token": token}
    assert client.get(url).status_code == 401
    assert client.get(url, headers=h).status_code == 409             # mosaico vazio

    calls = []

    async def fake_streamer(method, path, json=None):
        calls.append(json)
        return {"sid": "f" * 32, "qualidade_efetiva": "sub", "perfil": json["perfil"]}

    monkeypatch.setattr("app.api.v1.app_tv.streamer_request", fake_streamer)
    client.put(f"/api/v1/tvs/{tv['id']}/mosaico", json={"tiles": [{"posicao": 2, "dvr_id": dvr_id, "canal": 3}]}, headers=ADMIN)
    r = client.get(url, headers={**h, "X-Forwarded-Prefix": "/dvr"})
    assert r.status_code == 200
    assert r.json() == {"sid": "f" * 32, "url": f"/dvr/api/v1/tv/hls/{'f' * 32}/index.m3u8", "qualidade_efetiva": "sub",
                        "perfil_efetivo": "baixa"}
    tiles = [{"posicao": 2, "dvr_id": dvr_id, "canal": 3}]
    assert calls[0] == {"tv_id": tv["id"], "qualidade": "main", "perfil": "baixa", "tiles": tiles}   # padrão da TV: baixa
    assert token not in r.text
    # caminho novo do TV'sWEB: a URL do vídeo segue o mesmo caminho (/tv/api/v1/app/hls)
    r = client.get("/api/v1/app/me/stream", headers={**h, "X-Forwarded-Prefix": "/tv"})
    assert r.json()["url"] == f"/tv/api/v1/app/hls/{'f' * 32}/index.m3u8"
    # fallback do app: ?perfil=normal só neste pedido, sem mexer na TV
    r = client.get(url, headers=h, params={"perfil": "normal"})
    assert r.json()["perfil_efetivo"] == "normal" and calls[-1]["perfil"] == "normal"
    assert client.get(url, headers=h, params={"perfil": "turbo"}).status_code == 422
    client.put(f"/api/v1/tvs/{tv['id']}", json={"perfil_latencia": "normal"}, headers=ADMIN)
    client.get(url, headers=h)
    assert calls[-1]["perfil"] == "normal"

    async def full(method, path, json=None):
        raise HTTPException(status_code=503, detail="Servidor de vídeo no limite")

    monkeypatch.setattr("app.api.v1.app_tv.streamer_request", full)
    assert client.get(url, headers=h).status_code == 503

    client.put(f"/api/v1/tvs/{tv['id']}", json={"modo": "propaganda"}, headers=ADMIN)
    assert client.get(url, headers=h).status_code == 409


def test_comando_tem_timeout_rtsp_e_status_relido():
    cmd = " ".join(st.build_command(_session("vaapi", "sub", unavailable={1}), fps=15, bitrate="2500k", rotulos=True))
    assert cmd.count(f"-timeout {st.RTSP_IO_TIMEOUT_US} -i rtsp://") == 2
    # status só nas posições ao vivo (0 e 3), relido 1x por segundo, no centro do quadro
    assert "status_0.txt" in cmd and "status_3.txt" in cmd and "status_1.txt" not in cmd
    assert cmd.count(":reload=15") == 2 and "x=960+(960-text_w)/2:y=540+(540-text_h)/2" in cmd


def test_camera_que_cai_congela_so_ela(tmp_path):
    m = st.SessionManager()
    s = _session("vaapi", "sub")
    s.dir = tmp_path
    linha = "[in#1/rtsp @ 0x63a36533d600] Error during demuxing: Connection timed out"   # log real do teste
    match = st.INPUT_END_RE.search(linha)
    assert match and int(match.group(1)) == 1
    m._mark_dropped(s, int(match.group(1)), linha)
    assert s.unavailable == {1}
    assert (tmp_path / "status_1.txt").read_text() == st.DROPPED_TEXT
    assert not (tmp_path / "status_0.txt").exists()
    # posição vazia ou já marcada: nada muda
    m._mark_dropped(s, 2, linha)
    assert s.unavailable == {1}
    # avisos que não são fim de entrada não derrubam câmera
    assert not st.INPUT_END_RE.search("[h264 @ 0x55] error while decoding MB 10 20, bytestream -5")
    assert not st.INPUT_END_RE.search("[in#0/rtsp @ 0x55] max delay reached. need to consume packet")


def test_perfil_baixa_no_comando():
    baixa = " ".join(st.build_command(_session("vaapi", "sub", perfil="baixa"), fps=15, bitrate="2500k", rotulos=True))
    assert "-hls_time 0.5 -hls_list_size 4" in baixa
    assert "-g 8 -keyint_min 8 -sc_threshold 0 -force_key_frames expr:gte(t,n_forced*0.5)" in baixa
    assert "-flush_packets 1 -f hls" in baixa
    assert "-fflags nobuffer -flags low_delay" in baixa                  # entrada RTSP de baixa latência mantida
    # o normal continua igual ao de antes (segmento do .env)
    normal = " ".join(st.build_command(_session("vaapi", "sub"), fps=15, bitrate="2500k", rotulos=True, segmento=1.0))
    assert "-hls_time 1 -hls_list_size 6" in normal and "-g 15 " in normal
    assert "force_key_frames" not in normal and "flush_packets" not in normal


def test_ext_x_start_por_perfil():
    assert st.ext_x_start("normal", 1.0) == "#EXT-X-START:TIME-OFFSET=-2"
    assert st.ext_x_start("baixa", 1.0) == "#EXT-X-START:TIME-OFFSET=-1.5"
    assert st.perfil_segmento("normal", 0.5) == 0.5 and st.perfil_segmento("baixa", 1.0) == 0.5


def test_perfis_diferentes_nao_compartilham_ffmpeg(fake_manager):
    run = asyncio.run
    a = [(0, 1, 1), (1, 1, 2)]
    s1, _ = run(fake_manager.acquire(1, a, "sub", "baixa"))
    s2, _ = run(fake_manager.acquire(2, a, "sub", "normal"))
    s3, _ = run(fake_manager.acquire(3, a, "sub", "baixa"))
    assert s1 is not s2 and s1 is s3 and (s1.perfil, s2.perfil) == ("baixa", "normal")
    assert st.session_key(tuple(a), "sub", "baixa") != st.session_key(tuple(a), "sub", "normal")
    with pytest.raises(ValueError):
        run(fake_manager.acquire(4, a, "sub", "turbo"))


def test_hls_comeca_conforme_o_perfil(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from streamer import main as streamer_main

    s = _session("vaapi", "sub", perfil="baixa")
    s.dir = tmp_path
    (tmp_path / "index.m3u8").write_text("#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:0.533333,\nseg_1.ts\n")
    monkeypatch.setitem(streamer_main.manager.sessions, s.sid, s)
    r = TestClient(streamer_main.app).get(f"/api/v1/tv/hls/{s.sid}/index.m3u8")
    assert r.status_code == 200 and r.text.splitlines()[1] == "#EXT-X-START:TIME-OFFSET=-1.5"


def test_bitrate_medido_nos_segmentos(tmp_path):
    playlist = tmp_path / "index.m3u8"
    (tmp_path / "seg_1.ts").write_bytes(b"x" * 125_000)   # 1 Mbit
    (tmp_path / "seg_2.ts").write_bytes(b"x" * 62_500)    # 0,5 Mbit
    playlist.write_text("#EXTM3U\n#EXTINF:0.5,\nseg_1.ts\n#EXTINF:0.5,\nseg_2.ts\n#EXTINF:0.5,\nseg_3.ts\n")
    assert st.measure_bitrate(playlist) == 1500            # seg_3 sumiu (delete_segments): fica de fora
    assert st.measure_bitrate(tmp_path / "nada.m3u8") is None


def test_posicao_sem_url_do_dvrweb_vira_indisponivel():
    s = _session("vaapi", "sub")
    s.configured = {0, 1, 2, 3}                 # posição 2 está no mosaico, mas o DVRweb não deu a URL
    cmd = " ".join(st.build_command(s, fps=15, bitrate="2500k", rotulos=True))
    assert cmd.count("offline.txt") == 1 and cmd.count("-i rtsp://") == 3


def test_resolve_pede_a_url_ao_dvrweb_e_guarda_a_senha_para_redacao(tmp_path, monkeypatch):
    from app.services import dvrweb

    async def fake_rtsp(dvr_id, canal, qualidade):
        if dvr_id == 9:
            raise dvrweb.DvrwebError("não encontrado no DVRweb")
        return {"url": f"rtsp://admin:Se%40nha123@10.0.0.{dvr_id}:554/Streaming/Channels/{canal}02", "dvr_nome": f"DVR {dvr_id}"}

    monkeypatch.setattr(dvrweb, "rtsp", fake_rtsp)
    s = st.Session(sid="ef" * 16, key="k", tiles=((0, 1, 3), (1, 9, 1)), qualidade="sub", hw="none", dir=tmp_path)
    assert asyncio.run(st.SessionManager()._resolve(s)) is True
    assert set(s.sources) == {0} and (tmp_path / "label_0.txt").read_text() == "DVR 1 – Canal 3"
    assert {"Se%40nha123", "Se@nha123"} <= s.secrets
    assert st.redact(s, "falhou com Se@nha123 e Se%40nha123") == "falhou com *** e ***"
    # a posição que falhou continua pendente e é tentada de novo no próximo ciclo
    assert asyncio.run(st.SessionManager()._resolve(s)) is False and 1 not in s.sources


def test_hls_nos_dois_caminhos(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from streamer import main as streamer_main

    s = _session("vaapi", "sub")
    s.dir = tmp_path
    (tmp_path / "index.m3u8").write_text("#EXTM3U\n#EXTINF:1.0,\nseg_1.ts\n")
    (tmp_path / "seg_1.ts").write_bytes(b"\x47" * 188)
    monkeypatch.setitem(streamer_main.manager.sessions, s.sid, s)
    c = TestClient(streamer_main.app)
    for base in ("/api/v1/app/hls", "/api/v1/tv/hls"):
        assert c.get(f"{base}/{s.sid}/index.m3u8").status_code == 200
        assert c.get(f"{base}/{s.sid}/seg_1.ts").status_code == 200
    assert c.get(f"/api/v1/app/hls/{s.sid}/..%2Fetc%2Fpasswd").status_code == 404
    assert c.get("/api/v1/app/hls/NAOHEX/index.m3u8").status_code == 404
