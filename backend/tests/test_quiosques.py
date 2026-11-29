from datetime import timedelta

from app.models.quiosque import Quiosque, QuiosquePareamento
from app.services.tvs import CODE_ALPHABET, purge_expired_pairings, utcnow

ADMIN = {"X-Auth-Role": "administrador"}
PC = {"device_id": "pc-1", "hostname": "CAIXA-01", "so_versao": "Windows 11 23H2", "hw_resumo": "Celeron N4020 · 4 GB"}


def _start(client, **extra):
    r = client.post("/api/v1/kiosk/pair/start", json={**PC, **extra})
    assert r.status_code == 201
    return r.json()


def _pair(client, nome="Quiosque Caixa", loja="001"):
    """start -> claim -> status; devolve (quiosque, token)."""
    start = _start(client)
    claim = client.post("/api/v1/quiosques/claim", json={"codigo": start["codigo"], "nome": nome, "loja": loja}, headers=ADMIN)
    assert claim.status_code == 201
    token = client.get("/api/v1/kiosk/pair/status", params={"pair_id": start["pair_id"]}).json()["token"]
    return claim.json(), token


def _app(client, **campos):
    body = {"nome": "Catálogo", "tipo": "web", "alvo": "https://catalogo.local/", "opcoes": {"flags": ["--kiosk"]}, **campos}
    r = client.post("/api/v1/quiosques/aplicacoes", json=body, headers=ADMIN)
    assert r.status_code == 201, r.text
    return r.json()


def _config(client, token):
    return client.get("/api/v1/kiosk/me/config", headers={"X-Kiosk-Token": token})


def test_pareamento_completo(client):
    start = _start(client)
    assert len(start["codigo"]) == 6 and set(start["codigo"]) <= set(CODE_ALPHABET)
    status = lambda: client.get("/api/v1/kiosk/pair/status", params={"pair_id": start["pair_id"]}).json()  # noqa: E731
    assert status() == {"status": "aguardando", "token": None}

    claim = client.post("/api/v1/quiosques/claim", json={"codigo": start["codigo"].lower(), "nome": "Caixa 1", "loja": "002"}, headers=ADMIN)
    assert claim.status_code == 201
    q = claim.json()
    assert q["hostname"] == "CAIXA-01" and q["so_versao"] == "Windows 11 23H2" and q["hw_resumo"] == "Celeron N4020 · 4 GB"
    assert q["token_ativo"] is True and q["status"] == "offline" and q["aplicacao_id"] is None

    first = status()
    assert first["status"] == "pareado" and first["token"]
    assert status() == {"status": "pareado", "token": None}  # entregue uma única vez
    token = first["token"]

    assert _config(client, token).json() == {"quiosque_id": q["id"], "nome": "Caixa 1", "config_version": 1, "aplicacao": None}

    hb = client.post("/api/v1/kiosk/me/heartbeat", headers={"X-Kiosk-Token": token},
                     json={"ip_local": "192.168.40.40", "versao_agente": "0.1.0", "app_rodando": "", "estado": "ok"})
    assert hb.json() == {"config_version": 1}
    listed = client.get("/api/v1/quiosques").json()[0]
    assert listed["online"] is True and listed["status"] == "sem_carga"
    assert listed["ip_local"] == "192.168.40.40" and listed["versao_agente"] == "0.1.0"


def test_claim_exige_gestor_e_codigo_valido(client):
    start = _start(client)
    payload = {"codigo": start["codigo"], "nome": "Q", "loja": "001"}
    assert client.post("/api/v1/quiosques/claim", json=payload).status_code == 403
    assert client.post("/api/v1/quiosques/claim", json=payload, headers={"X-Auth-Role": "tecnico"}).status_code == 403
    assert client.post("/api/v1/quiosques/claim", json=payload, headers=ADMIN).status_code == 201
    assert client.post("/api/v1/quiosques/claim", json=payload, headers=ADMIN).status_code == 404  # já usado
    # código de TV não pareia quiosque (tabelas separadas)
    tv_start = client.post("/api/v1/app/pair/start", json={"device_id": "roku"}).json()
    assert client.post("/api/v1/quiosques/claim", json={**payload, "codigo": tv_start["codigo"]}, headers=ADMIN).status_code == 404


