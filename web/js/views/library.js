/* R36Studio — Library: Consoles, Games grid/list, Covers tool, Right drawer, Context menus & Bulk rename */

import { apiClient, buildMediaUrl } from "../api.js";
import { updateEjectButtonUI } from "../drive-watcher.js";
import { consoleIcon, escapeHtml, foldSearchText, formatBytes, prettyRomTitle } from "../format.js";
import { switchView } from "../navigation.js";
import { state } from "../state.js";
import { askConfirm, revealPath, showToast } from "../ui-helpers.js";
import { renderHomeSummary, updateLinuxUiBadge } from "./home.js";
import {
  addPendingChange,
  buildStagedImportGame,
  getPendingForGame,
  getStagedImportGamesForCurrentView,
  removePendingChangeById,
  updatePendingUI,
} from "./pending-changes.js";
import { closePmContextMenu, openGameInPortMaster } from "./portmaster.js";

export async function selectRomRoot(path, profileId = "", rerenderHome = true, source = "sd") {
  if (!path) return;
  state.romRoot = path;
  state.romSource = source || "sd";
  if (state.romSource === "manual") {
    state.bootRoot = "";
    state.bootLabel = "";
    state.bootMediaToken = "";
    state.romMediaToken = "";
    state.diagnostic = null;
    state.linuxReport = null;
  }
  state.profileId = profileId || "";
  updateEjectButtonUI();
  state.selectedSystemId = "all";
  state.gamesPage = 1;
  await loadSystems(false, rerenderHome);
}

export async function loadSystems(forceRefresh = false, rerenderHome = true) {
  if (!state.romRoot) return;
  const spinBtns = [document.getElementById("btn-rescan-library"), document.getElementById("btn-games-refresh")];
  if (forceRefresh) spinBtns.forEach((b) => b?.classList.add("spinning"));
  try {
    const data = await apiClient.getSystems({
      rom_root: state.romRoot,
      profile_id: state.profileId || "",
      force_refresh: forceRefresh ? "true" : "false",
    });
    state.systemsData = data;
    state.profileId = data.profile_id;
    document.getElementById("select-profile").value = data.profile_id;
    document.getElementById("btn-rescan-library").disabled = false;
    document.getElementById("btn-open-create-console").disabled = false;
    updateLinuxUiBadge();

    const installedCount = data.systems.filter((s) => s.game_count > 0).length;
    document.getElementById("sb-total-games").textContent = data.total_games.toLocaleString("pt-BR");
    document.getElementById("sb-total-consoles").textContent = String(installedCount);

    populateSystemSelects();
    populateConsoleManufacturers();
    renderConsolesGrid();
    renderCoversTool();
    if (rerenderHome) renderHomeSummary();
    await loadGamesPage(state.gamesPage);
  } catch (err) {
    showToast(`Erro ao carregar biblioteca: ${err.message}`);
  } finally {
    spinBtns.forEach((b) => b?.classList.remove("spinning"));
  }
}

export function populateSystemSelects() {
  if (!state.systemsData) return;
  const sysList = state.systemsData.systems;
  const opts =
    `<option value="all">Todos os consoles (${state.systemsData.total_games.toLocaleString("pt-BR")})</option>` +
    sysList
      .filter((s) => s.exists || s.game_count > 0)
      .map((s) => `<option value="${escapeHtml(s.id)}">${escapeHtml(s.name)} (${s.game_count.toLocaleString("pt-BR")})</option>`)
      .join("");

  const selGames = document.getElementById("select-system-filter");
  selGames.innerHTML = opts;
  selGames.value = state.selectedSystemId || "all";

  document.getElementById("bulk-system-select").innerHTML = opts;
}

export function openConsoleGames(sysId) {
  state.selectedSystemId = sysId;
  state.gamesPage = 1;
  document.getElementById("select-system-filter").value = sysId;
  switchView("library-games");
  loadGamesPage(1);
}

