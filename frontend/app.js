// Painel do TV'sWEB. Prefixo em que o app foi publicado, tirado da própria URL:
// "/tv" atrás do gateway Nginx (http://IP/tv/), "" direto na API (:8000/).
const APP_BASE = location.pathname.replace(/\/[^/]*$/, "");
const API_BASE = `${APP_BASE}/api/v1`;
if (APP_BASE) document.getElementById("btn-exit-portal")?.classList.remove("hidden");

let dvrsCache = [];        // catálogo de DVRs vindo do DVRweb (sem senhas)
let canaisCache = {};      // dvrId -> Promise<[{channel_number, name}]>
let souGestor = false;     // Administrador/Diretor (X-Auth-Role do login central)

const LOJA_OPTIONS = [
  { code: "001", label: "Matriz" },
  { code: "002", label: "Loja Praia" },
  { code: "004", label: "Loja Centro" },
  { code: "006", label: "Loja Norte" },
  { code: "007", label: "Loja Sul" },
  { code: "008", label: "Loja Leste" },
  { code: "DP/RH", label: "Dep. Pessoal/Rec. Humanos" },
  { code: "MON", label: "Monitoramento" },
];
function lojaLabel(code) {
  const opt = LOJA_OPTIONS.find((o) => o.code === code);
  return opt ? `${opt.label} (${opt.code})` : code || "—";
}

function populateLojaSelects() {
  const optionsHtml = LOJA_OPTIONS.map((o) => `<option value="${o.code}">${o.label} (${o.code})</option>`).join("");
  document.querySelectorAll("select.loja-select").forEach((select) => {
    select.innerHTML = optionsHtml;
  });
}

function populateLojaFilterSelects() {
  const optionsHtml =
    `<option value="">Todas as lojas</option>` +
    LOJA_OPTIONS.map((o) => `<option value="${o.code}">${o.label} (${o.code})</option>`).join("");
  document.querySelectorAll("select.loja-filter-select").forEach((select) => {
    select.innerHTML = optionsHtml;
  });
}

async function fetchJSON(url, options = {}) {
  const response = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body = await response.json();
      detail = body.detail || detail;
    } catch (_) {
      /* ignore */
    }
    throw new Error(detail);
  }
  if (response.status === 204) return null;
  return response.json();
}

function toast(message, type = "success") {
  const el = document.getElementById("toast");
  el.textContent = message;
  el.className =
    "fixed bottom-4 right-4 px-4 py-3 rounded-lg shadow-lg text-sm text-white z-50 " +
    (type === "error" ? "bg-red-600" : "bg-slate-900");
  el.classList.remove("hidden");
  setTimeout(() => el.classList.add("hidden"), 3500);
}

function formatDateTime(value) {
  if (!value) return "—";
  const d = new Date(value);
  return d.toLocaleString("pt-BR");
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text == null ? "" : String(text);
  return div.innerHTML;
}

function tileIndexFromId(id) {
  return Number(id.split("-").pop());
}

function dvrLojaCode(dvrId) {
  const dvr = dvrsCache.find((d) => String(d.id) === String(dvrId));
  return dvr ? dvr.loja : "";
}

function liveLojaOptionsHtml(selectedLoja) {
  const presentCodes = new Set(dvrsCache.map((d) => d.loja));
  const options = LOJA_OPTIONS.filter((o) => presentCodes.has(o.code))
    .map((o) => `<option value="${o.code}" ${o.code === selectedLoja ? "selected" : ""}>${o.label} (${o.code})</option>`)
    .join("");
  return `<option value="">Selecione a loja...</option>${options}`;
}

function liveDvrOptionsHtml(selectedDvrId, lojaFilter) {
  const options = dvrsCache
    .filter((dvr) => !lojaFilter || dvr.loja === lojaFilter)
    .map((dvr) => `<option value="${dvr.id}" ${String(dvr.id) === String(selectedDvrId) ? "selected" : ""}>${dvr.nome}</option>`)
    .join("");
  const placeholder = lojaFilter ? "Selecione o DVR..." : "Selecione a loja primeiro";
  return `<option value="">${placeholder}</option>${options}`;
}


// ---------------------------------------------------------------------------
// TVs Roku — pareamento, configuração e mosaico 2x2 (ver backend/app/api/v1/tvs.py).
// O editor de mosaico usa o filtro encadeado Loja -> DVR -> Canal (o mesmo do
// Ao Vivo do DVRweb), com os DVRs do catálogo que vem do DVRweb (/api/v1/dvrs).
// ---------------------------------------------------------------------------

const TVS_REFRESH_INTERVAL_MS = 90000;
const TV_MOSAICO_TILES = 4;
const TV_MODO_LABEL = { mosaico: "Mosaico", mediaweb: "MediaWeb", propaganda: "MediaWeb" };

let tvsCache = [];
let tvMosaicoTvId = null;
let tvMosaicoDraft = []; // uma posição por tile: { loja, dvrId, channel }
// o mesmo editor serve ao quiosque (visualizador nativo kiosk-mosaic): grade 1x1/2x2/3x3 e qualidade
let mosaicoKqId = null;  // não nulo = editando o mosaico deste quiosque (não de uma TV)
const KQ_LAYOUT_LADO = { "1x1": 1, "2x2": 2, "3x3": 3 };

async function loadTVs() {
  tvsCache = await fetchJSON(`${API_BASE}/tvs`);
  renderTVsTable();
}

function formatUptime(seconds) {
  const m = Math.floor(seconds / 60);
  return m >= 60 ? `${Math.floor(m / 60)}h${String(m % 60).padStart(2, "0")}` : `${m} min`;
}

