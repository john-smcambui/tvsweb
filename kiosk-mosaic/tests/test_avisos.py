"""Avisos de queda/volta de câmera para o DVRweb v2 (kiosk-mosaic 1.1.0).

    cd kiosk-mosaic && python3 -m unittest discover -s tests -v
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import inovatech_mosaic as m  # noqa: E402


class ApiFalsa:
    def __init__(self):
        self.eventos = []

    def stream_evento(self, camera_id, evento, detalhe=""):
        self.eventos.append((camera_id, evento))


def tile(camera_id=13, api=None):
    cfg = m.TileCfg(0, (0, 0, 10, 10), "FRENTE", "rtsp://x", camera_id=camera_id)
    t = m.Tile(cfg, tempfile.mkdtemp(), [], api)
    t._cmd = lambda *a, **k: None    # sem mpv
    return t


class TesteAvisos(unittest.TestCase):
    def test_queda_curta_nao_avisa(self):
        api = ApiFalsa()
        t = tile(api=api)
        t._indisponivel("erro ao abrir")
        t._checar_alerta(t.falha_desde + m.ALERTA_QUEDA_S - 1)
        self.assertEqual(api.eventos, [])

    def test_queda_longa_avisa_uma_vez_e_volta_avisa_reconectou(self):
        api = ApiFalsa()
        t = tile(api=api)
        t._indisponivel("erro ao abrir")
        t._checar_alerta(t.falha_desde + m.ALERTA_QUEDA_S + 1)
        t._checar_alerta(t.falha_desde + m.ALERTA_QUEDA_S + 30)
        self.assertEqual(api.eventos, [(13, "caiu")])
        t._evento({"event": "playback-restart"})
        self.assertEqual(api.eventos, [(13, "caiu"), (13, "reconectou")])
        self.assertFalse(t.alertado)

    def test_tipo_do_evento(self):
        api = ApiFalsa()
        t = tile(api=api)
        t.acesso_negado = True
        t._indisponivel("401")
        t._checar_alerta(t.falha_desde + m.ALERTA_QUEDA_S + 1)
        t2 = tile(camera_id=2, api=api)
        t2._indisponivel(f"imagem parada há {m.TRAVADO_S} s")
        t2._checar_alerta(t2.falha_desde + m.ALERTA_QUEDA_S + 1)
        self.assertEqual(api.eventos, [(13, "erro_autenticacao"), (2, "imagem_congelada")])

    def test_mosaico_antigo_sem_camera_id_nao_avisa(self):
        api = ApiFalsa()
        t = tile(camera_id=None, api=api)
        t._indisponivel("erro")
        t._checar_alerta(t.falha_desde + 999)
        self.assertEqual(api.eventos, [])

    def test_trocar_de_camera_zera_o_aviso(self):
        api = ApiFalsa()
        t = tile(api=api)
        t.alertado = True
        t.trocar_url("rtsp://y", "OUTRA", "", camera_id=99)
        self.assertFalse(t.alertado)


if __name__ == "__main__":
    unittest.main()
