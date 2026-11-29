"""Testes do agente do quiosque contra um TV'sWEB falso (só biblioteca padrão).

    cd kiosk-agent && python3 -m unittest discover -s tests -v

O "navegador" é um script que dorme (ou cai na hora), o tempo do agente é passado à
mão para tick() e nada abre na tela. Os processos de verdade (Popen) rodam.
"""
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import inovatech_agent as ag  # noqa: E402


class ServidorFalso:
    """Imita /api/v1/kiosk do TV'sWEB com um quiosque só."""

    def __init__(self):
        self.token = "tok-123"
        self.status = "aguardando"
        self.versao = 1
        self.app = None
        self.ativo = True
        self.heartbeats = []
        self.pares = 0
        srv = self

        class H(BaseHTTPRequestHandler):
            def _json(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _autorizado(self):
                return srv.ativo and self.headers.get("X-Kiosk-Token") == srv.token

            def do_POST(self):  # noqa: N802
                corpo = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if self.path.endswith("/pair/start"):
                    srv.pares += 1
                    srv.info = corpo
                    return self._json(201, {"pair_id": f"p{srv.pares}", "codigo": "ABC234", "expira_em": "x"})
                if self.path.endswith("/me/heartbeat"):
                    if not self._autorizado():
                        return self._json(401, {"detail": "x"})
                    srv.heartbeats.append(corpo)
                    return self._json(200, {"config_version": srv.versao})
                self._json(404, {})

            def do_GET(self):  # noqa: N802
                if "/pair/status" in self.path:
                    if srv.status == "pareado":
                        token, srv.status = srv.token, "lido"
                        return self._json(200, {"status": "pareado", "token": token})
                    return self._json(200, {"status": "pareado" if srv.status == "lido" else srv.status, "token": None})
                if self.path.endswith("/me/config"):
                    if not self._autorizado():
                        return self._json(401, {"detail": "x"})
                    return self._json(200, {"quiosque_id": 1, "nome": "Caixa 1", "config_version": srv.versao, "aplicacao": srv.app})
                self._json(404, {})

            def log_message(self, *_):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_port}/tv"


def script(pasta: Path, nome: str, corpo: str) -> str:
    p = pasta / nome
    p.write_text(f"#!/bin/sh\n{corpo}\n")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