// Card "Transmissões ao vivo": um mosaico por linha (o tv-streamer pode estar fora do ar sem afetar a tabela)
async function loadTvStreams() {
  const list = document.getElementById("tvs-streams-list");
  const summary = document.getElementById("tvs-streams-summary");
  let data;
  try {
    data = await fetchJSON(`${API_BASE}/tvs/streams`);
  } catch (err) {
    summary.textContent = "";
    list.innerHTML = `<p class="py-2 text-xs text-red-600">Servidor de vídeo indisponível: ${escapeHtml(err.message)}</p>`;
    return;
  }
  summary.textContent = `${data.sessoes.length} de ${data.max_sessoes} · encoder ${data.hw === "none" ? "software" : data.hw.toUpperCase()}`;
  if (data.sessoes.length === 0) {
    list.innerHTML = '<p class="py-2 text-xs text-slate-400">Nenhum mosaico no ar. Ele começa quando uma TV em modo Mosaico abre o vídeo.</p>';
    return;
  }
  list.innerHTML = data.sessoes
    .map((s) => {
      const cams = s.tiles
        .map((t) => `<span class="${t.disponivel ? "" : "text-red-600"}">${escapeHtml(t.rotulo || `DVR #${t.dvr_id} – Canal ${t.canal}`)}${t.disponivel ? "" : " (indisponível)"}</span>`)
        .join(" · ");
      const speed = s.speed == null ? "—" : `${s.speed.toFixed(2)}x`;
      return `
        <div class="py-2 flex flex-wrap items-start justify-between gap-x-4 gap-y-1">
          <div class="min-w-0">
            <p class="font-medium text-slate-800"><span class="tv-led${s.rodando ? " tv-led--on" : ""}"></span> <span class="font-mono text-xs text-slate-500">${s.sid.slice(0, 8)}</span> · ${s.qualidade} · latência ${s.perfil || "normal"} · ${escapeHtml(s.tvs.join(", ") || "nenhuma TV")}</p>
            <p class="text-xs text-slate-500">${cams}</p>
          </div>
          <p class="text-xs text-slate-500 whitespace-nowrap font-mono">no ar ${formatUptime(s.uptime_s)} · CPU ${Math.round(s.cpu_pct)}% · ${Math.round(s.rss_mb)} MB · ${speed}${s.bitrate_kbps ? ` · ${(s.bitrate_kbps / 1000).toFixed(1)} Mb/s` : ""}</p>
        </div>`;
    })
    .join("");
}

function tvStatusHtml(tv) {
  if (!tv.token_ativo) {
    return '<span class="text-xs font-semibold px-2 py-1 rounded-full bg-amber-100 text-amber-700">Token revogado</span>';
  }
  if (!tv.ativo) {
    return '<span class="text-xs font-semibold px-2 py-1 rounded-full bg-slate-100 text-slate-500">Inativa</span>';
  }
  const status = `<span class="inline-flex items-center gap-2"><span class="tv-led${tv.online ? " tv-led--on" : ""}"></span>${tv.online ? "Online" : "Offline"}</span>`;
  if (!tv.fallback_latencia) return status;
  // o app desistiu da latência baixa (rebuffer demais) e está tocando a normal até a próxima alteração
  return `${status}<span class="block mt-1 text-[11px] font-semibold text-amber-700" title="Mais de 3 travadas em 2 minutos na latência Baixa. A TV voltou sozinha para a Normal e fica nela até a próxima alteração desta TV.">Latência baixa falhou · usando normal</span>`;
}

function renderTVsTable() {
  const tbody = document.getElementById("tvs-table-body");
  const lojaFilter = document.getElementById("tvs-filter-loja").value;
  const filtered = lojaFilter ? tvsCache.filter((tv) => tv.loja === lojaFilter) : tvsCache;

  if (tvsCache.length === 0) {
    tbody.innerHTML = `<tr><td colspan="8" class="px-4 py-6 text-center text-slate-400 text-sm">Nenhuma TV pareada. Use "+ Parear TV" com o código exibido na TV.</td></tr>`;
    return;
  }
  if (filtered.length === 0) {
    tbody.innerHTML = `<tr><td colspan="8" class="px-4 py-6 text-center text-slate-400 text-sm">Nenhuma TV pareada para a loja selecionada.</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered
    .map(
      (tv) => `
      <tr>
        <td data-label="Nome" class="px-4 py-3 font-medium text-slate-800">${escapeHtml(tv.nome)}</td>
        <td data-label="Loja" class="px-4 py-3 text-slate-500">${lojaLabel(tv.loja)}</td>
        <td data-label="Modo" class="px-4 py-3 text-slate-500 whitespace-nowrap"><span>${TV_MODO_LABEL[tv.modo] || tv.modo}${tv.modo === "mosaico" ? ` <span class="text-xs text-slate-400">· ${tv.tiles.length}/4 · ${tv.qualidade_mosaico} · latência ${tv.perfil_latencia}</span>` : ""}</span></td>
        <td data-label="Status" class="px-4 py-3 whitespace-nowrap">${tvStatusHtml(tv)}</td>
        <td data-label="Último contato" class="px-4 py-3 text-slate-500">${formatDateTime(tv.ultimo_contato)}</td>
        <td data-label="IP" class="px-4 py-3 text-slate-500 font-mono text-xs">${escapeHtml(tv.ip_local || "—")}</td>
        <td data-label="Versão do app" class="px-4 py-3 text-slate-500 font-mono text-xs">${escapeHtml(tv.app_version || "—")}</td>
        <td data-label="Ações" class="px-4 py-3 text-right space-x-2 whitespace-nowrap">
          <button title="Editar" class="manager-only inline-flex items-center text-xs font-medium text-slate-600 hover:text-slate-900" onclick="openEditTvModal(${tv.id})">
            <svg xmlns="http://www.w3.org/2000/svg" class="h-4 w-4" viewBox="0 0 20 20" fill="currentColor">
              <path d="M13.586 3.586a2 2 0 112.828 2.828l-8.5 8.5a2 2 0 01-.878.507l-3 .75a.5.5 0 01-.606-.606l.75-3a2 2 0 01.507-.878l8.5-8.5z" />
            </svg>
          </button>
          <button class="text-xs font-medium text-blue-600 hover:underline" onclick="openTvMosaicoModal(${tv.id})">Mosaico</button>
          <button class="manager-only text-xs font-medium text-blue-600 hover:underline" onclick="openPairTvModal(${tv.id})">Parear novamente</button>
          <button class="manager-only text-xs font-medium text-amber-700 hover:underline disabled:opacity-40 disabled:no-underline" onclick="revokeTvToken(${tv.id})" ${tv.token_ativo ? "" : "disabled"}>Revogar</button>
          <button class="manager-only text-xs font-medium text-red-600 hover:underline" onclick="deleteTV(${tv.id})">Excluir</button>
        </td>
      </tr>`
    )
    .join("");
}

function openModal(modal) {
  modal.classList.remove("hidden");
  modal.classList.add("flex");
}

function closeModal(modal) {
  modal.classList.add("hidden");
  modal.classList.remove("flex");
}

let pairTvRepairId = null; // TV existente no "Parear novamente"; null = TV nova

// Sem tvId: TV nova (código, nome e loja). Com tvId: re-pareamento — só o
// código; a TV mantém nome, loja, modo e mosaico e ganha um token novo.
function openPairTvModal(tvId = null) {
  const tv = tvId ? tvsCache.find((t) => t.id === tvId) : null;
  if (tvId && !tv) return;
  pairTvRepairId = tv ? tv.id : null;
  const form = document.getElementById("pair-tv-form");
  form.reset();
  document.getElementById("pair-tv-title").textContent = tv ? `Parear novamente — ${tv.nome}` : "Parear TV";
  document.getElementById("pair-tv-hint").textContent = tv
    ? "Digite o código que aparece na TV. O token atual deixa de valer e a TV mantém nome, loja, modo e mosaico."
    : "Abra o app na TV e digite o código que aparece na tela. Ele vale por 10 minutos.";
  document.getElementById("pair-tv-new-fields").classList.toggle("hidden", !!tv);
  form.elements["nome"].required = !tv;
  form.elements["loja"].required = !tv;
  openModal(document.getElementById("pair-tv-modal"));
  document.getElementById("pair-tv-codigo").focus();
}

function initPairTvModal() {
  const modal = document.getElementById("pair-tv-modal");
  const form = document.getElementById("pair-tv-form");
  const codigo = document.getElementById("pair-tv-codigo");
  const close = () => {
    closeModal(modal);
    form.reset();
  };

  document.getElementById("btn-open-pair-tv").addEventListener("click", () => openPairTvModal());
  document.getElementById("btn-cancel-pair-tv").addEventListener("click", close);
  // o código da TV só tem letras maiúsculas e números (hífen/espaço colados junto são ignorados)
  codigo.addEventListener("input", () => {
    codigo.value = codigo.value.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 6);
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const formData = new FormData(form);
    const payload = pairTvRepairId
      ? { codigo: formData.get("codigo"), tv_id: pairTvRepairId }
      : { codigo: formData.get("codigo"), nome: formData.get("nome").trim(), loja: formData.get("loja") };
    try {
      const tv = await fetchJSON(`${API_BASE}/tvs/claim`, { method: "POST", body: JSON.stringify(payload) });
      toast(`TV "${tv.nome}" ${pairTvRepairId ? "pareada novamente" : "pareada"}. Ela sai da tela do código em instantes.`);
      close();
      await loadTVs();
    } catch (err) {
      toast(`Erro ao parear TV: ${err.message}`, "error");
    }
  });
}

function openEditTvModal(tvId) {
  const tv = tvsCache.find((t) => t.id === tvId);
  if (!tv) return;
  const form = document.getElementById("edit-tv-form");
  form.elements["id"].value = tv.id;
  form.elements["nome"].value = tv.nome;
  form.elements["loja"].value = tv.loja;
  form.elements["modo"].value = tv.modo;
  form.elements["qualidade_mosaico"].value = tv.qualidade_mosaico;
  form.elements["perfil_latencia"].value = tv.perfil_latencia;
  form.elements["ativo"].checked = tv.ativo;
  openModal(document.getElementById("edit-tv-modal"));
}

function initEditTvModal() {
  const modal = document.getElementById("edit-tv-modal");
  const form = document.getElementById("edit-tv-form");
  document.getElementById("btn-cancel-edit-tv").addEventListener("click", () => closeModal(modal));

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const formData = new FormData(form);
    const payload = {
      nome: formData.get("nome").trim(),
      loja: formData.get("loja"),
      modo: formData.get("modo"),
      qualidade_mosaico: formData.get("qualidade_mosaico"),
      perfil_latencia: formData.get("perfil_latencia"),
      ativo: formData.get("ativo") === "on",
    };
    try {
      await fetchJSON(`${API_BASE}/tvs/${formData.get("id")}`, { method: "PUT", body: JSON.stringify(payload) });
      toast("TV atualizada.");
      closeModal(modal);
      await loadTVs();
    } catch (err) {
      toast(`Erro ao atualizar TV: ${err.message}`, "error");
    }
  });
}

async function revokeTvToken(tvId) {
  const tv = tvsCache.find((t) => t.id === tvId);
  if (!tv) return;
  if (!confirm(`Revogar o token da TV "${tv.nome}"? Ela volta para a tela de pareamento e para de receber a configuração.`)) return;
  try {
    await fetchJSON(`${API_BASE}/tvs/${tvId}/revogar-token`, { method: "POST" });
    toast("Token revogado.");
    await loadTVs();
  } catch (err) {
    toast(`Erro ao revogar token: ${err.message}`, "error");
  }
}

async function deleteTV(tvId) {
  const tv = tvsCache.find((t) => t.id === tvId);
  if (!tv) return;
  if (!confirm(`Excluir a TV "${tv.nome}"? Ela perde o acesso e o mosaico configurado.`)) return;
  try {
    await fetchJSON(`${API_BASE}/tvs/${tvId}`, { method: "DELETE" });
    toast("TV excluída.");
    await loadTVs();
  } catch (err) {
    toast(`Erro ao excluir TV: ${err.message}`, "error");
  }
}

function tvMosaicoDraftFrom(tv, total = TV_MOSAICO_TILES) {
  return Array.from({ length: total }, (_, i) => {
    const tile = tv.tiles.find((t) => t.posicao === i);
    return tile ? { loja: dvrLojaCode(tile.dvr_id), dvrId: tile.dvr_id, channel: tile.canal } : { loja: "", dvrId: null, channel: null };
  });
}

function tvMosaicoTileHtml(i) {
  const { loja, dvrId } = tvMosaicoDraft[i];
  return `
    <div class="tv-screen__tile">
      <span class="tv-screen__pos">${i + 1}</span>
      <div class="w-full max-w-[220px] space-y-1.5">
        <select id="tv-tile-loja-${i}" class="tv-tile-loja-select w-full text-xs">${liveLojaOptionsHtml(loja)}</select>
        <select id="tv-tile-dvr-${i}" class="tv-tile-dvr-select w-full text-xs" ${loja ? "" : "disabled"}>${liveDvrOptionsHtml(dvrId, loja)}</select>
        <select id="tv-tile-channel-${i}" class="tv-tile-channel-select w-full text-xs" disabled></select>
      </div>
    </div>`;
}

function renderTvMosaicoGrid() {
  const grid = document.getElementById("tv-mosaico-grid");
  const lado = Math.round(Math.sqrt(tvMosaicoDraft.length)) || 2;
  // celular: uma coluna (regra do CSS); senão a grade do layout (1x1, 2x2, 3x3)
  grid.style.gridTemplateColumns = window.matchMedia("(max-width: 639px)").matches ? "" : `repeat(${lado}, 1fr)`;
  grid.closest(".bg-white").style.maxWidth = lado === 3 ? "1100px" : "";
  grid.innerHTML = tvMosaicoDraft.map((_, i) => tvMosaicoTileHtml(i)).join("");
  tvMosaicoDraft.forEach((tile, i) => {
    if (tile.dvrId) populateTvTileChannelSelect(i);
  });
}

async function populateTvTileChannelSelect(i) {
  const { dvrId, channel } = tvMosaicoDraft[i];
  const select = document.getElementById(`tv-tile-channel-${i}`);
  select.disabled = true;
  select.innerHTML = `<option value="">Carregando canais...</option>`;
  let channels = [];
  try {
    channels = await getLiveChannelsForDvr(dvrId);
  } catch (_) {
    /* DVR fora do ar: cai na lista vazia abaixo */
  }
  if (tvMosaicoDraft[i].dvrId !== dvrId) return; // trocou de DVR durante a requisição
  // DVR sem resposta: mantém o canal já salvo em vez de perdê-lo ao salvar
  if (channel && !channels.some((ch) => ch.channel_number === channel)) {
    channels = [...channels, { channel_number: channel, name: "sem resposta do DVR" }];
  }
  select.innerHTML =
    `<option value="">${channels.length ? "Selecione o canal..." : "Nenhum canal encontrado"}</option>` +
    channels
      .map((ch) => `<option value="${ch.channel_number}" ${ch.channel_number === channel ? "selected" : ""}>Canal ${ch.channel_number} - ${escapeHtml(ch.name)}</option>`)
      .join("");
  select.disabled = channels.length === 0;
}

function openTvMosaicoModal(tvId) {
  const tv = tvsCache.find((t) => t.id === tvId);
  if (!tv) return;
  tvMosaicoTvId = tvId;
  mosaicoKqId = null;
  tvMosaicoDraft = tvMosaicoDraftFrom(tv);
  document.getElementById("tv-mosaico-tv-name").textContent = tv.nome;
  document.getElementById("tv-mosaico-kq-opcoes").style.display = "none";
  document.getElementById("tv-mosaico-import-label").style.display = "";
  renderTvMosaicoGrid();
  openModal(document.getElementById("tv-mosaico-modal"));
}

// --- mosaico do quiosque (mesmo modal) ---------------------------------------------
function kqEhMosaico(q) {
  const app = kqApps.find((a) => a.id === q.aplicacao_id);
  return Boolean(app && app.opcoes && app.opcoes.mosaico);
}

function kqMosaicoAviso() {
  const layout = document.getElementById("tv-mosaico-kq-layout").value;
  const qualidade = document.getElementById("tv-mosaico-kq-qualidade").value;
  const q = kqCache.find((k) => k.id === mosaicoKqId);
  const avisos = [];
  if (q && !kqEhMosaico(q)) avisos.push("A carga atual deste quiosque não é o mosaico: envie a carga \u201cMosaico de câmeras\u201d para ele aparecer na tela.");
  if (qualidade === "main" && layout !== "1x1") avisos.push("Main em várias câmeras pesa em PC fraco: veja o limite por modelo no README do kiosk-mosaic.");
  document.getElementById("tv-mosaico-kq-aviso").textContent = avisos.join(" ");
}

// --- mosaico do DVRweb v2 (tela de inibição): escolhido aqui, desenhado no DVRweb v2 ---
async function carregarMosaicosV2(q) {
  const sel = document.getElementById("tv-mosaico-kq-v2");
  sel.innerHTML = '<option value="">— não usar (grade abaixo) —</option>';
  try {
    const lista = await fetchJSON(`${API_BASE}/quiosques/dvrweb2/mosaicos`);
    for (const m of lista) {
      const opt = document.createElement("option");
      opt.value = m.id;
      opt.textContent = `${m.nome} (${m.grade})`;
      sel.append(opt);
    }
    sel.disabled = !lista.length && !q.dvrweb2_mosaico_id;
  } catch (err) {
    sel.disabled = true;
    toast(`DVRweb v2 indisponível: ${err.message}`, "error");
  }
  sel.value = q.dvrweb2_mosaico_id ? String(q.dvrweb2_mosaico_id) : "";
  kqV2Visual();
}

function kqV2Visual() {
  const usandoV2 = Boolean(document.getElementById("tv-mosaico-kq-v2").value);
  for (const id of ["tv-mosaico-kq-layout", "tv-mosaico-kq-qualidade"]) document.getElementById(id).disabled = usandoV2;
  document.getElementById("tv-mosaico-grid").style.opacity = usandoV2 ? "0.35" : "";
  document.getElementById("tv-mosaico-grid").style.pointerEvents = usandoV2 ? "none" : "";
  if (usandoV2) document.getElementById("tv-mosaico-kq-aviso").textContent =
    "Câmeras, grade e qualidade vêm do mosaico escolhido no DVRweb v2 (edite lá). O quiosque recarrega sozinho em até 30 s.";
  else kqMosaicoAviso();
}

async function salvarKqMosaicoV2() {
  const valor = document.getElementById("tv-mosaico-kq-v2").value;
  try {
    const q = await fetchJSON(`${API_BASE}/quiosques/${mosaicoKqId}/mosaico-dvrweb2`, {
      method: "PUT", body: JSON.stringify({ mosaico_id: valor ? Number(valor) : null }) });
    kqCache = kqCache.map((k) => (k.id === q.id ? q : k));
    renderQuiosques();
    if (valor) kqNomesV2[Number(valor)] = document.getElementById("tv-mosaico-kq-v2").selectedOptions[0].textContent;
    renderQuiosques();
    toast(valor ? "Quiosque usando o mosaico do DVRweb v2. Recarrega em até 30 s." : "Quiosque voltou para a grade própria.");
  } catch (err) {
    toast(`Erro: ${err.message}`, "error");
  }
  kqV2Visual();
}

function openKqMosaicoModal(id) {
  const q = kqCache.find((k) => k.id === id);
  if (!q) return;
  mosaicoKqId = id;
  tvMosaicoTvId = null;
  const layout = KQ_LAYOUT_LADO[q.mosaico_layout] ? q.mosaico_layout : "2x2";
  document.getElementById("tv-mosaico-kq-layout").value = layout;
  document.getElementById("tv-mosaico-kq-qualidade").value = q.mosaico_qualidade === "main" ? "main" : "sub";
  tvMosaicoDraft = tvMosaicoDraftFrom(q, KQ_LAYOUT_LADO[layout] ** 2);
  document.getElementById("tv-mosaico-tv-name").textContent = `${q.nome} (quiosque)`;
  document.getElementById("tv-mosaico-kq-opcoes").style.display = "";
  document.getElementById("tv-mosaico-import-label").style.display = "none";
  renderTvMosaicoGrid();
  kqMosaicoAviso();
  carregarMosaicosV2(q);
  openModal(document.getElementById("tv-mosaico-modal"));
}

async function salvarKqMosaico(tiles) {
  const layout = document.getElementById("tv-mosaico-kq-layout").value;
  const qualidade = document.getElementById("tv-mosaico-kq-qualidade").value;
  try {
    const q = await fetchJSON(`${API_BASE}/quiosques/${mosaicoKqId}/mosaico`, { method: "PUT", body: JSON.stringify({ layout, qualidade, tiles }) });
    kqCache = kqCache.map((k) => (k.id === q.id ? q : k));
    renderQuiosques();
    toast(`Mosaico salvo (${layout}, ${tiles.length} câmera${tiles.length !== 1 ? "s" : ""}, ${qualidade}). O quiosque remonta a grade em até 30 s.`);
    closeModal(document.getElementById("tv-mosaico-modal"));
  } catch (err) {
    toast(`Erro ao salvar mosaico: ${err.message}`, "error");
  }
}

function onTvMosaicoTvSaved(tv) {
  tvsCache = tvsCache.map((t) => (t.id === tv.id ? tv : t));
  renderTVsTable();
}

function initTvMosaicoModal() {
  const modal = document.getElementById("tv-mosaico-modal");
  const grid = document.getElementById("tv-mosaico-grid");
  document.getElementById("btn-cancel-tv-mosaico").addEventListener("click", () => closeModal(modal));

  grid.addEventListener("change", (event) => {
    const select = event.target;
    const i = tileIndexFromId(select.id);
    const tile = tvMosaicoDraft[i];
    if (select.classList.contains("tv-tile-loja-select")) {
      tvMosaicoDraft[i] = { loja: select.value, dvrId: null, channel: null };
      const dvrSelect = document.getElementById(`tv-tile-dvr-${i}`);
      dvrSelect.innerHTML = liveDvrOptionsHtml("", select.value);
      dvrSelect.disabled = !select.value;
      const channelSelect = document.getElementById(`tv-tile-channel-${i}`);
      channelSelect.innerHTML = "";
      channelSelect.disabled = true;
    } else if (select.classList.contains("tv-tile-dvr-select")) {
      tvMosaicoDraft[i] = { loja: tile.loja, dvrId: select.value ? Number(select.value) : null, channel: null };
      if (tvMosaicoDraft[i].dvrId) {
        populateTvTileChannelSelect(i);
      } else {
        document.getElementById(`tv-tile-channel-${i}`).innerHTML = "";
      }
    } else if (select.classList.contains("tv-tile-channel-select")) {
      tile.channel = select.value ? Number(select.value) : null;
    }
  });

  document.getElementById("tv-mosaico-kq-layout").addEventListener("change", (event) => {
    // muda a grade mantendo as câmeras das posições que continuam existindo
    const total = KQ_LAYOUT_LADO[event.target.value] ** 2;
    tvMosaicoDraft = Array.from({ length: total }, (_, i) => tvMosaicoDraft[i] || { loja: "", dvrId: null, channel: null });
    renderTvMosaicoGrid();
    kqMosaicoAviso();
  });
  document.getElementById("tv-mosaico-kq-qualidade").addEventListener("change", kqMosaicoAviso);

  document.getElementById("tv-mosaico-kq-v2").addEventListener("change", salvarKqMosaicoV2);
  document.getElementById("btn-save-tv-mosaico").addEventListener("click", async () => {
    const tiles = tvMosaicoDraft
      .map((t, posicao) => ({ posicao, dvr_id: t.dvrId, canal: t.channel }))
      .filter((t) => t.dvr_id && t.canal);
    if (mosaicoKqId !== null) {
      await salvarKqMosaico(tiles);
      return;
    }
    try {
      const tv = await fetchJSON(`${API_BASE}/tvs/${tvMosaicoTvId}/mosaico`, { method: "PUT", body: JSON.stringify({ tiles }) });
      onTvMosaicoTvSaved(tv);
      toast(`Mosaico salvo (${tiles.length} câmera${tiles.length !== 1 ? "s" : ""}). A TV recarrega no próximo contato.`);
      closeModal(modal);
    } catch (err) {
      toast(`Erro ao salvar mosaico: ${err.message}`, "error");
    }
  });

  // importar salva direto na TV (o backend escolhe as 4 primeiras câmeras válidas)
  const input = document.getElementById("tv-mosaico-import-input");
  input.addEventListener("change", async () => {
    const file = input.files[0];
    input.value = "";
    if (!file) return;
    let plan;
    try {
      plan = JSON.parse(await file.text());
    } catch (_) {
      toast("Erro ao importar plano: arquivo não é um JSON válido.", "error");
      return;
    }
    try {
      const tv = await fetchJSON(`${API_BASE}/tvs/${tvMosaicoTvId}/mosaico/importar`, { method: "POST", body: JSON.stringify(plan) });
      onTvMosaicoTvSaved(tv);
      tvMosaicoDraft = tvMosaicoDraftFrom(tv);
      renderTvMosaicoGrid();
      toast(`Plano importado e salvo na TV (${tv.tiles.length} câmera${tv.tiles.length !== 1 ? "s" : ""}).`);
    } catch (err) {
      toast(`Erro ao importar plano: ${err.message}`, "error");
    }
  });
}

function initTvsTab() {
  initPairTvModal();
  initEditTvModal();
  initTvMosaicoModal();
  document.getElementById("tvs-filter-loja").addEventListener("change", renderTVsTable);
  setInterval(() => {
    if (!document.getElementById("tab-tvs").classList.contains("hidden")) loadTVs().catch((err) => console.error(err));
    if (!document.getElementById("tab-streams").classList.contains("hidden")) loadTvStreams();
  }, TVS_REFRESH_INTERVAL_MS);
}

// ---------------------------------------------------------------------------
// MediaWeb — uma linha por TV, forçar atualização e o modal de edição
// (ver backend/app/api/v1/mediaweb.py). A conversão para a tela da TV é feita
// pelo servidor ao salvar; a TV só troca quando os arquivos estão prontos.
// ---------------------------------------------------------------------------

const MW_REFRESH_MS = 15000;
const MW_STATUS = {
  atualizada: { label: "Atualizada", cls: "mw-dot--atualizada" },
  desatualizada: { label: "Desatualizada", cls: "mw-dot--desatualizada" },
  offline: { label: "Offline", cls: "mw-dot--offline" },
};
const MW_ORIENTACOES = [
  { value: "horizontal", label: "Horizontal", w: 34, h: 20, rot: 0 },
  { value: "horizontal_invertida", label: "Horizontal invertida (180°)", w: 34, h: 20, rot: 180 },
  { value: "vertical", label: "Vertical (90°)", w: 20, h: 34, rot: 90 },
  { value: "vertical_invertida", label: "Vertical invertida (270°)", w: 20, h: 34, rot: 270 },
];
let mwCache = [];
let mwForcando = new Set();     // TVs com "Forçar atualização" pedido, até a TV confirmar
let mwTv = null;                // TV aberta no modal
let mwDraft = [];               // itens do modal: { midia_id, tipo, nome, thumb_url, duracao_s, formato, com_audio, tem_audio }
let mwArrastando = null;

function mwThumb(url) {
  return `${APP_BASE}/${url}`;
}

function mwFmtDur(s) {
  if (s == null) return "";
  const t = Math.round(s);
  return t >= 60 ? `${Math.floor(t / 60)}min${String(t % 60).padStart(2, "0")}` : `${t} s`;
}

function mwStatusHtml(tv) {
  const st = MW_STATUS[tv.status];
  let extra = "";
  if (tv.status === "desatualizada") extra = `<span class="text-xs text-amber-700 font-medium">enviando… (TV na v${tv.playlist_confirmada ?? "—"}, servidor na v${tv.playlist_version})</span>`;
  if (tv.status === "atualizada") extra = `<span class="text-xs text-slate-400">v${tv.playlist_version}</span>`;
  return `<span class="inline-flex flex-wrap items-center gap-x-2 gap-y-0.5"><span class="inline-flex items-center gap-1.5 font-medium text-slate-700"><span class="mw-dot ${st.cls}"></span>${st.label}</span>${extra}</span>`;
}

function mwSituacaoHtml(tv) {
  const s = tv.situacao;
  const partes = [];
  if (s.processando) partes.push(`<span class="text-[#1f64c8] font-medium">Convertendo ${s.prontas}/${s.total} (${s.progresso}%)</span>`);
  if (s.erros) partes.push(`<span class="text-red-600 font-medium" title="${escapeHtml(s.mensagens_erro.join("\n"))}">${s.erros} arquivo${s.erros > 1 ? "s" : ""} com erro: ${escapeHtml(s.mensagens_erro[0] || "")}</span>`);
  if (!tv.resolucao_informada && tv.itens.length) partes.push(`<span class="text-slate-400">tela ainda não informada pela TV: convertendo para 1920x1080</span>`);
  return partes.length ? `<p class="text-xs mt-1 space-x-3">${partes.join("")}</p>` : "";
}

function mwThumbsHtml(tv) {
  if (!tv.itens.length) return `<p class="text-xs text-slate-400">Nenhum arquivo enviado para esta TV.</p>`;
  return `<div class="flex gap-2 overflow-x-auto pb-1">${tv.itens
    .map((it, i) => {
      const r = it.rendition.status;
      const cls = it.id === tv.tocando_agora && tv.modo === "mediaweb" ? " is-tocando" : r === "erro" ? " is-erro" : "";
      const dica = `${it.nome} · ${it.tipo === "video" ? `vídeo ${mwFmtDur(it.duracao_s)}` : `imagem ${it.duracao_s} s`}${r !== "pronta" ? ` · ${r}` : ""}`;
      return `<div class="mw-thumb${cls}" title="${escapeHtml(dica)}"><img src="${mwThumb(it.thumb_url)}" alt="" loading="lazy" /><span class="mw-thumb__n">${i + 1}</span><span class="mw-thumb__tipo">${it.tipo === "video" ? mwFmtDur(it.duracao_s) : `${it.duracao_s} s`}</span></div>`;
    })
    .join("")}</div>`;
}

function renderMediaweb(data) {
  const lista = document.getElementById("mw-lista");
  const d = data.disco;
  document.getElementById("mw-disco").textContent = `Disco: ${d.uso_pct}% usado · ${d.livre_gb} GB livres · MediaWeb ocupa ${d.mediaweb_mb} MB · vídeo em ${data.encoder === "vaapi" ? "VAAPI" : "software"}`;
  const alerta = document.getElementById("mw-disco-alerta");
  alerta.classList.toggle("hidden", !d.alerta);
  alerta.textContent = d.alerta ? `Atenção: o disco das mídias passou de 80% (${d.uso_pct}% usado). Apague arquivos antigos das TVs ou peça mais espaço.` : "";
  if (!data.tvs.length) {
    lista.innerHTML = `<div class="bg-white rounded-xl shadow p-6 text-center text-sm text-slate-400">Nenhuma TV pareada. Pareie na aba TVs.</div>`;
    return;
  }
  lista.innerHTML = data.tvs
    .map((tv) => {
      const forcando = mwForcando.has(tv.id) && tv.status !== "atualizada";
      const tocando = tv.itens.find((it) => it.id === tv.tocando_agora);
      return `
      <div class="bg-white rounded-xl shadow p-4 space-y-3">
        <div class="flex flex-wrap items-start justify-between gap-3">
          <div class="min-w-0">
            <p class="font-medium text-slate-800">${escapeHtml(tv.nome)} <span class="font-mono text-xs text-slate-500">${tv.codigo}</span>
              <span class="text-xs text-slate-500">· ${lojaLabel(tv.loja)} · ${TV_MODO_LABEL[tv.modo] || tv.modo}${tv.modo !== "mediaweb" ? " (a MediaWeb não está na tela)" : ""}</span></p>
            <div class="text-sm mt-1">${mwStatusHtml(tv)}${tocando && tv.modo === "mediaweb" && tv.status !== "offline" ? `<span class="text-xs text-slate-500 ml-3">tocando agora: ${escapeHtml(tocando.nome)}</span>` : ""}</div>
            ${mwSituacaoHtml(tv)}
          </div>
          <div class="flex items-center gap-2 shrink-0 manager-only">
            <button class="px-3 py-1.5 rounded-lg border border-slate-300 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50" onclick="mwForcar(${tv.id})" ${forcando ? "disabled" : ""}>${forcando ? "Enviando…" : "Forçar atualização"}</button>
            <button title="Editar MediaWeb" class="h-8 w-8 inline-flex items-center justify-center rounded-lg border border-slate-300 text-slate-600 hover:text-slate-900 hover:bg-slate-50" onclick="mwAbrir(${tv.id})">
              <svg xmlns="http://www.w3.org/2000/svg" class="h-4 w-4" viewBox="0 0 20 20" fill="currentColor"><path d="M13.586 3.586a2 2 0 112.828 2.828l-8.5 8.5a2 2 0 01-.878.507l-3 .75a.5.5 0 01-.606-.606l.75-3a2 2 0 01.507-.878l8.5-8.5z" /></svg>
            </button>
          </div>
        </div>
        ${mwThumbsHtml(tv)}
      </div>`;
    })
    .join("");
}

async function loadMediaweb() {
  try {
    const data = await fetchJSON(`${API_BASE}/mediaweb/tvs`);
    mwCache = data.tvs;
    mwCache.forEach((tv) => tv.status === "atualizada" && mwForcando.delete(tv.id));
    renderMediaweb(data);
  } catch (err) {
    document.getElementById("mw-lista").innerHTML = `<div class="bg-white rounded-xl shadow p-4 text-sm text-red-600">Erro ao carregar a MediaWeb: ${escapeHtml(err.message)}</div>`;
  }
}

async function mwForcar(tvId) {
  try {
    await fetchJSON(`${API_BASE}/mediaweb/tvs/${tvId}/forcar`, { method: "POST" });
    mwForcando.add(tvId);
    toast("Atualização enviada. A TV baixa no próximo contato (até 1 min) e confirma.");
    loadMediaweb();
  } catch (err) {
    toast(`Erro ao forçar atualização: ${err.message}`, "error");
  }
}

// ----- modal

function mwAbrir(tvId) {
  mwTv = mwCache.find((t) => t.id === tvId);
  if (!mwTv) return;
  mwDraft = mwTv.itens.map((it) => ({ ...it }));
  document.getElementById("mw-modal-tv").textContent = `${mwTv.nome} (${mwTv.codigo})`;
  document.getElementById("mw-modal-res").textContent = `tela ${mwTv.resolucao}${mwTv.resolucao_informada ? "" : " (padrão)"}`;
  document.getElementById("mw-orientacao").innerHTML = MW_ORIENTACOES.map(
    (o) => `<label class="mw-orient"><input type="radio" name="mw-orient" value="${o.value}" class="sr-only" ${o.value === mwTv.orientacao ? "checked" : ""} />
      <span class="mw-orient__tela" style="width:${o.w}px;height:${o.h}px;transform:rotate(${o.rot === 180 ? 180 : 0}deg)"></span>
      <span class="block text-xs font-medium text-slate-700 mt-1.5">${o.label}</span></label>`
  ).join("");
  document.getElementById("mw-formato-padrao").value = mwTv.formato_padrao;
  document.getElementById("mw-ativar-wrap").classList.toggle("hidden", mwTv.modo === "mediaweb");
  document.getElementById("mw-ativar").checked = false;
  document.getElementById("mw-envios").innerHTML = "";
  mwRenderItens();
  openModal(document.getElementById("mw-modal"));
}

function mwRenderItens() {
  const ul = document.getElementById("mw-itens");
  if (!mwDraft.length) {
    ul.innerHTML = `<li class="px-3 py-4 text-center text-xs text-slate-400">Nenhum arquivo. Importe imagens ou vídeos acima.</li>`;
    return;
  }
  ul.innerHTML = mwDraft
    .map((it, i) => {
      const formato = `<select data-i="${i}" data-campo="formato" class="mw-campo rounded-lg border-slate-300 text-xs">
          <option value="" ${!it.formato ? "selected" : ""}>Formato da TV</option>
          <option value="ajustar" ${it.formato === "ajustar" ? "selected" : ""}>Ajustar</option>
          <option value="preencher" ${it.formato === "preencher" ? "selected" : ""}>Preencher</option></select>`;
      const tempo = it.tipo === "imagem"
        ? `<label class="inline-flex items-center gap-1 text-xs text-slate-500"><input data-i="${i}" data-campo="duracao_s" type="number" min="1" max="3600" value="${it.duracao_s || 10}" class="mw-campo w-16 rounded-lg border-slate-300 text-xs" /> s</label>`
        : `<span class="text-xs text-slate-500">até o fim (${mwFmtDur(it.duracao_s)})</span>`;
      const audio = it.tipo === "video"
        ? it.tem_audio
          ? `<select data-i="${i}" data-campo="com_audio" class="mw-campo rounded-lg border-slate-300 text-xs"><option value="0" ${!it.com_audio ? "selected" : ""}>Silenciado</option><option value="1" ${it.com_audio ? "selected" : ""}>Com som</option></select>`
          : `<span class="text-[11px] text-slate-400">sem áudio</span>`
        : "";
      return `<li class="mw-item flex flex-wrap items-center gap-3 px-3 py-2" draggable="true" data-i="${i}">
          <span class="cursor-grab text-slate-400" title="Arraste para reordenar">⋮⋮</span>
          <div class="mw-thumb" style="width:80px"><img src="${mwThumb(it.thumb_url)}" alt="" /><span class="mw-thumb__n">${i + 1}</span></div>
          <div class="min-w-0 flex-1"><p class="text-sm text-slate-800 truncate">${escapeHtml(it.nome)}</p><p class="text-[11px] text-slate-400">${it.tipo === "video" ? "Vídeo" : "Imagem"}${it.largura ? ` · ${it.largura}x${it.altura}` : ""}</p></div>
          ${tempo}${formato}${audio}
          <button type="button" title="Excluir da playlist" class="text-xs font-medium text-red-600 hover:underline" onclick="mwRemover(${i})">Excluir</button>
        </li>`;
    })
    .join("");
}

function mwRemover(i) {
  mwDraft.splice(i, 1);
  mwRenderItens();
}

// envio com barra de progresso (fetch não informa progresso de upload)
function mwEnviar(arquivo) {
  const linha = document.createElement("div");
  linha.className = "text-xs text-slate-500";
  linha.textContent = `${arquivo.name}: enviando 0%`;
  document.getElementById("mw-envios").append(linha);
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_BASE}/mediaweb/midias`);
    xhr.upload.onprogress = (e) => e.lengthComputable && (linha.textContent = `${arquivo.name}: enviando ${Math.round((e.loaded / e.total) * 100)}%`);
    xhr.onload = () => {
      let body = {};
      try { body = JSON.parse(xhr.responseText); } catch (_) { /* resposta sem JSON */ }
      if (xhr.status === 201) {
        linha.remove();
        mwDraft.push({ midia_id: body.id, tipo: body.tipo, nome: body.nome, thumb_url: body.thumb_url, duracao_s: body.tipo === "imagem" ? 10 : body.duracao_s,
                       formato: null, com_audio: false, tem_audio: body.tem_audio, largura: body.largura, altura: body.altura });
        mwRenderItens();
      } else {
        linha.className = "text-xs text-red-600";
        linha.textContent = `${arquivo.name}: ${body.detail || `erro ${xhr.status}`}`;
      }
      resolve();
    };
    xhr.onerror = () => { linha.className = "text-xs text-red-600"; linha.textContent = `${arquivo.name}: falha de rede`; resolve(); };
    const form = new FormData();
    form.append("arquivo", arquivo);
    xhr.send(form);
  });
}

