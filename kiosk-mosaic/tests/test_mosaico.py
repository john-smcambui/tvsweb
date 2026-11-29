"""Testes do visualizador de mosaico (só biblioteca padrão, sem mpv nem tela).

    cd kiosk-mosaic && python3 -m unittest discover -s tests -v

O mpv de verdade é testado à parte (README, "Validação"); aqui ficam as regras: redação de
credenciais, geometria da grade, linha de comando sem URL e a remontagem que só mexe nos
tiles que mudaram.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import inovatech_mosaic as m  # noqa: E402

URL = "rtsp://admin:S3n%40%3Aha@10.0.0.7:554/Streaming/Channels/102"


class TesteRegras(unittest.TestCase):
    def test_redact_tira_usuario_e_senha(self):
        self.assertEqual(m.redact(f"Failed to open {URL}."), "Failed to open rtsp://***:***@10.0.0.7:554/Streaming/Channels/102.")
        self.assertEqual(m.redact("rtsp://admin:p@ss@10.0.0.7/x"), "rtsp://***:***@10.0.0.7/x")   # "@" sem escapar
        segredos = m.segredos_da_url(URL)
        self.assertIn("S3n@:ha", segredos)                                                   # decodificada
        self.assertNotIn("S3n", m.redact("ffmpeg repetiu a senha S3n@:ha e S3n%40%3Aha", segredos))
        self.assertEqual(m.segredos_da_url("rtsp://10.0.0.7/sem-senha"), ())

    def test_geometria_cobre_a_tela_sem_buraco(self):
        tela = (1366, 768)
        for lado in (1, 2, 3):
            area = 0
            for pos in range(lado * lado):
                x, y, w, h = m.geometria(pos, lado, tela)
                self.assertTrue(x + w <= tela[0] and y + h <= tela[1])
                area += w * h
            self.assertEqual(area, tela[0] * tela[1])                    # a última coluna/linha leva a sobra
        self.assertEqual(m.geometria(4, 3, (1920, 1080)), (640, 360, 640, 360))
        self.assertEqual(m.geometria(8, 3, (1366, 768)), (910, 512, 456, 256))

    def test_comando_mpv_sem_url_e_com_as_opcoes_pedidas(self):
        cmd = m.comando_mpv("/run/x/tile-0.sock", (0, 0, 960, 540), "inovatech-mosaico-0", ["--vo=null"])
        texto = " ".join(cmd)
        self.assertNotIn("rtsp://", texto)                               # a URL vai pelo socket
        for opc in ("--rtsp-transport=tcp", "--profile=low-latency", "--hwdec=auto", "--no-osc",
                    "--no-input-default-bindings", "--loop-file=inf", "--no-audio", "--no-border",
                    "--geometry=960x540+0+0", "--input-ipc-server=/run/x/tile-0.sock", "--vo=null"):
            self.assertIn(opc, cmd)

    def test_credenciais_ambiente_e_agent_conf(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "token").write_text("tok-arquivo\n")
        (tmp / "agent.conf").write_text(f"servidor = http://srv/tv\ntoken_arquivo = {tmp / 'token'}\n")
        args = SimpleNamespace(servidor=None, conf=str(tmp / "agent.conf"))
        antigo = {k: os.environ.pop(k, None) for k in ("INOVATECH_SERVIDOR", "INOVATECH_TOKEN", "INOVATECH_TOKEN_ARQUIVO")}
        try:
            self.assertEqual(m.credenciais(args), ("http://srv/tv", "tok-arquivo"))      # sem agente: agent.conf
            os.environ.update(INOVATECH_SERVIDOR="http://outro/tv", INOVATECH_TOKEN="tok-env")
            self.assertEqual(m.credenciais(args), ("http://outro/tv", "tok-env"))        # pelo agente: ambiente
        finally:
            for k, v in antigo.items():
                os.environ.pop(k, None)
                if v is not None:
                    os.environ[k] = v


class TileFalso:
    """Registra o que o Mosaico pede, sem abrir mpv."""
    criados = []

    def __init__(self, cfg, pasta, extra, api=None):
        self.cfg, self.parado, self.trocas = cfg, False, []
        self.falha_desde = None
        self.parar_ev = SimpleNamespace(set=lambda: None)
        TileFalso.criados.append(self)

    def iniciar(self):
        pass

    def parar(self):
        self.parado = True

    def trocar_url(self, url, nome, erro, camera_id=None):
        self.trocas.append(url)
        self.cfg.url, self.cfg.nome = url, nome


class TesteRemontagem(unittest.TestCase):
    def setUp(self):
        TileFalso.criados = []
        self._tile, m.Tile = m.Tile, TileFalso
        self._tela, m.tamanho_tela = m.tamanho_tela, lambda: (1280, 720)
        self.mos = m.Mosaico(api=None, extra=[])

    def tearDown(self):
        m.Tile, m.tamanho_tela = self._tile, self._tela
        self.mos.fechar()

    def dados(self, layout, tiles, versao=1):
        return {"layout": layout, "qualidade": "sub", "config_version": versao,
                "tiles": [{"posicao": p, "dvr_nome": "DVR", "canal": c, "rtsp": f"rtsp://u:s@h/{c}"} for p, c in tiles]}

    def test_so_o_que_mudou_e_remontado(self):
        self.mos.aplicar(self.dados("2x2", [(0, 1), (1, 2), (3, 4)]))
        t0, t1, t3 = (self.mos.tiles[p] for p in (0, 1, 3))
        self.assertIsNone(self.mos.aviso)
        # mesma grade: canal 2 -> 5 na posição 1 (recarrega na mesma janela), posição 3 sai, 2 entra
        self.mos.aplicar(self.dados("2x2", [(0, 1), (1, 5), (2, 6)], versao=2))
        self.assertIs(self.mos.tiles[0], t0)
        self.assertEqual(t0.trocas, [])                                  # intacto: nem recarregou
        self.assertIs(self.mos.tiles[1], t1)
        self.assertEqual(t1.trocas, ["rtsp://u:s@h/5"])
        self.assertTrue(t3.parado and 3 not in self.mos.tiles)
        self.assertIn(2, self.mos.tiles)
        # 2x2 -> 3x3: tudo muda de tamanho, todos os tiles são refeitos
        antigos = list(self.mos.tiles.values())
        self.mos.aplicar(self.dados("3x3", [(0, 1), (8, 9)], versao=3))
        self.assertTrue(all(t.parado for t in antigos))
        self.assertEqual(sorted(self.mos.tiles), [0, 8])
        self.assertEqual(self.mos.tiles[8].cfg.geo, m.geometria(8, 3, (1280, 720)))

    def test_mosaico_vazio_mostra_aviso_e_posicao_fora_da_grade_e_ignorada(self):
        self.mos.aplicar(self.dados("1x1", [(3, 1)]))
        self.assertEqual(self.mos.tiles, {})
        self.assertIsNotNone(self.mos.aviso)
        self.assertIn("Nenhuma câmera", self.mos.aviso.cfg.mensagem)
        self.mos.aplicar(self.dados("1x1", [(0, 1)], versao=2))
        self.assertIsNone(self.mos.aviso)


if __name__ == "__main__":
    unittest.main()
