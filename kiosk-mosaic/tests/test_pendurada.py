"""Conexão pendurada ("Conectando..." sem erro) também avisa queda (kiosk-mosaic 1.1.1)."""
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
        self.eventos.append((camera_id, evento, detalhe))


def tile(api):
    t = m.Tile(m.TileCfg(0, (0, 0, 10, 10), "SALA TI", "rtsp://x", camera_id=7), tempfile.mkdtemp(), [], api)
    t._cmd = lambda *a, **k: None
    return t


class TestePendurada(unittest.TestCase):
    def test_pendurada_mais_de_um_minuto_avisa(self):
        api = ApiFalsa()
        t = tile(api)
        t._carregar()
        inicio = t.conectando_desde
        t._carregar()                       # nova tentativa não reinicia a contagem
        self.assertEqual(t.conectando_desde, inicio)
        t._checar_alerta(inicio + m.ALERTA_QUEDA_S - 1)
        self.assertEqual(api.eventos, [])
        t._checar_alerta(inicio + m.ALERTA_QUEDA_S + 1)
        self.assertEqual([(c, e) for c, e, _ in api.eventos], [(7, "caiu")])
        self.assertIn("não completa", api.eventos[0][2])

    def test_imagem_chegando_zera(self):
        api = ApiFalsa()
        t = tile(api)
        t._carregar()
        t._evento({"event": "playback-restart"})
        self.assertIsNone(t.conectando_desde)
        t._checar_alerta(10**9)
        self.assertEqual(api.eventos, [])


if __name__ == "__main__":
    unittest.main()