async function mwEnviarVarios(lista) {
  for (const f of lista) await mwEnviar(f);   // um por vez: o servidor é fraco
}

async function mwSalvar() {
  const orientacao = document.querySelector('input[name="mw-orient"]:checked').value;
  const itens = mwDraft.map((it) => ({ midia_id: it.midia_id, duracao_s: Number(it.duracao_s) || 10, formato: it.formato || null, com_audio: !!it.com_audio }));
  const body = { orientacao, formato_padrao: document.getElementById("mw-formato-padrao").value, itens, ativar_mediaweb: document.getElementById("mw-ativar").checked };
  try {
    await fetchJSON(`${API_BASE}/mediaweb/tvs/${mwTv.id}`, { method: "PUT", body: JSON.stringify(body) });
    mwForcando.add(mwTv.id);
    toast("Salvo. O servidor está convertendo para a tela desta TV; ela troca sozinha quando ficar pronto.");
    closeModal(document.getElementById("mw-modal"));
    loadMediaweb();
  } catch (err) {
    toast(`Erro ao salvar: ${err.message}`, "error");
  }
}

function initMediaweb() {
  const modal = document.getElementById("mw-modal");
  document.getElementById("mw-cancelar").addEventListener("click", () => closeModal(modal));
  document.getElementById("mw-salvar").addEventListener("click", mwSalvar);
  const input = document.getElementById("mw-arquivos");
  input.addEventListener("change", () => { mwEnviarVarios([...input.files]); input.value = ""; });
  const drop = document.getElementById("mw-drop");
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("is-over"); }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, () => drop.classList.remove("is-over")));
  drop.addEventListener("drop", (e) => { e.preventDefault(); mwEnviarVarios([...e.dataTransfer.files]); });

  const ul = document.getElementById("mw-itens");
  ul.addEventListener("change", (e) => {
    const el = e.target.closest(".mw-campo");
    if (!el) return;
    const it = mwDraft[Number(el.dataset.i)];
    const campo = el.dataset.campo;
    it[campo] = campo === "com_audio" ? el.value === "1" : campo === "duracao_s" ? Number(el.value) : el.value || null;
  });
  // reordenar arrastando (HTML5 drag and drop)
  ul.addEventListener("dragstart", (e) => { const li = e.target.closest(".mw-item"); if (!li) return; mwArrastando = Number(li.dataset.i); li.classList.add("is-dragging"); });
  ul.addEventListener("dragend", () => { mwArrastando = null; ul.querySelectorAll(".mw-item").forEach((li) => li.classList.remove("is-dragging", "is-over")); });
  ul.addEventListener("dragover", (e) => { const li = e.target.closest(".mw-item"); if (li && mwArrastando !== null) { e.preventDefault(); ul.querySelectorAll(".is-over").forEach((x) => x.classList.remove("is-over")); li.classList.add("is-over"); } });
  ul.addEventListener("drop", (e) => {
    const li = e.target.closest(".mw-item");
    if (!li || mwArrastando === null) return;
    e.preventDefault();
    const [movido] = mwDraft.splice(mwArrastando, 1);
    mwDraft.splice(Number(li.dataset.i), 0, movido);
    mwArrastando = null;
    mwRenderItens();
  });
  setInterval(() => {
    if (!document.getElementById("tab-mediaweb").classList.contains("hidden")) loadMediaweb();
  }, MW_REFRESH_MS);
}