export function populateConsoleManufacturers() {
  if (!state.systemsData) return;
  const sel = document.getElementById("select-console-mfr");
  const cur = state.consoleMfr;
  const onDisk = state.systemsData.systems.filter((s) => s.exists);
  const mfrs = Array.from(new Set(onDisk.map((s) => s.manufacturer || "Outros"))).sort((a, b) =>
    a.localeCompare(b, "pt-BR")
  );
  sel.innerHTML =
    `<option value="">Fabricante</option>` +
    mfrs.map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`).join("");
  sel.value = mfrs.includes(cur) ? cur : "";
}

export function applyConsoleZoom(pxVal) {
  const w = Math.max(165, Math.min(460, Number(pxVal) || 250));
  const ratio = (w - 165) / (460 - 165);
  const ico = Math.round(58 + ratio * 48);
  const padTop = Math.round(ico * 0.72 + 4);
  document.documentElement.style.setProperty("--console-w", `${w}px`);
  document.documentElement.style.setProperty("--console-ico", `${ico}px`);
  document.documentElement.style.setProperty("--console-pad-top", `${padTop}px`);
}

export function renderConsolesGrid() {
  const grid = document.getElementById("consoles-grid");
  if (!state.systemsData) return;

  grid.classList.toggle("list-mode", state.consoleViewMode === "list");

  const allSystems = state.systemsData.systems || [];
  const onDisk = allSystems.filter((s) => s.exists);
  const unidCount = onDisk.filter((s) => s.unidentified).length;

  const lblUnid = document.getElementById("lbl-hide-unidentified");
  if (lblUnid) {
    lblUnid.textContent = unidCount > 0 ? `Ocultar não identificados (${unidCount})` : "Ocultar não identificados";
  }

  const visibleDisk = state.hideUnidentifiedConsoles ? onDisk.filter((s) => !s.unidentified) : onDisk;
  const withGamesAll = visibleDisk.filter((s) => s.game_count > 0);
  const emptyAll = visibleDisk.filter((s) => s.game_count === 0);

  document.getElementById("tab-installed-count").textContent = String(withGamesAll.length);
  document.getElementById("tab-available-count").textContent = String(emptyAll.length);

  let list = state.consoleTab === "empty" ? [...emptyAll] : [...withGamesAll];

  if (state.consoleMfr) {
    list = list.filter((s) => (s.manufacturer || "Outros") === state.consoleMfr);
  }
  if (state.consoleEra) {
    list = list.filter((s) => {
      const y = Number(s.release_year || 0);
      if (!y) return false;
      if (state.consoleEra === "70s80s") return y < 1990;
      if (state.consoleEra === "90s") return y >= 1990 && y < 2000;
      if (state.consoleEra === "2000s") return y >= 2000;
      return true;
    });
  }
  if (state.consoleSearch) {
    const q = foldSearchText(state.consoleSearch);
    list = list.filter(
      (s) =>
        foldSearchText(s.name || "").includes(q) ||
        foldSearchText(s.folder || "").includes(q) ||
        foldSearchText(s.manufacturer || "").includes(q) ||
        String(s.release_year || "").includes(q)
    );
  }

  if (state.consoleSort === "games_asc") {
    list.sort((a, b) => a.game_count - b.game_count || a.name.localeCompare(b.name, "pt-BR"));
  } else if (state.consoleSort === "name_asc") {
    list.sort((a, b) => a.name.localeCompare(b.name, "pt-BR"));
  } else if (state.consoleSort === "name_desc") {
    list.sort((a, b) => b.name.localeCompare(a.name, "pt-BR"));
  } else if (state.consoleSort === "year_asc") {
    list.sort((a, b) => (a.release_year || 9999) - (b.release_year || 9999) || a.name.localeCompare(b.name, "pt-BR"));
  } else if (state.consoleSort === "year_desc") {
    list.sort((a, b) => (b.release_year || 0) - (a.release_year || 0) || a.name.localeCompare(b.name, "pt-BR"));
  } else if (state.consoleSort === "covers_desc") {
    const pctOf = (x) => (x.game_count > 0 ? x.scraped_count / x.game_count : -1);
    list.sort((a, b) => pctOf(b) - pctOf(a) || b.game_count - a.game_count);
  } else {
    list.sort((a, b) => b.game_count - a.game_count || a.name.localeCompare(b.name, "pt-BR"));
  }

  const totalGamesShown = list.reduce((acc, s) => acc + (s.game_count || 0), 0);
  document.getElementById("consoles-status-left").textContent =
    `${list.length} pasta(s) no SD · ${totalGamesShown.toLocaleString("pt-BR")} jogos`;
  document.getElementById("consoles-status-right").textContent = `${onDisk.length} detectadas no cartão`;

  if (!list.length) {
    grid.innerHTML = `<div class="empty-inline">Nenhuma pasta encontrada com os filtros atuais.</div>`;
    return;
  }

  if (state.consoleViewMode === "list") {
    grid.innerHTML = list
      .map((s) => {
        const pct = s.game_count > 0 ? Math.round((s.scraped_count / s.game_count) * 100) : 0;
        const statusLabel = s.game_count > 0 ? `${pct}% com capa` : "Pasta vazia";
        const ico = consoleIcon(s.icon_id || s.id);
        const yearTxt = s.release_year ? ` · ${s.release_year}` : "";
        const biosBadge = s.bios_status === "missing" ? ` · Requer BIOS` : "";
        return `
          <div class="console-row" data-console-id="${escapeHtml(s.id)}">
            <img src="${ico}" alt="" onerror="this.src='/assets/consoles/default.png'" />
            <div style="min-width:0;">
              <div class="game-title">${escapeHtml(s.name)}</div>
              <div class="small muted">/${escapeHtml(s.folder)}${yearTxt}${s.unidentified ? " · Não identificado" : ""}${biosBadge}</div>
            </div>
            <span class="small muted">${escapeHtml(s.manufacturer || "Outros")}</span>
            <span class="small num"><strong>${s.game_count.toLocaleString("pt-BR")}</strong> jogos</span>
            <span class="small muted" style="text-align:right;">${escapeHtml(statusLabel)}</span>
          </div>
        `;
      })
      .join("");
  } else {
    grid.innerHTML = list
      .map((s) => {
        const pct = s.game_count > 0 ? Math.round((s.scraped_count / s.game_count) * 100) : 0;
        const dotCls = s.game_count > 0 ? "lit" : "dim";
        const statusLabel = s.game_count > 0 ? `${pct}% com capa` : "Pasta vazia";
        const ico = consoleIcon(s.icon_id || s.id);
        const yearPart = s.release_year ? ` · ${s.release_year}` : "";
        const biosPill =
          s.bios_status === "missing"
            ? `<span class="count-tag" style="color:#ffd38c; border-color:rgba(255,190,92,0.3);">BIOS</span>`
            : "";
        const badgeHtml = s.unidentified
          ? `<span class="count-tag">Não identificado</span>`
          : `<span class="count-tag">${escapeHtml(s.manufacturer || "Outros")}</span>`;

        return `
          <div class="console-card" data-console-id="${escapeHtml(s.id)}">
            <img class="console-3d" src="${ico}" alt="" onerror="this.src='/assets/consoles/default.png'" />
            <div class="console-top-badges">
              ${biosPill}
              ${badgeHtml}
            </div>
            <div style="min-width:0;">
              <div class="console-title" title="${escapeHtml(s.name)}">${escapeHtml(s.name)}</div>
              <div class="console-sub">/${escapeHtml(s.folder)}${yearPart}</div>
            </div>
            <div class="console-count"><strong>${s.game_count.toLocaleString("pt-BR")}</strong>jogos</div>
            <div class="console-footer">
              <span class="status-text"><span class="status-dot ${dotCls}"></span>${statusLabel}</span>
              <span class="small muted">Abrir ›</span>
            </div>
          </div>
        `;
      })
      .join("");
  }

  const byId = new Map(list.map((s) => [s.id, s]));
  grid.querySelectorAll("[data-console-id]").forEach((card) => {
    const sys = byId.get(card.dataset.consoleId);
    if (!sys) return;
    card.addEventListener("click", () => openConsoleGames(sys.id));
    card.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      openConsoleContextMenu(e.clientX, e.clientY, sys);
    });
  });
}

export async function promptCreateConsoleFolder(sys) {
  if (!state.romRoot || !sys) return;
  const ok = await askConfirm(
    `Ativar ${sys.name}`,
    `Criar a pasta /${sys.folder} no cartão SD para adicionar jogos de ${sys.name}?`,
    "Criar pasta"
  );
  if (!ok) return;
  try {
    await apiClient.createConsole({
      rom_root: state.romRoot,
      system_id: sys.id,
      profile_id: state.profileId || null,
    });
    showToast(`Pasta /${sys.folder} criada no cartão SD.`);
    await loadSystems(true);
    openConsoleGames(sys.id);
  } catch (err) {
    showToast(`Erro ao criar pasta: ${err.message}`);
  }
}

export function openConsoleContextMenu(x, y, sys) {
  closeContextMenu();
  closePmContextMenu();
  state.contextConsole = sys;
  const menu = document.getElementById("console-context-menu");
  document.getElementById("con-ctx-open").classList.toggle("hidden", !sys.exists);
  document.getElementById("con-ctx-add-roms").classList.toggle("hidden", !sys.exists);
  document.getElementById("con-ctx-covers").classList.toggle("hidden", !sys.exists || sys.game_count === 0);
  document.getElementById("con-ctx-folder").classList.toggle("hidden", !sys.exists);
  document.getElementById("con-ctx-create").classList.toggle("hidden", !!sys.exists);

  menu.classList.remove("hidden");
  const rect = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(8, Math.min(x, window.innerWidth - rect.width - 10))}px`;
  menu.style.top = `${Math.max(8, Math.min(y, window.innerHeight - rect.height - 10))}px`;
}

