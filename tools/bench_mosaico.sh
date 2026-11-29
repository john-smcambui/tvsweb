#!/usr/bin/env bash
# Teste de carga do mosaico das TVs (tvsweb-streamer) contra os DVRs reais.
#
# Uso: tools/bench_mosaico.sh [DVR_ID] [CANAIS_A] [CANAIS_B] [SEGUNDOS]
#   padrão: DVR 5 (DVR 74), canais 1,2,5,6 e 7,8,13,3, 60 s por fase
#
# Cada fase é "qualidade:perfil:sessões" (perfil de latência: normal | baixa).
# Padrão: sub normal x baixa com 1 e 2 sessões, e 1 sessão main baixa.
# Cada sessão é criada pelo próprio tvsweb-streamer (mesmo código que as TVs usam),
# mantida viva buscando o playlist e encerrada no fim. Mede, por fase:
# CPU média/pico do ffmpeg (100% = 1 núcleo), RAM, speed= do ffmpeg (precisa
# ficar >= 1.0x), bitrate real gerado (bytes dos segmentos / duração), tempo
# até o 1º segmento (do pedido até o playlist ter um segmento, como a TV
# espera) e CPU total do servidor.
# Só roda sem sessões abertas (não derruba TV nenhuma assistindo).
# Ex.: FASES=sub:baixa:1,main:normal:1 tools/bench_mosaico.sh
set -euo pipefail

CONTAINER=${CONTAINER:-tvsweb-staging-streamer}
DVR_ID=${1:-5}
CANAIS_A=${2:-1,2,5,6}
CANAIS_B=${3:-7,8,13,3}
SEGUNDOS=${4:-60}

docker exec -i -e FASES="${FASES:-sub:normal:1,sub:baixa:1,sub:normal:2,sub:baixa:2,main:baixa:1}" -e DVR_ID="$DVR_ID" -e CANAIS_A="$CANAIS_A" -e CANAIS_B="$CANAIS_B" -e SEGUNDOS="$SEGUNDOS" \
    "$CONTAINER" python - <<'PY'
import os, statistics, sys, threading, time
import httpx
from app.core.security import streamer_token

API = "http://127.0.0.1:8001"
H = {"X-Internal-Token": streamer_token()}
DVR = int(os.environ["DVR_ID"]); SECS = int(os.environ["SEGUNDOS"])
SETS = [[int(c) for c in os.environ[k].split(",")] for k in ("CANAIS_A", "CANAIS_B")]
c = httpx.Client(base_url=API, timeout=40)

info = c.get("/internal/sessions", headers=H).json()
if info["sessoes"]:
    sys.exit(f"Há {len(info['sessoes'])} sessão(ões) abertas no tvsweb-streamer; rode o benchmark sem TVs assistindo.")
print(f"encoder: {info['hw']} | DVR {DVR} | {SECS}s por fase | CPU limitada pelo compose do tvsweb-streamer", flush=True)

def host_cpu():
    v = [int(x) for x in open("/proc/stat").readline().split()[1:]]
    return sum(v), v[3] + v[4]

def phase(nome, qualidade, perfil, conjuntos):
    sids, first = [], []
    for i, canais in enumerate(conjuntos):
        tiles = [{"posicao": p, "dvr_id": DVR, "canal": ch} for p, ch in enumerate(canais)]
        t0 = time.monotonic()
        r = c.post("/internal/sessions", headers=H, json={"tv_id": -1 - i, "qualidade": qualidade, "perfil": perfil,
                                                          "tiles": tiles, "qualidade_exata": True})
        r.raise_for_status()
        sids.append(r.json()["sid"]); first.append(time.monotonic() - t0)
    cpu, rss, speed, kbps = [], [], [], []
    tot0, idle0 = host_cpu(); end = time.monotonic() + SECS
    while time.monotonic() < end:
        for sid in sids:
            c.get(f"/api/v1/tv/hls/{sid}/index.m3u8")
        time.sleep(5)
        for s in c.get("/internal/sessions", headers=H).json()["sessoes"]:
            if s["sid"] in sids and s["rodando"]:
                cpu.append(s["cpu_pct"]); rss.append(s["rss_mb"])
                if s["speed"] is not None: speed.append(s["speed"])
                if s["bitrate_kbps"]: kbps.append(s["bitrate_kbps"])
    tot1, idle1 = host_cpu()
    restarts = sum(s["reinicios"] for s in c.get("/internal/sessions", headers=H).json()["sessoes"] if s["sid"] in sids)
    for sid in sids:
        c.delete(f"/internal/sessions/{sid}", headers=H)
    n = len(sids)
    return {
        "fase": nome, "perfil": perfil, "kbps": statistics.mean(kbps) if kbps else 0, "cpu_med": statistics.mean(cpu) * n if cpu else 0, "cpu_pico": max(cpu) if cpu else 0,
        "ram": max(rss) * n if rss else 0, "spd_min": min(speed) if speed else 0,
        "spd_med": statistics.mean(speed) if speed else 0, "seg1": max(first),
        "host": 100 * (1 - (idle1 - idle0) / max(1, tot1 - tot0)), "reinicios": restarts,
    }

rows = []
from app.core.config import settings
from streamer.sessions import PERFIS, perfil_segmento
print(f"main: {settings.TV_MOSAICO_HW_DECODE} câmera(s) na GPU | {settings.TV_MOSAICO_FPS} fps | {settings.TV_MOSAICO_BITRATE} pedidos | segmento: "
      + ", ".join(f"{p} {perfil_segmento(p, settings.TV_MOSAICO_SEGMENTO_S):g}s" for p in PERFIS), flush=True)
for fase in os.environ["FASES"].split(","):
    q, perfil, n = fase.split(":")
    nome = f"{n}x {q}"
    print(f"... {nome} {perfil}", flush=True)
    rows.append(phase(nome, q, perfil, SETS[:int(n)]))
    time.sleep(3)

print()
print("| Fase    | Perfil | CPU ffmpeg média | CPU pico (1 sessão) | RAM ffmpeg | speed mín / média | Bitrate real (por sessão) | 1º segmento | CPU do servidor | Reinícios |")
print("|---------|--------|------------------|---------------------|------------|-------------------|---------------------------|-------------|-----------------|-----------|")
for r in rows:
    print(f"| {r['fase']:7s} | {r['perfil']:6s} | {r['cpu_med']:15.0f}% | {r['cpu_pico']:18.0f}% | {r['ram']:7.0f} MB | {r['spd_min']:5.2f}x / {r['spd_med']:4.2f}x   | {r['kbps'] / 1000:20.2f} Mb/s | {r['seg1']:9.1f} s | {r['host']:14.0f}% | {r['reinicios']:9d} |")
print("\nCPU do ffmpeg: 100% = 1 núcleo (o servidor tem 2). CPU do servidor: média de todos os núcleos, com tudo que roda nele.")
print("1º segmento: do pedido até o playlist ter um segmento (inclui o probe das câmeras). Bitrate real: média das amostras a cada 5 s.")
PY