// ---------------------------------------------------------------------------
// Catálogo de DVRs (DVRweb, pela API interna do servidor)
// ---------------------------------------------------------------------------

async function loadDVRs() {
  dvrsCache = await fetchJSON(`${API_BASE}/dvrs`);
}

function getLiveChannelsForDvr(dvrId) {
  if (!canaisCache[dvrId]) {
    canaisCache[dvrId] = fetchJSON(`${API_BASE}/dvrs/${dvrId}/canais`).catch((err) => {
      delete canaisCache[dvrId];
      throw err;
    });
  }
  return canaisCache[dvrId];
}

// ---------------------------------------------------------------------------
// Quiosques — PCs em modo quiosque e o catálogo de Aplicações (ver
// backend/app/api/v1/quiosques.py). Mesmo pareamento das TVs; "carga" é a
// Aplicação que o agente do PC mantém aberta.
// ---------------------------------------------------------------------------

const KQ_REFRESH_MS = 15000;
const KQ_STATUS = {
  rodando: { label: "Rodando", cls: "mw-dot--atualizada" },
  sem_carga: { label: "Sem carga", cls: "mw-dot--vazio" },
  erro: { label: "Erro", cls: "mw-dot--erro" },
  offline: { label: "Offline", cls: "mw-dot--offline" },
};
const KQ_OPCOES_EXEMPLO = {
  web: '{"flags": ["--kiosk", "--incognito"]}',
  nativo: '{"args": ["--fullscreen"]}',
};
let kqCache = [];
let kqApps = [];
let kqSub = "lista";
let kqSelecionados = new Set();
let kqRepairId = null;     // quiosque do "Parear novamente"; null = novo
let kqCargaIds = [];       // alvo do modal "Enviar carga"

