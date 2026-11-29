from datetime import timedelta

from app.models.tv_pareamento import TvPareamento
from app.services.tvs import CODE_ALPHABET, purge_expired_pairings, utcnow

ADMIN = {"X-Auth-Role": "administrador"}


def _add_dvr(db=None, nome="DVR Frente"):
    """DVR no catálogo vindo do DVRweb (o TV'sWEB não tem tabela de DVRs)."""
    from app.services.dvrweb import catalogo

    dvr_id = max(catalogo.dvrs, default=0) + 1
    catalogo.dvrs[dvr_id] = {"id": dvr_id, "nome": nome, "loja": "001", "ativo": True, "canais": []}
    return dvr_id


def _pair(client, nome="TV Caixa"):
    """start -> claim -> status; devolve (tv, token)."""
    start = client.post("/api/v1/tv/pair/start", json={"device_id": "roku-1", "modelo": "Roku Express", "serial": "SN1"})
    assert start.status_code == 201
    claim = client.post("/api/v1/tvs/claim", json={"codigo": start.json()["codigo"], "nome": nome, "loja": "001"}, headers=ADMIN)
    assert claim.status_code == 201
    status = client.get("/api/v1/tv/pair/status", params={"pair_id": start.json()["pair_id"]})
    return claim.json(), status.json()["token"]


def test_pareamento_completo(client):
    start = client.post("/api/v1/tv/pair/start", json={"device_id": "roku-1", "modelo": "Roku Express", "serial": "SN1"})
    assert start.status_code == 201
    body = start.json()
    assert len(body["codigo"]) == 6 and set(body["codigo"]) <= set(CODE_ALPHABET)
    pair_id = body["pair_id"]

    assert client.get("/api/v1/tv/pair/status", params={"pair_id": pair_id}).json() == {"status": "aguardando", "token": None}

    # código em minúsculas também vale (é digitado à mão)
    claim = client.post("/api/v1/tvs/claim", json={"codigo": body["codigo"].lower(), "nome": "TV Caixa", "loja": "002"}, headers=ADMIN)
    assert claim.status_code == 201
    tv = claim.json()
    assert tv["modelo"] == "Roku Express" and tv["serial"] == "SN1"
    assert tv["modo"] == "mosaico" and tv["qualidade_mosaico"] == "main"
    assert tv["token_ativo"] is True and tv["online"] is False

    first = client.get("/api/v1/tv/pair/status", params={"pair_id": pair_id}).json()
    assert first["status"] == "pareado" and first["token"]
    second = client.get("/api/v1/tv/pair/status", params={"pair_id": pair_id}).json()
    assert second == {"status": "pareado", "token": None}  # entregue uma única vez

    token = first["token"]
    config = client.get("/api/v1/tv/me/config", headers={"X-TV-Token": token})
    assert config.status_code == 200
    assert config.json() == {
        "tv_id": tv["id"],
        "nome": "TV Caixa",
        "loja": "002",
        "modo": "mosaico",
        "qualidade_mosaico": "main",
        "perfil_latencia": "baixa",
        "config_version": 1,
        "mosaico": {"layout": "2x2", "tiles": []},
        "propaganda": None,
        "playlist_version": 0,
        "orientacao": "horizontal",
        "pronta": True,
        "itens": [],
    }

    hb = client.post("/api/v1/tv/me/heartbeat", headers={"X-TV-Token": token}, json={"ip_local": "192.168.1.50", "app_version": "0.1.0", "estado": "ok"})
    assert hb.json() == {"config_version": 1, "playlist_version": 0}
    listed = client.get("/api/v1/tvs").json()[0]
    assert listed["online"] is True and listed["ip_local"] == "192.168.1.50" and listed["app_version"] == "0.1.0"


def test_codigo_usado_ou_errado_nao_reivindica(client):
    start = client.post("/api/v1/tv/pair/start", json={"device_id": "roku-1"}).json()
    payload = {"codigo": start["codigo"], "nome": "TV", "loja": "001"}
    assert client.post("/api/v1/tvs/claim", json=payload).status_code == 403  # sem nível de acesso
    assert client.post("/api/v1/tvs/claim", json=payload, headers=ADMIN).status_code == 201
    assert client.post("/api/v1/tvs/claim", json=payload, headers=ADMIN).status_code == 404  # já usado
    assert client.post("/api/v1/tvs/claim", json={**payload, "codigo": "ZZZZZZ"}, headers=ADMIN).status_code == 404