export function closeConsoleContextMenu() {
  const menu = document.getElementById("console-context-menu");
  if (menu) menu.classList.add("hidden");
  state.contextConsole = null;
}

export async function handleConsoleContextAction(action) {
  const sys = state.contextConsole;
  closeConsoleContextMenu();
  if (!sys) return;
  if (action === "open") {
    openConsoleGames(sys.id);
  } else if (action === "add-roms") {
    openConsoleGames(sys.id);
    setTimeout(() => document.getElementById("file-rom-input")?.click(), 120);
  } else if (action === "covers") {
    switchView("library-covers");
  } else if (action === "info") {
    openConsoleInfoModal(sys);
  } else if (action === "folder") {
    await revealPath(sys.full_path);
  } else if (action === "create") {
    await promptCreateConsoleFolder(sys);
  }
}

export function openConsoleInfoModal(sys) {
  if (!sys) return;
  const linuxMap = new Map((state.linuxReport?.systems || []).map((x) => [x.folder.toLowerCase(), x]));
  const linuxMatch = linuxMap.get((sys.folder || "").toLowerCase());
  const exts = linuxMatch?.extensions?.length ? linuxMatch.extensions : sys.extensions || [];
  const extsHtml = exts.length ? exts.map((e) => `<code>${escapeHtml(e)}</code>`).join(" ") : `<span class="muted">—</span>`;

  const biosHtml =
    sys.bios_status === "not_required"
      ? `<span class="field-chip strong">Não exige BIOS</span>`
      : sys.bios_status === "ok"
      ? `<span class="field-chip strong">BIOS OK</span>`
      : `<span class="field-chip warn">Ausente em /bios: ${escapeHtml((sys.bios_files || []).join(", "))}</span>`;

  const originLabel = linuxMatch
    ? "Confirmado no Linux (es_systems.cfg)"
    : sys.detected_by === "alias"
    ? "Sinônimo oficial"
    : sys.detected_by === "extension"
    ? "Detectado por extensão"
    : sys.unidentified
    ? "Pasta não identificada"
    : "Catálogo R36S";

  document.getElementById("console-info-title").textContent = sys.name;
  document.getElementById("console-info-body").innerHTML = `
    <div class="spec-row"><span class="spec-key">Pasta oficial</span><span class="spec-val"><code>/${escapeHtml(sys.folder)}</code></span></div>
    <div class="spec-row"><span class="spec-key">Lançamento</span><span class="spec-val">${sys.release_year || "—"}</span></div>
    <div class="spec-row"><span class="spec-key">Fabricante</span><span class="spec-val">${escapeHtml(sys.manufacturer || "Outros")}</span></div>
    <div class="spec-row"><span class="spec-key">Formatos aceitos</span><span class="spec-val">${extsHtml}</span></div>
    <div class="spec-row"><span class="spec-key">Status de BIOS</span><span class="spec-val">${biosHtml}</span></div>
    <div class="spec-row"><span class="spec-key">Detecção</span><span class="spec-val"><span class="field-chip ${linuxMatch ? "strong" : ""}">${escapeHtml(originLabel)}</span></span></div>
  `;
  document.getElementById("console-info-modal").classList.remove("hidden");
}

export function closeConsoleInfoModal() {
  const m = document.getElementById("console-info-modal");
  if (m) m.classList.add("hidden");
}