let kqNomesV2 = {};   // id -> nome dos mosaicos do DVRweb v2 (para a lista)

async function loadQuiosques() {
  [kqCache, kqApps] = await Promise.all([fetchJSON(`${API_BASE}/quiosques`), fetchJSON(`${API_BASE}/quiosques/aplicacoes`)]);
  if (kqCache.some((q) => q.dvrweb2_mosaico_id)) {
    try {
      kqNomesV2 = Object.fromEntries((await fetchJSON(`${API_BASE}/quiosques/dvrweb2/mosaicos`)).map((m) => [m.id, `${m.nome} (${m.grade})`]));
    } catch { /* DVRweb v2 fora: a lista mostra só o número */ }
  }
  const existentes = new Set(kqCache.map((q) => q.id));
  kqSelecionados = new Set([...kqSelecionados].filter((id) => existentes.has(id)));
  renderQuiosques();
  renderApps();
}

function kqIconeHtml(icone) {
  if (!icone) return "";
  if (/^https?:\/\//i.test(icone)) return `<img src="${escapeHtml(icone)}" alt="" class="kq-icone" />`;
  return `<span class="kq-icone">${escapeHtml(icone)}</span>`;
}

function kqStatusHtml(q) {
  if (!q.token_ativo) return '<span class="text-xs font-semibold px-2 py-1 rounded-full bg-amber-100 text-amber-700">Token revogado</span>';
  if (!q.ativo) return '<span class="text-xs font-semibold px-2 py-1 rounded-full bg-slate-100 text-slate-500">Inativo</span>';
  const st = KQ_STATUS[q.status];
  const detalhe = q.status === "erro" && q.estado ? `<span class="block mt-1 text-[11px] text-red-700 max-w-[130px] truncate" title="${escapeHtml(q.estado)}">${escapeHtml(q.estado)}</span>` : "";
  return `<span class="inline-flex items-center gap-2"><span class="mw-dot ${st.cls}"></span>${st.label}</span>${detalhe}`;
}

function kqAppAtualHtml(q) {
  if (!q.aplicacao_id) return '<span class="text-slate-400">—</span>';
  const app = kqApps.find((a) => a.id === q.aplicacao_id);
  const desativada = app && !app.ativo ? ' <span class="text-[11px] font-semibold text-amber-700">(desativada)</span>' : "";
  const rodando = q.app_rodando ? `<span class="block text-[11px] text-slate-400 max-w-[220px] truncate" title="Reportado pelo agente">na tela: ${escapeHtml(q.app_rodando)}</span>` : "";
  const mosaico = app && app.opcoes && app.opcoes.mosaico && q.dvrweb2_mosaico_id
    ? `<span class="block text-[11px] text-slate-400">DVRweb v2: ${escapeHtml(kqNomesV2[q.dvrweb2_mosaico_id] || `mosaico #${q.dvrweb2_mosaico_id}`)}</span>`
    : app && app.opcoes && app.opcoes.mosaico
    ? `<span class="block text-[11px] text-slate-400">${escapeHtml(q.mosaico_layout)} · ${q.tiles.length} câmera${q.tiles.length !== 1 ? "s" : ""} · ${escapeHtml(q.mosaico_qualidade)}</span>`
    : "";
  return `<span class="inline-flex items-center gap-1.5">${kqIconeHtml(app?.icone)}${escapeHtml(q.aplicacao_nome)}</span>${desativada}${mosaico}${rodando}`;
}

function kqVisiveis() {
  const loja = document.getElementById("kq-filter-loja").value;
  return loja ? kqCache.filter((q) => q.loja === loja) : kqCache;
}

function renderQuiosques() {
  const tbody = document.getElementById("kq-table-body");
  const lista = kqVisiveis();
  if (lista.length === 0) {
    const msg = kqCache.length ? "Nenhum quiosque na loja selecionada." : 'Nenhum quiosque pareado. Instale o agente no PC e use "+ Parear quiosque" com o código que ele mostrar.';
    tbody.innerHTML = `<tr><td colspan="8" class="px-4 py-6 text-center text-slate-400 text-sm">${msg}</td></tr>`;
  } else {
    tbody.innerHTML = lista
      .map(
        (q) => `
      <tr>
        <td class="manager-only px-4 py-3"><input type="checkbox" class="kq-sel rounded border-slate-300" data-id="${q.id}" ${kqSelecionados.has(q.id) ? "checked" : ""} /></td>
        <td data-label="Nome" class="px-4 py-3 font-medium text-slate-800">${escapeHtml(q.nome)}</td>
        <td data-label="Loja" class="px-4 py-3 text-slate-500">${lojaLabel(q.loja)}</td>
        <td data-label="App atual" class="px-4 py-3 text-slate-700">${kqAppAtualHtml(q)}</td>
        <td data-label="Status" class="px-4 py-3 whitespace-nowrap">${kqStatusHtml(q)}</td>
        <td data-label="Último contato" class="px-4 py-3 text-slate-500">${formatDateTime(q.ultimo_contato)}</td>
        <td data-label="PC" class="px-4 py-3 text-slate-500 font-mono text-xs whitespace-nowrap" title="${escapeHtml([q.so_versao, q.hw_resumo].filter(Boolean).join(" · "))}">${escapeHtml(q.ip_local || "—")}<span class="block text-slate-400">${escapeHtml(q.hostname || "")}</span><span class="block text-slate-400">agente ${escapeHtml(q.versao_agente || "—")}</span></td>
        <td data-label="Ações" class="px-4 py-3 text-right whitespace-nowrap">
          <div class="space-x-2">
          <button class="manager-only text-xs font-medium text-blue-600 hover:underline" onclick="openCargaModal([${q.id}])">Enviar carga</button>
          <button class="text-xs font-medium text-blue-600 hover:underline" onclick="openKqMosaicoModal(${q.id})">Mosaico</button>
          <button title="Editar" class="manager-only inline-flex items-center align-middle text-xs font-medium text-slate-600 hover:text-slate-900" onclick="openEditKqModal(${q.id})">
            <svg xmlns="http://www.w3.org/2000/svg" class="h-4 w-4" viewBox="0 0 20 20" fill="currentColor">
              <path d="M13.586 3.586a2 2 0 112.828 2.828l-8.5 8.5a2 2 0 01-.878.507l-3 .75a.5.5 0 01-.606-.606l.75-3a2 2 0 01.507-.878l8.5-8.5z" />
            </svg>
          </button>
          </div>
          <div class="mt-1 space-x-2">
          <button class="manager-only text-xs font-medium text-blue-600 hover:underline" onclick="openPairKqModal(${q.id})">Parear novamente</button>
          <button class="manager-only text-xs font-medium text-amber-700 hover:underline disabled:opacity-40 disabled:no-underline" onclick="revokeKqToken(${q.id})" ${q.token_ativo ? "" : "disabled"}>Revogar</button>
          <button class="manager-only text-xs font-medium text-red-600 hover:underline" onclick="deleteKq(${q.id})">Excluir</button>
          </div>
        </td>
      </tr>`
      )
      .join("");
  }
  const visiveis = lista.map((q) => q.id);
  const todos = document.getElementById("kq-sel-todos");
  todos.checked = visiveis.length > 0 && visiveis.every((id) => kqSelecionados.has(id));
  todos.indeterminate = !todos.checked && visiveis.some((id) => kqSelecionados.has(id));
  const lote = document.getElementById("btn-kq-carga-lote");
  lote.disabled = kqSelecionados.size === 0;
  lote.textContent = kqSelecionados.size ? `Enviar carga aos selecionados (${kqSelecionados.size})` : "Enviar carga aos selecionados";
}

function renderApps() {
  const tbody = document.getElementById("kq-apps-body");
  if (kqApps.length === 0) {
    tbody.innerHTML = '<tr><td colspan="7" class="px-4 py-6 text-center text-slate-400 text-sm">Catálogo vazio. Cadastre o que os quiosques podem abrir em "+ Nova aplicação".</td></tr>';
  } else {
    tbody.innerHTML = kqApps
      .map((a) => {
        const opcoes = Object.keys(a.opcoes || {}).length ? JSON.stringify(a.opcoes) : "—";
        return `
      <tr>
        <td data-label="Aplicação" class="px-4 py-3 font-medium text-slate-800"><span class="inline-flex items-center gap-2">${kqIconeHtml(a.icone)}${escapeHtml(a.nome)}</span></td>
        <td data-label="Tipo" class="px-4 py-3"><span class="kq-tipo kq-tipo--${a.tipo}">${a.tipo === "web" ? "Web" : "Nativo"}</span></td>
        <td data-label="Alvo" class="px-4 py-3 text-slate-600 font-mono text-xs max-w-[320px] truncate" title="${escapeHtml(a.alvo)}">${escapeHtml(a.alvo)}</td>
        <td data-label="Opções" class="px-4 py-3 text-slate-500 font-mono text-[11px] max-w-[220px] truncate" title="${escapeHtml(opcoes)}">${escapeHtml(opcoes)}</td>
        <td data-label="Em uso" class="px-4 py-3 text-slate-500">${a.em_uso ? `${a.em_uso} quiosque${a.em_uso > 1 ? "s" : ""}` : "—"}</td>
        <td data-label="Situação" class="px-4 py-3">${a.ativo ? '<span class="text-xs font-semibold px-2 py-1 rounded-full bg-emerald-100 text-emerald-700">Ativa</span>' : '<span class="text-xs font-semibold px-2 py-1 rounded-full bg-slate-100 text-slate-500">Desativada</span>'}</td>
        <td data-label="Ações" class="px-4 py-3 text-right space-x-2 whitespace-nowrap">
          <button title="Editar" class="manager-only inline-flex items-center align-middle text-xs font-medium text-slate-600 hover:text-slate-900" onclick="openAppModal(${a.id})">
            <svg xmlns="http://www.w3.org/2000/svg" class="h-4 w-4" viewBox="0 0 20 20" fill="currentColor">
              <path d="M13.586 3.586a2 2 0 112.828 2.828l-8.5 8.5a2 2 0 01-.878.507l-3 .75a.5.5 0 01-.606-.606l.75-3a2 2 0 01.507-.878l8.5-8.5z" />
            </svg>
          </button>
          <button class="manager-only text-xs font-medium text-red-600 hover:underline disabled:opacity-40 disabled:no-underline" onclick="deleteApp(${a.id})" ${a.em_uso ? 'disabled title="Em uso: envie outra carga aos quiosques antes"' : ""}>Excluir</button>
        </td>
      </tr>`;
      })
      .join("");
  }
}

function showKqSub(sub) {
  kqSub = sub;
  document.querySelectorAll("[data-kq-sub]").forEach((b) => b.classList.toggle("is-on", b.dataset.kqSub === sub));
  const lista = sub === "lista";
  document.getElementById("kq-lista").classList.toggle("hidden", !lista);
  document.getElementById("kq-apps").classList.toggle("hidden", lista);
  document.getElementById("kq-filtro-wrap").classList.toggle("hidden", !lista);
  document.getElementById("kq-acoes-lista").classList.toggle("hidden", !lista);
  document.getElementById("btn-new-app").classList.toggle("hidden", lista);
}

// select de Aplicação: só as ativas (+ a atual, mesmo desativada, para não sumir do formulário)
function fillAppSelects(atualId = null) {
  const opts = kqApps
    .filter((a) => a.ativo || a.id === atualId)
    .map((a) => `<option value="${a.id}">${escapeHtml(a.icone && !/^https?:/i.test(a.icone) ? `${a.icone} ` : "")}${escapeHtml(a.nome)} · ${a.tipo === "web" ? "web" : "nativo"}${a.ativo ? "" : " (desativada)"}</option>`)
    .join("");
  document.querySelectorAll("select.kq-app-select").forEach((s) => (s.innerHTML = `<option value="">Sem carga</option>${opts}`));
}

function openPairKqModal(id = null) {
  const q = id ? kqCache.find((k) => k.id === id) : null;
  if (id && !q) return;
  kqRepairId = q ? q.id : null;
  const form = document.getElementById("pair-kq-form");
  form.reset();
  document.getElementById("pair-kq-title").textContent = q ? `Parear novamente — ${q.nome}` : "Parear quiosque";
  document.getElementById("pair-kq-hint").textContent = q
    ? "Digite o código que aparece no PC. O token atual deixa de valer e o quiosque mantém nome, loja e carga."
    : "Abra o agente no PC e digite o código que aparece na tela. Ele vale por 10 minutos.";
  document.getElementById("pair-kq-new-fields").classList.toggle("hidden", !!q);
  form.elements["nome"].required = !q;
  form.elements["loja"].required = !q;
  openModal(document.getElementById("pair-kq-modal"));
  document.getElementById("pair-kq-codigo").focus();
}

function openEditKqModal(id) {
  const q = kqCache.find((k) => k.id === id);
  if (!q) return;
  fillAppSelects(q.aplicacao_id);
  const form = document.getElementById("edit-kq-form");
  form.elements["id"].value = q.id;
  form.elements["nome"].value = q.nome;
  form.elements["loja"].value = q.loja;
  form.elements["aplicacao_id"].value = q.aplicacao_id ?? "";
  form.elements["ativo"].checked = q.ativo;
  const pc = [["Hostname", q.hostname], ["Sistema", q.so_versao], ["Hardware", q.hw_resumo], ["Agente", q.versao_agente]];
  document.getElementById("edit-kq-pc").innerHTML = pc
    .map(([k, v]) => `<dt class="text-slate-500">${k}</dt><dd class="text-slate-700 font-mono truncate" title="${escapeHtml(v || "")}">${escapeHtml(v || "—")}</dd>`)
    .join("");
  openModal(document.getElementById("edit-kq-modal"));
}

function openCargaModal(ids) {
  kqCargaIds = ids;
  const alvos = kqCache.filter((q) => ids.includes(q.id));
  if (!alvos.length) return;
  fillAppSelects(alvos.length === 1 ? alvos[0].aplicacao_id : null);
  const form = document.getElementById("carga-kq-form");
  form.elements["aplicacao_id"].value = alvos.length === 1 ? (alvos[0].aplicacao_id ?? "") : "";
  document.getElementById("carga-kq-alvo").textContent =
    alvos.length === 1 ? `Para: ${alvos[0].nome} · ${lojaLabel(alvos[0].loja)}` : `Para ${alvos.length} quiosques: ${alvos.map((q) => q.nome).join(", ")}`;
  openModal(document.getElementById("carga-kq-modal"));
}

function openAppModal(id = null) {
  const a = id ? kqApps.find((x) => x.id === id) : null;
  const form = document.getElementById("app-form");
  form.reset();
  form.elements["id"].value = a ? a.id : "";
  document.getElementById("app-modal-title").textContent = a ? `Editar aplicação — ${a.nome}` : "Nova aplicação";
  form.elements["nome"].value = a?.nome || "";
  form.elements["icone"].value = a?.icone || "";
  form.elements["alvo"].value = a?.alvo || "";
  form.elements["opcoes"].value = a && Object.keys(a.opcoes || {}).length ? JSON.stringify(a.opcoes, null, 2) : "";
  form.elements["ativo"].checked = a ? a.ativo : true;
  form.querySelector(`input[name="tipo"][value="${a?.tipo || "web"}"]`).checked = true;
  syncAppTipo();
  openModal(document.getElementById("app-modal"));
}

function syncAppTipo() {
  const form = document.getElementById("app-form");
  const tipo = form.querySelector('input[name="tipo"]:checked').value;
  document.getElementById("app-alvo-label").textContent = tipo === "web" ? "URL" : "Comando ou pacote";
  form.elements["alvo"].placeholder = tipo === "web" ? "https://precos.exemplo.local/" : "C:\\Apps\\consulta.exe  ou  com.empresa.app";
  form.elements["opcoes"].placeholder = KQ_OPCOES_EXEMPLO[tipo];
  document.getElementById("app-opcoes-hint").textContent =
    tipo === "web" ? "Ex.: flags do Chromium. Vazio = padrão do agente." : "Ex.: argumentos do programa. Vazio = sem argumentos.";
}

async function revokeKqToken(id) {
  const q = kqCache.find((k) => k.id === id);
  if (!q || !confirm(`Revogar o token do quiosque "${q.nome}"? O agente volta para a tela de pareamento.`)) return;
  try {
    await fetchJSON(`${API_BASE}/quiosques/${id}/revogar-token`, { method: "POST" });
    toast("Token revogado.");
    await loadQuiosques();
  } catch (err) {
    toast(`Erro ao revogar token: ${err.message}`, "error");
  }
}

async function deleteKq(id) {
  const q = kqCache.find((k) => k.id === id);
  if (!q || !confirm(`Excluir o quiosque "${q.nome}"? O agente perde o acesso.`)) return;
  try {
    await fetchJSON(`${API_BASE}/quiosques/${id}`, { method: "DELETE" });
    kqSelecionados.delete(id);
    toast("Quiosque excluído.");
    await loadQuiosques();
  } catch (err) {
    toast(`Erro ao excluir quiosque: ${err.message}`, "error");
  }
}

async function deleteApp(id) {
  const a = kqApps.find((x) => x.id === id);
  if (!a || !confirm(`Excluir a aplicação "${a.nome}" do catálogo?`)) return;
  try {
    await fetchJSON(`${API_BASE}/quiosques/aplicacoes/${id}`, { method: "DELETE" });
    toast("Aplicação excluída.");
    await loadQuiosques();
  } catch (err) {
    toast(`Erro ao excluir aplicação: ${err.message}`, "error");
  }
}

function initQuiosques() {
  document.querySelectorAll("[data-kq-sub]").forEach((b) => b.addEventListener("click", () => showKqSub(b.dataset.kqSub)));
  document.getElementById("kq-filter-loja").addEventListener("change", renderQuiosques);
  document.getElementById("kq-table-body").addEventListener("change", (e) => {
    if (!e.target.classList.contains("kq-sel")) return;
    const id = Number(e.target.dataset.id);
    e.target.checked ? kqSelecionados.add(id) : kqSelecionados.delete(id);
    renderQuiosques();
  });
  document.getElementById("kq-sel-todos").addEventListener("change", (e) => {
    kqVisiveis().forEach((q) => (e.target.checked ? kqSelecionados.add(q.id) : kqSelecionados.delete(q.id)));
    renderQuiosques();
  });
  document.getElementById("btn-kq-carga-lote").addEventListener("click", () => openCargaModal([...kqSelecionados]));
  document.getElementById("btn-open-pair-kq").addEventListener("click", () => openPairKqModal());
  document.getElementById("btn-new-app").addEventListener("click", () => openAppModal());

  // parear
  const pairModal = document.getElementById("pair-kq-modal");
  const pairForm = document.getElementById("pair-kq-form");
  const codigo = document.getElementById("pair-kq-codigo");
  document.getElementById("btn-cancel-pair-kq").addEventListener("click", () => closeModal(pairModal));
  codigo.addEventListener("input", () => {
    codigo.value = codigo.value.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 6);
  });
  pairForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(pairForm);
    const payload = kqRepairId
      ? { codigo: f.get("codigo"), quiosque_id: kqRepairId }
      : { codigo: f.get("codigo"), nome: f.get("nome").trim(), loja: f.get("loja") };
    try {
      const q = await fetchJSON(`${API_BASE}/quiosques/claim`, { method: "POST", body: JSON.stringify(payload) });
      toast(`Quiosque "${q.nome}" ${kqRepairId ? "pareado novamente" : "pareado"}. O agente sai da tela do código em instantes.`);
      closeModal(pairModal);
      await loadQuiosques();
    } catch (err) {
      toast(`Erro ao parear quiosque: ${err.message}`, "error");
    }
  });

  // editar
  const editModal = document.getElementById("edit-kq-modal");
  const editForm = document.getElementById("edit-kq-form");
  document.getElementById("btn-cancel-edit-kq").addEventListener("click", () => closeModal(editModal));
  editForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(editForm);
    const payload = {
      nome: f.get("nome").trim(),
      loja: f.get("loja"),
      aplicacao_id: f.get("aplicacao_id") ? Number(f.get("aplicacao_id")) : null,
      ativo: f.get("ativo") === "on",
    };
    try {
      await fetchJSON(`${API_BASE}/quiosques/${f.get("id")}`, { method: "PUT", body: JSON.stringify(payload) });
      toast("Quiosque atualizado.");
      closeModal(editModal);
      await loadQuiosques();
    } catch (err) {
      toast(`Erro ao atualizar quiosque: ${err.message}`, "error");
    }
  });

  // enviar carga (1 ou vários)
  const cargaModal = document.getElementById("carga-kq-modal");
  const cargaForm = document.getElementById("carga-kq-form");
  document.getElementById("btn-cancel-carga-kq").addEventListener("click", () => closeModal(cargaModal));
  cargaForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const v = new FormData(cargaForm).get("aplicacao_id");
    const aplicacao_id = v ? Number(v) : null;
    try {
      if (kqCargaIds.length === 1) {
        await fetchJSON(`${API_BASE}/quiosques/${kqCargaIds[0]}/carga`, { method: "POST", body: JSON.stringify({ aplicacao_id }) });
      } else {
        await fetchJSON(`${API_BASE}/quiosques/carga`, { method: "POST", body: JSON.stringify({ aplicacao_id, quiosque_ids: kqCargaIds }) });
        kqSelecionados.clear();
      }
      toast(`Carga enviada a ${kqCargaIds.length} quiosque${kqCargaIds.length > 1 ? "s" : ""}. Troca no próximo contato do agente.`);
      closeModal(cargaModal);
      await loadQuiosques();
    } catch (err) {
      toast(`Erro ao enviar carga: ${err.message}`, "error");
    }
  });

  // catálogo
  const appModal = document.getElementById("app-modal");
  const appForm = document.getElementById("app-form");
  document.getElementById("btn-cancel-app").addEventListener("click", () => closeModal(appModal));
  appForm.querySelectorAll('input[name="tipo"]').forEach((r) => r.addEventListener("change", syncAppTipo));
  appForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = new FormData(appForm);
    let opcoes = {};
    const texto = f.get("opcoes").trim();
    if (texto) {
      try {
        opcoes = JSON.parse(texto);
      } catch (_) {
        return toast("Opções: JSON inválido.", "error");
      }
      if (!opcoes || typeof opcoes !== "object" || Array.isArray(opcoes)) return toast('Opções: use um objeto JSON, ex.: {"flags": ["--kiosk"]}.', "error");
    }
    const payload = {
      nome: f.get("nome").trim(),
      tipo: f.get("tipo"),
      alvo: f.get("alvo").trim(),
      opcoes,
      icone: f.get("icone").trim() || null,
      ativo: f.get("ativo") === "on",
    };
    const id = f.get("id");
    try {
      await fetchJSON(`${API_BASE}/quiosques/aplicacoes${id ? `/${id}` : ""}`, { method: id ? "PUT" : "POST", body: JSON.stringify(payload) });
      toast(id ? "Aplicação atualizada." : "Aplicação cadastrada.");
      closeModal(appModal);
      await loadQuiosques();
    } catch (err) {
      toast(`Erro ao salvar aplicação: ${err.message}`, "error");
    }
  });

  setInterval(() => {
    if (!document.getElementById("tab-quiosques").classList.contains("hidden")) loadQuiosques().catch((err) => console.error(err));
  }, KQ_REFRESH_MS);
}