def test_pareamento_expirado(client, db_session):
    db, _ = db_session
    start = _start(client)
    p = db.query(QuiosquePareamento).filter_by(pair_id=start["pair_id"]).one()
    p.expira_em = utcnow() - timedelta(seconds=1)
    db.commit()
    assert client.get("/api/v1/kiosk/pair/status", params={"pair_id": start["pair_id"]}).json()["status"] == "expirado"
    assert client.post("/api/v1/quiosques/claim", json={"codigo": start["codigo"], "nome": "Q", "loja": "001"}, headers=ADMIN).status_code == 404
    assert purge_expired_pairings(db) == 1


def test_token_invalido(client):
    q, token = _pair(client)
    assert client.get("/api/v1/kiosk/me/config").status_code == 401
    assert _config(client, "nao-existe").status_code == 401
    assert client.post("/api/v1/kiosk/me/heartbeat", headers={"X-Kiosk-Token": "nao-existe"}, json={}).status_code == 401
    # token de quiosque não vale como token de TV, e vice-versa
    assert client.get("/api/v1/app/me/config", headers={"X-TV-Token": token}).status_code == 401
    assert client.get("/api/v1/kiosk/me/config", headers={"X-TV-Token": token}).status_code == 401

    client.put(f"/api/v1/quiosques/{q['id']}", json={"ativo": False}, headers=ADMIN)
    assert _config(client, token).status_code == 401           # inativo
    client.put(f"/api/v1/quiosques/{q['id']}", json={"ativo": True}, headers=ADMIN)
    assert _config(client, token).status_code == 200

    assert client.post(f"/api/v1/quiosques/{q['id']}/revogar-token", headers=ADMIN).json()["token_ativo"] is False
    assert _config(client, token).status_code == 401


def test_carga_muda_config_version(client):
    q, token = _pair(client)
    app = _app(client)
    r = client.post(f"/api/v1/quiosques/{q['id']}/carga", json={"aplicacao_id": app["id"]}, headers=ADMIN)
    assert r.status_code == 200 and r.json()["config_version"] == 2 and r.json()["aplicacao_nome"] == "Catálogo"
    assert client.post("/api/v1/kiosk/me/heartbeat", headers={"X-Kiosk-Token": token}, json={}).json() == {"config_version": 2}
    assert _config(client, token).json()["aplicacao"] == {"tipo": "web", "alvo": "https://catalogo.local/", "opcoes": {"flags": ["--kiosk"]}}

    # editar a Aplicação em uso faz o quiosque recarregar
    edit = client.put(f"/api/v1/quiosques/aplicacoes/{app['id']}", json={**app, "alvo": "https://novo.local/"}, headers=ADMIN)
    assert edit.status_code == 200 and edit.json()["em_uso"] == 1
    cfg = _config(client, token).json()
    assert cfg["config_version"] == 3 and cfg["aplicacao"]["alvo"] == "https://novo.local/"

    # Aplicação desativada: não dá para enviar, e quem já tinha recebe aplicacao null
    client.put(f"/api/v1/quiosques/aplicacoes/{app['id']}", json={**app, "ativo": False}, headers=ADMIN)
    assert _config(client, token).json()["aplicacao"] is None
    assert client.post(f"/api/v1/quiosques/{q['id']}/carga", json={"aplicacao_id": app["id"]}, headers=ADMIN).status_code == 422

    # tirar a carga (null), também pelo PUT
    r = client.post(f"/api/v1/quiosques/{q['id']}/carga", json={"aplicacao_id": None}, headers=ADMIN).json()
    assert r["aplicacao_id"] is None and r["config_version"] == 5
    assert client.post(f"/api/v1/quiosques/{q['id']}/carga", json={"aplicacao_id": 999}, headers=ADMIN).status_code == 404
    assert client.post(f"/api/v1/quiosques/{q['id']}/carga", json={"aplicacao_id": None}).status_code == 403

    # PUT sem mudança não sobe versão; PUT com aplicacao_id null explícito tira a carga
    outro = _app(client, nome="Nativo", tipo="nativo", alvo="C:\\Apps\\pdv.exe")
    v = client.put(f"/api/v1/quiosques/{q['id']}", json={"aplicacao_id": outro["id"]}, headers=ADMIN).json()["config_version"]
    assert client.put(f"/api/v1/quiosques/{q['id']}", json={"nome": "Quiosque Caixa"}, headers=ADMIN).json()["config_version"] == v
    r = client.put(f"/api/v1/quiosques/{q['id']}", json={"aplicacao_id": None}, headers=ADMIN).json()
    assert r["aplicacao_id"] is None and r["config_version"] == v + 1