def test_pareamento_expirado(client, db_session):
    db, _ = db_session
    start = client.post("/api/v1/tv/pair/start", json={"device_id": "roku-1"}).json()
    pareamento = db.query(TvPareamento).filter_by(pair_id=start["pair_id"]).one()
    pareamento.expira_em = utcnow() - timedelta(seconds=1)
    db.commit()

    assert client.get("/api/v1/tv/pair/status", params={"pair_id": start["pair_id"]}).json()["status"] == "expirado"
    claim = client.post("/api/v1/tvs/claim", json={"codigo": start["codigo"], "nome": "TV", "loja": "001"}, headers=ADMIN)
    assert claim.status_code == 404

    assert purge_expired_pairings(db) == 1
    assert client.get("/api/v1/tv/pair/status", params={"pair_id": start["pair_id"]}).json()["status"] == "expirado"


def test_token_invalido(client):
    tv, token = _pair(client)
    assert client.get("/api/v1/tv/me/config").status_code == 401
    assert client.get("/api/v1/tv/me/config", headers={"X-TV-Token": "nao-existe"}).status_code == 401
    assert client.post("/api/v1/tv/me/heartbeat", headers={"X-TV-Token": "nao-existe"}, json={}).status_code == 401

    # TV inativa
    client.put(f"/api/v1/tvs/{tv['id']}", json={"ativo": False}, headers=ADMIN)
    assert client.get("/api/v1/tv/me/config", headers={"X-TV-Token": token}).status_code == 401
    client.put(f"/api/v1/tvs/{tv['id']}", json={"ativo": True}, headers=ADMIN)
    assert client.get("/api/v1/tv/me/config", headers={"X-TV-Token": token}).status_code == 200

    # token revogado
    revoked = client.post(f"/api/v1/tvs/{tv['id']}/revogar-token", headers=ADMIN).json()
    assert revoked["token_ativo"] is False
    assert client.get("/api/v1/tv/me/config", headers={"X-TV-Token": token}).status_code == 401


def test_config_version_incrementa(client, db_session):
    db, _ = db_session
    dvr_id = _add_dvr(db)
    tv, token = _pair(client)
    tv_url = f"/api/v1/tvs/{tv['id']}"
    assert tv["config_version"] == 1

    assert client.put(tv_url, json={"nome": "TV Caixa 2", "qualidade_mosaico": "sub"}, headers=ADMIN).json()["config_version"] == 2
    # sem mudança de fato, não sobe
    assert client.put(tv_url, json={"nome": "TV Caixa 2"}, headers=ADMIN).json()["config_version"] == 2

    tiles = [{"posicao": 0, "dvr_id": dvr_id, "canal": 1}, {"posicao": 3, "dvr_id": dvr_id, "canal": 4}]
    updated = client.put(f"{tv_url}/mosaico", json={"tiles": tiles}, headers=ADMIN).json()
    assert updated["config_version"] == 3 and len(updated["tiles"]) == 2

    plan = {
        "version": 1,
        "name": "Frente",
        "gridSize": 4,
        "tiles": [
            {"index": 0, "dvrId": None, "channel": None},
            {"index": 1, "dvrId": 9999, "channel": 1},  # DVR que não existe nesta base
            {"index": 2, "dvrId": dvr_id, "channel": 2},
            {"index": 3, "dvrId": dvr_id, "channel": None},
            {"index": 4, "dvrId": dvr_id, "channel": 5},
            {"index": 5, "dvrId": str(dvr_id), "channel": 6},
            {"index": 6, "dvrId": dvr_id, "channel": 7},
            {"index": 7, "dvrId": dvr_id, "channel": 8},
        ],
    }
    imported = client.post(f"{tv_url}/mosaico/importar", json=plan, headers=ADMIN).json()
    assert imported["config_version"] == 4
    assert [(t["posicao"], t["canal"]) for t in imported["tiles"]] == [(0, 2), (1, 5), (2, 6), (3, 7)]

    hb = client.post("/api/v1/tv/me/heartbeat", headers={"X-TV-Token": token}, json={})
    assert hb.json() == {"config_version": 4, "playlist_version": 0}
    config = client.get("/api/v1/tv/me/config", headers={"X-TV-Token": token}).json()
    assert config["nome"] == "TV Caixa 2" and config["qualidade_mosaico"] == "sub"
    assert config["mosaico"]["tiles"][0] == {"posicao": 0, "dvr_id": dvr_id, "canal": 2, "dvr_nome": "DVR Frente"}