// ---------------------------------------------------------------------------
// Configurações (só leitura)
// ---------------------------------------------------------------------------

async function loadConfig() {
  const dl = document.getElementById("config-status");
  let health = {};
  let streams = null;
  try { health = await fetchJSON(`${APP_BASE}/api/health`); } catch (_) { /* fica vazio */ }
  try { streams = await fetchJSON(`${API_BASE}/tvs/streams`); } catch (_) { /* streamer fora do ar */ }
  const linhas = [
    ["Seu nível", souGestor ? "Gestor (Administrador/Diretor)" : "Somente leitura"],
    ["Banco do TV'sWEB", health.db === "ok" ? "ok" : "sem resposta"],
    ["DVRs no catálogo (DVRweb)", health.catalogo_erro ? `${health.dvrs_no_catalogo ?? 0} (erro: ${health.catalogo_erro})` : String(health.dvrs_no_catalogo ?? "—")],
    ["Servidor de vídeo", streams ? `no ar · encoder ${streams.hw === "none" ? "software" : streams.hw.toUpperCase()} · até ${streams.max_sessoes} mosaicos` : "fora do ar"],
  ];
  dl.innerHTML = linhas.map(([k, v]) => `<div><dt class="text-xs text-slate-500">${escapeHtml(k)}</dt><dd class="font-medium text-slate-800">${escapeHtml(v)}</dd></div>`).join("");
}