export function renderCreateConsolePreview() {
  const sysId = document.getElementById("create-console-select").value;
  const preview = document.getElementById("create-console-preview");
  const submitBtn = document.getElementById("btn-create-console-submit");
  const sys = (state.systemsData?.systems || []).find((s) => s.id === sysId);
  if (!sys) {
    preview.classList.add("hidden");
    preview.innerHTML = "";
    submitBtn.disabled = true;
    return;
  }
  submitBtn.disabled = false;
  const linuxMap = new Map((state.linuxReport?.systems || []).map((x) => [x.folder.toLowerCase(), x]));
  const linuxMatch = linuxMap.get((sys.folder || "").toLowerCase());
  const exts = linuxMatch?.extensions?.length ? linuxMatch.extensions : sys.extensions || [];
  const extsHtml = exts.length ? exts.map((e) => `<code>${escapeHtml(e)}</code>`).join(" ") : "—";

  const biosHtml =
    sys.bios_status === "not_required"
      ? `<span class="field-chip strong">Não exige BIOS</span>`
      : sys.bios_status === "ok"
      ? `<span class="field-chip strong">BIOS OK em /bios</span>`
      : `<span class="field-chip warn">Requer: ${escapeHtml((sys.bios_files || []).slice(0, 2).join(" ou "))}</span>`;

  preview.innerHTML = `
    <div class="spec-row"><span class="spec-key">Pasta oficial</span><span class="spec-val"><code>/${escapeHtml(sys.folder)}</code></span></div>
    <div class="spec-row"><span class="spec-key">Lançamento</span><span class="spec-val">${sys.release_year || "—"}</span></div>
    <div class="spec-row"><span class="spec-key">Formatos aceitos</span><span class="spec-val">${extsHtml}</span></div>
    <div class="spec-row"><span class="spec-key">Status de BIOS</span><span class="spec-val">${biosHtml}</span></div>
    ${linuxMatch ? `<div class="spec-row"><span class="spec-key">Verificação Linux</span><span class="spec-val"><span class="field-chip strong">Confirmado em es_systems.cfg</span></span></div>` : ""}
  `;
  preview.classList.remove("hidden");
}

export function openCreateConsoleModal() {
  if (!state.romRoot || !state.systemsData) return;
  const sel = document.getElementById("create-console-select");
  const activeProfile = state.profileId || "arkos";
  const linuxFolders = state.linuxReport?.systems?.length
    ? new Set(state.linuxReport.systems.map((x) => x.folder.toLowerCase()))
    : null;

  const missing = (state.systemsData.systems || [])
    .filter((s) => {
      if (s.exists || s.unidentified) return false;
      if (linuxFolders) {
        return linuxFolders.has((s.folder || "").toLowerCase());
      }
      return !s.supported_os?.length || s.supported_os.includes(activeProfile);
    })
    .sort((a, b) => a.name.localeCompare(b.name, "pt-BR"));
  sel.innerHTML =
    `<option value="">— Escolher console —</option>` +
    missing
      .map(
        (s) =>
          `<option value="${escapeHtml(s.id)}">${escapeHtml(s.name)} (/${escapeHtml(s.folder)})${s.release_year ? ` · ${s.release_year}` : ""}</option>`
      )
      .join("");
  renderCreateConsolePreview();
  document.getElementById("create-console-modal").classList.remove("hidden");
}

export function closeCreateConsoleModal() {
  const m = document.getElementById("create-console-modal");
  if (m) m.classList.add("hidden");
}

export async function submitCreateConsoleFolder() {
  if (!state.romRoot) return;
  const systemId = document.getElementById("create-console-select").value;
  if (!systemId) {
    showToast("Escolha um console da lista.");
    return;
  }
  try {
    const res = await apiClient.createConsole({
      rom_root: state.romRoot,
      system_id: systemId,
      profile_id: state.profileId || null,
    });
    closeCreateConsoleModal();
    showToast(`Pasta /${res.folder} criada no cartão SD.`);
    await loadSystems(true);
    if (res.system_id) openConsoleGames(res.system_id);
  } catch (err) {
    showToast(`Erro: ${err.message}`);
  }
}

export function renderCoversTool() {
  const container = document.getElementById("covers-overview");
  if (!state.systemsData) return;
  const active = state.systemsData.systems.filter((s) => s.game_count > 0);
  if (!active.length) {
    container.innerHTML = `<div class="empty-box">Nenhum console com jogos.</div>`;
    return;
  }

  container.innerHTML = active
    .map((s) => {
      const missing = Math.max(0, s.game_count - s.scraped_count);
      const pct = s.game_count > 0 ? Math.round((s.scraped_count / s.game_count) * 100) : 0;
      return `
        <div class="cover-sys-card">
          <div class="cover-sys-top">
            <img src="${consoleIcon(s.id)}" alt="" onerror="this.src='/assets/consoles/default.png'" />
            <div style="flex:1; min-width:0;">
              <strong style="font-size:13.5px;">${escapeHtml(s.name)}</strong>
              <div class="small muted">${s.scraped_count.toLocaleString("pt-BR")} / ${s.game_count.toLocaleString("pt-BR")} (${pct}%)</div>
            </div>
          </div>
          <div class="usage-bar"><div class="usage-bar-fill" style="width:${pct}%"></div></div>
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <span class="small muted">${missing.toLocaleString("pt-BR")} sem capa</span>
            <button class="btn btn-surface btn-sm" data-batch-cover-sys="${escapeHtml(s.id)}" ${missing === 0 || (!s.libretro_system && s.id !== "ports") ? "disabled" : ""}>
              Prévia (25)
            </button>
          </div>
        </div>
      `;
    })
    .join("");

  container.querySelectorAll("[data-batch-cover-sys]").forEach((btn) => {
    btn.addEventListener("click", () => previewBatchCoversForSystem(btn.dataset.batchCoverSys, btn));
  });
}