def test_carga_em_lote(client):
    a, _ = _pair(client, "A", "001")
    b, _ = _pair(client, "B", "001")
    c, _ = _pair(client, "C", "002")
    app = _app(client)
    r = client.post("/api/v1/quiosques/carga", json={"aplicacao_id": app["id"], "loja": "001"}, headers=ADMIN)
    assert r.status_code == 200 and [q["nome"] for q in r.json()] == ["A", "B"]
    assert all(q["aplicacao_id"] == app["id"] and q["config_version"] == 2 for q in r.json())
    r = client.post("/api/v1/quiosques/carga", json={"aplicacao_id": None, "quiosque_ids": [a["id"], c["id"]]}, headers=ADMIN)
    assert {q["nome"]: q["aplicacao_id"] for q in r.json()} == {"A": None, "C": None}
    assert client.post("/api/v1/quiosques/carga", json={"aplicacao_id": None, "quiosque_ids": [a["id"], 999]}, headers=ADMIN).status_code == 404
    assert client.post("/api/v1/quiosques/carga", json={"aplicacao_id": None}, headers=ADMIN).status_code == 422  # sem alvo
    assert client.post("/api/v1/quiosques/carga", json={"aplicacao_id": None, "loja": "008"}, headers=ADMIN).status_code == 404


def test_repareamento_mantem_quiosque_e_troca_token(client):
    q, token_antigo = _pair(client)
    app = _app(client)
    client.post(f"/api/v1/quiosques/{q['id']}/carga", json={"aplicacao_id": app["id"]}, headers=ADMIN)
    client.post(f"/api/v1/quiosques/{q['id']}/revogar-token", headers=ADMIN)

    start = _start(client, hostname="CAIXA-01-NOVO")
    r = client.post("/api/v1/quiosques/claim", json={"codigo": start["codigo"], "quiosque_id": q["id"]}, headers=ADMIN)
    assert r.status_code == 200
    novo = r.json()
    assert novo["id"] == q["id"] and novo["nome"] == q["nome"] and novo["aplicacao_id"] == app["id"]
    assert novo["hostname"] == "CAIXA-01-NOVO" and novo["token_ativo"] is True and novo["config_version"] == 3
    token = client.get("/api/v1/kiosk/pair/status", params={"pair_id": start["pair_id"]}).json()["token"]
    assert token != token_antigo
    assert _config(client, token_antigo).status_code == 401
    assert _config(client, token).json()["aplicacao"]["alvo"] == "https://catalogo.local/"
    assert len(client.get("/api/v1/quiosques").json()) == 1


def test_status_erro_e_exclusao(client, db_session):
    db, _ = db_session
    q, token = _pair(client)
    app = _app(client)
    client.post(f"/api/v1/quiosques/{q['id']}/carga", json={"aplicacao_id": app["id"]}, headers=ADMIN)
    client.post("/api/v1/kiosk/me/heartbeat", headers={"X-Kiosk-Token": token}, json={"estado": "ok", "app_rodando": "chromium"})
    assert client.get(f"/api/v1/quiosques/{q['id']}").json()["status"] == "rodando"
    client.post("/api/v1/kiosk/me/heartbeat", headers={"X-Kiosk-Token": token}, json={"estado": "erro: navegador fechou"})
    assert client.get(f"/api/v1/quiosques/{q['id']}").json()["status"] == "erro"
    db.query(Quiosque).update({Quiosque.ultimo_contato: utcnow() - timedelta(minutes=5)})
    db.commit()
    assert client.get(f"/api/v1/quiosques/{q['id']}").json()["status"] == "offline"

    assert client.delete(f"/api/v1/quiosques/aplicacoes/{app['id']}", headers=ADMIN).status_code == 409  # em uso
    assert client.delete(f"/api/v1/quiosques/{q['id']}").status_code == 403
    assert client.delete(f"/api/v1/quiosques/{q['id']}", headers=ADMIN).status_code == 204
    assert _config(client, token).status_code == 401
    assert client.delete(f"/api/v1/quiosques/aplicacoes/{app['id']}", headers=ADMIN).status_code == 204