// ---------------------------------------------------------------------------
// Abas, menu e início
// ---------------------------------------------------------------------------

const TAB_TITLES = {
  tvs: ["TVs", "TVs Roku das lojas: pareamento, modo e mosaico de câmeras"],
  streams: ["Transmissões", "Mosaicos ao vivo no servidor de vídeo"],
  mediaweb: ["MediaWeb", "Imagens e vídeos nas TVs: o que cada uma passa e se já está atualizada"],
  quiosques: ["Quiosques", "PCs em modo quiosque: pareamento e a aplicação que cada um mantém aberta"],
  config: ["Configurações", "Situação do TV'sWEB e das integrações"],
};

function showTab(tab) {
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("hidden", p.id !== `tab-${tab}`));
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    const active = btn.dataset.tab === tab;
    btn.classList.toggle("bg-white/15", active);
    btn.classList.toggle("text-white", active);
    btn.classList.toggle("text-blue-100", !active);
  });
  const [title, subtitle] = TAB_TITLES[tab];
  document.getElementById("page-title").textContent = title;
  document.getElementById("page-subtitle").textContent = subtitle;
  if (tab === "tvs") loadTVs().catch((err) => toast(`Erro ao carregar TVs: ${err.message}`, "error"));
  if (tab === "streams") loadTvStreams();
  if (tab === "config") loadConfig();
  if (tab === "mediaweb") loadMediaweb();
  if (tab === "quiosques") loadQuiosques().catch((err) => toast(`Erro ao carregar quiosques: ${err.message}`, "error"));
  closeMobileSidebar();
}