export async function previewBatchCoversForSystem(systemId, buttonEl) {
  if (!state.romRoot) return;
  const old = buttonEl.textContent;
  buttonEl.disabled = true;
  buttonEl.textContent = "Buscando...";
  try {
    const artType = document.getElementById("covers-art-type").value || "Named_Boxarts";
    const res = await apiClient.previewCoverSystem({
      rom_root: state.romRoot,
      system_id: systemId,
      profile_id: state.profileId,
      only_missing: true,
      art_type: artType,
    });
    let queued = 0;
    for (const item of res.results || []) {
      if (item.success) {
        addPendingChange(
          {
            action: "scrape_cover",
            system_id: item.system_id,
            filename: item.game_filename,
            label: item.game_filename,
            matched_name: item.matched_name,
            source_url: item.source_url,
            target_path: item.cover_relative_path,
          },
          false
        );
        queued += 1;
      }
    }
    updatePendingUI();
    showToast(`${queued} de ${res.total_checked} capas adicionadas à fila.`);
  } catch (err) {
    showToast(`Erro no lote: ${err.message}`);
  } finally {
    buttonEl.disabled = false;
    buttonEl.textContent = old;
  }
}

/* ==================== GAMES GRID / LIST ==================== */

export async function loadGamesPage(page = 1) {
  if (!state.romRoot) return;
  state.gamesPage = page;

  const isAll = state.selectedSystemId === "all";
  const sysObj = isAll ? null : state.systemsData?.systems?.find((s) => s.id === state.selectedSystemId);

  const dropzone = document.getElementById("dropzone");
  if (sysObj) {
    dropzone.classList.remove("hidden");
    document.getElementById("dropzone-system").textContent = `${sysObj.name} (/${sysObj.folder})`;
    const extsEl = document.getElementById("dropzone-exts");
    if (extsEl) {
      extsEl.innerHTML = sysObj.extensions?.length
        ? `(${sysObj.extensions.slice(0, 6).map((e) => `<code>${escapeHtml(e)}</code>`).join(" ")})`
        : "de ROM";
    }
  } else {
    dropzone.classList.add("hidden");
  }

  let searchVal = document.getElementById("games-search-input").value.trim();
  if (state.quickFilter === "ptbr") {
    searchVal = searchVal ? `${searchVal} pt-br` : "pt-br";
  }

  const qs = new URLSearchParams({
    rom_root: state.romRoot,
    system_id: state.selectedSystemId || "all",
    profile_id: state.profileId || "",
    search: searchVal,
    only_missing_cover: state.quickFilter === "missing_cover" ? "true" : "false",
    only_favorites: state.quickFilter === "favorites" ? "true" : "false",
    only_issues: state.quickFilter === "issues" ? "true" : "false",
    only_hidden: state.quickFilter === "hidden" ? "true" : "false",
    genre: state.filterGenre,
    subfolder: state.filterSubfolder,
    sort: state.sortGames,
    page: String(page),
    page_size: "48",
  });

  try {
    const res = await apiClient.getGames(qs);
    state.games = res.games || [];
    state.gamesPage = res.page || 1;
    state.gamesTotalPages = res.total_pages || 1;
    state.gamesTotalFiltered = res.total_filtered || 0;
    state.availableGenres = res.available_genres || [];
    state.availableSubfolders = res.available_subfolders || [];

    const scopeName = sysObj ? sysObj.name : "Todos os consoles";
    document.getElementById("lib-status-left").textContent =
      `${state.gamesTotalFiltered.toLocaleString("pt-BR")} jogo(s) · ${scopeName}`;
    document.getElementById("games-results-text").textContent =
      state.gamesTotalPages > 1 ? `Página ${state.gamesPage} de ${state.gamesTotalPages}` : "";

    renderGames();
    renderGamesPagination();
    if (state.drawerMode === "filters") renderFiltersDrawer();
  } catch (err) {
    showToast(`Erro ao listar jogos: ${err.message}`);
  }
}

export function renderGamesPagination() {
  const pager = document.getElementById("games-pagination");
  pager.classList.toggle("hidden", state.gamesTotalPages <= 1);
  document.getElementById("games-page-info").textContent = `${state.gamesPage} / ${state.gamesTotalPages}`;
  document.getElementById("btn-games-prev").disabled = state.gamesPage <= 1;
  document.getElementById("btn-games-next").disabled = state.gamesPage >= state.gamesTotalPages;
}

