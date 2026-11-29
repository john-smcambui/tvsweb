"""Servidor digitado na tela de pareamento (agente 1.2.0).

    cd kiosk-agent && python3 -m unittest discover -s tests -v
"""
import json
import socket
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import inovatech_agent as ag  # noqa: E402
from test_agente import ServidorFalso, script  # noqa: E402


class TestValidar(unittest.TestCase):
    def test_validos(self):
        self.assertEqual(ag.validar_servidor("http://192.168.10.5/tv/"), "http://192.168.10.5/tv")
        self.assertEqual(ag.validar_servidor(" 10.0.0.5:8088/tv "), "http://10.0.0.5:8088/tv")
        self.assertEqual(ag.validar_servidor("https://tv.exemplo.com.br"), "https://tv.exemplo.com.br")

    def test_invalidos(self):
        for ruim in ("", "ftp://x/tv", "http://", "http://a b/tv", "http://u:s@x/tv", "http://x/tv?a=1",
                     "http://x/tv#y", "http://x:99999/tv", "javascript:alert(1)", "x" * 300):
            with self.assertRaises(ValueError, msg=ruim):
                ag.validar_servidor(ruim)


class TestConfig(unittest.TestCase):
    def test_ordem(self):
        tmp = Path(tempfile.mkdtemp())
        dig = tmp / "servidor"
        conf = tmp / "agent.conf"
        conf.write_text(f"[agente]\nservidor = http://a/tv\nservidor_arquivo = {dig}\n")
        with mock.patch.object(ag.Path, "read_text", autospec=True, side_effect=lambda self, **k: (
                "BOOT=x quiet" if str(self) == "/proc/cmdline" else open(self, encoding="utf-8").read())):
            c = ag.Config.ler(str(conf))
            self.assertEqual((c.servidor, c.servidor_origem), ("http://a/tv", "agent.conf"))
            dig.write_text("http://b:8088/tv\n")
            c = ag.Config.ler(str(conf))
            self.assertEqual((c.servidor, c.servidor_origem, c.servidor_conf), ("http://b:8088/tv", "digitado", "http://a/tv"))
            dig.write_text("lixo com espaço")
            self.assertEqual(ag.Config.ler(str(conf)).servidor, "http://a/tv")
        dig.write_text("http://b/tv")
        with mock.patch.object(ag.Path, "read_text", autospec=True, side_effect=lambda self, **k: (
                "quiet inovatech.servidor=http://c/tv" if str(self) == "/proc/cmdline" else open(self, encoding="utf-8").read())):
            c = ag.Config.ler(str(conf))
            self.assertEqual((c.servidor, c.servidor_origem), ("http://c/tv", "boot"))


class TestTroca(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.srv = ServidorFalso()
        self.token_arq = self.tmp / "token"
        self.token_arq.touch(mode=0o600)
        self.dig = self.tmp / "servidor"
        chrome = script(self.tmp, "chrome-falso", "exec sleep 60")
        conf = ag.Config(servidor="http://127.0.0.1:9/tv", servidor_conf="http://127.0.0.1:9/tv",
                         token_arquivo=str(self.token_arq), navegador=chrome, porta_tela=0, servidor_arquivo=str(self.dig))
        self.a = ag.Agente(conf)
        self.a.api = ag.Api(conf.servidor, timeout=1)

    def tearDown(self):
        self.a.sup.parar()
        self.srv.http.shutdown()

    def test_troca_e_pareia_no_novo(self):
        self.a.tick(1000.0)
        self.assertEqual(self.a.tela.estado()["modo"], "conectando")
        self.assertTrue(self.a.tela.estado()["pode_trocar_servidor"])
        self.assertEqual(self.a.pedir_troca_servidor(self.srv.url + "/"), self.srv.url)
        self.assertEqual(self.dig.read_text(), self.srv.url)
        self.a.tick(1001.0)   # ainda no intervalo de nova tentativa: a troca zera a espera
        self.assertEqual(self.a.conf.servidor, self.srv.url)
        self.assertEqual(self.a.conf.servidor_origem, "digitado")
        self.assertEqual(self.a.tela.estado()["modo"], "pareando")

    def test_servidor_que_nao_responde(self):
        with self.assertRaises(ConnectionError):
            self.a.pedir_troca_servidor("http://127.0.0.1:9/outro")
        self.assertFalse(self.dig.exists())
        self.assertEqual(self.a.pedir_troca_servidor("http://127.0.0.1:9/outro", forcar=True), "http://127.0.0.1:9/outro")
        self.assertEqual(self.dig.read_text(), "http://127.0.0.1:9/outro")

    def test_vazio_volta_ao_padrao(self):
        self.a.pedir_troca_servidor("http://127.0.0.1:9/outro", forcar=True)
        self.a.tick(1000.0)
        self.assertEqual(self.a.pedir_troca_servidor("", forcar=True), "http://127.0.0.1:9/tv")
        self.a.tick(1001.0)
        self.assertEqual(self.dig.read_text(), "")
        self.assertEqual((self.a.conf.servidor, self.a.conf.servidor_origem), ("http://127.0.0.1:9/tv", "agent.conf"))

    def test_pareado_nao_troca(self):
        self.token_arq.write_text("tk")
        self.assertFalse(self.a._pode_trocar())
        with self.assertRaises(PermissionError):
            self.a.pedir_troca_servidor(self.srv.url)

    def test_boot_nao_troca(self):
        self.a.conf.servidor_origem = "boot"
        with self.assertRaises(PermissionError):
            self.a.pedir_troca_servidor(self.srv.url)

    def test_post_da_tela(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.a.tela.porta = s.getsockname()[1]
        self.a.tela.iniciar()
        time.sleep(0.2)
        base = f"http://127.0.0.1:{self.a.tela.porta}"

        def post(corpo, **h):
            cab = {"Content-Type": "application/json", "X-Inovatech-Tela": "1"}
            cab.update(h)
            req = urllib.request.Request(f"{base}/servidor", data=json.dumps(corpo).encode(), method="POST",
                                         headers={k: v for k, v in cab.items() if v is not None})
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return r.status, json.load(r)
            except urllib.error.HTTPError as exc:
                try:
                    return exc.code, json.load(exc)
                except ValueError:
                    return exc.code, {}

        self.assertEqual(post({"servidor": self.srv.url}, **{"X-Inovatech-Tela": None})[0], 403)
        self.assertEqual(post({"servidor": self.srv.url}, Origin="http://evil.example")[0], 403)
        self.assertEqual(post({"servidor": self.srv.url}, **{"Content-Type": "text/plain"})[0], 403)
        cod, d = post({"servidor": "ftp://x"})
        self.assertEqual((cod, d["ok"]), (422, False))
        cod, d = post({"servidor": "http://127.0.0.1:9/x"})
        self.assertEqual((cod, d.get("pode_forcar")), (422, True))
        cod, d = post({"servidor": self.srv.url}, Origin=base)
        self.assertEqual((cod, d), (200, {"ok": True, "servidor": self.srv.url}))
        self.token_arq.write_text("tk")
        self.assertEqual(post({"servidor": self.srv.url})[0], 409)


if __name__ == "__main__":
    unittest.main()