const SIDEBAR_COLLAPSE_KEY = "tvsweb-sidebar-collapsed";
const isMobileViewport = () => window.matchMedia("(max-width: 639px)").matches;

function applySidebarState(collapsed) {
  const sidebar = document.getElementById("sidebar");
  sidebar.classList.toggle("sm:w-[260px]", !collapsed);
  sidebar.classList.toggle("sm:w-[70px]", collapsed);
  document.querySelectorAll(".nav-label").forEach((el) => el.classList.toggle("hidden", collapsed));
  document.querySelectorAll(".nav-btn").forEach((btn) => btn.classList.toggle("justify-center", collapsed));
  document.getElementById("sidebar-header").classList.toggle("justify-center", collapsed);
  document.getElementById("btn-sidebar-toggle").title = collapsed ? "Expandir menu" : "Minimizar menu";
}

function openMobileSidebar() {
  document.getElementById("sidebar").classList.remove("-translate-x-full");
  document.getElementById("sidebar-backdrop").classList.remove("hidden");
}

function closeMobileSidebar() {
  if (!isMobileViewport()) return;
  document.getElementById("sidebar").classList.add("-translate-x-full");
  document.getElementById("sidebar-backdrop").classList.add("hidden");
}

function initSidebar() {
  applySidebarState(localStorage.getItem(SIDEBAR_COLLAPSE_KEY) === "true");
  document.getElementById("btn-sidebar-toggle").addEventListener("click", () => {
    if (isMobileViewport()) return closeMobileSidebar();
    const now = !document.getElementById("sidebar").classList.contains("sm:w-[70px]");
    applySidebarState(now);
    localStorage.setItem(SIDEBAR_COLLAPSE_KEY, String(now));
  });
  document.getElementById("btn-mobile-menu").addEventListener("click", openMobileSidebar);
  document.getElementById("sidebar-backdrop").addEventListener("click", closeMobileSidebar);
  document.querySelectorAll(".nav-btn[data-tab]").forEach((btn) => btn.addEventListener("click", () => showTab(btn.dataset.tab)));
}

document.addEventListener("DOMContentLoaded", async () => {
  populateLojaSelects();
  populateLojaFilterSelects();
  initSidebar();
  initTvsTab();
  initMediaweb();
  initQuiosques();
  try {
    const eu = await fetchJSON(`${API_BASE}/eu`);
    souGestor = eu.gestor;
    document.getElementById("app-version").textContent = eu.versao;
  } catch (_) { /* sem login central (acesso direto): somente leitura */ }
  document.body.classList.toggle("sem-gestao", !souGestor);
  loadDVRs().catch((err) => toast(`Catálogo de DVRs indisponível: ${err.message}`, "error"));
  showTab("tvs");
  document.getElementById("last-updated").textContent = `Atualizado às ${new Date().toLocaleTimeString("pt-BR")}`;
});