export function renderGames() {
  const grid = document.getElementById("games-grid");
  grid.classList.toggle("list-mode", state.viewMode === "list");
  grid.classList.toggle("hide-titles", !state.showTitles);

  const stagedGames = state.gamesPage === 1 ? getStagedImportGamesForCurrentView() : [];
  const displayedGames = [...stagedGames, ...state.games];

  if (!displayedGames.length) {
    grid.innerHTML = `<div class="empty-inline">Nenhum jogo encontrado.</div>`;
    return;
  }

  const isAll = state.selectedSystemId === "all";

  if (state.viewMode === "list") {
    grid.innerHTML = displayedGames
      .map((g, idx) => {
        const sysRel = g.system_relative_path || g.filename;
        const { del, cov, edit } = getPendingForGame(g.system_id, sysRel);
        const title = edit?.title || g.title;
        const isFav = edit?.favorite !== undefined && edit?.favorite !== null ? edit.favorite : g.favorite;
        const img =
          cov?.source_url ||
          (g.cover_relative_path
            ? buildMediaUrl({
                romRoot: state.romRoot,
                relPath: g.cover_relative_path,
                profileId: state.profileId,
                cacheBust: state.gamesCacheBust,
              })
            : consoleIcon(g.system_id));
        const statusTxt = g.is_staged_import
          ? "Novo · Pendente"
          : del
          ? "Excluir"
          : cov || edit
          ? "Pendente"
          : g.has_cover
          ? "Com capa"
          : "Sem capa";
        return `
          <div class="game-row ${del ? "pending-delete" : ""}" data-game-idx="${idx}">
            <img src="${img}" alt="" loading="lazy" />
            <div style="min-width:0;">
              <div class="game-title">${isFav ? "★ " : ""}${escapeHtml(title)}</div>
              <div class="small muted" style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(sysRel)}</div>
            </div>
            <span class="small muted">${escapeHtml(g.system_name || g.system_id)}</span>
            <span class="small muted">${formatBytes(g.size_bytes)}</span>
            <span class="small muted">${statusTxt}</span>
          </div>
        `;
      })
      .join("");
  } else {
    grid.innerHTML = displayedGames
      .map((g, idx) => {
        const sysRel = g.system_relative_path || g.filename;
        const { del, cov, edit } = getPendingForGame(g.system_id, sysRel);
        const title = edit?.title || g.title;
        const isFav = edit?.favorite !== undefined && edit?.favorite !== null ? edit.favorite : g.favorite;
        const isHidden = edit?.hidden !== undefined && edit?.hidden !== null ? edit.hidden : g.hidden;

        let coverUrl = g.cover_relative_path
          ? buildMediaUrl({
              romRoot: state.romRoot,
              relPath: g.cover_relative_path,
              profileId: state.profileId,
              cacheBust: state.gamesCacheBust,
            })
          : "";
        if (cov?.source_url) coverUrl = cov.source_url;

        const cls = [
          "game-card",
          g.is_staged_import || cov || edit ? "pending-changed" : "",
          del ? "pending-delete" : "",
          isHidden ? "is-hidden-rom" : "",
        ]
          .filter(Boolean)
          .join(" ");

        const leftTag = isFav
          ? `<span class="corner-tag">★</span>`
          : isHidden
          ? `<span class="corner-tag">Oculto</span>`
          : `<span></span>`;
        const rightTag = g.is_staged_import
          ? `<span class="corner-tag solid">Novo · Pendente</span>`
          : del
          ? `<span class="corner-tag solid">Excluir</span>`
          : cov || edit
          ? `<span class="corner-tag solid">Pendente</span>`
          : "";

        return `
          <div class="${cls}" data-game-idx="${idx}">
            <div class="game-cover">
              ${
                coverUrl
                  ? `<div class="game-cover-blur" style="background-image:url('${coverUrl}')"></div><img class="game-cover-fg" src="${coverUrl}" alt="${escapeHtml(title)}" loading="lazy" decoding="async" />`
                  : `<div class="cover-empty"><img src="${consoleIcon(g.system_id)}" alt="" /><span>${escapeHtml(g.extension)}</span></div>`
              }
              <div class="cover-corner">${leftTag}${rightTag}</div>
            </div>
            <div class="game-caption">
              <div class="game-title">${escapeHtml(title)}</div>
              <div class="game-sub">
                <span>${escapeHtml(isAll ? g.system_name || g.system_id : g.subfolder || g.extension)}</span>
                <span>${formatBytes(g.size_bytes)}</span>
              </div>
            </div>
          </div>
        `;
      })
      .join("");
  }

  grid.querySelectorAll("[data-game-idx]").forEach((el) => {
    const game = displayedGames[Number(el.dataset.gameIdx)];
    el.addEventListener("click", () => openGamePropertiesDrawer(game));
    el.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      openContextMenu(e.clientX, e.clientY, game);
    });
  });
}

/* ==================== RIGHT DRAWER (FILTERS & PROPERTIES) ==================== */

export function openDrawer(mode, title) {
  state.drawerMode = mode;
  document.getElementById("drawer-title").textContent = title;
  document.getElementById("right-drawer").classList.remove("hidden");
}

export function closeDrawer() {
  state.drawerMode = null;
  state.activeGame = null;
  document.getElementById("right-drawer").classList.add("hidden");
}

export function renderFiltersDrawer() {
  openDrawer("filters", "Filtros");
  const body = document.getElementById("drawer-content");
  const genreOpts =
    `<option value="">Todos</option>` +
    state.availableGenres.map((g) => `<option value="${escapeHtml(g)}">${escapeHtml(g)}</option>`).join("");
  const subOpts =
    `<option value="">Todas</option>` +
    state.availableSubfolders.map((s) => `<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`).join("");

  body.innerHTML = `
    <div class="field">
      <label for="drw-genre">Gênero</label>
      <select id="drw-genre" class="compact-select">${genreOpts}</select>
    </div>
    <div class="field">
      <label for="drw-subfolder">Subpasta</label>
      <select id="drw-subfolder" class="compact-select">${subOpts}</select>
    </div>
    <button id="btn-drw-clear-filters" class="btn btn-surface btn-sm">Limpar filtros</button>
  `;

  const gSel = document.getElementById("drw-genre");
  const sSel = document.getElementById("drw-subfolder");
  gSel.value = state.filterGenre;
  sSel.value = state.filterSubfolder;

  gSel.addEventListener("change", () => {
    state.filterGenre = gSel.value;
    loadGamesPage(1);
  });
  sSel.addEventListener("change", () => {
    state.filterSubfolder = sSel.value;
    loadGamesPage(1);
  });
  document.getElementById("btn-drw-clear-filters").addEventListener("click", () => {
    state.filterGenre = "";
    state.filterSubfolder = "";
    state.quickFilter = "all";
    document.getElementById("select-quick-filter").value = "all";
    loadGamesPage(1);
  });
}