class TesteAgente(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.srv = ServidorFalso()
        self.token_arq = self.tmp / "token"
        self.token_arq.touch(mode=0o600)
        self.chrome = script(self.tmp, "chrome-falso", "exec sleep 60")
        os.environ["XDG_CACHE_HOME"] = str(self.tmp / "cache")
        conf = ag.Config(servidor=self.srv.url, token_arquivo=str(self.token_arq), navegador=self.chrome, porta_tela=0)
        self.a = ag.Agente(conf)
        self.t = 1000.0

    def tearDown(self):
        self.a.sup.parar()
        self.srv.http.shutdown()

    def passar(self, segundos=0.0, ticks=1):
        for _ in range(ticks):
            self.t += segundos
            self.a.tick(self.t)

    def parear(self):
        self.passar()                       # pair/start
        self.srv.status = "pareado"
        self.passar(3)                      # status -> token
        self.passar()                       # config
        self.passar(1)                      # heartbeat

    def test_pareamento_completo_e_espera(self):
        self.passar()
        self.assertEqual(self.a.tela.estado()["modo"], "pareando")
        self.assertEqual(self.a.tela.estado()["codigo"], "ABC234")
        self.assertEqual(set(self.srv.info), {"device_id", "hostname", "so_versao", "hw_resumo"})
        self.assertEqual(len(self.srv.info["device_id"]), 32)
        self.assertIn(self.a.tela.url(), self.a.sup.spec.argv)         # a tela do código no Chrome
        self.passar(1)
        self.assertEqual(self.token_arq.read_text(), "")                # ainda aguardando
        self.srv.status = "pareado"
        self.passar(3)
        self.assertEqual(self.token_arq.read_text(), "tok-123")
        self.assertEqual(stat.S_IMODE(self.token_arq.stat().st_mode), 0o600)
        self.passar()
        self.passar(1)
        self.assertEqual(self.a.tela.estado()["modo"], "espera")
        self.assertEqual(self.a.tela.estado()["nome"], "Caixa 1")
        hb = self.srv.heartbeats[-1]
        self.assertEqual(hb["estado"], "aguardando carga")
        self.assertEqual(hb["app_rodando"], "")
        self.assertEqual(hb["versao_agente"], ag.VERSAO)

    def test_carga_web_aplica_quando_config_version_muda(self):
        self.parear()
        self.srv.app = {"tipo": "web", "alvo": "https://precos.local/", "opcoes": {"flags": ["--lang=pt-BR", "rm -rf /"]}}
        self.srv.versao = 2
        self.passar(30)                     # heartbeat devolve a versão 2
        self.passar(0.5)                    # busca a config na hora
        argv = self.a.sup.spec.argv
        self.assertEqual(argv[-1], "https://precos.local/")
        for f in ("--kiosk", "--noerrdialogs", "--disable-session-crashed-bubble", "--disable-infobars", "--incognito", "--lang=pt-BR"):
            self.assertIn(f, argv)
        self.assertNotIn("rm -rf /", argv)                              # só flags "--"
        self.assertTrue(self.a.sup.rodando())
        self.passar(1)                                                  # heartbeat 1 s depois de aplicar
        self.assertEqual(self.srv.heartbeats[-1]["app_rodando"], "web: https://precos.local/")
        self.assertEqual(self.srv.heartbeats[-1]["estado"], "ok")
        # mesma app reenviada (versão nova) = reabre
        pid = self.a.sup.proc.pid
        self.srv.versao = 3
        self.passar(30)
        self.passar(0.5)
        self.assertNotEqual(self.a.sup.proc.pid, pid)

    def test_nativo_que_cai_reabre_com_backoff(self):
        self.parear()
        self.srv.app = {"tipo": "nativo", "alvo": "sh -c 'exit 3'", "opcoes": {}}
        self.srv.versao = 2
        self.passar(30)
        self.passar(0.5)
        esperas = []
        for _ in range(4):
            self.a.sup.proc.wait(5)
            self.passar(0)                                              # percebe a queda
            esperas.append(round(self.a.sup.proxima - self.t))
            self.passar(esperas[-1])                                    # reabre
        self.assertEqual(esperas, [3, 10, 30, 30])
        self.assertTrue(self.a.estado().startswith("erro: sh fechou"))
        # o programa foi consertado: depois de 60 s estável o erro some do heartbeat
        self.a.sup.spec.argv = ["sleep", "120"]
        self.a.sup.proc.wait(5)
        self.passar(0)
        self.passar(self.a.sup.proxima - self.t)
        self.assertTrue(self.a.sup.rodando())
        self.passar(61)
        self.assertEqual(self.a.estado(), "ok")

    def test_nativo_recebe_servidor_e_token_no_ambiente(self):
        self.parear()
        saida = self.tmp / "env.txt"
        prog = script(self.tmp, "mosaico-falso", f'echo "$INOVATECH_SERVIDOR|$INOVATECH_TOKEN|$*" > {saida}; exec sleep 60')
        self.srv.app = {"tipo": "nativo", "alvo": prog, "opcoes": {"args": ["--x"]}}
        self.srv.versao = 2
        self.passar(30)
        self.passar(0.5)
        for _ in range(50):
            if saida.exists() and saida.read_text().strip():
                break
            time.sleep(0.05)
        self.assertEqual(saida.read_text().strip(), f"{self.srv.url}|tok-123|--x")
        self.assertNotIn("tok-123", " ".join(self.a.sup.spec.argv))      # token nunca na linha de comando
        # nativo sem recarga_propria: versão nova (reenviar a carga) reabre, como na web
        pid = self.a.sup.proc.pid
        self.srv.versao = 3
        self.passar(30)
        self.passar(0.5)
        self.assertNotEqual(self.a.sup.proc.pid, pid)

    def test_recarga_propria_nao_reinicia_com_versao_nova(self):
        self.parear()
        prog = script(self.tmp, "mosaico-falso", "exec sleep 60")
        self.srv.app = {"tipo": "nativo", "alvo": prog, "opcoes": {"mosaico": True, "recarga_propria": True}}
        self.srv.versao = 2
        self.passar(30)
        self.passar(0.5)
        pid = self.a.sup.proc.pid
        self.srv.versao = 3                                             # mosaico editado no painel
        self.passar(30)
        self.passar(0.5)
        self.assertEqual(self.a.cfg_versao, 3)
        self.assertEqual(self.a.sup.proc.pid, pid)                      # o mosaico se remonta sozinho
        # trocar de Aplicação fecha o mosaico (SIGTERM no grupo) e abre a outra
        self.srv.app = {"tipo": "web", "alvo": "https://precos.local/", "opcoes": {}}
        self.srv.versao = 4
        self.passar(30)
        self.passar(0.5)
        self.assertTrue(self.a.sup.spec.chrome)
        self.assertNotEqual(self.a.sup.proc.pid, pid)

    def test_comando_inexistente_vira_erro(self):
        self.parear()
        self.srv.app = {"tipo": "nativo", "alvo": "/nao/existe/pdv", "opcoes": {}}
        self.srv.versao = 2
        self.passar(30)
        self.passar(0.5)
        self.assertIn("não abriu /nao/existe/pdv", self.a.estado())

    def test_401_apaga_token_e_volta_ao_pareamento(self):
        self.parear()
        self.srv.ativo = False                                          # revogado no painel
        self.passar(30)
        self.assertEqual(self.token_arq.read_text(), "")
        self.passar()
        self.assertEqual(self.a.tela.estado()["modo"], "pareando")
        self.assertEqual(self.srv.pares, 2)

    def test_chrome_caindo_liga_disable_gpu(self):
        self.a.navegador = script(self.tmp, "chrome-ruim", "exit 1")
        self.passar()
        self.assertNotIn("--disable-gpu", self.a.sup.spec.argv)
        for _ in range(2):
            self.a.sup.proc.wait(5)
            self.passar(0)
            self.passar(self.a.sup.proxima - self.t)
        self.assertTrue(self.a.sem_gpu)
        self.assertIn("--disable-gpu", self.a.sup.spec.argv)

    def test_sem_servidor_mostra_conectando(self):
        self.a.api = ag.Api("http://127.0.0.1:9/tv", timeout=1)
        self.passar()
        self.assertEqual(self.a.tela.estado()["modo"], "conectando")
        self.assertTrue(self.a.tela.estado()["erro_rede"])

    def test_tela_local(self):
        tela = ag.Tela(0)
        tela.mostrar(modo="pareando", codigo="XYZ789")
        # porta livre: sobe e descobre qual foi
        import socket
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            tela.porta = s.getsockname()[1]
        tela.iniciar()
        base = f"http://127.0.0.1:{tela.porta}"
        time.sleep(0.2)
        self.assertEqual(json.load(urllib.request.urlopen(f"{base}/estado"))["codigo"], "XYZ789")
        self.assertIn(b"Inova Tech OS", urllib.request.urlopen(f"{base}/").read())
        self.assertEqual(urllib.request.urlopen(f"{base}/fonts/barlow-500.woff2").status, 200)
        for ruim in ("/fonts/../inovatech_agent.py", "/../inovatech_agent.py", "/fonts/x.woff2", "/index.html"):
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(f"{base}{ruim}")
            self.assertEqual(cm.exception.code, 404, ruim)


if __name__ == "__main__":
    unittest.main()