def test_aplicacao_validacao(client):
    r = client.post("/api/v1/quiosques/aplicacoes", json={"nome": "X", "tipo": "web", "alvo": "javascript:alert(1)"}, headers=ADMIN)
    assert r.status_code == 422
    assert client.post("/api/v1/quiosques/aplicacoes", json={"nome": "X", "tipo": "outro", "alvo": "a"}, headers=ADMIN).status_code == 422
    assert client.post("/api/v1/quiosques/aplicacoes", json={"nome": "X", "tipo": "nativo", "alvo": "a", "opcoes": [1]}, headers=ADMIN).status_code == 422
    assert client.post("/api/v1/quiosques/aplicacoes", json={"nome": "X", "tipo": "nativo", "alvo": "a"}).status_code == 403
    assert client.get("/api/v1/quiosques/aplicacoes").json() == []


# --- mosaico de câmeras (visualizador nativo kiosk-mosaic) -------------------


def _dvr(catalogo, dvr_id=7, nome="DVR Loja 1"):
    catalogo.dvrs[dvr_id] = {"id": dvr_id, "nome": nome, "loja": "001", "ativo": True, "canais": []}
    return dvr_id


def _app_mosaico(client):
    return _app(client, nome="Mosaico", tipo="nativo", alvo="/usr/local/bin/inovatech-mosaico",
                opcoes={"mosaico": True, "recarga_propria": True})


def test_mosaico_salvar_valida_e_sobe_versao(client, catalogo_fake):
    q, _ = _pair(client)
    dvr = _dvr(catalogo_fake)
    url = f"/api/v1/quiosques/{q['id']}/mosaico"
    body = {"layout": "2x2", "qualidade": "main", "tiles": [{"posicao": 0, "dvr_id": dvr, "canal": 3}, {"posicao": 3, "dvr_id": dvr, "canal": 1}]}
    assert client.put(url, json=body).status_code == 403                       # sem nível de acesso
    r = client.put(url, json=body, headers=ADMIN)
    assert r.status_code == 200, r.text
    salvo = r.json()
    assert salvo["mosaico_layout"] == "2x2" and salvo["mosaico_qualidade"] == "main"
    assert [(t["posicao"], t["canal"]) for t in salvo["tiles"]] == [(0, 3), (3, 1)]
    assert salvo["config_version"] == q["config_version"] + 1
    # posição fora da grade, repetida, DVR desconhecido
    assert client.put(url, json={**body, "layout": "1x1"}, headers=ADMIN).status_code == 422
    rep = {**body, "tiles": [{"posicao": 0, "dvr_id": dvr, "canal": 1}, {"posicao": 0, "dvr_id": dvr, "canal": 2}]}
    assert client.put(url, json=rep, headers=ADMIN).status_code == 422
    assert client.put(url, json={**body, "tiles": [{"posicao": 0, "dvr_id": 99, "canal": 1}]}, headers=ADMIN).status_code == 422
    # 3x3 aceita posição 8; trocar substitui tudo
    r = client.put(url, json={"layout": "3x3", "qualidade": "sub", "tiles": [{"posicao": 8, "dvr_id": dvr, "canal": 9}]}, headers=ADMIN)
    assert [(t["posicao"], t["canal"]) for t in r.json()["tiles"]] == [(8, 9)]
    # esvaziar não depende do catálogo
    catalogo_fake.dvrs.clear()
    assert client.put(url, json={"layout": "2x2", "qualidade": "sub", "tiles": []}, headers=ADMIN).json()["tiles"] == []