export function openGamePropertiesDrawer(game) {
  if (!game) return;
  state.activeGame = game;
  const sysRel = game.system_relative_path || game.filename;
  const { del, cov, edit } = getPendingForGame(game.system_id, sysRel);

  const curTitle = edit?.title ?? game.title;
  const curGenre = edit?.genre ?? game.genre ?? "";
  const curDev = edit?.developer ?? game.developer ?? "";
  const curDesc = edit?.description ?? game.description ?? "";
  const curFav = edit?.favorite ?? game.favorite;
  const curHid = edit?.hidden ?? game.hidden;

  const coverUrl =
    cov?.source_url ||
    (game.cover_relative_path
      ? buildMediaUrl({
          romRoot: state.romRoot,
          relPath: game.cover_relative_path,
          profileId: state.profileId,
          cacheBust: state.gamesCacheBust,
        })
      : "");

  openDrawer("properties", game.is_staged_import ? "Novo Jogo · Pendente" : "Propriedades");
  const body = document.getElementById("drawer-content");
  body.innerHTML = `
    <div class="drawer-cover-stage">
      ${
        coverUrl
          ? `<div class="game-cover-blur" style="background-image:url('${coverUrl}')"></div><img class="game-cover-fg" src="${coverUrl}" alt="" />`
          : `<div class="cover-empty"><img src="${consoleIcon(game.system_id)}" alt="" /><span>Sem capa</span></div>`
      }
    </div>
    <div style="display:flex; gap:8px;">
      <button id="btn-prop-scrape" class="btn btn-surface btn-sm grow">${cov ? "Desfazer capa" : "Buscar capa"}</button>
      ${game.is_staged_import ? "" : `<button id="btn-prop-reveal" class="btn btn-surface btn-sm">Explorer</button>`}
    </div>
    <div class="small muted"><code>${escapeHtml(game.relative_path)}</code> · ${formatBytes(game.size_bytes)}</div>
    <div class="field">
      <label for="prop-title">Nome no R36S</label>
      <input type="text" id="prop-title" class="compact-input" value="${escapeHtml(curTitle)}" />
    </div>
    <div class="field">
      <label for="prop-genre">Gênero</label>
      <input type="text" id="prop-genre" class="compact-input" value="${escapeHtml(curGenre)}" />
    </div>
    <div class="field">
      <label for="prop-dev">Desenvolvedora</label>
      <input type="text" id="prop-dev" class="compact-input" value="${escapeHtml(curDev)}" />
    </div>
    <div class="field">
      <label for="prop-desc">Sinopse</label>
      <textarea id="prop-desc" class="compact-input">${escapeHtml(curDesc)}</textarea>
    </div>
    <div style="display:flex; gap:14px; flex-wrap:wrap;">
      <label class="dt-chk"><input type="checkbox" id="prop-fav" ${curFav ? "checked" : ""} /><span>Favorito</span></label>
      <label class="dt-chk"><input type="checkbox" id="prop-hidden" ${curHid ? "checked" : ""} /><span>Ocultar</span></label>
    </div>
    <div style="display:flex; gap:8px; margin-top:4px;">
      <button id="btn-prop-queue" class="btn btn-white btn-sm grow">${game.is_staged_import ? "Salvar dados na fila" : "Adicionar à fila"}</button>
      <button id="btn-prop-delete" class="btn btn-surface btn-sm">${game.is_staged_import ? "Remover" : del ? "Cancelar" : "Excluir"}</button>
    </div>
  `;

  document.getElementById("btn-prop-scrape").addEventListener("click", async () => {
    if (cov) {
      removePendingChangeById(cov.id);
      openGamePropertiesDrawer(game);
    } else {
      await previewCoverForGame(game);
      openGamePropertiesDrawer(game);
    }
  });
  document.getElementById("btn-prop-reveal")?.addEventListener("click", () => revealPath(game.path));
  document.getElementById("btn-prop-queue").addEventListener("click", () => {
    addPendingChange({
      action: "edit_metadata",
      system_id: game.system_id,
      filename: sysRel,
      label: document.getElementById("prop-title").value.trim() || game.title,
      title: document.getElementById("prop-title").value.trim(),
      genre: document.getElementById("prop-genre").value.trim(),
      developer: document.getElementById("prop-dev").value.trim(),
      description: document.getElementById("prop-desc").value.trim(),
      favorite: document.getElementById("prop-fav").checked,
      hidden: document.getElementById("prop-hidden").checked,
    });
    showToast("Dados atualizados na fila de salvamento.");
    openGamePropertiesDrawer(game);
  });
  document.getElementById("btn-prop-delete").addEventListener("click", () => {
    if (game.is_staged_import) {
      const lower = sysRel.toLowerCase();
      state.pendingChanges = state.pendingChanges.filter(
        (c) => !(c.system_id === game.system_id && c.filename.toLowerCase() === lower)
      );
      updatePendingUI();
      renderGames();
      closeDrawer();
      showToast(`"${game.title}" removido da fila.`);
      return;
    }
    if (del) removePendingChangeById(del.id);
    else {
      addPendingChange({ action: "delete_rom", system_id: game.system_id, filename: sysRel, label: game.title });
      showToast(`"${game.title}" marcado para exclusão na fila.`);
    }
    openGamePropertiesDrawer(game);
  });
}

/* ==================== CONTEXT MENU ==================== */