def test_mosaico_validacao(client, db_session):
    db, _ = db_session
    dvr_id = _add_dvr(db)
    tv, _ = _pair(client)
    url = f"/api/v1/tvs/{tv['id']}/mosaico"

    five = [{"posicao": i % 4, "dvr_id": dvr_id, "canal": 1} for i in range(5)]
    assert client.put(url, json={"tiles": five}, headers=ADMIN).status_code == 422
    assert client.put(url, json={"tiles": [{"posicao": 4, "dvr_id": dvr_id, "canal": 1}]}, headers=ADMIN).status_code == 422
    assert client.put(url, json={"tiles": [{"posicao": 0, "dvr_id": 9999, "canal": 1}]}, headers=ADMIN).status_code == 422
    dup = [{"posicao": 0, "dvr_id": dvr_id, "canal": 1}, {"posicao": 0, "dvr_id": dvr_id, "canal": 2}]
    assert client.put(url, json={"tiles": dup}, headers=ADMIN).status_code == 422
    assert client.post(f"{url}/importar", json={"tiles": [{"dvrId": 9999, "channel": 1}]}, headers=ADMIN).status_code == 422
    assert client.get(f"/api/v1/tvs/{tv['id']}").json()["config_version"] == 1

    # trocar o mosaico inteiro (inclusive reaproveitando posições) funciona
    ok = [{"posicao": 0, "dvr_id": dvr_id, "canal": 1}]
    assert client.put(url, json={"tiles": ok}, headers=ADMIN).status_code == 200
    assert client.put(url, json={"tiles": ok}, headers=ADMIN).status_code == 200

    assert client.delete(f"/api/v1/tvs/{tv['id']}", headers=ADMIN).status_code == 204
    assert client.get(f"/api/v1/tvs/{tv['id']}").status_code == 404


def test_repareamento_mantem_tv_e_troca_token(client, db_session):
    db, _ = db_session
    dvr_id = _add_dvr(db)
    tv, old_token = _pair(client)
    tv_url = f"/api/v1/tvs/{tv['id']}"
    client.put(f"{tv_url}/mosaico", json={"tiles": [{"posicao": 0, "dvr_id": dvr_id, "canal": 2}]}, headers=ADMIN)
    client.put(tv_url, json={"modo": "mediaweb"}, headers=ADMIN)
    before = client.get(tv_url).json()

    start = client.post("/api/v1/tv/pair/start", json={"device_id": "roku-novo", "modelo": "Roku Ultra", "serial": "SN2"}).json()
    claim = client.post("/api/v1/tvs/claim", json={"codigo": start["codigo"], "tv_id": tv["id"]}, headers=ADMIN)
    assert claim.status_code == 200
    after = claim.json()
    assert after["id"] == tv["id"] and after["nome"] == before["nome"] and after["loja"] == before["loja"]
    assert after["modo"] == "mediaweb" and after["tiles"] == before["tiles"]
    assert after["config_version"] == before["config_version"] + 1
    assert after["modelo"] == "Roku Ultra" and after["serial"] == "SN2"
    assert len(client.get("/api/v1/tvs").json()) == 1

    new_token = client.get("/api/v1/tv/pair/status", params={"pair_id": start["pair_id"]}).json()["token"]
    assert new_token and new_token != old_token
    assert client.get("/api/v1/tv/me/config", headers={"X-TV-Token": old_token}).status_code == 401
    assert client.get("/api/v1/tv/me/config", headers={"X-TV-Token": new_token}).status_code == 200