def test_me_mosaico_entrega_rtsp_so_para_a_carga_mosaico(client, catalogo_fake, monkeypatch):
    from app.services import dvrweb

    chamadas = []

    async def fake_rtsp(dvr_id, canal, qualidade):
        chamadas.append((dvr_id, canal, qualidade))
        if canal == 2:
            raise dvrweb.DvrwebError("DVRweb respondeu 502")
        return {"url": f"rtsp://u:p@10.0.0.7:554/Streaming/Channels/{canal}0{1 if qualidade == 'main' else 2}", "dvr_nome": "DVR Loja 1"}

    monkeypatch.setattr(dvrweb, "rtsp", fake_rtsp)
    monkeypatch.setattr(dvrweb, "_rtsp_cache", {})
    q, token = _pair(client)
    dvr = _dvr(catalogo_fake)
    tiles = [{"posicao": 0, "dvr_id": dvr, "canal": 1}, {"posicao": 1, "dvr_id": dvr, "canal": 2}, {"posicao": 2, "dvr_id": dvr, "canal": 3}]
    client.put(f"/api/v1/quiosques/{q['id']}/mosaico", json={"layout": "2x2", "qualidade": "sub", "tiles": tiles}, headers=ADMIN)
    me = lambda: client.get("/api/v1/kiosk/me/mosaico", headers={"X-Kiosk-Token": token})  # noqa: E731

    assert client.get("/api/v1/kiosk/me/mosaico").status_code == 401
    assert me().status_code == 409                                              # carga não é o mosaico
    web = _app(client)
    client.post(f"/api/v1/quiosques/{q['id']}/carga", json={"aplicacao_id": web["id"]}, headers=ADMIN)
    assert me().status_code == 409

    app = _app_mosaico(client)
    client.post(f"/api/v1/quiosques/{q['id']}/carga", json={"aplicacao_id": app["id"]}, headers=ADMIN)
    r = me()
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["layout"] == "2x2" and d["qualidade"] == "sub" and d["config_version"] == _config(client, token).json()["config_version"]
    por_pos = {t["posicao"]: t for t in d["tiles"]}
    assert por_pos[0]["rtsp"].endswith("/Streaming/Channels/102") and por_pos[0]["dvr_nome"] == "DVR Loja 1"
    assert por_pos[1]["rtsp"] is None and "502" in por_pos[1]["erro"]          # câmera indisponível
    assert por_pos[2]["rtsp"].endswith("/Streaming/Channels/302")

    # cache curto: a 2ª leitura logo em seguida não chama o DVRweb de novo (só o que falhou)
    n = len(chamadas)
    me()
    assert [c for c in chamadas[n:]] == [(dvr, 2, "sub")]

    # DVR que sumiu do catálogo vira tile indisponível, sem chamar o DVRweb
    catalogo_fake.dvrs.clear()
    assert all(t["rtsp"] is None and t["erro"] for t in me().json()["tiles"])


def test_me_mosaico_esconde_posicoes_fora_da_grade_e_aplicacao_desativada(client, catalogo_fake, monkeypatch):
    from app.services import dvrweb

    async def fake_rtsp(dvr_id, canal, qualidade):
        return {"url": f"rtsp://u:p@h/Streaming/Channels/{canal}01", "dvr_nome": "D"}

    monkeypatch.setattr(dvrweb, "rtsp", fake_rtsp)
    monkeypatch.setattr(dvrweb, "_rtsp_cache", {})
    q, token = _pair(client)
    dvr = _dvr(catalogo_fake)
    app = _app_mosaico(client)
    client.post(f"/api/v1/quiosques/{q['id']}/carga", json={"aplicacao_id": app["id"]}, headers=ADMIN)
    client.put(f"/api/v1/quiosques/{q['id']}/mosaico", headers=ADMIN,
               json={"layout": "3x3", "qualidade": "main", "tiles": [{"posicao": 0, "dvr_id": dvr, "canal": 1}, {"posicao": 8, "dvr_id": dvr, "canal": 2}]})
    me = lambda: client.get("/api/v1/kiosk/me/mosaico", headers={"X-Kiosk-Token": token})  # noqa: E731
    assert [t["posicao"] for t in me().json()["tiles"]] == [0, 8]
    client.put(f"/api/v1/quiosques/aplicacoes/{app['id']}", headers=ADMIN,
               json={"nome": "Mosaico", "tipo": "nativo", "alvo": "/usr/local/bin/inovatech-mosaico", "opcoes": {"mosaico": True}, "ativo": False})
    assert me().status_code == 409