export function openContextMenu(x, y, game) {
  closePmContextMenu();
  closeConsoleContextMenu();
  state.contextGame = game;
  const menu = document.getElementById("context-menu");
  document.getElementById("ctx-open-portmaster").classList.toggle("hidden", game.system_id !== "ports");
  const revealBtn = menu.querySelector('[data-ctx="reveal"]');
  if (revealBtn) revealBtn.classList.toggle("hidden", !!game.is_staged_import);
  menu.classList.remove("hidden");
  const rect = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(8, Math.min(x, window.innerWidth - rect.width - 10))}px`;
  menu.style.top = `${Math.max(8, Math.min(y, window.innerHeight - rect.height - 10))}px`;
}

export function closeContextMenu() {
  document.getElementById("context-menu").classList.add("hidden");
  state.contextGame = null;
}

export async function handleContextAction(action) {
  const game = state.contextGame;
  closeContextMenu();
  if (!game) return;
  const sysRel = game.system_relative_path || game.filename;
  const { del, edit } = getPendingForGame(game.system_id, sysRel);

  if (action === "properties") openGamePropertiesDrawer(game);
  else if (action === "scrape") await previewCoverForGame(game);
  else if (action === "favorite") {
    const nextFav = !(edit?.favorite ?? game.favorite);
    addPendingChange({
      action: "edit_metadata",
      system_id: game.system_id,
      filename: sysRel,
      label: game.title,
      favorite: nextFav,
    });
    showToast(nextFav ? "Adicionado aos favoritos na fila." : "Favorito removido na fila.");
  } else if (action === "hidden") {
    const nextHid = !(edit?.hidden ?? game.hidden);
    addPendingChange({
      action: "edit_metadata",
      system_id: game.system_id,
      filename: sysRel,
      label: game.title,
      hidden: nextHid,
    });
    showToast(nextHid ? "Será ocultado no R36S." : "Ficará visível no R36S.");
  } else if (action === "reveal") await revealPath(game.path);
  else if (action === "open-portmaster") await openGameInPortMaster(game);
  else if (action === "delete") {
    if (game.is_staged_import) {
      const lower = sysRel.toLowerCase();
      state.pendingChanges = state.pendingChanges.filter(
        (c) => !(c.system_id === game.system_id && c.filename.toLowerCase() === lower)
      );
      updatePendingUI();
      renderGames();
      if (state.activeGame?.id === game.id) closeDrawer();
      showToast(`"${game.title}" removido da fila.`);
      return;
    }
    if (del) removePendingChangeById(del.id);
    else {
      addPendingChange({ action: "delete_rom", system_id: game.system_id, filename: sysRel, label: game.title });
      showToast(`"${game.title}" marcado para exclusão na fila.`);
    }
  }
}

export async function previewCoverForGame(game) {
  const sysRel = game.system_relative_path || game.filename;
  showToast(`Buscando capa...`);
  try {
    const res = await apiClient.previewCoverGame({
      rom_root: state.romRoot,
      system_id: game.system_id,
      filename: sysRel,
      profile_id: state.profileId,
      art_type: state.config?.scraper_art_type || "Named_Boxarts",
    });
    if (res.success) {
      addPendingChange({
        action: "scrape_cover",
        system_id: game.system_id,
        filename: sysRel,
        label: game.title,
        matched_name: res.matched_name,
        source_url: res.source_url,
        target_path: res.cover_relative_path,
      });
      showToast(`Capa na fila: ${res.matched_name}`);
    } else {
      showToast(res.message);
    }
  } catch (err) {
    showToast(`Erro no scraper: ${err.message}`);
  }
}

export function queueRomImports(fileList) {
  if (!fileList?.length || !state.romRoot || !state.selectedSystemId || state.selectedSystemId === "all") return;
  const sysObj = state.systemsData?.systems?.find((s) => s.id === state.selectedSystemId);
  const autoScrape = !!state.config?.auto_scrape_on_import;
  let firstQueued = null;

  for (const file of fileList) {
    const cleanTitle = prettyRomTitle(file.name);
    addPendingChange(
      {
        action: "import_rom",
        system_id: state.selectedSystemId,
        folder: sysObj?.folder || state.selectedSystemId,
        filename: file.name,
        label: cleanTitle,
        title: cleanTitle,
        size_bytes: file.size,
        auto_scrape: autoScrape,
        file,
      },
      false
    );
    if (!firstQueued) {
      const { imp } = getPendingForGame(state.selectedSystemId, file.name);
      if (imp) firstQueued = imp;
    }
  }

  state.gamesPage = 1;
  updatePendingUI();
  renderGames();
  if (firstQueued) {
    openGamePropertiesDrawer(buildStagedImportGame(firstQueued));
  }
  showToast(`${fileList.length} ROM(s) adicionada(s) como pendente(s) — configure capa e dados antes de salvar.`);
}

/* ==================== BULK NAME CLEANER ==================== */

export async function generateBulkRenamePreview() {
  if (!state.romRoot) {
    showToast("Selecione a pasta de ROMs primeiro.");
    return;
  }
  const container = document.getElementById("bulk-preview-list");
  container.innerHTML = `<div class="empty-inline">Analisando nomes...</div>`;

  try {
    const res = await apiClient.bulkRenamePreview({
      rom_root: state.romRoot,
      system_id: document.getElementById("bulk-system-select").value || "all",
      profile_id: state.profileId || null,
      strip_numbers: document.getElementById("bulk-strip-numbers").checked,
      fix_separators: document.getElementById("bulk-fix-sep").checked,
      strip_tags: document.getElementById("bulk-strip-tags").checked,
      limit: 150,
    });
    state.bulkSuggestions = res.suggestions || [];
    document.getElementById("btn-bulk-queue").classList.toggle("hidden", !state.bulkSuggestions.length);

    if (!state.bulkSuggestions.length) {
      container.innerHTML = `<div class="empty-inline">Nenhum nome precisando de limpeza.</div>`;
      return;
    }

    container.innerHTML = state.bulkSuggestions
      .map(
        (s, idx) => `
      <label class="bulk-row">
        <input type="checkbox" data-bulk-idx="${idx}" checked />
        <span class="muted" style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(s.old_title)}</span>
        <span class="muted">→</span>
        <strong style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(s.new_title)}</strong>
        <span class="small muted">${escapeHtml(s.system_id)}</span>
      </label>`
      )
      .join("");
  } catch (err) {
    container.innerHTML = `<div class="empty-inline">Erro: ${escapeHtml(err.message)}</div>`;
  }
}

export function queueSelectedBulkRenames() {
  const checked = document.querySelectorAll("[data-bulk-idx]:checked");
  if (!checked.length) return;
  checked.forEach((cb) => {
    const s = state.bulkSuggestions[Number(cb.dataset.bulkIdx)];
    addPendingChange(
      {
        action: "edit_metadata",
        system_id: s.system_id,
        filename: s.filename,
        label: `${s.old_title} → ${s.new_title}`,
        title: s.new_title,
      },
      false
    );
  });
  updatePendingUI();
  showToast(`${checked.length} renomeação(ões) enviada(s) para a fila.`);
}

export function toggleTitlesVisibility() {
  state.showTitles = !state.showTitles;
  document.getElementById("btn-toggle-titles").classList.toggle("active", state.showTitles);
  const chk = document.getElementById("cfg-show-titles");
  if (chk) chk.checked = state.showTitles;
  renderGames();
}