def test_claim_valida_nome_loja_e_tv_id(client):
    start = client.post("/api/v1/tv/pair/start", json={"device_id": "roku-1"}).json()
    assert client.post("/api/v1/tvs/claim", json={"codigo": start["codigo"]}, headers=ADMIN).status_code == 422
    assert client.post("/api/v1/tvs/claim", json={"codigo": start["codigo"], "tv_id": 999}, headers=ADMIN).status_code == 404
    # o código continua valendo depois das tentativas recusadas
    assert client.post("/api/v1/tvs/claim", json={"codigo": start["codigo"], "nome": "TV", "loja": "001"}, headers=ADMIN).status_code == 201


def test_perfil_latencia_e_fallback(client):
    tv, token = _pair(client)
    tv_url = f"/api/v1/tvs/{tv['id']}"
    h = {"X-TV-Token": token}
    assert tv["perfil_latencia"] == "baixa" and tv["fallback_latencia"] is False
    assert client.get("/api/v1/tv/me/config", headers=h).json()["perfil_latencia"] == "baixa"
    assert client.put(tv_url, json={"perfil_latencia": "experimental"}, headers=ADMIN).status_code == 422
    assert client.put(tv_url, json={"perfil_latencia": "normal"}, headers=ADMIN).json()["config_version"] == 2

    # o app desistiu do perfil baixa: o painel mostra o aviso enquanto a TV estiver online
    client.post("/api/v1/tv/me/heartbeat", headers=h, json={"estado": "fallback_latencia"})
    read = client.get(tv_url).json()
    assert read["estado"] == "fallback_latencia" and read["fallback_latencia"] is True
    # a próxima troca de configuração encerra o fallback (o aviso some na hora)
    read = client.put(tv_url, json={"perfil_latencia": "baixa"}, headers=ADMIN).json()
    assert read["config_version"] == 3 and read["fallback_latencia"] is False and read["estado"] is None
    client.post("/api/v1/tv/me/heartbeat", headers=h, json={"estado": "mosaico:playing"})
    assert client.get(tv_url).json()["estado"] == "mosaico:playing"
    assert client.post("/api/v1/tv/me/heartbeat", headers=h, json={"estado": "x" * 41}).status_code == 422


def test_rotas_novas_e_antigas_do_app(client):
    """/api/v1/app (TV'sWEB) e /api/v1/tv (caminho antigo do DVRweb) são as mesmas rotas."""
    start = client.post("/api/v1/app/pair/start", json={"device_id": "roku-2"})
    assert start.status_code == 201
    pair_id = start.json()["pair_id"]
    assert client.get("/api/v1/tv/pair/status", params={"pair_id": pair_id}).json()["status"] == "aguardando"
    claim = client.post("/api/v1/tvs/claim", json={"codigo": start.json()["codigo"], "nome": "TV Nova", "loja": "001"}, headers=ADMIN)
    token = client.get("/api/v1/app/pair/status", params={"pair_id": pair_id}).json()["token"]
    for base in ("/api/v1/app", "/api/v1/tv"):
        assert client.get(f"{base}/me/config", headers={"X-TV-Token": token}).json()["tv_id"] == claim.json()["id"]


def test_token_temporario_fica_criptografado_no_banco(client, db_session):
    _, TestingSession = db_session
    start = client.post("/api/v1/app/pair/start", json={"device_id": "roku-3"}).json()
    client.post("/api/v1/tvs/claim", json={"codigo": start["codigo"], "nome": "TV Cripto", "loja": "001"}, headers=ADMIN)
    db = TestingSession()
    from sqlalchemy import text

    bruto = db.execute(text("SELECT token_temporario FROM tv_pareamentos")).scalar()
    db.close()
    token = client.get("/api/v1/app/pair/status", params={"pair_id": start["pair_id"]}).json()["token"]
    assert bruto and bruto.startswith("gAAAA") and token not in bruto   # Fernet, não o token puro


def test_mosaico_sem_catalogo_responde_503(client, catalogo_fake):
    tv, _ = _pair(client)
    r = client.put(f"/api/v1/tvs/{tv['id']}/mosaico", json={"tiles": [{"posicao": 0, "dvr_id": 1, "canal": 1}]}, headers=ADMIN)
    assert r.status_code == 503
    # esvaziar o mosaico não depende do catálogo
    assert client.put(f"/api/v1/tvs/{tv['id']}/mosaico", json={"tiles": []}, headers=ADMIN).status_code == 200
