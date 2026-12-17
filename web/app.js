/* R36Studio v0.2 — Clean Monochrome Desktop App */

const state = {
  currentView: "dashboard",
  navHistory: ["dashboard"],
  navIndex: 0,
  dtbTestResult: null,
  config: null,
  health: null,
  profiles: [],
  drives: [],
  bootRoot: "",
  bootLabel: "",
  bootMediaToken: "",
  bootDigest: "",
  romRoot: "",
  romMediaToken: "",
  profileId: "",
  lastDriveSignature: null,
  connecting: false,
  inWelcome: true,
  allowOfflineMode: false,
  systemsData: null,
  selectedSystemId: "all",
  consoleTab: "installed",
  consoleViewMode: "grid",
  consoleMfr: "",
  consoleEra: "",
  consoleSort: "games_desc",
  hideUnidentifiedConsoles: true,
  consoleSearch: "",
  contextConsole: null,
  viewMode: "grid",
  showTitles: true,
  quickFilter: "all",
  filterGenre: "",
  filterSubfolder: "",
  sortGames: "title",
  availableGenres: [],
  availableSubfolders: [],
  games: [],
  gamesPage: 1,
  gamesTotalPages: 1,
  gamesTotalFiltered: 0,
  gamesCacheBust: 0,
  pendingChanges: [],
  bulkSuggestions: [],
  diagnostic: null,
  linuxReport: null,
  backupSummary: null,
  osCatalog: null,
  osTab: "compatible",
  osReleases: {},
  drawerMode: null,
  activeGame: null,
  contextGame: null,
  pm: {
    loaded: false,
    tab: "explore",
    viewMode: "grid",
    page: 1,
    totalPages: 1,
    items: [],
    genresPopulated: false,
    activePort: null,
    contextPort: null,
  },
  downloadJobs: [],
  backup: {
    tab: "create",
    scanData: null,
    restoreInfo: null,
    jobs: [],
    pollTimer: null,
    notifiedJobs: {},
  },
  downloadsPopupOpen: false,
  downloadsPollTimer: null,
  notifiedJobs: {},
};

const LABELS_PT = {
  role: { boot: "Boot", roms: "ROMs", combined: "Combinado", unknown: "Removível" },
  match_type: { exact_md5: "MD5 Exato", heuristic: "Heurística", unknown: "Desconhecido" },
  os_status: {
    recommended: "Recomendado",
    compatible: "Compatível",
    incompatible: "Incompatível",
    caution: "Atenção",
  },
};

function labelOf(group, key) {
  return (LABELS_PT[group] && LABELS_PT[group][key]) || key;
}

function consoleIcon(sysId) {
  return `/assets/consoles/${encodeURIComponent(sysId || "default")}.png?v=3`;
}

function escapeHtml(str = "") {
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function foldSearchText(str = "") {
  return String(str)
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

/* ==================== SHARED UI ENGINES (SEARCH, VIEW/ZOOM, RESIZERS) ==================== */

function bindSearchField({ inputId, clearBtnId, debounceMs = 200, onSearch }) {
  const input = document.getElementById(inputId);
  const clearBtn = document.getElementById(clearBtnId);
  if (!input) return;
  let timer = null;

  input.addEventListener("input", () => {
    if (clearBtn) clearBtn.classList.toggle("hidden", !input.value);
    clearTimeout(timer);
    if (debounceMs > 0) {
      timer = setTimeout(() => onSearch(input.value.trim()), debounceMs);
    } else {
      onSearch(input.value.trim());
    }
  });

  if (clearBtn) {
    clearBtn.addEventListener("click", () => {
      input.value = "";
      clearBtn.classList.add("hidden");
      clearTimeout(timer);
      onSearch("");
    });
  }
}

function bindViewAndZoom({ gridBtnId, listBtnId, zoomId, cssVar, onModeChange, onZoom }) {
  const gridBtn = document.getElementById(gridBtnId);
  const listBtn = document.getElementById(listBtnId);
  const zoomEl = document.getElementById(zoomId);

  if (gridBtn && listBtn) {
    gridBtn.addEventListener("click", () => {
      gridBtn.classList.add("active");
      listBtn.classList.remove("active");
      onModeChange("grid");
    });
    listBtn.addEventListener("click", () => {
      listBtn.classList.add("active");
      gridBtn.classList.remove("active");
      onModeChange("list");
    });
  }
  if (zoomEl) {
    zoomEl.addEventListener("input", (e) => {
      const val = Number(e.target.value);
      if (onZoom) onZoom(val);
      else if (cssVar) document.documentElement.style.setProperty(cssVar, `${val}px`);
    });
  }
}

function bindHorizontalResizer({ handleId, cssVar, storageKey, minW, maxW, defaultW, edge = "right" }) {
  const handle = document.getElementById(handleId);
  if (!handle) return;

  try {
    const saved = Number(localStorage.getItem(storageKey));
    if (saved >= minW && saved <= maxW) {
      document.documentElement.style.setProperty(cssVar, `${saved}px`);
    }
  } catch {}

  let active = false;
  handle.addEventListener("mousedown", (e) => {
    e.preventDefault();
    active = true;
    handle.classList.add("dragging");
    document.body.classList.add("resizing-col");
  });

  window.addEventListener("mousemove", (e) => {
    if (!active) return;
    const rawW = edge === "right" ? e.clientX : window.innerWidth - e.clientX;
    const clamped = Math.max(minW, Math.min(maxW, Math.round(rawW)));
    document.documentElement.style.setProperty(cssVar, `${clamped}px`);
  });

  window.addEventListener("mouseup", () => {
    if (!active) return;
    active = false;
    handle.classList.remove("dragging");
    document.body.classList.remove("resizing-col");
    const cur = parseInt(getComputedStyle(document.documentElement).getPropertyValue(cssVar), 10);
    if (!Number.isNaN(cur)) {
      try { localStorage.setItem(storageKey, String(cur)); } catch {}
    }
  });

  handle.addEventListener("dblclick", () => {
    document.documentElement.style.setProperty(cssVar, `${defaultW}px`);
    try { localStorage.setItem(storageKey, String(defaultW)); } catch {}
  });
}

function formatBytes(bytes) {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  let val = bytes;
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i++;
  }
  return `${val.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function showToast(message) {
  const container = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => el.remove(), 3600);
}

async function api(path, options = {}) {
  const fetchOpts = { ...options };
  if (typeof fetchOpts.body === "string") {
    const hdrs = { ...(fetchOpts.headers || {}) };
    if (!Object.keys(hdrs).some((k) => k.toLowerCase() === "content-type")) {
      hdrs["Content-Type"] = "application/json";
    }
    fetchOpts.headers = hdrs;
  }
  const resp = await fetch(path, fetchOpts);
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const err = await resp.json();
      if (typeof err.detail === "string") {
        detail = err.detail;
      } else if (Array.isArray(err.detail)) {
        detail = err.detail.map((e) => e?.msg || JSON.stringify(e)).join("; ");
      } else if (err.detail) {
        detail = JSON.stringify(err.detail);
      }
    } catch {}
    throw new Error(detail);
  }
  return resp.json();
}

/* ==================== NATIVE FRAMELESS WINDOW CONTROLS ==================== */

function winClose() {
  if (window.pywebview?.api?.close) {
    window.pywebview.api.close();
  } else {
    window.close();
  }
}

/* ==================== NAVIGATION & HISTORY ==================== */

function updateHistoryButtons() {
  const backBtn = document.getElementById("btn-nav-back");
  const fwdBtn = document.getElementById("btn-nav-forward");
  if (backBtn) backBtn.disabled = state.navIndex <= 0;
  if (fwdBtn) fwdBtn.disabled = state.navIndex >= state.navHistory.length - 1;
}

function navigateHistory(delta) {
  const nextIdx = state.navIndex + delta;
  if (nextIdx < 0 || nextIdx >= state.navHistory.length) return;
  state.navIndex = nextIdx;
  switchView(state.navHistory[nextIdx], false);
  updateHistoryButtons();
}

function switchView(viewName, pushHistory = true) {
  let openSystemSubtab = null;
  if (viewName === "flasher") {
    viewName = "backup";
    openSystemSubtab = "os";
  }
  if (pushHistory && state.currentView !== viewName) {
    state.navHistory = state.navHistory.slice(0, state.navIndex + 1);
    state.navHistory.push(viewName);
    state.navIndex = state.navHistory.length - 1;
  }
  updateHistoryButtons();
  state.currentView = viewName;
  document.querySelectorAll(".view").forEach((sec) => {
    sec.classList.toggle("active", sec.id === `view-${viewName}`);
  });

  const isLibrary = viewName.startsWith("library-");
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.classList.toggle(
      "active",
      btn.dataset.view === viewName || (isLibrary && btn.id === "btn-toggle-library")
    );
  });
  document.querySelectorAll(".nav-sub-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });
  if (isLibrary) {
    document.getElementById("nav-group-library").classList.add("open");
  }

  if (viewName === "portmaster" && !state.pm.loaded) {
    loadPortMasterCatalog(false);
  }
  if (viewName === "library-consoles") {
    renderConsolesGrid();
  }
  if (viewName === "library-covers") {
    renderCoversTool();
  }
  if (viewName === "downloads") {
    renderDownloadsUI();
  }
  if (viewName === "backup") {
    if (openSystemSubtab) setSystemSubtab(openSystemSubtab);
    loadBackupSources();
    loadOsCatalog();
    pollBackupJobs();
    pollOsJobs();
  }
  if (viewName !== "library-games" && state.drawerMode) {
    closeDrawer();
  }
}

/* ==================== PENDING CHANGES QUEUE ==================== */

function pendingKey(action, systemId, filename) {
  return `${action}::${systemId}::${filename.toLowerCase()}`;
}

function prettyRomTitle(filename = "") {
  const dot = filename.lastIndexOf(".");
  const stem = dot > 0 ? filename.slice(0, dot) : filename;
  return stem
    .replace(/^\s*\d{1,6}[\s._\-]+/, "")
    .replace(/\s*[\(\[][^\)\]]*[\)\]]/g, "")
    .replace(/_/g, " ")
    .replace(/\s+/g, " ")
    .trim() || stem;
}

function buildStagedImportGame(imp) {
  const dot = (imp.filename || "").lastIndexOf(".");
  const ext = dot > 0 ? imp.filename.slice(dot).toLowerCase() : "";
  const sysObj = state.systemsData?.systems?.find((s) => s.id === imp.system_id);
  return {
    id: `staged_${imp.id}`,
    is_staged_import: true,
    import_change_id: imp.id,
    system_id: imp.system_id,
    system_name: sysObj?.name || imp.system_id,
    filename: imp.filename,
    title: imp.title || prettyRomTitle(imp.filename),
    path: "",
    relative_path: `${imp.folder || imp.system_id}/${imp.filename}`,
    system_relative_path: imp.filename,
    subfolder: "",
    size_bytes: imp.size_bytes || 0,
    extension: ext,
    has_cover: Boolean(imp.source_url),
    cover_relative_path: null,
    description: imp.description || "",
    genre: imp.genre || "",
    developer: imp.developer || "",
    release_year: "",
    favorite: Boolean(imp.favorite),
    hidden: Boolean(imp.hidden),
    issues: [],
  };
}

function getStagedImportGamesForCurrentView() {
  const imports = state.pendingChanges.filter((c) => c.action === "import_rom");
  if (!imports.length) return [];
  const searchQ = (document.getElementById("games-search-input")?.value || "").trim().toLowerCase();
  return imports
    .filter((c) => {
      if (state.selectedSystemId !== "all" && c.system_id !== state.selectedSystemId) return false;
      if (searchQ) {
        const hay = `${c.title || ""} ${c.filename || ""} ${c.system_id || ""}`.toLowerCase();
        if (!hay.includes(searchQ)) return false;
      }
      return true;
    })
    .map(buildStagedImportGame);
}

function getPendingForGame(systemId, sysRel) {
  const lower = sysRel.toLowerCase();
  return {
    del: state.pendingChanges.find((c) => c.action === "delete_rom" && c.system_id === systemId && c.filename.toLowerCase() === lower),
    cov: state.pendingChanges.find((c) => c.action === "scrape_cover" && c.system_id === systemId && c.filename.toLowerCase() === lower),
    edit: state.pendingChanges.find((c) => c.action === "edit_metadata" && c.system_id === systemId && c.filename.toLowerCase() === lower),
    imp: state.pendingChanges.find((c) => c.action === "import_rom" && c.system_id === systemId && c.filename.toLowerCase() === lower),
  };
}

function addPendingChange(changeObj, rerender = true) {
  const key = pendingKey(changeObj.action, changeObj.system_id, changeObj.filename);
  const idx = state.pendingChanges.findIndex((c) => c._key === key);
  const entry = {
    ...(idx >= 0 ? state.pendingChanges[idx] : {}),
    ...changeObj,
    id: (idx >= 0 && state.pendingChanges[idx].id) || `${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
    _key: key,
  };
  if (idx >= 0) state.pendingChanges[idx] = entry;
  else state.pendingChanges.push(entry);

  updatePendingUI();
  if (rerender) renderGames();
}

function removePendingChangeById(changeId) {
  state.pendingChanges = state.pendingChanges.filter((c) => c.id !== changeId);
  updatePendingUI();
  renderGames();
  if (!document.getElementById("changes-modal").classList.contains("hidden")) {
    renderChangesModalList();
    if (!state.pendingChanges.length) closeChangesModal();
  }
}

let _confirmResolve = null;

function askConfirm(title, message, okLabel = "Confirmar") {
  return new Promise((resolve) => {
    _confirmResolve = resolve;
    document.getElementById("confirm-modal-title").textContent = title;
    document.getElementById("confirm-modal-message").textContent = message;
    document.getElementById("btn-confirm-ok").textContent = okLabel;
    document.getElementById("confirm-modal").classList.remove("hidden");
  });
}

function closeConfirmModal(accepted) {
  document.getElementById("confirm-modal").classList.add("hidden");
  if (_confirmResolve) {
    const fn = _confirmResolve;
    _confirmResolve = null;
    fn(Boolean(accepted));
  }
}

async function discardAllPendingChanges() {
  if (!state.pendingChanges.length) return;
  const ok = await askConfirm(
    "Descartar alterações",
    `Descartar ${state.pendingChanges.length} alteração(ões) pendente(s) da fila?`,
    "Descartar"
  );
  if (!ok) return;
  state.pendingChanges = [];
  updatePendingUI();
  renderGames();
  closeChangesModal();
  showToast("Alterações pendentes descartadas.");
}

function updatePendingUI() {
  const count = state.pendingChanges.length;
  document.getElementById("btn-top-pending").classList.toggle("hidden", count === 0);
  document.getElementById("nav-pending-badge").classList.toggle("hidden", count === 0);
  document.getElementById("nav-pending-badge").textContent = String(count);
  document.getElementById("top-pending-text").textContent =
    count === 1 ? "1 alteração · Revisar e Salvar" : `${count} alterações · Revisar e Salvar`;
}

function openChangesModal() {
  if (!state.pendingChanges.length) {
    showToast("Nenhuma alteração pendente.");
    return;
  }
  renderChangesModalList();
  document.getElementById("changes-modal").classList.remove("hidden");
}

function closeChangesModal() {
  document.getElementById("changes-modal").classList.add("hidden");
}

function renderChangesModalList() {
  const container = document.getElementById("changes-modal-list");
  if (!state.pendingChanges.length) {
    container.innerHTML = `<div class="empty-inline">Nenhuma alteração pendente.</div>`;
    return;
  }

  container.innerHTML = state.pendingChanges
    .map((c) => {
      let tag = "";
      let detail = "";
      let thumb = "";

      if (c.action === "scrape_cover") {
        tag = "Capa";
        detail = `<code>${escapeHtml(c.target_path || c.filename)}</code>`;
        if (c.source_url) thumb = `<img class="change-thumb" src="${escapeHtml(c.source_url)}" alt="" />`;
      } else if (c.action === "edit_metadata") {
        tag = "Editar";
        const parts = [];
        if (c.title) parts.push(`Nome: "${c.title}"`);
        if (c.favorite !== undefined && c.favorite !== null) parts.push(c.favorite ? "Favorito" : "Sem favorito");
        if (c.hidden !== undefined && c.hidden !== null) parts.push(c.hidden ? "Oculto" : "Visível");
        if (c.genre !== undefined && c.genre !== null) parts.push(`Gênero: ${c.genre || "-"}`);
        detail = `${escapeHtml(parts.join(" · "))}`;
      } else if (c.action === "delete_rom") {
        tag = "Excluir";
        detail = `<code>${escapeHtml(c.system_id)}/${escapeHtml(c.filename)}</code>`;
      } else if (c.action === "import_rom") {
        tag = "Importar";
        const extra = [];
        if (c.title) extra.push(`"${c.title}"`);
        if (c.genre) extra.push(c.genre);
        if (c.favorite) extra.push("Favorito");
        detail = `<code>/${escapeHtml(c.folder || c.system_id)}/${escapeHtml(c.filename)}</code> (${formatBytes(c.size_bytes)})${extra.length ? ` · ${escapeHtml(extra.join(" · "))}` : ""}`;
      }

      return `
        <div class="change-row">
          <div class="change-row-left">
            ${thumb}
            <div style="min-width:0;">
              <div style="display:flex; align-items:center; gap:7px; margin-bottom:2px;">
                <span class="count-tag">${tag}</span>
                <strong style="font-size:12.5px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(c.label || c.filename)}</strong>
              </div>
              <div class="small muted" style="word-break:break-all;">${detail}</div>
            </div>
          </div>
          <button class="btn btn-ghost btn-sm" data-remove-change="${escapeHtml(c.id)}">Remover</button>
        </div>
      `;
    })
    .join("");

  container.querySelectorAll("[data-remove-change]").forEach((btn) => {
    btn.addEventListener("click", () => removePendingChangeById(btn.dataset.removeChange));
  });
}

async function applyPendingChanges() {
  if (!state.pendingChanges.length || !state.romRoot) return;
  const btn = document.getElementById("btn-changes-apply");
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Gravando...";

  const jsonChanges = state.pendingChanges.filter((c) => c.action !== "import_rom");
  const importChanges = state.pendingChanges.filter((c) => c.action === "import_rom");

  let okCount = 0;
  let failCount = 0;
  const doneIds = new Set();

  try {
    // 1. First import any staged ROM files so subsequent cover/metadata changes target the newly saved file
    for (const imp of importChanges) {
      try {
        const hasQueuedCover = jsonChanges.some(
          (c) =>
            c.action === "scrape_cover" &&
            c.system_id === imp.system_id &&
            c.filename.toLowerCase() === imp.filename.toLowerCase()
        );
        const form = new FormData();
        form.append("rom_root", state.romRoot);
        form.append("system_id", imp.system_id);
        form.append("profile_id", state.profileId || "");
        form.append("auto_scrape", !hasQueuedCover && imp.auto_scrape ? "true" : "false");
        form.append("files", imp.file);
        await api("/api/library/import", { method: "POST", body: form });
        okCount += 1;
        doneIds.add(imp.id);
      } catch (err) {
        failCount += 1;
        showToast(`Erro ao importar ${imp.filename}: ${err.message}`);
      }
    }

    // 2. Then commit metadata edits, previewed covers, and deletions
    if (jsonChanges.length) {
      const res = await api("/api/library/apply-changes", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          rom_root: state.romRoot,
          profile_id: state.profileId || null,
          expected_rom_media_token: state.romMediaToken || "",
          changes: jsonChanges.map((c) => ({
            id: c.id,
            action: c.action,
            system_id: c.system_id,
            filename: c.filename,
            source_url: c.source_url ?? null,
            matched_name: c.matched_name ?? null,
            title: c.title ?? null,
            description: c.description ?? null,
            genre: c.genre ?? null,
            developer: c.developer ?? null,
            favorite: c.favorite ?? null,
            hidden: c.hidden ?? null,
          })),
        }),
      });
      for (const r of res.results || []) {
        if (r.success) {
          okCount += 1;
          doneIds.add(r.id);
        } else {
          failCount += 1;
          showToast(`${r.filename}: ${r.message}`);
        }
      }
    }

    state.pendingChanges = state.pendingChanges.filter((c) => !doneIds.has(c.id));
    state.gamesCacheBust = Date.now();
    updatePendingUI();
    closeChangesModal();
    await loadSystems(false);

    showToast(
      failCount === 0
        ? `${okCount} alteração(ões) gravada(s) no cartão SD.`
        : `${okCount} gravada(s), ${failCount} com erro.`
    );
  } catch (err) {
    state.osFlashActive = false;
    showToast(`Erro ao gravar: ${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
}

/* ==================== WELCOME STAGE & LIVE HOT-PLUG WATCHER ==================== */

function setWelcomeStep(stepId, status, detail = "") {
  const el = document.getElementById(stepId);
  if (!el) return;
  el.classList.remove("active", "done", "waiting");
  if (status) el.classList.add(status);
  const detEl = document.getElementById(`${stepId}-detail`);
  if (detEl) detEl.textContent = detail;
}

function showWelcomeScreen(title, subtitle, waitingIdle = true) {
  state.inWelcome = true;
  const welcome = document.getElementById("welcome-screen");
  const workspace = document.getElementById("app-workspace");
  welcome.classList.remove("hidden", "leaving", "connected", "idle");
  if (waitingIdle) welcome.classList.add("idle");
  workspace.classList.add("workspace-hidden");
  document.getElementById("welcome-title").textContent = title;
  document.getElementById("welcome-sub").textContent = subtitle;
  document.getElementById("btn-welcome-retry").classList.toggle("hidden", !waitingIdle);
  setWelcomeStep("wstep-drive", waitingIdle ? "waiting" : "active", waitingIdle ? "Não encontrado" : "Escaneando...");
  setWelcomeStep("wstep-dtb", "", "");
  setWelcomeStep("wstep-library", "", "");
}

function enterWorkspaceSmoothly() {
  const welcome = document.getElementById("welcome-screen");
  const workspace = document.getElementById("app-workspace");
  if (!state.inWelcome) return;
  state.inWelcome = false;
  welcome.classList.add("connected", "leaving");
  setTimeout(() => {
    welcome.classList.add("hidden");
    welcome.classList.remove("leaving");
    workspace.classList.remove("workspace-hidden");
  }, 260);
}

async function resetDisconnectedState(reasonTitle = "Cartão SD desconectado") {
  const hadPending = state.pendingChanges.length;
  state.bootRoot = "";
  state.bootLabel = "";
  state.bootMediaToken = "";
  state.bootDigest = "";
  state.romRoot = "";
  state.romMediaToken = "";
  state.profileId = "";
  state.drives = [];
  state.diagnostic = null;
  state.linuxReport = null;
  state.systemsData = null;
  state.games = [];
  state.gamesTotalFiltered = 0;
  state.gamesTotalPages = 1;
  state.gamesPage = 1;
  state.selectedSystemId = "all";
  state.pendingChanges = [];
  state.bulkSuggestions = [];
  state.allowOfflineMode = false;

  updateEjectButtonUI();
  updatePendingUI();
  closeDrawer();
  closeChangesModal();
  closeDtbModal();
  closeContextMenu();
  closePmContextMenu();
  closeConsoleContextMenu();
  closeCreateConsoleModal();
  closeConsoleInfoModal();
  closeLinuxSystemsModal();

  document.getElementById("sb-total-games").textContent = "0";
  document.getElementById("sb-total-consoles").textContent = "0";
  document.getElementById("lib-status-left").textContent = "0 jogos";
  document.getElementById("games-grid").innerHTML = `<div class="empty-inline">Cartão SD desconectado.</div>`;
  document.getElementById("consoles-grid").innerHTML = `<div class="empty-inline">Cartão SD desconectado.</div>`;
  document.getElementById("covers-overview").innerHTML = `<div class="empty-inline">Cartão SD desconectado.</div>`;
  document.getElementById("bulk-preview-list").innerHTML = `<div class="empty-inline">Conecte o cartão SD para continuar.</div>`;
  document.getElementById("btn-rescan-library").disabled = true;
  document.getElementById("btn-open-create-console").disabled = true;
  document.getElementById("btn-consoles-read-linux").disabled = true;
  document.getElementById("btn-consoles-linux-label").textContent = "Escanear Linux";

  try {
    await api("/api/library/clear-cache", { method: "POST" });
  } catch {}

  renderHomeSummary();
  showWelcomeScreen(
    reasonTitle,
    "Insira o cartão microSD do seu R36S no leitor ou escolha uma pasta manualmente."
  );

  if (hadPending > 0) {
    showToast(`Cartão SD desconectado (${hadPending} alteração(ões) não salva(s) descartada(s)).`);
  } else {
    showToast("Cartão SD desconectado.");
  }
}

async function runConnectionSequence(isStartup = false) {
  if (state.connecting) return;
  state.connecting = true;

  try {
    if (state.inWelcome) {
      document.getElementById("welcome-screen").classList.remove("idle");
      document.getElementById("btn-welcome-retry").classList.add("hidden");
      document.getElementById("welcome-title").textContent = isStartup
        ? "Bem-vindo ao R36Studio"
        : "Detectando cartão SD...";
      document.getElementById("welcome-sub").textContent = "Verificando unidades removíveis...";
      setWelcomeStep("wstep-drive", "active", "Escaneando...");
      setWelcomeStep("wstep-dtb", "", "");
      setWelcomeStep("wstep-library", "", "");
    }

    const data = await api("/api/drives?include_fixed=false");
    state.drives = data.drives || [];

    const bootDrive = state.drives.find((d) => d.role === "boot" || d.role === "combined");
    const romDrive = state.drives.find((d) => d.role === "roms" || d.role === "combined");

    if (!bootDrive && !romDrive) {
      if (state.bootRoot || state.romRoot) {
        await resetDisconnectedState("Cartão SD desconectado");
      } else if (state.inWelcome) {
        document.getElementById("welcome-screen").classList.add("idle");
        document.getElementById("btn-welcome-retry").classList.remove("hidden");
        document.getElementById("welcome-title").textContent = "Nenhum cartão SD encontrado";
        document.getElementById("welcome-sub").textContent =
          "Insira o microSD do seu R36S no leitor (detecção automática ativa).";
        setWelcomeStep("wstep-drive", "waiting", "Não encontrado");
      }
      renderHomeSummary();
      return;
    }

    // Step 1 complete: Drive(s) detected
    const mountsDesc = [bootDrive?.mountpoint, romDrive?.mountpoint]
      .filter((v, i, a) => v && a.indexOf(v) === i)
      .join(" · ");
    if (state.inWelcome) {
      document.getElementById("welcome-title").textContent = "Cartão microSD detectado";
      document.getElementById("welcome-sub").textContent = "Preparando ambiente do seu R36S...";
      setWelcomeStep("wstep-drive", "done", mountsDesc);
      setWelcomeStep("wstep-dtb", "active", "Analisando DTB...");
    }

    // Step 2: Analyze Boot / DTB
    if (bootDrive) {
      state.bootMediaToken = bootDrive.media_token || "";
      await selectBootRoot(bootDrive.mountpoint, bootDrive.label, false);
      const hwLabel = state.diagnostic?.hardware_family === "clone_k36"
        ? "Clone K36"
        : state.diagnostic?.hardware_family === "original_r36s"
        ? "R36S Original"
        : "Analisado";
      if (state.inWelcome) setWelcomeStep("wstep-dtb", "done", hwLabel);
    } else if (state.inWelcome) {
      setWelcomeStep("wstep-dtb", "done", "Somente ROMs");
    }

    // Step 3: Index ROM Library
    if (romDrive) {
      state.romMediaToken = romDrive.media_token || "";
      if (state.inWelcome) setWelcomeStep("wstep-library", "active", "Indexando jogos...");
      await selectRomRoot(romDrive.mountpoint, romDrive.detected_profile_id || "", false);
      const total = state.systemsData ? `${state.systemsData.total_games.toLocaleString("pt-BR")} jogos` : "Pronto";
      if (state.inWelcome) setWelcomeStep("wstep-library", "done", total);
    } else if (state.inWelcome) {
      setWelcomeStep("wstep-library", "done", "Sem partição ROMs");
    }

    // Load cached Linux ext4 inspection if previously read (zero UAC)
    await loadCachedLinuxReport();

    renderHomeSummary();
    updateEjectButtonUI();

    if (state.inWelcome) {
      // Brief pause so user sees all 3 green/white checks cleanly before smooth transition
      setTimeout(() => enterWorkspaceSmoothly(), 420);
    } else {
      showToast(`Cartão SD conectado (${mountsDesc}).`);
    }
  } catch (err) {
    if (state.inWelcome) {
      document.getElementById("welcome-sub").textContent = `Erro na detecção: ${err.message}`;
    } else {
      showToast(`Erro ao escanear: ${err.message}`);
    }
  } finally {
    state.connecting = false;
  }
}

function startDriveWatcher() {
  setInterval(async () => {
    if (state.connecting || state.osFlashActive) return;
    try {
      const qs = new URLSearchParams({
        boot_root: state.bootRoot || "",
        rom_root: state.romRoot || "",
      });
      const status = await api(`/api/drives/watch?${qs.toString()}`);

      // Case 1: Active SD card was unplugged OR silently swapped on the same drive letter!
      const hadBoot = Boolean(state.bootRoot);
      const hadRom = Boolean(state.romRoot);
      const bootTokenSwapped =
        hadBoot && state.bootMediaToken && status.boot_media_token && status.boot_media_token !== state.bootMediaToken;
      const romTokenSwapped =
        hadRom && state.romMediaToken && status.rom_media_token && status.rom_media_token !== state.romMediaToken;
      if (
        (hadBoot && !status.boot_alive) ||
        (hadRom && !status.rom_alive) ||
        bootTokenSwapped ||
        romTokenSwapped
      ) {
        state.lastDriveSignature = status.signature;
        const swapDetected = bootTokenSwapped || romTokenSwapped;
        await resetDisconnectedState(swapDetected ? "Cartão SD trocado — reescaneando" : "Cartão SD desconectado");
        if (swapDetected) {
          await runConnectionSequence(false);
        }
        return;
      }

      if (hadBoot && status.boot_media_token && !state.bootMediaToken) {
        state.bootMediaToken = status.boot_media_token;
      }
      if (hadRom && status.rom_media_token && !state.romMediaToken) {
        state.romMediaToken = status.rom_media_token;
      }

      // Case 2: New removable drive appeared while waiting or offline
      if (state.lastDriveSignature === null) {
        state.lastDriveSignature = status.signature;
        return;
      }

      if (status.signature !== state.lastDriveSignature) {
        state.lastDriveSignature = status.signature;
        if (!state.bootRoot && !state.romRoot && status.mounts.length > 0) {
          await runConnectionSequence(false);
        }
      }
    } catch {
      // Ignore transient poll errors
    }
  }, 2000);
}

/* ==================== HOME (UNIFIED, CLEAN, ZERO DUPLICATION) ==================== */

function getActiveSdDriveLetter() {
  const candidate = state.romRoot || state.bootRoot || "";
  const m = candidate.match(/^([A-Za-z]:)/);
  return m ? m[1].toUpperCase() : "";
}

function updateEjectButtonUI() {
  const letter = getActiveSdDriveLetter();
  const btn = document.getElementById("btn-top-eject");
  const lbl = document.getElementById("top-eject-label");
  const menuAct = document.getElementById("menu-act-eject-sd");
  if (btn) btn.classList.toggle("hidden", !letter);
  if (lbl) lbl.textContent = letter ? `Ejetar ${letter}` : "Ejetar SD";
  if (menuAct) menuAct.disabled = !letter;
}

async function ejectSdCard() {
  const targetPath = state.romRoot || state.bootRoot || "";
  const letter = getActiveSdDriveLetter();
  if (!letter) {
    showToast("Nenhum cartão SD conectado para ejetar.");
    return;
  }
  const pendingCount = state.pendingChanges.length;
  const msg = pendingCount
    ? `Você possui ${pendingCount} alteração(ões) pendente(s) não salvas na fila. Deseja descartar e ejetar o cartão SD (${letter}) com segurança?`
    : `Ejetar o cartão SD (${letter}) com segurança para remoção?`;
  const ok = await askConfirm("Ejetar Cartão SD", msg, "Ejetar");
  if (!ok) return;

  const btn = document.getElementById("btn-top-eject");
  if (btn) btn.disabled = true;
  try {
    const res = await api("/api/drives/eject", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ drive_path: targetPath }),
    });
    if (res.ejected) {
      await resetDisconnectedState("Cartão SD ejetado com segurança");
      showToast(res.message || `Cartão SD (${letter}) ejetado com segurança.`);
    } else {
      showToast(res.message || `Não foi possível ejetar ${letter}.`);
    }
  } catch (err) {
    showToast(`Erro ao ejetar: ${err.message}`);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function scanDrives() {
  const btn = document.getElementById("btn-scan-drives");
  btn?.classList.add("spinning");
  try {
    await runConnectionSequence(false);
  } finally {
    btn?.classList.remove("spinning");
  }
}

async function selectBootRoot(path, label = "", rerenderHome = true) {
  if (!path) return;
  state.bootRoot = path;
  state.bootLabel = label;
  updateEjectButtonUI();
  try {
    state.diagnostic = await api("/api/diagnostics/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ boot_path: path, volume_label: label }),
    });
    if (rerenderHome) renderHomeSummary();
  } catch (err) {
    showToast(`Diagnóstico: ${err.message}`);
  }
}

async function loadBackupSummary() {
  try {
    state.backupSummary = await api("/api/backups/summary");
  } catch {
    state.backupSummary = null;
  }
}

function updateLinuxUiBadge() {
  const btn = document.getElementById("btn-consoles-read-linux");
  const lbl = document.getElementById("btn-consoles-linux-label");
  if (!btn || !lbl) return;
  const hasDrive = Boolean(state.romRoot || state.bootRoot);
  btn.disabled = !hasDrive;
  if (state.linuxReport && state.linuxReport.system_count > 0) {
    lbl.textContent = `Linux · ${state.linuxReport.system_count} sistemas`;
  } else {
    lbl.textContent = "Escanear Linux";
  }
}

async function loadCachedLinuxReport() {
  const drv = state.romRoot || state.bootRoot;
  if (!drv) {
    state.linuxReport = null;
    updateLinuxUiBadge();
    return;
  }
  try {
    const res = await api(`/api/diagnostics/linux-cache?drive_path=${encodeURIComponent(drv)}`);
    state.linuxReport = res.cached ? res.report : null;
  } catch {
    state.linuxReport = null;
  }
  updateLinuxUiBadge();
}

async function runLinuxPartitionRead() {
  const drv = state.romRoot || state.bootRoot;
  if (!drv) {
    showToast("Conecte um cartão SD primeiro.");
    return;
  }
  const btn = document.getElementById("btn-consoles-read-linux");
  const lbl = document.getElementById("btn-consoles-linux-label");
  if (btn) btn.disabled = true;
  if (lbl) lbl.textContent = "Escaneando...";
  showToast("Aguardando permissão de Administrador (somente leitura)...");

  try {
    const report = await api(`/api/diagnostics/read-linux-partition?drive_path=${encodeURIComponent(drv)}`, {
      method: "POST",
    });
    state.linuxReport = report;
    updateLinuxUiBadge();
    renderHomeSummary();
    renderConsolesGrid();
    const coresPart = report.cores_count ? ` · ${report.cores_count} núcleos` : "";
    showToast(`Partição Linux escaneada: ${report.os_version || "Linux"} · ${report.system_count} sistemas${coresPart}.`);
  } catch (err) {
    showToast(err.message);
    updateLinuxUiBadge();
  }
}

function renderHomeSummary() {
  const card = document.getElementById("home-device-summary");
  const romDrive = state.drives.find((d) => d.mountpoint === state.romRoot) || state.drives.find((d) => d.role === "roms");
  const diag = state.diagnostic;
  const primaryDtb = diag?.dtb_files?.[0] || null;

  let hwHeadline = "Sem cartão SD";
  let hwBadge = "Desconectado";
  let hwBadgeCls = "";

  if (diag) {
    if (diag.hardware_family === "clone_k36") {
      hwHeadline = "R36S Clone · K36";
      hwBadge = primaryDtb?.match_type === "exact_md5" ? "MD5 Verificado" : "Heurística";
      hwBadgeCls = "strong";
    } else if (diag.hardware_family === "original_r36s") {
      hwHeadline = "R36S Original";
      hwBadge = primaryDtb?.match_type === "exact_md5" ? "MD5 Verificado" : "Original";
      hwBadgeCls = "strong";
    } else if (diag.hardware_family === "incompatible_fake") {
      hwHeadline = "Modelo Incompatível";
      hwBadge = "Allwinner / GB350";
      hwBadgeCls = "warn";
    } else {
      hwHeadline = "DTB Não Cadastrado";
      hwBadge = "Desconhecido";
      hwBadgeCls = "warn";
    }
  } else if (state.romRoot || state.bootRoot) {
    hwHeadline = "R36S Conectado";
    hwBadge = "Somente ROMs";
  }

  const totalBytes = romDrive?.total_bytes || 0;
  const freeBytes = romDrive?.free_bytes || 0;
  const usedBytes = Math.max(0, totalBytes - freeBytes);
  const usedPct = totalBytes > 0 ? Math.round((usedBytes / totalBytes) * 100) : 0;

  const totalGames = state.systemsData?.total_games || 0;
  const totalScraped = state.systemsData?.total_scraped || 0;
  const activeConsoles = state.systemsData
    ? state.systemsData.systems.filter((s) => s.game_count > 0).length
    : 0;

  const lastBackup = state.backupSummary?.last_backup;
  const compatSystems = (diag?.compatibility_matrix || []).filter(
    (c) => c.status === "recommended" || c.status === "compatible"
  );

  const compatChipsHtml = compatSystems.length
    ? compatSystems
        .map(
          (c) =>
            `<button class="field-chip clickable ${c.status === "recommended" ? "strong" : ""}" data-goto-os-chip>${escapeHtml(c.name)}</button>`
        )
        .join("")
    : `<button class="field-chip clickable" data-goto-os-chip>Ver sistemas ›</button>`;

  const boardVal = primaryDtb?.detected_strings?.[0] || diag?.classification || "—";
  const driverVal = primaryDtb?.panel_drivers?.join(", ") || diag?.panel_summary || "—";

  card.innerHTML = `
    <div class="device-stage">
      <div class="device-showcase">
        <div class="device-render-wrap">
          <img class="device-render-img" src="/assets/r36s_device.png" alt="R36S" />
        </div>
        <div class="device-verdict-name">${escapeHtml(hwHeadline)}</div>
        <div class="chip-row">
          <span class="field-chip ${hwBadgeCls}">${escapeHtml(hwBadge)}</span>
          ${state.bootRoot ? `<span class="field-chip">Boot ${escapeHtml(state.bootRoot)}</span>` : ""}
          ${state.romRoot ? `<span class="field-chip">ROMs ${escapeHtml(state.romRoot)}</span>` : ""}
        </div>
        <div class="device-cta-col">
          <button id="btn-home-backup" class="btn btn-white" ${state.bootRoot ? "" : "disabled"}>Backup Boot / DTB</button>
          <div class="device-cta-row">
            <button id="btn-home-library" class="btn btn-surface" ${state.romRoot ? "" : "disabled"}>Biblioteca</button>
            <button id="btn-home-dtb" class="btn btn-surface" ${diag ? "" : "disabled"}>Detalhes DTB</button>
          </div>
        </div>
      </div>

      <div class="device-specs-card">
        <div class="spec-row">
          <span class="spec-key">Sistema Atual</span>
          <span class="spec-val">${escapeHtml(state.linuxReport?.os_version || diag?.installed_os || "—")}</span>
        </div>
        <div class="spec-row">
          <span class="spec-key">Partição Linux (ext4)</span>
          <span class="spec-val">
            ${
              state.linuxReport
                ? `<button id="btn-home-open-linux-systems" class="field-chip clickable strong">${state.linuxReport.system_count} sistemas${state.linuxReport.cores_count ? ` · ${state.linuxReport.cores_count} núcleos` : ""} ›</button>
                   ${
                     typeof state.linuxReport.ext4_free_bytes === "number"
                       ? `<span class="field-chip ${state.linuxReport.ext4_free_bytes < 150 * 1024 * 1024 ? "warn" : ""}">${formatBytes(state.linuxReport.ext4_free_bytes)} livres${state.linuxReport.ext4_total_bytes ? ` / ${formatBytes(state.linuxReport.ext4_total_bytes)}` : ""}</span>`
                       : ""
                   }
                   <button id="btn-home-read-linux" class="field-chip clickable">Reescanear</button>`
                : `<button id="btn-home-read-linux" class="field-chip clickable" ${state.romRoot || state.bootRoot ? "" : "disabled"}>
                     <svg style="width:13px;height:13px;" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
                     <span>Escanear partição Linux</span>
                   </button>`
            }
          </span>
        </div>
        <div class="spec-row">
          <span class="spec-key">Sistemas Compatíveis</span>
          <span class="spec-val">${compatChipsHtml}</span>
        </div>
        <div class="spec-row">
          <span class="spec-key">Placa / Assinatura</span>
          <span class="spec-val">${escapeHtml(boardVal)}</span>
        </div>
        <div class="spec-row">
          <span class="spec-key">Painel / Driver</span>
          <span class="spec-val"><code>${escapeHtml(driverVal)}</code></span>
        </div>
        <div class="spec-row">
          <span class="spec-key">Arquivo DTB</span>
          <span class="spec-val">
            ${
              primaryDtb
                ? `<code>${escapeHtml(primaryDtb.filename)}</code><button id="btn-home-copy-md5" class="field-chip clickable" title="${escapeHtml(primaryDtb.md5)}">Copiar MD5</button>`
                : `—`
            }
          </span>
        </div>
        <div class="spec-row">
          <span class="spec-key">Armazenamento</span>
          <span class="spec-val">
            ${
              totalBytes > 0
                ? `<div class="spec-storage-wrap">
                    <div style="display:flex; justify-content:space-between; width:100%; font-size:12.5px;">
                      <span class="${usedPct >= 90 ? "muted" : "muted"}">${formatBytes(freeBytes)} livres</span>
                      <span>${usedPct}% · ${formatBytes(totalBytes)}</span>
                    </div>
                    <div class="usage-bar"><div class="usage-bar-fill ${usedPct >= 90 ? "high" : ""}" style="width:${usedPct}%"></div></div>
                  </div>`
                : `—`
            }
          </span>
        </div>
        <div class="spec-row">
          <span class="spec-key">Biblioteca</span>
          <span class="spec-val">
            ${
              state.romRoot
                ? `<button id="btn-home-games-chip" class="field-chip clickable">${totalGames.toLocaleString("pt-BR")} jogos</button>
                   <button id="btn-home-consoles-chip" class="field-chip clickable">${activeConsoles} consoles</button>
                   <span class="field-chip">${totalScraped.toLocaleString("pt-BR")} capas</span>`
                : `<button id="btn-home-pick-roms" class="field-chip clickable">Selecionar pasta ROMs ›</button>`
            }
          </span>
        </div>
        <div class="spec-row">
          <span class="spec-key">Backup Boot / DTB</span>
          <span class="spec-val">
            ${
              lastBackup
                ? `<span class="field-chip strong">${escapeHtml(lastBackup.created_display)}</span>`
                : `<span class="field-chip warn">Pendente</span>`
            }
          </span>
        </div>
      </div>
    </div>
  `;

  document.getElementById("btn-home-backup")?.addEventListener("click", backupBootDtb);
  document.getElementById("btn-home-read-linux")?.addEventListener("click", runLinuxPartitionRead);
  document.getElementById("btn-home-open-linux-systems")?.addEventListener("click", openLinuxSystemsModal);
  document.getElementById("btn-home-library")?.addEventListener("click", () => switchView("library-consoles"));
  document.getElementById("btn-home-dtb")?.addEventListener("click", openDtbModal);
  document.getElementById("btn-home-games-chip")?.addEventListener("click", () => switchView("library-games"));
  document.getElementById("btn-home-consoles-chip")?.addEventListener("click", () => switchView("library-consoles"));
  document.getElementById("btn-home-pick-roms")?.addEventListener("click", async () => {
    const p = await pickFolder("Selecionar pasta ROMs");
    if (p) { await selectRomRoot(p); switchView("library-consoles"); }
  });
  document.getElementById("btn-home-copy-md5")?.addEventListener("click", async () => {
    if (!primaryDtb?.md5) return;
    try {
      await navigator.clipboard.writeText(primaryDtb.md5);
      showToast(`MD5 copiado: ${primaryDtb.md5}`);
    } catch {
      showToast(primaryDtb.md5);
    }
  });
  card.querySelectorAll("[data-goto-os-chip]").forEach((el) => {
    el.addEventListener("click", () => switchView("flasher"));
  });
}

async function testUploadedDtbFile(file) {
  if (!file) return;
  const resultBox = document.getElementById("dtb-tester-result");
  const clearBtn = document.getElementById("btn-dtb-test-clear");
  resultBox.classList.remove("hidden");
  resultBox.innerHTML = `<div class="small muted">Analisando ${escapeHtml(file.name)}...</div>`;

  try {
    const form = new FormData();
    form.append("file", file);
    const res = await api("/api/diagnostics/analyze-dtb-upload", { method: "POST", body: form });
    state.dtbTestResult = res;
    clearBtn.classList.remove("hidden");

    const dtb = res.dtb || {};
    const compat = (res.compatibility_matrix || []).filter(
      (c) => c.status === "recommended" || c.status === "compatible"
    );
    const compatHtml = compat.length
      ? compat
          .map(
            (c) =>
              `<button class="field-chip clickable ${c.status === "recommended" ? "strong" : ""}" data-test-goto-os>${escapeHtml(c.name)}</button>`
          )
          .join("")
      : `<span class="field-chip warn">Nenhum compatível</span>`;

    resultBox.innerHTML = `
      <div class="spec-row">
        <span class="spec-key">Arquivo</span>
        <span class="spec-val"><code>${escapeHtml(dtb.filename || file.name)}</code><span class="field-chip">${escapeHtml(labelOf("match_type", dtb.match_type))}</span></span>
      </div>
      <div class="spec-row">
        <span class="spec-key">Classificação</span>
        <span class="spec-val"><span class="field-chip ${res.hardware_family === "incompatible_fake" || res.hardware_family === "unknown" ? "warn" : "strong"}">${escapeHtml(res.classification || "Desconhecido")}</span></span>
      </div>
      <div class="spec-row">
        <span class="spec-key">Painel / Driver</span>
        <span class="spec-val"><code>${escapeHtml(dtb.panel_drivers?.join(", ") || res.panel_summary || "—")}</code></span>
      </div>
      <div class="spec-row">
        <span class="spec-key">MD5</span>
        <span class="spec-val"><code>${escapeHtml(dtb.md5 || "—")}</code></span>
      </div>
      <div class="spec-row">
        <span class="spec-key">Sistemas Compatíveis</span>
        <span class="spec-val">${compatHtml}</span>
      </div>
    `;

    resultBox.querySelectorAll("[data-test-goto-os]").forEach((btn) => {
      btn.addEventListener("click", () => switchView("flasher"));
    });
  } catch (err) {
    resultBox.innerHTML = `<div class="small muted">Erro: ${escapeHtml(err.message)}</div>`;
  }
}

/* ==================== SISTEMA / OS (COMPATÍVEIS, INCOMPATÍVEIS & GITHUB) ==================== */

async function loadOsCatalog() {
  const family = state.diagnostic?.hardware_family || "unknown";
  try {
    state.osCatalog = await api(`/api/os/catalog?hardware_family=${encodeURIComponent(family)}`);
    document.getElementById("os-compat-count").textContent = String(state.osCatalog.compatible.length);
    document.getElementById("os-incompat-count").textContent = String(state.osCatalog.incompatible.length);

    const sub = document.getElementById("os-hardware-subtitle");
    if (family === "clone_k36") {
      sub.textContent = "Placa: Clone · K36";
    } else if (family === "original_r36s") {
      sub.textContent = "Placa: R36S Original";
    } else {
      sub.textContent = "Sem placa detectada";
    }
    renderOsTab();
  } catch (err) {
    showToast(`Erro ao carregar catálogo de OS: ${err.message}`);
  }
}

function renderOsTab() {
  const listPane = document.getElementById("os-tab-list-pane");
  const ghPane = document.getElementById("os-tab-github-pane");
  const flashPane = document.getElementById("os-tab-flash-pane");
  const doctorPane = document.getElementById("os-tab-doctor-pane");

  listPane.classList.add("hidden");
  ghPane.classList.add("hidden");
  flashPane.classList.add("hidden");
  if (doctorPane) doctorPane.classList.add("hidden");

  if (state.osTab === "github") {
    ghPane.classList.remove("hidden");
    return;
  }
  if (state.osTab === "doctor") {
    if (doctorPane) doctorPane.classList.remove("hidden");
    loadSdDoctorDisks();
    return;
  }
  if (state.osTab === "flash") {
    flashPane.classList.remove("hidden");
    loadRemovableDisks();
    loadAssistedFlashers();
    pollOsJobs();
    return;
  }

  listPane.classList.remove("hidden");
  const container = document.getElementById("os-list-container");
  if (!state.osCatalog) return;

  const items = state.osTab === "incompatible" ? state.osCatalog.incompatible : state.osCatalog.compatible;
  if (!items.length) {
    container.innerHTML = `<div class="empty-inline">Nenhum sistema nesta categoria.</div>`;
    return;
  }

  container.innerHTML = items
    .map((os) => {
      const rel = os.github_repo ? state.osReleases[os.github_repo.toLowerCase()] : null;
      const isRec = os.compat_status === "recommended";
      const isIncomp = os.compat_status === "incompatible";

      let releaseHtml = "";
      if (rel) {
        const repoKey = (os.github_repo || "").toLowerCase();
        const groups = Array.isArray(rel.asset_groups) && rel.asset_groups.length
          ? rel.asset_groups
          : (rel.assets || []).map((a) => ({
              base_name: a.name,
              is_image: !!a.is_image,
              is_multipart: false,
              part_count: 1,
              total_size_bytes: a.size_bytes || 0,
              parts: [{ part_number: 1, name: a.name, size_bytes: a.size_bytes || 0, download_url: a.download_url }],
            }));

        const assetsHtml = groups.length
          ? `<div class="stack-sm" style="${groups.length > 6 ? "max-height:280px; overflow-y:auto; padding-right:4px;" : ""}">` +
            groups
              .map((g, gIdx) => {
                const firstUrl = g.parts?.[0]?.download_url || rel.release_url || "";
                const partsBadge = g.is_multipart ? ` · <strong>${g.part_count} partes</strong>` : "";
                const dlBtn = g.is_image
                  ? g.is_multipart
                    ? `<button class="btn btn-white btn-sm" data-os-bundle-repo="${escapeHtml(repoKey)}" data-os-bundle-idx="${gIdx}">Baixar no App (${g.part_count} partes)</button>`
                    : `<button class="btn btn-white btn-sm" data-os-dl-url="${escapeHtml(firstUrl)}" data-os-dl-name="${escapeHtml(g.base_name)}">Baixar no App</button>`
                  : "";
                return `
                  <div class="os-asset-row">
                    <span style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;"><code>${escapeHtml(g.base_name)}</code> · ${formatBytes(g.total_size_bytes)}${partsBadge}</span>
                    <div style="display:flex; gap:6px; flex-shrink:0;">
                      ${dlBtn}
                      ${firstUrl ? `<button class="btn btn-surface btn-sm" data-open-url="${escapeHtml(g.is_multipart ? (rel.release_url || firstUrl) : firstUrl)}">${g.is_multipart ? "Release ↗" : "Navegador ↗"}</button>` : ""}
                    </div>
                  </div>`;
              })
              .join("") +
            `</div>`
          : `<div class="small muted">Nenhum arquivo anexado na última release (clique em Ver no GitHub para links externos).</div>`;

        releaseHtml = `
          <div class="os-release-box">
            <div style="display:flex; justify-content:space-between; align-items:center;">
              <strong class="small">Última release: ${escapeHtml(rel.tag_name || rel.release_name || "Sem tag")} ${rel.published_at ? `(${escapeHtml(rel.published_at)})` : ""}</strong>
              ${rel.release_url ? `<button class="link-btn" data-open-url="${escapeHtml(rel.release_url)}">Ver no GitHub ›</button>` : ""}
            </div>
            ${assetsHtml}
          </div>`;
      }

      return `
        <div class="os-card-row">
          <div class="os-card-head">
            <div>
              <div style="display:flex; align-items:center; gap:8px;">
                <strong style="font-size:13.5px;">${escapeHtml(os.name)}</strong>
                ${isRec ? `<span class="count-tag">Recomendado</span>` : ""}
                ${os.is_custom ? `<span class="count-tag">Comunidade</span>` : ""}
              </div>
              <div class="small muted" style="margin-top:2px;">${escapeHtml(os.summary || "")}</div>
              <div class="small muted" style="margin-top:4px;">${escapeHtml(os.reason || "")}</div>
            </div>
            <div style="display:flex; gap:6px; flex-shrink:0; flex-wrap:wrap; justify-content:flex-end;">
              ${!isIncomp && os.github_repo ? `<button class="btn btn-surface btn-sm" data-fetch-rel="${escapeHtml(os.github_repo)}">${rel ? "Atualizar Release" : "Buscar Release (GitHub)"}</button>` : ""}
              ${os.homepage ? `<button class="btn btn-ghost btn-sm" data-open-url="${escapeHtml(os.homepage)}">GitHub ›</button>` : ""}
              ${os.is_custom ? `<button class="btn btn-ghost btn-sm" data-del-custom-os="${escapeHtml(os.id)}">Remover</button>` : ""}
            </div>
          </div>
          ${releaseHtml}
        </div>
      `;
    })
    .join("");

  container.querySelectorAll("[data-open-url]").forEach((btn) => {
    btn.addEventListener("click", () => openExternalUrl(btn.dataset.openUrl));
  });
  container.querySelectorAll("[data-os-dl-url]").forEach((btn) => {
    btn.addEventListener("click", () => startOsImageDownload(btn.dataset.osDlUrl, btn.dataset.osDlName));
  });
  container.querySelectorAll("[data-os-bundle-repo]").forEach((btn) => {
    btn.addEventListener("click", () =>
      startOsBundleDownload(btn.dataset.osBundleRepo, Number(btn.dataset.osBundleIdx))
    );
  });
  container.querySelectorAll("[data-fetch-rel]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const repo = btn.dataset.fetchRel;
      const old = btn.textContent;
      btn.disabled = true;
      btn.textContent = "Consultando...";
      try {
        const rel = await api(`/api/os/release?repo=${encodeURIComponent(repo)}&force_refresh=true`);
        state.osReleases[repo.toLowerCase()] = rel;
        renderOsTab();
      } catch (err) {
        showToast(err.message);
        btn.disabled = false;
        btn.textContent = old;
      }
    });
  });
  container.querySelectorAll("[data-del-custom-os]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`/api/os/custom-repo?repo_id=${encodeURIComponent(btn.dataset.delCustomOs)}`, { method: "DELETE" });
      showToast("Repositório removido.");
      await loadOsCatalog();
    });
  });
}

let _osJobsTimer = null;
const _osNotifiedJobs = {};
let _sdDoctorDisks = [];

async function loadSdDoctorDisks() {
  const container = document.getElementById("sd-doctor-disks-container");
  if (!container) return;
  container.innerHTML = `<div class="empty-inline">Escaneando discos externos USB/SD...</div>`;
  try {
    const res = await api("/api/sd-doctor/disks");
    _sdDoctorDisks = res.disks || [];
    renderSdDoctorUI();
  } catch (err) {
    container.innerHTML = `<div class="empty-inline">Erro ao listar discos: ${escapeHtml(err.message)}</div>`;
  }
}

function renderSdDoctorUI() {
  const container = document.getElementById("sd-doctor-disks-container");
  if (!container) return;
  if (!_sdDoctorDisks.length) {
    container.innerHTML = `<div class="empty-inline">Nenhum cartão SD ou unidade externa USB detectado. Conecte seu leitor de cartão SD e clique em Atualizar Discos.</div>`;
    return;
  }

  container.innerHTML = _sdDoctorDisks
    .map((d) => {
      const letters = (d.drive_letters || []).join(", ") || "nenhuma letra";
      const capAdv = d.capacity_advisory;
      const parts = d.partitions || [];

      const alertsHtml = [
        d.is_large_external_disk
          ? `<div class="sd-doc-alert warn"><strong>Disco acima de 256 GiB (${formatBytes(d.size_bytes)}):</strong> se for um cartão microSD de 512 GB/1 TB tudo bem, mas redobre a atenção para não confundir com um HD/SSD externo USB.</div>`
          : "",
        capAdv
          ? `<div class="sd-doc-alert warn"><strong>${escapeHtml(capAdv.title)}:</strong> ${escapeHtml(capAdv.message)} <span class="muted">${escapeHtml(capAdv.disclaimer)}</span></div>`
          : "",
        d.ghost_gpt_backup_detected
          ? `<div class="sd-doc-alert danger"><strong>GPT Backup Header fantasma detectado no final do disco MBR:</strong> resíduo de instalação GPT anterior. Recomenda-se rodar <code>diskpart clean</code> antes de regravar um novo sistema.</div>`
          : "",
      ]
        .filter(Boolean)
        .join("");

      const partsHtml = parts.length
        ? parts
            .map((p) => {
              const sevClass = `sev-${p.severity || "info"}`;
              const metaBits = [
                formatBytes(p.size || 0),
                p.drive_letter ? `Unidade ${p.drive_letter}` : "Sem letra",
                p.effective_label ? `Rótulo: ${p.effective_label}` : "",
                p.mbr_type != null ? `MBR 0x${Number(p.mbr_type).toString(16).toUpperCase().padStart(2, "0")}` : "",
                p.gpt_type ? `GPT ${p.gpt_type}` : "",
              ]
                .filter(Boolean)
                .join(" · ");
              return `
                <div class="sd-doc-part">
                  <div style="min-width:0; flex:1;">
                    <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
                      <strong class="small">Partição ${p.number}</strong>
                      <span class="sd-doc-badge ${sevClass}">${escapeHtml(p.badge || p.status)}</span>
                    </div>
                    <div class="small muted" style="margin-top:3px;">${escapeHtml(metaBits)}</div>
                    <div class="small" style="margin-top:4px; color:var(--text-dim);">${escapeHtml(p.explanation || "")}</div>
                  </div>
                  <div style="display:flex; gap:6px; flex-shrink:0;">
                    ${
                      p.can_unlock
                        ? `<button class="btn btn-white btn-sm" data-sd-unlock-disk="${d.disk_number}" data-sd-unlock-part="${p.number}">Destravar no Windows</button>`
                        : ""
                    }
                  </div>
                </div>
              `;
            })
            .join("")
        : `<div class="empty-inline">Disco sem partições (pronto para gravar imagem no Rufus ou Raspberry Pi Imager).</div>`;

      return `
        <div class="surface-card sd-doc-card stack-sm">
          <div class="sd-doc-head">
            <div>
              <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
                <strong>Disco ${d.disk_number} · ${escapeHtml(d.friendly_name || "Disco Externo")}</strong>
                <span class="count-tag">${escapeHtml(d.bus_type)}</span>
                <span class="count-tag">${escapeHtml(d.partition_style || "RAW")}</span>
                ${d.deep_inspected ? `<span class="count-tag">Assinaturas Verificadas</span>` : ""}
              </div>
              <div class="small muted" style="margin-top:3px;">
                Capacidade: ${formatBytes(d.size_bytes)} · Letras atuais: ${escapeHtml(letters)}
              </div>
            </div>
            <div style="display:flex; gap:6px; flex-wrap:wrap;">
              <button class="btn btn-surface btn-sm" data-sd-inspect="${d.disk_number}">
                ${d.deep_inspected ? "Reinspecionar (Somente Leitura)" : "Inspeção Profunda (UAC)"}
              </button>
              <button class="btn btn-ghost btn-sm sd-doc-danger-btn" data-sd-clean="${d.disk_number}">
                Limpar Disco (diskpart clean)
              </button>
            </div>
          </div>
          ${alertsHtml}
          <div class="stack-sm">${partsHtml}</div>
        </div>
      `;
    })
    .join("");

  container.querySelectorAll("[data-sd-inspect]").forEach((btn) => {
    btn.addEventListener("click", () => inspectSdDoctorDisk(Number(btn.dataset.sdInspect), btn));
  });
  container.querySelectorAll("[data-sd-unlock-disk]").forEach((btn) => {
    btn.addEventListener("click", () =>
      unlockSdDoctorPartition(Number(btn.dataset.sdUnlockDisk), Number(btn.dataset.sdUnlockPart), btn)
    );
  });
  container.querySelectorAll("[data-sd-clean]").forEach((btn) => {
    btn.addEventListener("click", () => cleanSdDoctorDisk(Number(btn.dataset.sdClean)));
  });
}

async function inspectSdDoctorDisk(diskNumber, btn) {
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Inspecionando...";
  try {
    const res = await api("/api/sd-doctor/inspect", {
      method: "POST",
      body: JSON.stringify({ disk_number: diskNumber }),
    });
    if (res.disk) {
      _sdDoctorDisks = _sdDoctorDisks.map((d) => (d.disk_number === diskNumber ? res.disk : d));
      renderSdDoctorUI();
      showToast(`Inspeção profunda concluída no Disco ${diskNumber}.`);
    }
  } catch (err) {
    showToast(`Inspeção cancelada/falhou: ${err.message}`);
    btn.disabled = false;
    btn.textContent = old;
  }
}

async function unlockSdDoctorPartition(diskNumber, partNumber, btn) {
  const disk = _sdDoctorDisks.find((d) => d.disk_number === diskNumber);
  const part = (disk?.partitions || []).find((p) => Number(p.number) === Number(partNumber));
  const ok = window.confirm(
    `Destravar a Partição ${partNumber} do Disco ${diskNumber} no Windows?\n\n` +
      `Esta operação corrige apenas o tipo/atributos da partição (MBR/GPT) e atribui uma letra de unidade — SEM formatar e SEM apagar dados.\n\n` +
      `O Windows solicitará confirmação de Administrador (UAC).`
  );
  if (!ok) return;
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Destravando...";
  try {
    const res = await api("/api/sd-doctor/unlock-partition", {
      method: "POST",
      body: JSON.stringify({
        disk_number: diskNumber,
        partition_number: partNumber,
        expected_model: disk?.friendly_name || "",
        expected_size_bytes: disk?.size_bytes || 0,
        expected_disk_fingerprint: disk?.disk_fingerprint || "",
        expected_part_offset: part ? Number(part.offset ?? -1) : -1,
        expected_part_size: part ? Number(part.size ?? -1) : -1,
      }),
    });
    if (res.disk) {
      _sdDoctorDisks = _sdDoctorDisks.map((d) => (d.disk_number === diskNumber ? res.disk : d));
      renderSdDoctorUI();
    }
    const letterTxt = res.drive_letter ? ` (${res.drive_letter})` : "";
    showToast(`Partição ${partNumber} destravada com sucesso${letterTxt}!`);
    await scanDrives();
  } catch (err) {
    showToast(`Erro ao destravar partição: ${err.message}`);
    btn.disabled = false;
    btn.textContent = old;
  }
}

async function cleanSdDoctorDisk(diskNumber) {
  const disk = _sdDoctorDisks.find((d) => d.disk_number === diskNumber);
  if (!disk) return;
  const letters = (disk.drive_letters || []).join(", ") || "nenhuma letra";
  const needsExtra = Boolean(disk.requires_extra_confirmation || disk.is_large_external_disk);
  const reasons = Array.isArray(disk.risk_reasons) ? disk.risk_reasons : [];
  const riskWarn = needsExtra
    ? `\n⚠️ ATENÇÃO EXTRA (ALTO RISCO):\n${reasons.length ? reasons.map((r) => `• ${r}`).join("\n") : "• Disco acima de 256 GiB ou possível HD/SSD/pendrive pessoal."}\n`
    : "";

  const confirmed = window.confirm(
    `CONFIRMAÇÃO DESTRUTIVA — LIMPAR DISCO (diskpart clean)\n\n` +
      `• Disco físico: Disco ${disk.disk_number}\n` +
      `• Modelo: ${disk.friendly_name}\n` +
      `• Capacidade: ${formatBytes(disk.size_bytes)} (${disk.size_bytes} bytes)\n` +
      `• Barramento: ${disk.bus_type} (${disk.media_type || "Unspecified"})\n` +
      `• Letras atuais: ${letters}\n` +
      `${riskWarn}\n` +
      `Isso apagará a tabela de partições (MBR + GPT primário e de backup) para preparar o cartão SD antes de gravar no Rufus ou Raspberry Pi Imager. Todos os dados deste disco serão perdidos!\n\n` +
      `Deseja continuar?`
  );
  if (!confirmed) return;

  let confirmPhrase = "";
  if (needsExtra) {
    const typed = window.prompt(
      `Confirmação reforçada obrigatória: digite LIMPAR ${disk.disk_number} para confirmar a limpeza do disco '${disk.friendly_name}':`
    );
    confirmPhrase = (typed || "").trim();
    if (confirmPhrase.toUpperCase() !== `LIMPAR ${disk.disk_number}`) {
      showToast("Limpeza cancelada na confirmação reforçada.");
      return;
    }
  }

  try {
    const res = await api("/api/sd-doctor/clean-disk", {
      method: "POST",
      body: JSON.stringify({
        disk_number: disk.disk_number,
        expected_model: disk.friendly_name || "",
        expected_size_bytes: disk.size_bytes,
        expected_disk_fingerprint: disk.disk_fingerprint || "",
        confirm_risky_disk: needsExtra,
        confirmation_phrase: confirmPhrase,
      }),
    });
    showToast(res.message || `Disco ${diskNumber} limpo com sucesso!`);
    await loadSdDoctorDisks();
    await scanDrives();
  } catch (err) {
    showToast(`Limpeza cancelada/falhou: ${err.message}`);
  }
}

async function loadRemovableDisks() {
  const sel = document.getElementById("os-flash-disk-select");
  if (!sel) return [];
  sel.innerHTML = `<option value="">Buscando cartões SD removíveis...</option>`;
  try {
    const res = await api("/api/os/removable-disks");
    const disks = res.disks || [];
    if (!disks.length) {
      sel.innerHTML = `<option value="">Nenhum cartão SD / USB removível detectado</option>`;
      return [];
    }
    sel.innerHTML = disks
      .map((d) => {
        const letters = (d.drive_letters || []).join(", ") || "sem letra";
        return `<option value="${d.disk_number}">Disco ${d.disk_number} · ${escapeHtml(d.friendly_name)} (${formatBytes(d.size_bytes)} · ${escapeHtml(letters)})</option>`;
      })
      .join("");
    return disks;
  } catch (err) {
    sel.innerHTML = `<option value="">Erro ao listar unidades removíveis</option>`;
    return [];
  }
}

async function startOsImageDownload(url, filename) {
  try {
    await api("/api/os/download-image", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, filename }),
    });
    showToast(`Baixando ${filename}...`);
    await pollOsJobs();
    ensureOsJobsPolling();
  } catch (err) {
    showToast(`Erro ao baixar imagem: ${err.message}`);
  }
}

async function startOsBundleDownload(repoKey, groupIdx) {
  const rel = state.osReleases[repoKey];
  const group = rel?.asset_groups?.[groupIdx];
  if (!group || !group.parts?.length) {
    showToast("Grupo de download não encontrado. Atualize a release e tente novamente.");
    return;
  }
  try {
    await api("/api/os/download-bundle", {
      method: "POST",
      body: JSON.stringify({
        bundle_name: group.base_name,
        parts: group.parts.map((p) => ({
          url: p.download_url,
          filename: p.name,
          size_bytes: p.size_bytes || 0,
        })),
        auto_extract: true,
        delete_parts_after_extract: true,
      }),
    });
    showToast(`Baixando ${group.base_name} (${group.part_count} partes)...`);
    await pollOsJobs();
    ensureOsJobsPolling();
  } catch (err) {
    showToast(`Erro ao baixar partes: ${err.message}`);
  }
}

let _assistedFlashers = null;

async function loadAssistedFlashers() {
  const box = document.getElementById("os-external-flashers-box");
  if (!box) return;
  try {
    _assistedFlashers = await api("/api/os/flashers");
    renderAssistedFlashersUI();
  } catch (err) {
    box.innerHTML = `<div class="empty-inline">Erro ao detectar gravadores externos: ${escapeHtml(err.message)}</div>`;
  }
}

function renderAssistedFlashersUI() {
  const box = document.getElementById("os-external-flashers-box");
  const dtbSel = document.getElementById("os-dtb-backup-select");
  if (!box || !_assistedFlashers) return;

  const r = _assistedFlashers.rufus || {};
  const rpi = _assistedFlashers.rpi_imager || {};

  box.innerHTML = `
    <div class="sd-doc-part">
      <div style="min-width:0; flex:1;">
        <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
          <strong class="small">Rufus (Recomendado no Windows)</strong>
          <span class="sd-doc-badge ${r.installed ? "sev-ok" : "sev-info"}">${r.installed ? `Detectado · ${escapeHtml(r.name)}` : "Não detectado"}</span>
        </div>
        <div class="small muted" style="margin-top:3px;">
          ${r.installed ? escapeHtml(r.path) : "Baixe o executável portátil oficial para tools/rufus/ em 1 clique ou manualmente em rufus.ie."}
        </div>
      </div>
      <div style="display:flex; gap:6px; flex-shrink:0; flex-wrap:wrap;">
        ${
          r.installed
            ? `<button class="btn btn-white btn-sm" id="btn-launch-rufus">Abrir no Rufus + Destacar Imagem</button>`
            : `<button class="btn btn-white btn-sm" id="btn-download-rufus">Baixar Rufus Portátil</button>
               <button class="btn btn-ghost btn-sm" data-open-url="${escapeHtml(r.download_url || "https://rufus.ie/")}">rufus.ie ↗</button>`
        }
      </div>
    </div>
    <div class="sd-doc-part">
      <div style="min-width:0; flex:1;">
        <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
          <strong class="small">Raspberry Pi Imager</strong>
          <span class="sd-doc-badge ${rpi.installed ? "sev-ok" : "sev-info"}">${rpi.installed ? "Instalado" : "Opcional"}</span>
        </div>
        <div class="small muted" style="margin-top:3px;">
          ${rpi.installed ? escapeHtml(rpi.path) : "Alternativa oficial recomendada pela comunidade ArkOS/dArkOS (inclui verificação pós-gravação)."}
        </div>
      </div>
      <div style="display:flex; gap:6px; flex-shrink:0; flex-wrap:wrap;">
        ${
          rpi.installed
            ? `<button class="btn btn-surface btn-sm" id="btn-launch-rpi-imager">Abrir no Raspberry Pi Imager</button>`
            : `<button class="btn btn-surface btn-sm" data-open-url="${escapeHtml(rpi.download_url || "https://www.raspberrypi.com/software/")}">Baixar Imager ↗</button>`
        }
      </div>
    </div>
  `;

  box.querySelectorAll("[data-open-url]").forEach((b) => {
    b.addEventListener("click", () => openExternalUrl(b.dataset.openUrl));
  });
  const btnLaunchRufus = document.getElementById("btn-launch-rufus");
  if (btnLaunchRufus) btnLaunchRufus.addEventListener("click", () => launchAssistedFlasher("rufus"));
  const btnDlRufus = document.getElementById("btn-download-rufus");
  if (btnDlRufus) btnDlRufus.addEventListener("click", () => downloadPortableRufus(btnDlRufus));
  const btnLaunchRpi = document.getElementById("btn-launch-rpi-imager");
  if (btnLaunchRpi) btnLaunchRpi.addEventListener("click", () => launchAssistedFlasher("rpi_imager"));

  if (dtbSel) {
    const backups = _assistedFlashers.dtb_backups || [];
    const prevVal = dtbSel.value;
    if (!backups.length) {
      dtbSel.innerHTML = `<option value="">Nenhum backup de DTB encontrado em backups/</option>`;
    } else {
      dtbSel.innerHTML = backups
        .map((b) => `<option value="${escapeHtml(b.path)}">${escapeHtml(b.name)} (${escapeHtml(b.created_display)} · ${escapeHtml((b.dtb_files || []).join(", "))})</option>`)
        .join("");
      if (prevVal && backups.some((b) => b.path === prevVal)) dtbSel.value = prevVal;
    }
  }
}

async function downloadPortableRufus(btn) {
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Baixando Rufus...";
  try {
    const res = await api("/api/os/flashers/download-rufus", { method: "POST" });
    showToast(`Rufus portátil baixado: ${res.name}`);
    await loadAssistedFlashers();
  } catch (err) {
    showToast(err.message);
    btn.disabled = false;
    btn.textContent = old;
  }
}

async function prepareAssistedFlashDtb() {
  const statusEl = document.getElementById("os-prepare-status");
  if (!state.bootRoot) {
    showToast("Nenhuma partição BOOT detectada agora. Conecte o SD ou reescaneie primeiro.");
    return;
  }
  try {
    const res = await api("/api/os/flashers/prepare", {
      method: "POST",
      body: JSON.stringify({ boot_root: state.bootRoot }),
    });
    if (statusEl) {
      statusEl.textContent = `Backup salvo (${(res.dtb_files || []).join(", ")})`;
    }
    showToast(`Backup pré-flash salvo em ${res.backup_dir}`);
    await loadAssistedFlashers();
    const dtbSel = document.getElementById("os-dtb-backup-select");
    if (dtbSel && res.backup_dir) dtbSel.value = res.backup_dir;
  } catch (err) {
    showToast(`Erro no backup de DTB: ${err.message}`);
  }
}

async function prepareAssistedFlashClean() {
  const diskVal = document.getElementById("os-flash-disk-select")?.value;
  if (!diskVal) {
    showToast("Selecione um cartão SD na Etapa 1 primeiro.");
    return;
  }
  const diskNum = Number(diskVal);
  // Ensure _sdDoctorDisks is loaded so cleanSdDoctorDisk has full metadata + >256GiB guard
  const res = await api("/api/sd-doctor/disks");
  _sdDoctorDisks = res.disks || [];
  await cleanSdDoctorDisk(diskNum);
  await loadRemovableDisks();
}

async function launchAssistedFlasher(tool) {
  const imagePath = document.getElementById("os-flash-image-input")?.value.trim() || "";
  try {
    const res = await api("/api/os/flashers/launch", {
      method: "POST",
      body: JSON.stringify({ tool, image_path: imagePath, reveal_image: true }),
    });
    showToast(res.message || "Gravador externo aberto!");
  } catch (err) {
    showToast(`Erro ao abrir gravador: ${err.message}`);
  }
}

async function injectAssistedDtb(allowMismatch = false) {
  const dtbDir = document.getElementById("os-dtb-backup-select")?.value || "";
  const fb = document.getElementById("os-dtb-inject-feedback");
  if (!dtbDir) {
    showToast("Selecione um backup de DTB primeiro.");
    return;
  }
  if (!state.bootRoot) {
    showToast("Partição BOOT não detectada. Clique em 'Reescanear SD' ou reconecte o leitor de SD.");
    return;
  }
  try {
    const res = await api("/api/os/flashers/inject-dtb", {
      method: "POST",
      body: JSON.stringify({
        dtb_backup_dir: dtbDir,
        boot_root: state.bootRoot,
        allow_mismatch: allowMismatch,
        expected_boot_media_token: state.bootMediaToken || "",
      }),
    });
    if (res.needs_confirmation && !res.injected) {
      const c = res.compatibility || {};
      const warnList = (c.warnings || []).map((w) => `<li>${escapeHtml(w)}</li>`).join("");
      if (fb) {
        fb.classList.remove("hidden");
        fb.innerHTML = `
          <div class="sd-doc-alert ${c.severity === "danger" ? "danger" : "warn"} stack-sm">
            <strong>Atenção — Injeção de DTB pausada por segurança:</strong>
            <ul style="margin:4px 0 6px 18px;">${warnList}</ul>
            <div style="display:flex; gap:8px; flex-wrap:wrap;">
              <button class="btn btn-ghost btn-sm sd-doc-danger-btn" id="btn-force-inject-dtb">Injetar Mesmo Assim</button>
              <button class="btn btn-surface btn-sm" id="btn-cancel-inject-dtb">Cancelar (Manter DTB da Nova Imagem)</button>
            </div>
          </div>
        `;
        document.getElementById("btn-force-inject-dtb")?.addEventListener("click", () => injectAssistedDtb(true));
        document.getElementById("btn-cancel-inject-dtb")?.addEventListener("click", () => fb.classList.add("hidden"));
      }
      return;
    }
    if (fb) fb.classList.add("hidden");
    showToast(`DTB injetado em ${state.bootRoot}: ${(res.injected_files || []).join(", ")}`);
  } catch (err) {
    showToast(`Erro ao injetar DTB: ${err.message}`);
  }
}

async function copyAssistedImagePath() {
  const imagePath = document.getElementById("os-flash-image-input")?.value.trim() || "";
  if (!imagePath) {
    showToast("Nenhuma imagem selecionada para copiar.");
    return;
  }
  try {
    await navigator.clipboard.writeText(imagePath);
    showToast("Caminho da imagem copiado para a área de transferência!");
  } catch {
    showToast(imagePath);
  }
}

async function startSystemSnapshotFromBackup(stayInWizard = false) {
  const disks = await loadRemovableDisks();
  if (!disks.length) {
    showToast("Nenhum cartão SD removível detectado para salvar cópia do sistema.");
    return;
  }
  const target = disks[0];
  const destDir = document.getElementById("backup-dest-input")?.value.trim() || "";
  const ok = await askConfirm(
    "Salvar Cópia do Sistema (BOOT + Linux)",
    `Salvar cópia compactada (.img.gz) das partições do sistema do Disco ${target.disk_number} (${target.friendly_name}) sem incluir os jogos? Requer confirmação de Administrador (UAC).`,
    "Salvar Cópia"
  );
  if (!ok) return;

  try {
    await api("/api/os/snapshot", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        disk_number: target.disk_number,
        destination_dir: destDir || null,
        expected_model: target.friendly_name || "",
        expected_size_bytes: target.size_bytes || 0,
        expected_disk_fingerprint: target.disk_fingerprint || "",
      }),
    });
    showToast("Confirme o UAC para iniciar a cópia do sistema.");
    await pollOsJobs();
    ensureOsJobsPolling();
  } catch (err) {
    showToast(`Erro ao iniciar cópia do sistema: ${err.message}`);
  }
}

function ensureOsJobsPolling() {
  if (_osJobsTimer) return;
  _osJobsTimer = setInterval(pollOsJobs, 600);
}

async function pollOsJobs() {
  try {
    const res = await api("/api/os/jobs");
    const jobs = res.jobs || [];
    let anyRunning = false;
    state.osFlashActive = jobs.some((j) => j.kind === "os_flash" && j.status === "running");
    for (const j of jobs) {
      if (j.status === "running") anyRunning = true;
      else if (!_osNotifiedJobs[j.id]) {
        _osNotifiedJobs[j.id] = true;
        if (j.status === "completed") {
          showToast(`${j.stage || j.name}`);
          const ws = state.wizard || loadWizardState();
          if (j.kind === "os_flash" && ws.pendingFlashJobId === j.id) {
            ws.done[2] = true;
            ws.pendingFlashJobId = null;
            ws.step = 3;
            saveWizardState(ws);
            renderWizardUI();
          } else if (j.kind === "system_snapshot" && ws.queuedGamesBackup) {
            ws.queuedGamesBackup = false;
            saveWizardState(ws);
            _startWizardGamesBackup();
          }
        } else if (j.status === "failed") showToast(`Erro: ${j.error || j.stage}`);
      }
    }
    renderOsJobsUI(jobs);
    if (!anyRunning && _osJobsTimer) {
      clearInterval(_osJobsTimer);
      _osJobsTimer = null;
    }
  } catch {}
}

function setSystemSubtab(tabKey) {
  state.backup.tab = tabKey;
  document.querySelectorAll("[data-backup-tab]").forEach((t) => t.classList.toggle("active", t.dataset.backupTab === tabKey));
  document.getElementById("backup-pane-wizard").classList.toggle("hidden", tabKey !== "wizard");
  document.getElementById("backup-pane-create").classList.toggle("hidden", tabKey !== "create");
  document.getElementById("backup-pane-restore").classList.toggle("hidden", tabKey !== "restore");
  document.getElementById("backup-pane-os").classList.toggle("hidden", tabKey !== "os");
  if (tabKey === "wizard") renderWizardUI();
  if (tabKey === "os") renderOsTab();
}

function renderOsJobsUI(jobs) {
  const wrap = document.getElementById("backup-os-jobs-wrap");
  if (!wrap) return;
  if (!jobs.length) {
    wrap.classList.add("hidden");
    wrap.innerHTML = "";
    return;
  }
  const html = jobs
    .map((j) => {
      const pct = Math.min(100, Math.max(0, j.percent || 0));
      const spd = formatSpeed(j.speed_bps);
      const eta = formatEta(j.eta_seconds);
      const detail = [
        j.bytes_done ? (j.total_bytes ? `${formatBytes(j.bytes_done)} / ${formatBytes(j.total_bytes)}` : formatBytes(j.bytes_done)) : "",
        spd,
        eta ? `${eta} restantes` : "",
      ].filter(Boolean).join(" · ");
      const canUseInFlasher = j.status === "completed" && j.output_path && (j.kind === "os_download" || j.kind === "system_snapshot");
      return `
        <div class="dl-job-card">
          <div class="dl-job-top">
            <span class="dl-job-title">${escapeHtml(j.name)}</span>
            <div style="display:flex; align-items:center; gap:6px;">
              ${canUseInFlasher ? `<button class="btn btn-white btn-sm" data-use-os-img="${escapeHtml(j.output_path)}">Usar no Gravador</button>` : ""}
              ${j.status === "running"
                ? `<span class="count-tag">${pct}%</span>${j.kind === "os_download" ? `<button class="btn btn-ghost btn-sm sd-doc-danger-btn" data-cancel-os-job="${escapeHtml(j.id)}">Cancelar</button>` : ""}`
                : j.status === "completed"
                ? `<span class="count-tag">✓ Concluído</span><button class="icon-btn" data-dismiss-os-job="${escapeHtml(j.id)}">×</button>`
                : j.status === "cancelled"
                ? `<span class="count-tag">Cancelado</span><button class="icon-btn" data-dismiss-os-job="${escapeHtml(j.id)}">×</button>`
                : `<span class="count-tag" style="color:#ff9c96;">Erro</span><button class="icon-btn" data-dismiss-os-job="${escapeHtml(j.id)}">×</button>`}
            </div>
          </div>
          <div class="usage-bar"><div class="usage-bar-fill" style="width:${pct}%"></div></div>
          <div class="small muted">${escapeHtml(j.stage || "")}${detail ? ` · ${escapeHtml(detail)}` : ""}</div>
          ${j.output_path && j.status === "completed" ? `<div class="small muted"><code>${escapeHtml(j.output_path)}</code></div>` : ""}
          ${j.warning ? `<div class="small" style="color:#fde68a;">${escapeHtml(j.warning)}</div>` : ""}
          ${j.error ? `<div class="small" style="color:#ff9c96;">${escapeHtml(j.error)}</div>` : ""}
        </div>`;
    })
    .join("");

  wrap.classList.remove("hidden");
  wrap.innerHTML = html;
  wrap.querySelectorAll("[data-use-os-img]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = btn.dataset.useOsImg;
      document.getElementById("os-flash-image-input").value = p;
      const wizIn = document.getElementById("wiz-image-input");
      if (wizIn) wizIn.value = p;
      const ws = state.wizard || loadWizardState();
      ws.imagePath = p;
      saveWizardState(ws);
      setSystemSubtab("os");
      state.osTab = "flash";
      document.querySelectorAll("[data-os-tab]").forEach((t) => t.classList.toggle("active", t.dataset.osTab === "flash"));
      renderOsTab();
    });
  });
  wrap.querySelectorAll("[data-cancel-os-job]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      btn.textContent = "Cancelando...";
      await api(`/api/os/jobs/${encodeURIComponent(btn.dataset.cancelOsJob)}/cancel`, { method: "POST" });
      await pollOsJobs();
    });
  });
  wrap.querySelectorAll("[data-dismiss-os-job]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`/api/os/jobs/${encodeURIComponent(btn.dataset.dismissOsJob)}`, { method: "DELETE" });
      await pollOsJobs();
    });
  });
}

async function addCustomGithubOs() {
  const input = document.getElementById("input-github-repo");
  const target = document.getElementById("select-github-target").value;
  const repoUrl = input.value.trim();
  if (!repoUrl) {
    showToast("Cole um link ou 'usuario/repositorio' do GitHub.");
    return;
  }
  const btn = document.getElementById("btn-github-lookup");
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Consultando GitHub...";

  try {
    const res = await api("/api/os/custom-repo", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ repo_url: repoUrl, target_hardware: [target] }),
    });
    state.osReleases[res.release.repo.toLowerCase()] = res.release;
    input.value = "";
    showToast(`Adicionado "${res.entry.name}" (${res.release.tag_name || "sem release"})!`);
    state.osTab = "compatible";
    document.querySelectorAll("[data-os-tab]").forEach((t) => t.classList.toggle("active", t.dataset.osTab === "compatible"));
    await loadOsCatalog();
  } catch (err) {
    showToast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
}

function openDtbModal() {
  const diag = state.diagnostic;
  if (!diag) {
    showToast("Nenhuma partição Boot analisada.");
    return;
  }
  const body = document.getElementById("dtb-modal-body");
  const dtbs = diag.dtb_files || [];
  const drivesHtml = state.drives
    .map(
      (d) => `
    <div class="clean-row">
      <span><strong>${escapeHtml(d.mountpoint)}</strong> ${d.label ? `(${escapeHtml(d.label)})` : ""} · ${escapeHtml(d.fstype)}</span>
      <span class="small muted">${escapeHtml(labelOf("role", d.role))} · ${formatBytes(d.free_bytes)} livres</span>
    </div>`
    )
    .join("");

  const dtbsHtml = dtbs.length
    ? dtbs
        .map(
          (f, idx) => `
      <div class="change-row">
        <div style="min-width:0;">
          <div style="display:flex; align-items:center; gap:8px; margin-bottom:4px;">
            <strong>${escapeHtml(f.filename)}</strong>
            <span class="count-tag">${escapeHtml(labelOf("match_type", f.match_type))}</span>
          </div>
          <div class="small muted">MD5: <code>${escapeHtml(f.md5)}</code></div>
          <div class="small muted" style="margin-top:2px;">SHA-256: <code>${escapeHtml(f.sha256.slice(0, 32))}...</code></div>
          ${f.panel_drivers?.length ? `<div class="small muted" style="margin-top:2px;">Driver: <code>${escapeHtml(f.panel_drivers.join(", "))}</code></div>` : ""}
        </div>
        <button class="btn btn-surface btn-sm" data-copy-pr="${idx}">Copiar JSON PR</button>
      </div>`
        )
        .join("")
    : `<div class="empty-inline">Nenhum arquivo .dtb encontrado.</div>`;

  body.innerHTML = `
    <div>
      <div class="small muted" style="margin-bottom:6px; font-weight:600;">Arquivos DTB detectados</div>
      <div class="stack-sm">${dtbsHtml}</div>
    </div>
    ${drivesHtml ? `<div style="margin-top:10px;"><div class="small muted" style="margin-bottom:4px; font-weight:600;">Partições montadas</div><div class="clean-list">${drivesHtml}</div></div>` : ""}
  `;

  body.querySelectorAll("[data-copy-pr]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const snippet = JSON.stringify(dtbs[Number(btn.dataset.copyPr)].pr_snippet, null, 2);
      try {
        await navigator.clipboard.writeText(snippet);
        showToast("JSON do DTB copiado para envio de Pull Request.");
      } catch {
        showToast("Veja o JSON no console.");
      }
    });
  });

  document.getElementById("dtb-modal").classList.remove("hidden");
}

function openLinuxSystemsModal() {
  if (!state.linuxReport?.systems?.length) {
    showToast("Escaneie a partição Linux primeiro.");
    return;
  }
  const rep = state.linuxReport;
  document.getElementById("linux-systems-title").textContent =
    `${rep.os_version || "Linux"} · ${rep.system_count} sistemas`;
  document.getElementById("linux-systems-sub").textContent =
    `${rep.es_systems_path || "/etc/emulationstation/es_systems.cfg"}${rep.cores_count ? ` · ${rep.cores_count} núcleos RetroArch` : ""}`;
  document.getElementById("linux-systems-search").value = "";
  document.getElementById("btn-linux-systems-clear").classList.add("hidden");
  renderLinuxSystemsList("");
  document.getElementById("linux-systems-modal").classList.remove("hidden");
}

function closeLinuxSystemsModal() {
  const m = document.getElementById("linux-systems-modal");
  if (m) m.classList.add("hidden");
}

function renderLinuxSystemsList(query = "") {
  const listEl = document.getElementById("linux-systems-list");
  const countEl = document.getElementById("linux-systems-filtered-count");
  const all = state.linuxReport?.systems || [];
  const existingFolders = new Set(
    (state.systemsData?.systems || []).filter((s) => s.exists).map((s) => (s.folder || "").toLowerCase())
  );

  const q = foldSearchText(query);
  const filtered = q
    ? all.filter(
        (s) =>
          foldSearchText(s.fullname || "").includes(q) ||
          foldSearchText(s.folder || "").includes(q) ||
          foldSearchText(s.name || "").includes(q)
      )
    : all;

  countEl.textContent = `${filtered.length} de ${all.length}`;
  if (!filtered.length) {
    listEl.innerHTML = `<div class="empty-inline">Nenhum sistema encontrado.</div>`;
    return;
  }

  listEl.innerHTML = filtered
    .map((s) => {
      const onSd = existingFolders.has((s.folder || "").toLowerCase());
      const extsTxt = (s.extensions || []).slice(0, 6).join(" ");
      return `
        <div class="change-row">
          <div class="change-row-left">
            <img class="change-thumb" src="${consoleIcon(s.folder)}" alt="" onerror="this.src='/assets/consoles/default.png?v=3'" />
            <div style="min-width:0;">
              <div style="display:flex; align-items:center; gap:8px;">
                <strong style="font-size:13px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(s.fullname || s.name)}</strong>
                <code>/${escapeHtml(s.folder)}</code>
              </div>
              <div class="small muted" style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(extsTxt || "Sem extensões listadas")}</div>
            </div>
          </div>
          ${
            onSd
              ? `<span class="field-chip strong">No SD</span>`
              : `<button class="btn btn-surface btn-sm" data-linux-create-folder="${escapeHtml(s.folder)}" ${state.romRoot ? "" : "disabled"}>Criar pasta</button>`
          }
        </div>
      `;
    })
    .join("");

  listEl.querySelectorAll("[data-linux-create-folder]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const folder = btn.dataset.linuxCreateFolder;
      if (!state.romRoot || !folder) return;
      btn.disabled = true;
      btn.textContent = "Criando...";
      try {
        await api("/api/library/create-console", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ rom_root: state.romRoot, custom_folder: folder, profile_id: state.profileId || null }),
        });
        showToast(`Pasta /${folder} criada no cartão SD.`);
        await loadSystems(true);
        renderLinuxSystemsList(document.getElementById("linux-systems-search").value.trim());
      } catch (err) {
        showToast(`Erro: ${err.message}`);
        btn.disabled = false;
        btn.textContent = "Criar pasta";
      }
    });
  });
}

function closeDtbModal() {
  document.getElementById("dtb-modal").classList.add("hidden");
}

async function backupBootDtb() {
  if (!state.bootRoot) {
    showToast("Nenhuma partição Boot selecionada.");
    return;
  }
  try {
    const res = await api("/api/diagnostics/backup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ boot_path: state.bootRoot }),
    });
    await loadBackupSummary();
    renderHomeSummary();
    showToast(`Backup salvo (${res.file_count} arquivos) em ${res.backup_path}`);
  } catch (err) {
    showToast(`Backup falhou: ${err.message}`);
  }
}

/* ==================== LIBRARY, CONSOLES 3D, COVERS & BULK ==================== */

let searchTimer = null;

async function selectRomRoot(path, profileId = "", rerenderHome = true) {
  if (!path) return;
  state.romRoot = path;
  state.profileId = profileId || "";
  updateEjectButtonUI();
  state.selectedSystemId = "all";
  state.gamesPage = 1;
  await loadSystems(false, rerenderHome);
}

async function loadSystems(forceRefresh = false, rerenderHome = true) {
  if (!state.romRoot) return;
  const spinBtns = [document.getElementById("btn-rescan-library"), document.getElementById("btn-games-refresh")];
  if (forceRefresh) spinBtns.forEach((b) => b?.classList.add("spinning"));
  try {
    const qs = new URLSearchParams({
      rom_root: state.romRoot,
      force_refresh: forceRefresh ? "true" : "false",
    });
    if (state.profileId) qs.set("profile_id", state.profileId);

    const data = await api(`/api/library/systems?${qs.toString()}`);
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

function populateSystemSelects() {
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

function openConsoleGames(sysId) {
  state.selectedSystemId = sysId;
  state.gamesPage = 1;
  document.getElementById("select-system-filter").value = sysId;
  switchView("library-games");
  loadGamesPage(1);
}

function populateConsoleManufacturers() {
  if (!state.systemsData) return;
  const sel = document.getElementById("select-console-mfr");
  const cur = state.consoleMfr;
  const onDisk = state.systemsData.systems.filter((s) => s.exists);
  const mfrs = Array.from(
    new Set(onDisk.map((s) => s.manufacturer || "Outros"))
  ).sort((a, b) => a.localeCompare(b, "pt-BR"));
  sel.innerHTML =
    `<option value="">Fabricante</option>` +
    mfrs.map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`).join("");
  sel.value = mfrs.includes(cur) ? cur : "";
}

function applyConsoleZoom(pxVal) {
  const w = Math.max(165, Math.min(460, Number(pxVal) || 250));
  const ratio = (w - 165) / (460 - 165); // 0.0 -> 1.0
  const ico = Math.round(58 + ratio * 48); // 58px -> 106px
  const padTop = Math.round(ico * 0.72 + 4);
  document.documentElement.style.setProperty("--console-w", `${w}px`);
  document.documentElement.style.setProperty("--console-ico", `${ico}px`);
  document.documentElement.style.setProperty("--console-pad-top", `${padTop}px`);
}

function renderConsolesGrid() {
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

  // Sort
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
  document.getElementById("consoles-status-right").textContent =
    `${onDisk.length} detectadas no cartão`;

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

async function promptCreateConsoleFolder(sys) {
  if (!state.romRoot || !sys) return;
  const ok = await askConfirm(
    `Ativar ${sys.name}`,
    `Criar a pasta /${sys.folder} no cartão SD para adicionar jogos de ${sys.name}?`,
    "Criar pasta"
  );
  if (!ok) return;
  try {
    await api("/api/library/create-console", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rom_root: state.romRoot, system_id: sys.id, profile_id: state.profileId || null }),
    });
    showToast(`Pasta /${sys.folder} criada no cartão SD.`);
    await loadSystems(true);
    openConsoleGames(sys.id);
  } catch (err) {
    showToast(`Erro ao criar pasta: ${err.message}`);
  }
}

function openConsoleContextMenu(x, y, sys) {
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

function closeConsoleContextMenu() {
  const menu = document.getElementById("console-context-menu");
  if (menu) menu.classList.add("hidden");
  state.contextConsole = null;
}

async function handleConsoleContextAction(action) {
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

function openConsoleInfoModal(sys) {
  if (!sys) return;
  const linuxMap = new Map(
    (state.linuxReport?.systems || []).map((x) => [x.folder.toLowerCase(), x])
  );
  const linuxMatch = linuxMap.get((sys.folder || "").toLowerCase());
  const exts = linuxMatch?.extensions?.length ? linuxMatch.extensions : sys.extensions || [];
  const extsHtml = exts.length
    ? exts.map((e) => `<code>${escapeHtml(e)}</code>`).join(" ")
    : `<span class="muted">—</span>`;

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

function closeConsoleInfoModal() {
  const m = document.getElementById("console-info-modal");
  if (m) m.classList.add("hidden");
}

function renderCreateConsolePreview() {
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
  const linuxMap = new Map(
    (state.linuxReport?.systems || []).map((x) => [x.folder.toLowerCase(), x])
  );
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

function openCreateConsoleModal() {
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

function closeCreateConsoleModal() {
  const m = document.getElementById("create-console-modal");
  if (m) m.classList.add("hidden");
}

async function submitCreateConsoleFolder() {
  if (!state.romRoot) return;
  const systemId = document.getElementById("create-console-select").value;
  if (!systemId) {
    showToast("Escolha um console da lista.");
    return;
  }
  try {
    const res = await api("/api/library/create-console", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        rom_root: state.romRoot,
        system_id: systemId,
        profile_id: state.profileId || null,
      }),
    });
    closeCreateConsoleModal();
    showToast(`Pasta /${res.folder} criada no cartão SD.`);
    await loadSystems(true);
    if (res.system_id) openConsoleGames(res.system_id);
  } catch (err) {
    showToast(`Erro: ${err.message}`);
  }
}

function renderCoversTool() {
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

async function previewBatchCoversForSystem(systemId, buttonEl) {
  if (!state.romRoot) return;
  const old = buttonEl.textContent;
  buttonEl.disabled = true;
  buttonEl.textContent = "Buscando...";
  try {
    const artType = document.getElementById("covers-art-type").value || "Named_Boxarts";
    const res = await api("/api/scraper/preview-system", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        rom_root: state.romRoot,
        system_id: systemId,
        profile_id: state.profileId,
        only_missing: true,
        art_type: artType,
      }),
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

async function loadGamesPage(page = 1) {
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
    const res = await api(`/api/library/games?${qs.toString()}`);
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

function renderGamesPagination() {
  const pager = document.getElementById("games-pagination");
  pager.classList.toggle("hidden", state.gamesTotalPages <= 1);
  document.getElementById("games-page-info").textContent = `${state.gamesPage} / ${state.gamesTotalPages}`;
  document.getElementById("btn-games-prev").disabled = state.gamesPage <= 1;
  document.getElementById("btn-games-next").disabled = state.gamesPage >= state.gamesTotalPages;
}

function renderGames() {
  const grid = document.getElementById("games-grid");
  grid.classList.toggle("list-mode", state.viewMode === "list");
  grid.classList.toggle("hide-titles", !state.showTitles);

  // Merge staged (not yet saved) ROM imports at the top of page 1 so user can edit cover/metadata immediately
  const stagedGames = state.gamesPage === 1 ? getStagedImportGamesForCurrentView() : [];
  const displayedGames = [...stagedGames, ...state.games];

  if (!displayedGames.length) {
    grid.innerHTML = `<div class="empty-inline">Nenhum jogo encontrado.</div>`;
    return;
  }

  const isAll = state.selectedSystemId === "all";
  const bust = state.gamesCacheBust ? `&v=${state.gamesCacheBust}` : "";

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
            ? `/api/media?rom_root=${encodeURIComponent(state.romRoot)}&rel_path=${encodeURIComponent(g.cover_relative_path)}&profile_id=${encodeURIComponent(state.profileId)}${bust}`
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
          ? `/api/media?rom_root=${encodeURIComponent(state.romRoot)}&rel_path=${encodeURIComponent(g.cover_relative_path)}&profile_id=${encodeURIComponent(state.profileId)}${bust}`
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

        const leftTag = isFav ? `<span class="corner-tag">★</span>` : isHidden ? `<span class="corner-tag">Oculto</span>` : `<span></span>`;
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

function openDrawer(mode, title) {
  state.drawerMode = mode;
  document.getElementById("drawer-title").textContent = title;
  document.getElementById("right-drawer").classList.remove("hidden");
}

function closeDrawer() {
  state.drawerMode = null;
  state.activeGame = null;
  document.getElementById("right-drawer").classList.add("hidden");
}

function renderFiltersDrawer() {
  openDrawer("filters", "Filtros");
  const body = document.getElementById("drawer-content");
  const genreOpts = `<option value="">Todos</option>` + state.availableGenres.map((g) => `<option value="${escapeHtml(g)}">${escapeHtml(g)}</option>`).join("");
  const subOpts = `<option value="">Todas</option>` + state.availableSubfolders.map((s) => `<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`).join("");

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

  gSel.addEventListener("change", () => { state.filterGenre = gSel.value; loadGamesPage(1); });
  sSel.addEventListener("change", () => { state.filterSubfolder = sSel.value; loadGamesPage(1); });
  document.getElementById("btn-drw-clear-filters").addEventListener("click", () => {
    state.filterGenre = "";
    state.filterSubfolder = "";
    state.quickFilter = "all";
    document.getElementById("select-quick-filter").value = "all";
    loadGamesPage(1);
  });
}

function openGamePropertiesDrawer(game) {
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

  const bust = state.gamesCacheBust ? `&v=${state.gamesCacheBust}` : "";
  const coverUrl =
    cov?.source_url ||
    (game.cover_relative_path
      ? `/api/media?rom_root=${encodeURIComponent(state.romRoot)}&rel_path=${encodeURIComponent(game.cover_relative_path)}&profile_id=${encodeURIComponent(state.profileId)}${bust}`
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
      // Remove staged import + any staged cover/metadata tied to it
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

function openContextMenu(x, y, game) {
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

function closeContextMenu() {
  document.getElementById("context-menu").classList.add("hidden");
  state.contextGame = null;
}

async function handleContextAction(action) {
  const game = state.contextGame;
  closeContextMenu();
  if (!game) return;
  const sysRel = game.system_relative_path || game.filename;
  const { del, edit } = getPendingForGame(game.system_id, sysRel);

  if (action === "properties") openGamePropertiesDrawer(game);
  else if (action === "scrape") await previewCoverForGame(game);
  else if (action === "favorite") {
    const nextFav = !(edit?.favorite ?? game.favorite);
    addPendingChange({ action: "edit_metadata", system_id: game.system_id, filename: sysRel, label: game.title, favorite: nextFav });
    showToast(nextFav ? "Adicionado aos favoritos na fila." : "Favorito removido na fila.");
  } else if (action === "hidden") {
    const nextHid = !(edit?.hidden ?? game.hidden);
    addPendingChange({ action: "edit_metadata", system_id: game.system_id, filename: sysRel, label: game.title, hidden: nextHid });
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

async function previewCoverForGame(game) {
  const sysRel = game.system_relative_path || game.filename;
  showToast(`Buscando capa...`);
  try {
    const res = await api("/api/scraper/preview-game", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        rom_root: state.romRoot,
        system_id: game.system_id,
        filename: sysRel,
        profile_id: state.profileId,
        art_type: state.config?.scraper_art_type || "Named_Boxarts",
      }),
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

async function revealPath(path) {
  try {
    await api("/api/library/reveal-in-explorer", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    });
  } catch (err) {
    showToast(`Explorer: ${err.message}`);
  }
}

function queueRomImports(fileList) {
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

async function generateBulkRenamePreview() {
  if (!state.romRoot) {
    showToast("Selecione a pasta de ROMs primeiro.");
    return;
  }
  const container = document.getElementById("bulk-preview-list");
  container.innerHTML = `<div class="empty-inline">Analisando nomes...</div>`;

  try {
    const res = await api("/api/library/bulk-rename-preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        rom_root: state.romRoot,
        system_id: document.getElementById("bulk-system-select").value || "all",
        profile_id: state.profileId || null,
        strip_numbers: document.getElementById("bulk-strip-numbers").checked,
        fix_separators: document.getElementById("bulk-fix-sep").checked,
        strip_tags: document.getElementById("bulk-strip-tags").checked,
        limit: 150,
      }),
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

function queueSelectedBulkRenames() {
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

/* ==================== PORTMASTER & STAGED DOWNLOADS ==================== */

let pmSearchTimer = null;

async function loadPortMasterCatalog(forceRefresh = false) {
  const grid = document.getElementById("pm-grid");
  const refreshBtn = document.getElementById("btn-pm-refresh");
  if (forceRefresh) refreshBtn?.classList.add("spinning");
  if (!state.pm.loaded) {
    grid.innerHTML = `<div class="empty-inline">Carregando catálogo PortMaster...</div>`;
  }

  const isInstalledTab = state.pm.tab === "installed";
  const hideInstalled = !isInstalledTab && !!document.getElementById("pm-hide-installed")?.checked;

  const qs = new URLSearchParams({
    search: document.getElementById("pm-search").value.trim(),
    genre: document.getElementById("pm-genre").value,
    sort: document.getElementById("pm-sort").value,
    type_filter: document.getElementById("pm-type-filter").value || "all",
    r36s_only: "true",
    installed_only: isInstalledTab ? "true" : "false",
    hide_installed: hideInstalled ? "true" : "false",
    page: String(state.pm.page),
    page_size: "24",
    force_refresh: forceRefresh ? "true" : "false",
  });
  if (state.romRoot) qs.set("rom_root", state.romRoot);
  if (state.profileId) qs.set("profile_id", state.profileId);

  try {
    const data = await api(`/api/portmaster/catalog?${qs.toString()}`);
    state.pm.loaded = true;
    state.pm.items = data.items || [];
    state.pm.page = data.page || 1;
    state.pm.totalPages = data.total_pages || 1;

    if (!state.pm.genresPopulated && data.genres?.length) {
      document.getElementById("pm-genre").innerHTML =
        `<option value="">Todos os gêneros</option>` +
        data.genres.map((g) => `<option value="${escapeHtml(g)}">${escapeHtml(g)}</option>`).join("");
      state.pm.genresPopulated = true;
    }

    document.getElementById("pm-explore-count").textContent = (data.total_explore ?? data.total_catalog ?? 0).toLocaleString("pt-BR");
    document.getElementById("pm-installed-count").textContent = String(data.total_installed || 0);
    document.getElementById("pm-stats").textContent = `${data.total_filtered.toLocaleString("pt-BR")} resultado(s)`;
    document.getElementById("pm-count-pill").textContent =
      state.pm.totalPages > 1 ? `Página ${state.pm.page} de ${state.pm.totalPages}` : "";
    renderPortMasterGrid();
    renderPortMasterPagination();
    loadPortMasterEnvStatus();
  } catch (err) {
    grid.innerHTML = `<div class="empty-inline">Erro ao carregar: ${escapeHtml(err.message)}</div>`;
  } finally {
    refreshBtn?.classList.remove("spinning");
  }
}

async function loadPortMasterEnvStatus() {
  const banner = document.getElementById("pm-env-banner");
  if (!banner) return;
  if (!state.romRoot || state.pm.envBannerDismissed) {
    banner.classList.add("hidden");
    return;
  }
  try {
    const qs = new URLSearchParams({ rom_root: state.romRoot });
    if (state.profileId) qs.set("profile_id", state.profileId);
    const env = await api(`/api/portmaster/env-status?${qs.toString()}`);
    state.pm.envStatus = env;
    const linuxOutdated = state.linuxReport && state.linuxReport.portmaster_modern === false;
    const showWarn = Boolean(env.outdated_detected || linuxOutdated);
    if (!showWarn) {
      banner.classList.add("hidden");
      return;
    }

    const logsHint = env.affected_logs?.length
      ? `Detectado em log.txt de: ${env.affected_logs.slice(0, 4).join(", ")}.`
      : "Detectado na partição Linux do cartão SD.";
    const detail = env.installer_present
      ? `Ports modernos podem fechar sozinhos no R36S. O atualizador (${env.installer_name || "Atualizar_PortMaster.sh"}) já está em /ports — execute-o 1 vez no menu Ports do R36S para atualizar offline.`
      : `Ports modernos podem fechar sozinhos porque o PortMaster do portátil está antigo. Baixe o PortMaster.zip + Atualizar_PortMaster.sh (24 MB, 100% offline, sem usar /tmp) e execute 1 vez no menu Ports do R36S.`;

    banner.innerHTML = `
      <div class="pm-env-banner-text">
        <strong>PortMaster desatualizado no R36S · ${escapeHtml(logsHint)}</strong>
        <span>${escapeHtml(detail)}</span>
      </div>
      <div style="display:flex; gap:8px; align-items:center; flex-shrink:0;">
        <button id="btn-pm-download-updater" class="btn btn-white btn-sm">${env.installer_present ? "Baixar versão mais recente" : "Baixar Atualizador Offline"}</button>
        <button id="btn-pm-dismiss-banner" class="btn btn-ghost btn-sm">Dispensar</button>
      </div>
    `;
    banner.classList.remove("hidden");
    document.getElementById("btn-pm-download-updater")?.addEventListener("click", startPortMasterOfflineUpdater);
    document.getElementById("btn-pm-dismiss-banner")?.addEventListener("click", () => {
      state.pm.envBannerDismissed = true;
      banner.classList.add("hidden");
    });
  } catch {
    banner.classList.add("hidden");
  }
}

async function startPortMasterOfflineUpdater() {
  if (!state.romRoot) {
    showToast("Conecte o cartão SD primeiro.");
    return;
  }
  try {
    await api("/api/portmaster/install-updater", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rom_root: state.romRoot, profile_id: state.profileId || null }),
    });
    showToast("Baixando PortMaster.zip (24 MB) — acompanhe em Downloads.");
    await pollDownloadJobs();
    ensureDownloadsPolling();
  } catch (err) {
    showToast(`Erro ao baixar atualizador: ${err.message}`);
  }
}

function renderPortMasterGrid() {
  const grid = document.getElementById("pm-grid");
  grid.classList.toggle("list-mode", state.pm.viewMode === "list");

  if (!state.pm.items.length) {
    grid.innerHTML = `<div class="empty-inline">${state.pm.tab === "installed" ? "Nenhum port instalado no cartão SD." : "Nenhum port encontrado."}</div>`;
    return;
  }

  if (state.pm.viewMode === "list") {
    grid.innerHTML = state.pm.items
      .map((p, idx) => {
        const thumb = p.screenshot_url || p.cover_url || "";
        const typeLabel = p.installed && p.needs_data_files
          ? "Faltam arquivos"
          : p.rtr
          ? "Pronto para jogar"
          : "Requer arquivos";
        const prefix = p.installed ? (p.needs_data_files ? "⚠ " : "✓ ") : "";
        return `
          <div class="pm-row ${p.installed ? "is-installed" : ""}" data-pm-idx="${idx}">
            ${thumb ? `<img class="pm-row-thumb" src="${escapeHtml(thumb)}" alt="" loading="lazy" onerror="this.style.visibility='hidden'" />` : `<div class="pm-row-thumb"></div>`}
            <div style="min-width:0;">
              <div class="game-title">${prefix}${escapeHtml(p.title)}</div>
              <div class="small muted" style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(p.description || "")}</div>
            </div>
            <span class="small muted" style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml((p.genres || []).slice(0, 2).join(" · "))}</span>
            <span class="count-tag" style="justify-self:start;">${typeLabel}</span>
            <span class="small muted num" style="text-align:right;">${formatBytes(p.size_bytes)}</span>
          </div>
        `;
      })
      .join("");
  } else {
    grid.innerHTML = state.pm.items
      .map((p, idx) => {
        const thumb = p.screenshot_url || p.cover_url || "";
        const typeTag = p.rtr
          ? `<span class="corner-tag">Pronto para jogar</span>`
          : `<span class="corner-tag needs-files-tag">Requer arquivos</span>`;
        const instTag = p.installed
          ? p.needs_data_files
            ? `<span class="corner-tag missing-files-tag">Faltam arquivos</span>`
            : `<span class="corner-tag installed-tag">✓ Instalado</span>`
          : "";

        return `
          <div class="pm-card ${p.installed ? "is-installed" : ""}" data-pm-idx="${idx}">
            <div class="pm-thumb">
              ${thumb ? `<img src="${escapeHtml(thumb)}" alt="" loading="lazy" onerror="this.remove()" />` : `<span class="small muted">${escapeHtml(p.title)}</span>`}
              <div class="cover-corner">
                ${typeTag}
                ${instTag}
              </div>
            </div>
            <div class="pm-body">
              <div class="pm-title">${escapeHtml(p.title)}</div>
              <div class="pm-desc">${escapeHtml(p.description || "")}</div>
              <div class="small muted" style="margin-top:auto; display:flex; justify-content:space-between; gap:8px;">
                <span style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml((p.genres || []).slice(0, 2).join(" · "))}</span>
                <span class="num">${formatBytes(p.size_bytes)}</span>
              </div>
            </div>
          </div>
        `;
      })
      .join("");
  }

  grid.querySelectorAll("[data-pm-idx]").forEach((card) => {
    const port = state.pm.items[Number(card.dataset.pmIdx)];
    card.addEventListener("click", () => openPortModal(port));
    card.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      openPmContextMenu(e.clientX, e.clientY, port);
    });
  });
}

function openPmContextMenu(x, y, port) {
  closeContextMenu();
  state.pm.contextPort = port;
  const menu = document.getElementById("pm-context-menu");
  document.getElementById("pm-ctx-install").classList.toggle("hidden", !!port.installed);
  document.getElementById("pm-ctx-folder").classList.toggle("hidden", !port.installed || !port.installed_path);
  document.getElementById("pm-ctx-edit-library").classList.toggle("hidden", !port.installed);
  document.getElementById("pm-ctx-uninstall").classList.toggle("hidden", !port.installed);
  document.getElementById("pm-ctx-danger-sep").classList.toggle("hidden", !port.installed);

  menu.classList.remove("hidden");
  const rect = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(8, Math.min(x, window.innerWidth - rect.width - 10))}px`;
  menu.style.top = `${Math.max(8, Math.min(y, window.innerHeight - rect.height - 10))}px`;
}

function closePmContextMenu() {
  const menu = document.getElementById("pm-context-menu");
  if (menu) menu.classList.add("hidden");
  state.pm.contextPort = null;
}

async function uninstallPortWithConfirm(port, isLeftoverOnly = false) {
  if (!port || !state.romRoot) return false;
  const title = isLeftoverOnly ? "Limpar Resíduos do Port" : "Desinstalar Port";
  const body = isLeftoverOnly
    ? `Remover a pasta residual de "${port.title}" que ficou no cartão SD?`
    : !port.rtr
    ? `Remover "${port.title}" do cartão SD? A pasta do port e quaisquer arquivos originais copiados dentro dela também serão apagados.`
    : `Remover "${port.title}" e seus arquivos do cartão SD?`;
  const confirmLabel = isLeftoverOnly ? "Limpar resíduos" : "Desinstalar";

  const ok = await askConfirm(title, body, confirmLabel);
  if (!ok) return false;
  try {
    const qs = new URLSearchParams({ slug: port.slug, rom_root: state.romRoot });
    if (state.profileId) qs.set("profile_id", state.profileId);
    await api(`/api/portmaster/uninstall?${qs.toString()}`, { method: "DELETE" });
    showToast(isLeftoverOnly ? `Resíduos de "${port.title}" removidos.` : `"${port.title}" removido.`);
    closePortModal();
    await loadPortMasterCatalog(false);
    await loadSystems(false);
    return true;
  } catch (err) {
    showToast(`Falha: ${err.message}`);
    return false;
  }
}

async function openPortInLibrary(port) {
  if (!port || !state.romRoot) return;
  closePortModal();
  state.selectedSystemId = "ports";
  state.quickFilter = "all";
  state.filterGenre = "";
  state.filterSubfolder = "";
  document.getElementById("select-system-filter").value = "ports";
  document.getElementById("select-quick-filter").value = "all";
  document.getElementById("games-search-input").value = "";
  document.getElementById("btn-clear-search").classList.add("hidden");
  switchView("library-games");
  await loadGamesPage(1);

  const shNames = (port.items || []).filter((i) => i.toLowerCase().endsWith(".sh")).map((i) => i.toLowerCase());
  const normTitle = (port.title || "").toLowerCase();
  const normSlug = (port.slug || "").toLowerCase();

  let match = state.games.find(
    (g) =>
      shNames.includes((g.filename || "").toLowerCase()) ||
      (g.title || "").toLowerCase() === normTitle ||
      (g.filename || "").toLowerCase().includes(normSlug)
  );
  if (!match) {
    document.getElementById("games-search-input").value = port.title || port.slug;
    document.getElementById("btn-clear-search").classList.remove("hidden");
    await loadGamesPage(1);
    match = state.games[0];
  }
  if (match) {
    openGamePropertiesDrawer(match);
  }
}

async function openGameInPortMaster(game) {
  if (!game) return;
  state.pm.tab = "installed";
  document.querySelectorAll("[data-pm-tab]").forEach((t) => t.classList.toggle("active", t.dataset.pmTab === "installed"));
  document.getElementById("pm-hide-installed-wrap").classList.add("hidden");
  document.getElementById("pm-search").value = "";
  document.getElementById("btn-pm-clear-search").classList.add("hidden");
  switchView("portmaster");
  await loadPortMasterCatalog(false);

  const fnameLower = (game.filename || "").toLowerCase();
  const titleLower = (game.title || "").toLowerCase();
  const found = state.pm.items.find(
    (p) =>
      (p.items || []).some((i) => i.toLowerCase() === fnameLower) ||
      (p.title || "").toLowerCase() === titleLower
  );
  if (found) {
    openPortModal(found);
    return;
  }
  // Fallback: switch to Explore and search by title
  state.pm.tab = "explore";
  document.querySelectorAll("[data-pm-tab]").forEach((t) => t.classList.toggle("active", t.dataset.pmTab === "explore"));
  document.getElementById("pm-hide-installed-wrap").classList.remove("hidden");
  document.getElementById("pm-search").value = game.title || "";
  document.getElementById("btn-pm-clear-search").classList.remove("hidden");
  await loadPortMasterCatalog(false);
}

async function handlePmContextAction(action) {
  const port = state.pm.contextPort;
  closePmContextMenu();
  if (!port) return;
  const pmPageUrl = `https://portmaster.games/detail.html?name=${encodeURIComponent(port.slug)}`;

  if (action === "details") {
    openPortModal(port);
  } else if (action === "install") {
    if (!state.romRoot) { showToast("Selecione a pasta de ROMs primeiro."); return; }
    await startPortInstallJob(port);
  } else if (action === "folder" && port.installed_path) {
    await revealPath(port.installed_path);
  } else if (action === "edit-library") {
    await openPortInLibrary(port);
  } else if (action === "site") {
    await openExternalUrl(pmPageUrl);
  } else if (action === "copy-link") {
    try {
      await navigator.clipboard.writeText(pmPageUrl);
      showToast("Link do PortMaster copiado.");
    } catch {
      showToast(pmPageUrl);
    }
  } else if (action === "uninstall") {
    await uninstallPortWithConfirm(port);
  }
}

function renderPortMasterPagination() {
  const bar = document.getElementById("pm-pagination");
  bar.classList.toggle("hidden", state.pm.totalPages <= 1);
  document.getElementById("pm-page-info").textContent = `${state.pm.page} / ${state.pm.totalPages}`;
  document.getElementById("btn-pm-prev").disabled = state.pm.page <= 1;
  document.getElementById("btn-pm-next").disabled = state.pm.page >= state.pm.totalPages;
}

function openPortModal(port, justInstalled = false) {
  if (!port) return;
  state.pm.activePort = port;
  const pmPageUrl = `https://portmaster.games/detail.html?name=${encodeURIComponent(port.slug)}`;
  const activeJob = state.downloadJobs.find((j) => j.slug === port.slug && j.status === "running");

  const shLaunchers = (port.items || []).filter((i) => i.toLowerCase().endsWith(".sh"));

  document.getElementById("pm-modal-title").textContent = port.title;
  document.getElementById("pm-modal-badges").innerHTML = `
    <span class="field-chip ${port.rtr ? "" : "warn"}">${port.rtr ? "Pronto para jogar" : "Requer arquivos"}</span>
    ${
      port.installed
        ? port.needs_data_files
          ? `<span class="field-chip warn">Faltam arquivos do jogo</span>`
          : `<span class="field-chip strong">✓ Instalado</span>`
        : ""
    }
    ${!port.installed && port.has_leftover_files ? `<span class="field-chip warn">Pasta residual no SD</span>` : ""}
    ${port.r36s_compatible ? `<span class="field-chip">Compatível R36S</span>` : `<span class="field-chip warn">Não verificado R36S</span>`}
  `;

  const hero = port.screenshot_url || port.cover_url || "";
  const targetSub = port.data_target_subpath || port.slug;
  const guideBox =
    !port.rtr && (port.installed || justInstalled)
      ? `
      <div class="pm-guide-box">
        <strong class="small">${port.needs_data_files ? "Guia para concluir a instalação" : "Status da instalação"}</strong>
        <div class="pm-guide-step done">
          <span class="pm-guide-dot">✓</span>
          <span>1. Port base extraído no cartão SD</span>
        </div>
        <div class="pm-guide-step ${port.needs_data_files ? "pending" : "done"}">
          <span class="pm-guide-dot">${port.needs_data_files ? "2" : "✓"}</span>
          <span>${
            port.needs_data_files
              ? `2. Copie os arquivos do jogo original para <code>ports/${escapeHtml(targetSub)}</code> abaixo`
              : `2. Arquivos do jogo original encontrados em <code>ports/${escapeHtml(targetSub)}</code>`
          }</span>
        </div>
        <div class="pm-guide-step ${port.needs_data_files ? "" : "done"}">
          <span class="pm-guide-dot">${port.needs_data_files ? "3" : "✓"}</span>
          <span>3. Ejete o cartão com segurança e abra o jogo em <strong>Ports</strong> no R36S</span>
        </div>
      </div>`
      : "";

  const logAlertBox = port.log_issue
    ? `
      <div class="pm-log-alert">
        <strong>Diagnóstico do último log.txt no R36S:</strong>
        <span>${escapeHtml(port.log_issue)}</span>
      </div>`
    : "";

  const glibcAlertBox = port.glibc_warning
    ? `
      <div id="pm-glibc-alert" class="pm-log-alert">
        <strong>Incompatibilidade de GLIBC detectada:</strong>
        <span>${escapeHtml(port.glibc_warning)}</span>
      </div>`
    : `<div id="pm-glibc-alert" class="pm-log-alert hidden"></div>`;

  const runtimesActionBox =
    (port.runtimes || []).length > 0 && state.romRoot
      ? `
      <div class="pm-guide-box">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
          <strong class="small">Runtime obrigatório (para R36S offline)</strong>
          <span class="small muted">Execute <code>Instalar_Runtimes_PortMaster</code> 1 vez no R36S após baixar</span>
        </div>
        <div style="display:flex; gap:8px; flex-wrap:wrap;">
          ${port.runtimes
            .map(
              (rt) =>
                `<button class="btn btn-surface btn-sm" data-download-runtime="${escapeHtml(rt)}">↓ Baixar ${escapeHtml(rt)}</button>`
            )
            .join("")}
        </div>
      </div>`
      : "";

  const launchersInfo =
    shLaunchers.length > 1
      ? `<div class="small muted"><strong>Lançadores criados (${shLaunchers.length}):</strong> ${shLaunchers.map((s) => `<code>${escapeHtml(s)}</code>`).join(" ")}</div>`
      : "";

  const uploadBox = !port.rtr
    ? `
      <div id="pm-upload-box" class="pm-upload-box">
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap;">
          <strong class="small">Arquivos do jogo original</strong>
          <code>ports/${escapeHtml(targetSub)}</code>
        </div>
        <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
          <input type="text" id="pm-upload-subpath" class="dt-input grow" value="${escapeHtml(targetSub)}" />
          <button id="btn-pm-upload-files" class="btn btn-surface btn-sm" ${!state.romRoot || !port.installed ? "disabled" : ""}>Enviar arquivos</button>
          <button id="btn-pm-upload-folder" class="btn btn-surface btn-sm" ${!state.romRoot || !port.installed ? "disabled" : ""}>Enviar pasta</button>
          <input type="file" id="pm-data-file-input" multiple hidden />
          <input type="file" id="pm-data-folder-input" webkitdirectory directory multiple hidden />
        </div>
        <div id="pm-upload-progress" class="pm-upload-progress hidden">
          <div class="pm-upload-progress-row">
            <span id="pm-upload-status-text">Enviando arquivos...</span>
            <span id="pm-upload-pct" class="num">0%</span>
          </div>
          <div class="usage-bar"><div id="pm-upload-bar-fill" class="usage-bar-fill" style="width:0%"></div></div>
        </div>
      </div>`
    : "";

  const updated = port.date_updated || port.date_added || "—";
  const genresTxt = (port.genres || []).join(", ") || "—";
  const portersTxt = (port.porters || []).join(", ") || "—";
  const runtimesTxt = (port.runtimes || []).join(", ");

  document.getElementById("pm-modal-body").innerHTML = `
    ${hero ? `<img class="pm-modal-hero" src="${escapeHtml(hero)}" alt="" />` : ""}
    ${logAlertBox}
    ${glibcAlertBox}
    ${guideBox}
    ${runtimesActionBox}
    <div class="pm-meta-grid">
      <div class="pm-meta-cell"><span class="pm-meta-key">Tamanho</span><span class="pm-meta-val">${formatBytes(port.size_bytes)}</span></div>
      <div class="pm-meta-cell"><span class="pm-meta-key">Atualizado</span><span class="pm-meta-val">${escapeHtml(updated)}</span></div>
      <div class="pm-meta-cell"><span class="pm-meta-key">Gênero</span><span class="pm-meta-val">${escapeHtml(genresTxt)}</span></div>
      <div class="pm-meta-cell"><span class="pm-meta-key">Autor</span><span class="pm-meta-val">${escapeHtml(portersTxt)}</span></div>
      ${runtimesTxt ? `<div class="pm-meta-cell"><span class="pm-meta-key">Runtime</span><span class="pm-meta-val">${escapeHtml(runtimesTxt)}</span></div>` : ""}
    </div>
    ${port.description ? `<p class="small muted">${escapeHtml(port.description)}</p>` : ""}
    ${port.instructions ? `<div class="pm-instructions">${escapeHtml(port.instructions)}</div>` : ""}
    ${launchersInfo}
    ${uploadBox}
    <div id="pm-log-viewer-wrap" class="hidden"></div>
    <div class="pm-modal-actions">
      <div style="display:flex; gap:8px; flex-wrap:wrap;">
        <button id="btn-pm-modal-site" class="btn btn-surface">Abrir no PortMaster ↗</button>
        ${port.installed && port.installed_path ? `<button id="btn-pm-modal-folder" class="btn btn-surface">Abrir pasta</button>` : ""}
        ${port.installed ? `<button id="btn-pm-modal-edit-lib" class="btn btn-surface">Editar na Biblioteca</button>` : ""}
        ${port.installed && state.romRoot ? `<button id="btn-pm-modal-log" class="btn btn-surface">Ver log.txt</button>` : ""}
      </div>
      <div style="display:flex; gap:8px;">
        ${
          !port.installed && port.has_leftover_files
            ? `<button id="btn-pm-modal-clean-leftover" class="btn btn-danger">Limpar resíduos</button>`
            : ""
        }
        ${
          port.installed
            ? `<button id="btn-pm-modal-uninstall" class="btn btn-danger">Desinstalar</button>`
            : `<button id="btn-pm-modal-install" class="btn btn-white" ${activeJob ? "disabled" : ""}>${activeJob ? "Instalando..." : "Baixar e Instalar"}</button>`
        }
      </div>
    </div>
  `;

  document.getElementById("btn-pm-modal-site")?.addEventListener("click", () => openExternalUrl(pmPageUrl));
  document.getElementById("btn-pm-modal-folder")?.addEventListener("click", () => revealPath(port.installed_path));
  document.getElementById("btn-pm-modal-edit-lib")?.addEventListener("click", () => openPortInLibrary(port));
  document.querySelectorAll("[data-download-runtime]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const rt = btn.dataset.downloadRuntime;
      if (!rt || !state.romRoot) return;
      try {
        await api("/api/portmaster/download-runtime", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ runtime_name: rt, rom_root: state.romRoot, profile_id: state.profileId || null }),
        });
        showToast(`Baixando runtime ${rt} — acompanhe em Downloads.`);
        await pollDownloadJobs();
        ensureDownloadsPolling();
      } catch (err) {
        showToast(`Erro ao baixar runtime: ${err.message}`);
      }
    });
  });
  if (port.installed && !port.glibc_warning && state.romRoot) {
    const qs = new URLSearchParams({ rom_root: state.romRoot });
    if (state.profileId) qs.set("profile_id", state.profileId);
    api(`/api/portmaster/port/${encodeURIComponent(port.slug)}?${qs.toString()}`)
      .then((fresh) => {
        if (fresh?.glibc_warning && state.pm.activePort?.slug === port.slug) {
          const el = document.getElementById("pm-glibc-alert");
          if (el) {
            el.innerHTML = `<strong>Incompatibilidade de GLIBC detectada:</strong><span>${escapeHtml(fresh.glibc_warning)}</span>`;
            el.classList.remove("hidden");
          }
        }
      })
      .catch(() => {});
  }
  document.getElementById("btn-pm-modal-log")?.addEventListener("click", async () => {
    const wrap = document.getElementById("pm-log-viewer-wrap");
    if (!wrap) return;
    if (!wrap.classList.contains("hidden")) {
      wrap.classList.add("hidden");
      return;
    }
    try {
      const qs = new URLSearchParams({ slug: port.slug, rom_root: state.romRoot });
      if (state.profileId) qs.set("profile_id", state.profileId);
      const data = await api(`/api/portmaster/log?${qs.toString()}`);
      wrap.innerHTML = data.exists
        ? `<pre class="pm-log-pre">${escapeHtml(data.content || "(vazio)")}</pre>`
        : `<div class="small muted">Nenhum arquivo log.txt gerado ainda (execute o port 1 vez no R36S).</div>`;
      wrap.classList.remove("hidden");
    } catch (err) {
      showToast(`Erro ao ler log.txt: ${err.message}`);
    }
  });

  const instBtn = document.getElementById("btn-pm-modal-install");
  if (instBtn) {
    instBtn.addEventListener("click", async () => {
      if (!state.romRoot) { showToast("Selecione a pasta de ROMs primeiro."); return; }
      await startPortInstallJob(port);
      closePortModal();
    });
  }

  document.getElementById("btn-pm-modal-clean-leftover")?.addEventListener("click", () => {
    uninstallPortWithConfirm(port, true);
  });

  const uninstBtn = document.getElementById("btn-pm-modal-uninstall");
  if (uninstBtn) {
    uninstBtn.addEventListener("click", () => uninstallPortWithConfirm(port, false));
  }

  async function collectDroppedFiles(dataTransfer) {
    const items = Array.from(dataTransfer?.items || []);
    const entries = items
      .map((item) => (typeof item.webkitGetAsEntry === "function" ? item.webkitGetAsEntry() : null))
      .filter(Boolean);
    if (!entries.length) {
      const plain = Array.from(dataTransfer?.files || []).map((file) => ({ file, relPath: file.name }));
      return { files: plain, isFolderDrop: false };
    }

    const out = [];
    let hasDirectory = false;

    async function walkEntry(entry, prefix) {
      if (entry.isFile) {
        const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
        out.push({ file, relPath: prefix ? `${prefix}/${entry.name}` : entry.name });
      } else if (entry.isDirectory) {
        hasDirectory = true;
        const reader = entry.createReader();
        const dirPath = prefix ? `${prefix}/${entry.name}` : entry.name;
        while (true) {
          const batch = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
          if (!batch.length) break;
          for (const child of batch) {
            await walkEntry(child, dirPath);
          }
        }
      }
    }

    for (const entry of entries) {
      await walkEntry(entry, "");
    }
    return { files: out, isFolderDrop: hasDirectory && entries.length === 1 && entries[0].isDirectory };
  }

  async function uploadPortPayload(fileEntries, stripRootDir = false) {
    if (!fileEntries?.length || !state.romRoot || !port.installed) return;
    const upBtnEl = document.getElementById("btn-pm-upload-files");
    const upFolderEl = document.getElementById("btn-pm-upload-folder");
    const progWrap = document.getElementById("pm-upload-progress");
    const progText = document.getElementById("pm-upload-status-text");
    const progPct = document.getElementById("pm-upload-pct");
    const progFill = document.getElementById("pm-upload-bar-fill");

    const form = new FormData();
    form.append("slug", port.slug);
    form.append("rom_root", state.romRoot);
    if (state.profileId) form.append("profile_id", state.profileId);
    const sub = document.getElementById("pm-upload-subpath")?.value.trim();
    if (sub) form.append("subpath_override", sub);
    if (stripRootDir) form.append("strip_root_dir", "true");
    for (const item of fileEntries) {
      const f = item.file || item;
      const relName = item.relPath || f.webkitRelativePath || f.name;
      form.append("files", f, relName);
    }

    if (upBtnEl) upBtnEl.disabled = true;
    if (upFolderEl) upFolderEl.disabled = true;
    if (progWrap) progWrap.classList.remove("hidden");
    if (progText) progText.textContent = `Copiando ${fileEntries.length} arquivo(s)...`;
    if (progPct) progPct.textContent = "0%";
    if (progFill) progFill.style.width = "0%";

    try {
      const res = await new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", "/api/portmaster/upload-data");
        xhr.upload.onprogress = (ev) => {
          if (ev.lengthComputable && ev.total > 0) {
            const pct = Math.min(99, Math.round((ev.loaded / ev.total) * 100));
            if (progPct) progPct.textContent = `${pct}%`;
            if (progFill) progFill.style.width = `${pct}%`;
            if (progText) progText.textContent = `Copiando ${formatBytes(ev.loaded)} / ${formatBytes(ev.total)}`;
          }
        };
        xhr.onload = () => {
          let data = {};
          try { data = JSON.parse(xhr.responseText || "{}"); } catch {}
          if (xhr.status >= 200 && xhr.status < 300) resolve(data);
          else reject(new Error(data.detail || `HTTP ${xhr.status}`));
        };
        xhr.onerror = () => reject(new Error("Falha de rede durante o envio."));
        xhr.send(form);
      });
      if (progPct) progPct.textContent = "100%";
      if (progFill) progFill.style.width = "100%";
      showToast(`${res.saved_count} arquivo(s) copiado(s) para ${res.destination}.`);
      // Refresh port status live so "Faltam arquivos" flips to "✓ Instalado"
      try {
        const qs = new URLSearchParams({ rom_root: state.romRoot });
        if (state.profileId) qs.set("profile_id", state.profileId);
        const fresh = await api(`/api/portmaster/port/${encodeURIComponent(port.slug)}?${qs.toString()}`);
        openPortModal(fresh, false);
        loadPortMasterCatalog(false);
      } catch {}
    } catch (err) {
      showToast(`Erro: ${err.message}`);
    } finally {
      if (upBtnEl) upBtnEl.disabled = false;
      if (upFolderEl) upFolderEl.disabled = false;
      if (progWrap) setTimeout(() => progWrap.classList.add("hidden"), 900);
    }
  }

  const upBtn = document.getElementById("btn-pm-upload-files");
  const upInput = document.getElementById("pm-data-file-input");
  const upFolderBtn = document.getElementById("btn-pm-upload-folder");
  const upFolderInput = document.getElementById("pm-data-folder-input");
  const upBox = document.getElementById("pm-upload-box");
  if (upBtn && upInput) {
    upBtn.addEventListener("click", () => upInput.click());
    upInput.addEventListener("change", async (e) => {
      const files = Array.from(e.target.files || []).map((file) => ({ file, relPath: file.name }));
      await uploadPortPayload(files, false);
      upInput.value = "";
    });
  }
  if (upFolderBtn && upFolderInput) {
    upFolderBtn.addEventListener("click", () => upFolderInput.click());
    upFolderInput.addEventListener("change", async (e) => {
      const files = Array.from(e.target.files || []).map((file) => ({
        file,
        relPath: file.webkitRelativePath || file.name,
      }));
      await uploadPortPayload(files, true);
      upFolderInput.value = "";
    });
  }
  if (upBox) {
    upBox.addEventListener("dragover", (e) => { e.preventDefault(); upBox.classList.add("dragover"); });
    upBox.addEventListener("dragleave", () => upBox.classList.remove("dragover"));
    upBox.addEventListener("drop", async (e) => {
      e.preventDefault();
      upBox.classList.remove("dragover");
      const { files, isFolderDrop } = await collectDroppedFiles(e.dataTransfer);
      await uploadPortPayload(files, isFolderDrop);
    });
  }

  document.getElementById("pm-modal").classList.remove("hidden");
}

function closePortModal() {
  document.getElementById("pm-modal").classList.add("hidden");
}

async function startPortInstallJob(port) {
  try {
    await api("/api/portmaster/install-async", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ slug: port.slug, rom_root: state.romRoot, profile_id: state.profileId || null }),
    });
    showToast(`Baixando "${port.title}" — acompanhe em Downloads.`);
    await pollDownloadJobs();
    ensureDownloadsPolling();
  } catch (err) {
    showToast(`Falha ao iniciar download: ${err.message}`);
  }
}

function ensureDownloadsPolling() {
  if (state.downloadsPollTimer) return;
  state.downloadsPollTimer = setInterval(pollDownloadJobs, 450);
}

async function pollDownloadJobs() {
  try {
    const res = await api("/api/portmaster/jobs");
    state.downloadJobs = res.jobs || [];

    let anyRunning = false;
    let newlyCompleted = false;
    let newlyCompletedNeedsFilesSlug = "";
    let updaterCompleted = false;

    for (const j of state.downloadJobs) {
      if (j.status === "running") {
        anyRunning = true;
      } else if (!state.notifiedJobs[j.id]) {
        state.notifiedJobs[j.id] = true;
        if (j.status === "completed") {
          newlyCompleted = true;
          if (j.slug === "__portmaster_updater__") {
            updaterCompleted = true;
            showToast("Atualizar_PortMaster.sh + PortMaster.zip prontos em /ports — execute 1 vez no R36S.");
          } else if (String(j.slug || "").startsWith("__runtime__")) {
            showToast(`${j.title} salvo — execute Instalar_Runtimes_PortMaster 1 vez no R36S.`);
          } else if (!j.rtr) {
            newlyCompletedNeedsFilesSlug = j.slug;
            showToast(`Base de "${j.title}" instalada — copie os arquivos originais para concluir.`);
          } else {
            showToast(`"${j.title}" instalado no cartão SD.`);
          }
        } else if (j.status === "failed") {
          showToast(`Erro em "${j.title}": ${j.error}`);
        }
      }
    }

    renderDownloadsUI();

    if (newlyCompleted) {
      await loadPortMasterCatalog(false);
      await loadSystems(false);
      if (updaterCompleted) await loadPortMasterEnvStatus();
      if (newlyCompletedNeedsFilesSlug && state.romRoot) {
        try {
          const qs = new URLSearchParams({ rom_root: state.romRoot });
          if (state.profileId) qs.set("profile_id", state.profileId);
          const fresh = await api(`/api/portmaster/port/${encodeURIComponent(newlyCompletedNeedsFilesSlug)}?${qs.toString()}`);
          openPortModal(fresh, true);
        } catch {}
      }
    }

    if (!anyRunning && state.downloadsPollTimer) {
      clearInterval(state.downloadsPollTimer);
      state.downloadsPollTimer = null;
    }
  } catch {
    // Ignore transient poll error
  }
}

function formatEta(seconds) {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) return "";
  const s = Math.max(1, Math.round(seconds));
  if (s < 60) return `~${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return rem ? `~${m}m ${rem}s` : `~${m}m`;
}

function formatSpeed(bps) {
  if (!bps || bps < 1024) return "";
  return `${formatBytes(bps)}/s`;
}

function computeJobOverallPercent(j) {
  if (!j) return 0;
  if (j.status === "completed") return 100;
  if (j.job_type === "tool" || j.slug === "__portmaster_updater__") {
    if (j.stage === "lookup") return 3;
    if (j.stage === "download") return 4 + Math.round((j.percent || 0) * 0.92);
    if (j.stage === "finalize") return 98;
    return 4;
  }
  if (j.stage === "download") return Math.round((j.percent || 0) * 0.5);
  if (j.stage === "verify") return 54;
  if (j.stage === "extract") return 55 + Math.round((j.percent || 0) * 0.39);
  if (j.stage === "register") return 96;
  return 4;
}

function renderJobCardsHtml(jobs) {
  const PORT_ORDER = ["download", "verify", "extract", "register"];
  const PORT_LABELS = {
    download: "Baixando pacote",
    verify: "Verificando MD5",
    extract: "Extraindo no cartão SD",
    register: "Capa e gamelist.xml",
  };
  const TOOL_ORDER = ["lookup", "download", "finalize"];
  const TOOL_LABELS = {
    lookup: "Consultando release oficial",
    download: "Baixando para o cartão SD",
    finalize: "Finalizando arquivo no cartão",
  };

  return jobs
    .map((j) => {
      const isTool = j.job_type === "tool" || j.slug === "__portmaster_updater__";
      const ORDER = isTool ? TOOL_ORDER : PORT_ORDER;
      const LABELS = isTool ? TOOL_LABELS : PORT_LABELS;
      const curIdx = j.stage === "done" ? 99 : ORDER.indexOf(j.stage);
      const speedTxt = formatSpeed(j.speed_bps);
      const etaTxt = formatEta(j.eta_seconds);

      const stagesHtml = ORDER.map((key, idx) => {
        let cls = "";
        let detail = "";
        if (j.status === "failed" && idx === curIdx) {
          cls = "failed";
          detail = "Erro";
        } else if (idx < curIdx || j.status === "completed") {
          cls = "done";
          if (key === "download" && j.bytes_total) detail = formatBytes(j.bytes_total);
          if (key === "extract" && j.total_files) {
            detail = j.extract_total_bytes
              ? `${j.total_files} arq. · ${formatBytes(j.extract_total_bytes)}`
              : `${j.total_files} arq.`;
          }
        } else if (idx === curIdx && j.status === "running") {
          cls = "active";
          if (key === "download") {
            const base = j.bytes_total
              ? `${formatBytes(j.bytes_downloaded)} / ${formatBytes(j.bytes_total)}`
              : formatBytes(j.bytes_downloaded);
            detail = [base, speedTxt, etaTxt ? `${etaTxt} restantes` : ""].filter(Boolean).join(" · ");
          } else if (key === "extract") {
            const bytesPart = j.extract_total_bytes
              ? `${formatBytes(j.extracted_bytes || 0)} / ${formatBytes(j.extract_total_bytes)}`
              : j.total_files
              ? `${j.extracted_files} / ${j.total_files} arq.`
              : "";
            detail = [bytesPart, speedTxt, etaTxt ? `${etaTxt} restantes` : ""].filter(Boolean).join(" · ");
          }
        }
        return `
          <div class="dl-stage-row ${cls}">
            <span class="wstep-indicator"></span>
            <span>${LABELS[key]}</span>
            <span class="dl-stage-detail">${escapeHtml(detail)}</span>
          </div>`;
      }).join("");

      const barPct = computeJobOverallPercent(j);

      return `
        <div class="dl-job-card">
          <div class="dl-job-top">
            <span class="dl-job-title">${escapeHtml(j.title)}</span>
            <div style="display:flex; align-items:center; gap:6px; flex-shrink:0;">
              ${
                j.status === "running"
                  ? `<span class="count-tag">${barPct}%${etaTxt ? ` · ${etaTxt}` : ""}</span>`
                  : j.status === "completed"
                  ? `<span class="count-tag">✓ Concluído</span><button class="icon-btn" data-dismiss-job="${escapeHtml(j.id)}" title="Remover">×</button>`
                  : `<span class="count-tag" style="color:#ff9c96;">Erro</span><button class="icon-btn" data-dismiss-job="${escapeHtml(j.id)}" title="Remover">×</button>`
              }
            </div>
          </div>
          <div class="usage-bar"><div class="usage-bar-fill" style="width:${barPct}%"></div></div>
          <div class="dl-stages">${stagesHtml}</div>
          ${j.error ? `<div class="small" style="color:#ff9c96;">${escapeHtml(j.error)}</div>` : ""}
        </div>`;
    })
    .join("");
}

function wireDismissJobButtons(container) {
  if (!container) return;
  container.querySelectorAll("[data-dismiss-job]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`/api/portmaster/jobs/${encodeURIComponent(btn.dataset.dismissJob)}`, { method: "DELETE" });
      await pollDownloadJobs();
    });
  });
}

function renderDownloadsUI() {
  const jobs = state.downloadJobs || [];
  const running = jobs.filter((j) => j.status === "running");

  // Update bottom-left Sidebar Downloads dock (Hydra/Steam style)
  const sbBadge = document.getElementById("nav-downloads-badge");
  const sbLive = document.getElementById("sb-dl-live");
  const sbStatus = document.getElementById("sb-dl-status");
  const sbFill = document.getElementById("sb-dl-bar-fill");

  if (sbBadge) {
    sbBadge.classList.toggle("hidden", jobs.length === 0);
    sbBadge.textContent = running.length
      ? `${computeJobOverallPercent(running[0])}%`
      : String(jobs.length);
  }
  if (sbLive) {
    const active = running[0];
    sbLive.classList.toggle("hidden", !active);
    if (active) {
      const pct = computeJobOverallPercent(active);
      const eta = formatEta(active.eta_seconds);
      if (sbStatus) sbStatus.textContent = eta ? `${active.title} · ${eta}` : active.title;
      if (sbFill) sbFill.style.width = `${pct}%`;
    }
  }

  // Update dedicated Downloads page
  const pageCount = document.getElementById("downloads-view-count");
  const pageList = document.getElementById("downloads-view-list");
  if (pageCount) pageCount.textContent = `${jobs.length} ${jobs.length === 1 ? "item" : "itens"}`;
  if (pageList) {
    pageList.innerHTML = jobs.length
      ? renderJobCardsHtml(jobs)
      : `<div class="empty-inline">Nenhum download ou instalação recente.</div>`;
    wireDismissJobButtons(pageList);
  }
}

/* ==================== CONFIG & EVENTS ==================== */

async function openExternalUrl(url) {
  if (!url) return;
  try {
    await api("/api/open-url", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
  } catch {
    window.open(url, "_blank");
  }
}

async function pickFile(title, kind = "any") {
  try {
    const res = await api(`/api/dialog/file?title=${encodeURIComponent(title)}&kind=${encodeURIComponent(kind)}`, { method: "POST" });
    return res.path || "";
  } catch {
    return "";
  }
}

/* ==================== UNIVERSAL MODULAR BACKUP & RESTORE ==================== */

async function loadBackupSources() {
  const modGrid = document.getElementById("backup-modules-grid");
  const conGrid = document.getElementById("backup-consoles-grid");
  const btn = document.getElementById("btn-backup-rescan");
  if (!modGrid || !conGrid) return;

  const targetEl = document.getElementById("restore-target-info");
  if (targetEl) {
    targetEl.textContent = [state.bootRoot ? `BOOT: ${state.bootRoot}` : "", state.romRoot ? `ROMS: ${state.romRoot}` : ""]
      .filter(Boolean)
      .join(" · ") || "Nenhum cartão SD conectado";
  }

  if (!state.bootRoot && !state.romRoot) {
    state.backup.scanData = null;
    modGrid.innerHTML = `<div class="empty-inline">Conecte um cartão SD para analisar os módulos disponíveis.</div>`;
    conGrid.innerHTML = "";
    document.getElementById("backup-est-size").textContent = "0 B";
    return;
  }

  btn?.classList.add("spinning");
  modGrid.innerHTML = `<div class="empty-inline">Calculando tamanhos do cartão SD...</div>`;
  try {
    const qs = new URLSearchParams();
    if (state.bootRoot) qs.set("boot_root", state.bootRoot);
    if (state.romRoot) qs.set("rom_root", state.romRoot);
    if (state.profileId) qs.set("profile_id", state.profileId);
    const data = await api(`/api/backup/scan?${qs.toString()}`);
    state.backup.scanData = data;

    const destInput = document.getElementById("backup-dest-input");
    if (destInput && !destInput.value) destInput.value = data.default_destination || "";
    const nameInput = document.getElementById("backup-name-input");
    if (nameInput && !nameInput.value) {
      const d = new Date();
      const pad = (n) => String(n).padStart(2, "0");
      nameInput.value = `R36S_Backup_${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
    }

    renderBackupCreateUI();
    applyBackupPreset(state.backup.preset || "games");
    renderWizardUI();
  } catch (err) {
    modGrid.innerHTML = `<div class="empty-inline">Erro: ${escapeHtml(err.message)}</div>`;
  } finally {
    btn?.classList.remove("spinning");
  }
}

function applyBackupPreset(preset) {
  state.backup.preset = preset;
  document.querySelectorAll("[data-bkp-preset]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.bkpPreset === preset);
  });
  const isSys = preset === "system";
  const detailsEl = document.getElementById("backup-custom-details");
  const fmtField = document.getElementById("backup-format-field");
  const btnStart = document.getElementById("btn-backup-start");
  const btnSnap = document.getElementById("btn-backup-sys-snapshot");
  const btnToggle = document.getElementById("btn-backup-toggle-details");

  if (fmtField) fmtField.classList.toggle("hidden", isSys);
  if (btnStart) btnStart.classList.toggle("hidden", isSys);
  if (btnSnap) btnSnap.classList.toggle("hidden", !isSys);
  if (btnToggle) btnToggle.classList.toggle("hidden", isSys);
  if (detailsEl) {
    if (preset === "custom") detailsEl.classList.remove("hidden");
    else detailsEl.classList.add("hidden");
  }

  if (isSys) {
    document.getElementById("backup-est-size").textContent = "~2–3 GB (.img.gz)";
    return;
  }

  if (preset === "dtb") {
    document.querySelectorAll("[data-bkp-mod]").forEach((cb) => { cb.checked = !cb.disabled && cb.dataset.bkpMod === "dtb"; });
    document.querySelectorAll("[data-bkp-con]").forEach((cb) => { cb.checked = false; });
  } else if (preset === "games") {
    const wanted = new Set(["dtb", "bios", "saves", "ports", "themes"]);
    document.querySelectorAll("[data-bkp-mod]").forEach((cb) => { cb.checked = !cb.disabled && wanted.has(cb.dataset.bkpMod); });
    document.querySelectorAll("[data-bkp-con]").forEach((cb) => { cb.checked = true; });
    document.getElementById("backup-inc-images").checked = true;
    document.getElementById("backup-inc-videos").checked = false;
  } else if (preset === "full") {
    document.querySelectorAll("[data-bkp-mod]").forEach((cb) => { cb.checked = !cb.disabled; });
    document.querySelectorAll("[data-bkp-con]").forEach((cb) => { cb.checked = true; });
    document.getElementById("backup-inc-images").checked = true;
    document.getElementById("backup-inc-videos").checked = true;
  }
  recalcBackupEstimatedSize();
}

const WIZ_STORAGE_KEY = "r36studio_os_wizard_v1";
function loadWizardState() {
  try {
    const raw = localStorage.getItem(WIZ_STORAGE_KEY);
    if (raw) return JSON.parse(raw);
  } catch {}
  return { step: 1, done: {}, backupPath: "", imagePath: "" };
}
function saveWizardState(ws) {
  state.wizard = ws;
  try { localStorage.setItem(WIZ_STORAGE_KEY, JSON.stringify(ws)); } catch {}
}
function setWizardStep(step) {
  const ws = state.wizard || loadWizardState();
  ws.step = Math.min(4, Math.max(1, Number(step) || 1));
  saveWizardState(ws);
  renderWizardUI();
}
function renderWizardUI() {
  const ws = state.wizard || loadWizardState();
  state.wizard = ws;
  document.querySelectorAll("[data-wiz-step]").forEach((el) => {
    const n = Number(el.dataset.wizStep);
    el.classList.toggle("active", n === ws.step);
    el.classList.toggle("done", !!ws.done[n]);
  });
  for (let i = 1; i <= 4; i++) {
    document.getElementById(`wiz-panel-${i}`)?.classList.toggle("hidden", ws.step !== i);
  }

  // Update Step 1 size estimate
  const data = state.backup.scanData;
  const szEl = document.getElementById("wiz-games-size");
  if (szEl && data) {
    const modSum = (data.modules || []).filter((m) => m.available && m.id !== "boot").reduce((a, m) => a + (m.size_bytes || 0), 0);
    const conSum = (data.consoles || []).reduce((a, c) => a + (c.roms_bytes || 0) + (c.saves_bytes || 0) + (c.images_bytes || 0), 0);
    szEl.textContent = formatBytes(modSum + conSum);
  }
  const s1 = document.getElementById("wiz-s1-status");
  if (s1) s1.textContent = ws.done[1] ? "✓ Concluído" : "Pendente";
  const s2 = document.getElementById("wiz-s2-status");
  if (s2) s2.textContent = ws.done[2] ? "✓ Gravado" : "Pendente";
  const s3 = document.getElementById("wiz-s3-status");
  if (s3) s3.textContent = ws.done[3] ? "✓ Pronto" : (state.romRoot ? "SD conectado" : "Aguardando SD");
  const s4 = document.getElementById("wiz-s4-status");
  if (s4) s4.textContent = ws.done[4] ? "✓ Restaurado" : "Pronto";

  const imgIn = document.getElementById("wiz-image-input");
  if (imgIn && ws.imagePath && !imgIn.value) imgIn.value = ws.imagePath;
  const bkpIn = document.getElementById("wiz-restore-path");
  if (bkpIn && ws.backupPath) bkpIn.value = ws.backupPath;
  if (ws.step === 2) loadWizardDisks();
}

async function loadWizardDisks() {
  const sel = document.getElementById("wiz-disk-select");
  if (!sel) return;
  const disks = await loadRemovableDisks();
  if (!disks.length) {
    sel.innerHTML = `<option value="">Nenhum cartão SD removível detectado</option>`;
    return;
  }
  sel.innerHTML = disks
    .map((d) => {
      const letters = (d.drive_letters || []).join(", ") || "sem letra";
      return `<option value="${d.disk_number}">Disco ${d.disk_number} · ${escapeHtml(d.friendly_name)} (${formatBytes(d.size_bytes)} · ${escapeHtml(letters)})</option>`;
    })
    .join("");
}

async function _startWizardGamesBackup() {
  const data = state.backup.scanData;
  if (!data) return;
  const dest = document.getElementById("backup-dest-input")?.value.trim() || data?.default_destination || "";
  const modules = (data.modules || []).filter((m) => m.available && m.id !== "boot").map((m) => m.id);
  const console_ids = (data.consoles || []).map((c) => c.id);
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  const name = `R36S_Upgrade_${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  try {
    const job = await api("/api/backup/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        destination_dir: dest,
        backup_name: name,
        output_format: "folder",
        boot_root: state.bootRoot || null,
        rom_root: state.romRoot || null,
        profile_id: state.profileId || null,
        modules,
        console_ids,
        include_images: true,
        include_videos: false,
        hardware_class: state.diagnostic?.hardware_family || "unknown",
        hardware_family: state.diagnostic?.hardware_family || "unknown",
        os_version: state.linuxReport?.os_version || state.diagnostic?.installed_os || "",
      }),
    });
    const ws = state.wizard || loadWizardState();
    ws.pendingBackupJobId = job.id;
    if (job.output_path) ws.backupPath = job.output_path;
    saveWizardState(ws);
    showToast("Backup dos jogos iniciado!");
    await pollBackupJobs();
    ensureBackupJobsPolling();
  } catch (err) {
    showToast(`Erro no backup: ${err.message}`);
  }
}

async function runWizardStep1() {
  const incGames = !!document.getElementById("wiz-inc-games")?.checked;
  const incSys = !!document.getElementById("wiz-inc-sys")?.checked;
  if (!incGames && !incSys) { showToast("Marque pelo menos uma opção ou clique em Avançar."); return; }

  // Run sequentially (never concurrently) so both don't compete for the SD card USB bus
  if (incSys) {
    const ws = state.wizard || loadWizardState();
    ws.queuedGamesBackup = !!incGames;
    saveWizardState(ws);
    await startSystemSnapshotFromBackup(true);
    return;
  }
  if (incGames) {
    await _startWizardGamesBackup();
  }
}

async function runWizardStep2() {
  const imagePath = document.getElementById("wiz-image-input")?.value.trim() || "";
  if (imagePath) {
    const flashInput = document.getElementById("os-flash-image-input");
    if (flashInput) flashInput.value = imagePath;
    const ws = state.wizard || loadWizardState();
    ws.imagePath = imagePath;
    saveWizardState(ws);
  }
  setSystemSubtab("os");
  state.osTab = "flash";
  document.querySelectorAll("[data-os-tab]").forEach((t) => t.classList.toggle("active", t.dataset.osTab === "flash"));
  renderOsTab();
  showToast("Siga as 4 etapas do Fluxo Assistido (Rufus / Raspberry Pi Imager) e volte ao Assistente após gravar.");
}

async function runWizardStep4() {
  const src = document.getElementById("wiz-restore-path").value.trim();
  if (!src) { showToast("Selecione a pasta ou arquivo .ZIP de backup."); return; }
  if (!state.romRoot) { showToast("Conecte o cartão SD com o novo sistema primeiro."); return; }
  try {
    const info = await api("/api/backup/inspect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source_path: src }),
    });
    // Safe cross-OS restore: never overwrite DTB/BOOT of the new OS!
    const safeMods = (info.modules || []).map((m) => m.id).filter((id) => id !== "dtb" && id !== "boot");
    const consoles = (info.consoles || []).map((c) => c.id);
    if (!safeMods.length && !consoles.length) {
      showToast("Nenhum jogo ou módulo portável encontrado neste backup.");
      return;
    }
    await api("/api/backup/restore", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source_path: src,
        boot_root: state.bootRoot || null,
        rom_root: state.romRoot || null,
        profile_id: state.profileId || null,
        modules: safeMods,
        console_ids: consoles,
        target_hardware_class: state.diagnostic?.hardware_family || "unknown",
        target_hardware_family: state.diagnostic?.hardware_family || "unknown",
        target_os_version: state.linuxReport?.os_version || state.diagnostic?.installed_os || "",
        allow_hardware_mismatch: false,
        expected_rom_media_token: state.romMediaToken || "",
        expected_boot_media_token: state.bootMediaToken || "",
      }),
    });
    const ws = state.wizard || loadWizardState();
    ws.done[4] = true;
    saveWizardState(ws);
    renderWizardUI();
    showToast("Restauração dos jogos iniciada!");
    await pollBackupJobs();
    ensureBackupJobsPolling();
  } catch (err) {
    showToast(`Erro ao restaurar: ${err.message}`);
  }
}

function renderBackupCreateUI() {
  const data = state.backup.scanData;
  const modGrid = document.getElementById("backup-modules-grid");
  const conGrid = document.getElementById("backup-consoles-grid");
  if (!data || !modGrid || !conGrid) return;

  modGrid.innerHTML = (data.modules || [])
    .map(
      (m) => `
      <label class="backup-mod-card ${m.available ? "" : "disabled"}">
        <input type="checkbox" data-bkp-mod="${escapeHtml(m.id)}" ${m.available && m.recommended ? "checked" : ""} ${m.available ? "" : "disabled"} />
        <div class="backup-mod-info">
          <span class="backup-mod-title">${escapeHtml(m.name)}</span>
          <span class="small muted num">${m.available ? `${formatBytes(m.size_bytes)} · ${m.file_count.toLocaleString("pt-BR")} arq.` : "Não detectado"}</span>
        </div>
      </label>`
    )
    .join("");

  conGrid.innerHTML = (data.consoles || []).length
    ? data.consoles
        .map(
          (c) => `
          <label class="backup-mod-card">
            <input type="checkbox" data-bkp-con="${escapeHtml(c.id)}" />
            <div class="backup-mod-info">
              <span class="backup-mod-title">${escapeHtml(c.name)}</span>
              <span class="small muted num">${formatBytes(c.total_bytes)} · ${c.game_count.toLocaleString("pt-BR")} jogos</span>
            </div>
          </label>`
        )
        .join("")
    : `<div class="empty-inline">Nenhum console com arquivos encontrado.</div>`;

  modGrid.querySelectorAll("[data-bkp-mod]").forEach((cb) => cb.addEventListener("change", recalcBackupEstimatedSize));
  conGrid.querySelectorAll("[data-bkp-con]").forEach((cb) => cb.addEventListener("change", recalcBackupEstimatedSize));
  recalcBackupEstimatedSize();
}

function recalcBackupEstimatedSize() {
  const data = state.backup.scanData;
  if (!data) return;
  const incImg = !!document.getElementById("backup-inc-images")?.checked;
  const incVid = !!document.getElementById("backup-inc-videos")?.checked;

  let total = 0;
  document.querySelectorAll("[data-bkp-mod]:checked").forEach((cb) => {
    const m = (data.modules || []).find((x) => x.id === cb.dataset.bkpMod);
    if (m) total += m.size_bytes || 0;
  });
  document.querySelectorAll("[data-bkp-con]:checked").forEach((cb) => {
    const c = (data.consoles || []).find((x) => x.id === cb.dataset.bkpCon);
    if (c) {
      total += (c.roms_bytes || 0) + (c.saves_bytes || 0);
      if (incImg) total += c.images_bytes || 0;
      if (incVid) total += c.videos_bytes || 0;
    }
  });
  document.getElementById("backup-est-size").textContent = formatBytes(total);
}

async function startModularBackup() {
  const modules = Array.from(document.querySelectorAll("[data-bkp-mod]:checked")).map((cb) => cb.dataset.bkpMod);
  const console_ids = Array.from(document.querySelectorAll("[data-bkp-con]:checked")).map((cb) => cb.dataset.bkpCon);
  if (!modules.length && !console_ids.length) {
    showToast("Selecione pelo menos um módulo ou console.");
    return;
  }
  const dest = document.getElementById("backup-dest-input").value.trim();
  const name = document.getElementById("backup-name-input").value.trim();
  const fmt = document.getElementById("backup-format-select").value || "folder";
  try {
    await api("/api/backup/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        destination_dir: dest,
        backup_name: name,
        output_format: fmt,
        boot_root: state.bootRoot || null,
        rom_root: state.romRoot || null,
        profile_id: state.profileId || null,
        modules,
        console_ids,
        include_images: !!document.getElementById("backup-inc-images")?.checked,
        include_videos: !!document.getElementById("backup-inc-videos")?.checked,
        hardware_class: state.diagnostic?.hardware_family || "unknown",
        hardware_family: state.diagnostic?.hardware_family || "unknown",
        os_version: state.linuxReport?.os_version || state.diagnostic?.installed_os || "",
      }),
    });
    showToast("Backup iniciado!");
    await pollBackupJobs();
    ensureBackupJobsPolling();
  } catch (err) {
    showToast(`Erro no backup: ${err.message}`);
  }
}

async function inspectRestoreSource(path) {
  if (!path) return;
  document.getElementById("restore-source-input").value = path;
  const metaRow = document.getElementById("restore-meta-row");
  const hwWarn = document.getElementById("restore-hw-warn");
  const wrap = document.getElementById("restore-content-wrap");
  try {
    const info = await api("/api/backup/inspect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source_path: path }),
    });
    state.backup.restoreInfo = info;

    metaRow.innerHTML = [
      `<span class="field-chip">${info.format === "zip" ? "Compactado (.ZIP)" : "Pasta"}</span>`,
      info.source_os ? `<span class="field-chip">Origem: ${escapeHtml(info.source_os)}</span>` : "",
      info.hardware_class && info.hardware_class !== "unknown"
        ? `<span class="field-chip">Hardware: ${escapeHtml(info.hardware_class)}</span>`
        : "",
      `<span class="field-chip strong">${formatBytes(info.total_bytes)}</span>`,
    ].join("");
    metaRow.classList.remove("hidden");

    const srcHw = info.hardware_family || info.hardware_class || "unknown";
    const curHw = state.diagnostic?.hardware_family || "unknown";
    const mismatch = srcHw !== curHw || srcHw === "unknown" || curHw === "unknown";
    if (mismatch) {
      hwWarn.innerHTML = `<strong>Atenção de segurança (Boot/DTB):</strong><span>Origem: <code>${escapeHtml(srcHw)}</code> (${escapeHtml(info.source_os_family || "SO desconhecido")}) · Destino: <code>${escapeHtml(curHw)}</code>. Boot/DTB ficam desmarcados por padrão para restaurar apenas jogos, BIOS, saves e ports com segurança.</span>`;
      hwWarn.classList.remove("hidden");
    } else {
      hwWarn.classList.add("hidden");
    }

    document.getElementById("restore-modules-grid").innerHTML = (info.modules || []).length
      ? info.modules
          .map(
            (m) => `
            <label class="backup-mod-card">
              <input type="checkbox" data-rst-mod="${escapeHtml(m.id)}" ${m.id !== "dtb" && m.id !== "boot" ? "checked" : ""} />
              <div class="backup-mod-info">
                <span class="backup-mod-title">${escapeHtml(m.name)}</span>
                <span class="small muted num">${formatBytes(m.size_bytes)} · ${m.file_count.toLocaleString("pt-BR")} arq.</span>
              </div>
            </label>`
          )
          .join("")
      : `<div class="empty-inline">Nenhum módulo de sistema encontrado neste backup.</div>`;

    document.getElementById("restore-consoles-grid").innerHTML = (info.consoles || []).length
      ? info.consoles
          .map(
            (c) => `
            <label class="backup-mod-card">
              <input type="checkbox" data-rst-con="${escapeHtml(c.id)}" checked />
              <div class="backup-mod-info">
                <span class="backup-mod-title">${escapeHtml(c.name)}</span>
                <span class="small muted num">${formatBytes(c.size_bytes)} · ${c.file_count.toLocaleString("pt-BR")} arq.</span>
              </div>
            </label>`
          )
          .join("")
      : `<div class="empty-inline">Nenhum console encontrado neste backup.</div>`;

    wrap.classList.remove("hidden");
  } catch (err) {
    showToast(`Erro ao ler backup: ${err.message}`);
    wrap.classList.add("hidden");
  }
}

async function startModularRestore() {
  const src = document.getElementById("restore-source-input").value.trim();
  if (!src) { showToast("Selecione a origem do backup."); return; }
  if (!state.romRoot && !state.bootRoot) { showToast("Conecte o cartão SD de destino primeiro."); return; }
  const modules = Array.from(document.querySelectorAll("[data-rst-mod]:checked")).map((cb) => cb.dataset.rstMod);
  const console_ids = Array.from(document.querySelectorAll("[data-rst-con]:checked")).map((cb) => cb.dataset.rstCon);
  if (!modules.length && !console_ids.length) {
    showToast("Selecione pelo menos um módulo ou console para restaurar.");
    return;
  }

  const ok = await askConfirm(
    "Restaurar Backup no Cartão SD",
    `Restaurar ${modules.length} módulo(s) e ${console_ids.length} console(s) no cartão conectado?`,
    "Restaurar"
  );
  if (!ok) return;

  try {
    await api("/api/backup/restore", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source_path: src,
        boot_root: state.bootRoot || null,
        rom_root: state.romRoot || null,
        profile_id: state.profileId || null,
        modules,
        console_ids,
        target_hardware_class: state.diagnostic?.hardware_family || "unknown",
        target_hardware_family: state.diagnostic?.hardware_family || "unknown",
        target_os_version: state.linuxReport?.os_version || state.diagnostic?.installed_os || "",
        allow_hardware_mismatch: false,
        expected_rom_media_token: state.romMediaToken || "",
        expected_boot_media_token: state.bootMediaToken || "",
      }),
    });
    showToast("Restauração iniciada!");
    await pollBackupJobs();
    ensureBackupJobsPolling();
  } catch (err) {
    showToast(`Erro na restauração: ${err.message}`);
  }
}

function ensureBackupJobsPolling() {
  if (state.backup.pollTimer) return;
  state.backup.pollTimer = setInterval(pollBackupJobs, 500);
}

async function pollBackupJobs() {
  try {
    const res = await api("/api/backup/jobs");
    state.backup.jobs = res.jobs || [];
    let anyRunning = false;
    let restoredDone = false;

    for (const j of state.backup.jobs) {
      if (j.status === "running") anyRunning = true;
      else if (!state.backup.notifiedJobs[j.id]) {
        state.backup.notifiedJobs[j.id] = true;
        if (j.status === "completed") {
          showToast(`${j.title} concluído!`);
          if (j.kind === "restore") restoredDone = true;
          const ws = state.wizard || loadWizardState();
          if (j.kind === "backup" && ws.pendingBackupJobId === j.id) {
            ws.done[1] = true;
            ws.backupPath = j.output_path || ws.backupPath;
            ws.pendingBackupJobId = null;
            ws.step = 2;
            saveWizardState(ws);
            renderWizardUI();
          }
        } else if (j.status === "failed") {
          showToast(`Erro em ${j.title}: ${j.error}`);
        }
      }
    }

    renderBackupJobsUI();
    if (restoredDone && state.romRoot) await loadSystems(true);
    if (!anyRunning && state.backup.pollTimer) {
      clearInterval(state.backup.pollTimer);
      state.backup.pollTimer = null;
    }
  } catch {}
}

function renderBackupJobsUI() {
  const wrap = document.getElementById("backup-jobs-wrap");
  if (!wrap) return;
  const jobs = state.backup.jobs || [];
  wrap.classList.toggle("hidden", jobs.length === 0);
  if (!jobs.length) return;

  wrap.innerHTML = jobs
    .map((j) => {
      const spd = formatSpeed(j.speed_bps);
      const eta = formatEta(j.eta_seconds);
      const detail =
        j.status === "running"
          ? [
              j.bytes_total ? `${formatBytes(j.bytes_done)} / ${formatBytes(j.bytes_total)}` : `${j.files_done} arq.`,
              spd,
              eta ? `${eta} restantes` : "",
            ]
              .filter(Boolean)
              .join(" · ")
          : j.status === "completed"
          ? `${j.files_total.toLocaleString("pt-BR")} arquivo(s) · ${formatBytes(j.bytes_total)}`
          : j.error || "Erro";
      return `
        <div class="dl-job-card">
          <div class="dl-job-top">
            <span class="dl-job-title">${escapeHtml(j.title)}</span>
            <div style="display:flex; align-items:center; gap:6px;">
              ${
                j.status === "running"
                  ? `<span class="count-tag">${j.percent}%</span>`
                  : j.status === "completed"
                  ? `<span class="count-tag">✓ Concluído</span>
                     ${j.output_path ? `<button class="btn btn-ghost btn-sm" data-bkp-open="${escapeHtml(j.output_path)}">Abrir</button>` : ""}
                     <button class="icon-btn" data-bkp-dismiss="${escapeHtml(j.id)}">×</button>`
                  : `<span class="count-tag" style="color:#ff9c96;">Erro</span><button class="icon-btn" data-bkp-dismiss="${escapeHtml(j.id)}">×</button>`
              }
            </div>
          </div>
          <div class="usage-bar"><div class="usage-bar-fill" style="width:${j.status === "completed" ? 100 : j.percent}%"></div></div>
          <div class="small muted">${escapeHtml(detail)}</div>
        </div>`;
    })
    .join("");

  wrap.querySelectorAll("[data-bkp-open]").forEach((btn) => {
    btn.addEventListener("click", () => revealPath(btn.dataset.bkpOpen));
  });
  wrap.querySelectorAll("[data-bkp-dismiss]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await api(`/api/backup/jobs/${encodeURIComponent(btn.dataset.bkpDismiss)}`, { method: "DELETE" });
      await pollBackupJobs();
    });
  });
}

async function pickFolder(title) {
  try {
    const res = await api(`/api/dialog/folder?title=${encodeURIComponent(title)}`, { method: "POST" });
    return res.path || "";
  } catch {
    return "";
  }
}

async function loadConfigAndProfiles() {
  const [health, cfg, profiles] = await Promise.all([api("/api/health"), api("/api/config"), api("/api/profiles")]);
  state.health = health;
  state.config = cfg;
  state.profiles = profiles;

  document.getElementById("select-profile").innerHTML = profiles
    .map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)}</option>`)
    .join("");

  document.getElementById("cfg-art-type").value = cfg.scraper_art_type || "Named_Boxarts";
  document.getElementById("covers-art-type").value = cfg.scraper_art_type || "Named_Boxarts";
  document.getElementById("cfg-auto-scrape").checked = !!cfg.auto_scrape_on_import;
  document.getElementById("cfg-show-titles").checked = state.showTitles;
  document.getElementById("cfg-repo-url").value = cfg.community?.repository_url || "";

  document.getElementById("path-app-root").value = health.app_root || "";
  document.getElementById("path-backups-dir").value = health.backups_dir || "";
}

function closeAllMenus() {
  document.querySelectorAll(".menu-group.open").forEach((g) => g.classList.remove("open"));
}

function wireEvents() {
  // App icon + History Back / Forward arrows
  document.getElementById("btn-app-home").addEventListener("click", () => {
    if (!state.inWelcome) switchView("dashboard");
  });
  document.getElementById("btn-nav-back").addEventListener("click", () => navigateHistory(-1));
  document.getElementById("btn-nav-forward").addEventListener("click", () => navigateHistory(1));
  document.addEventListener("keydown", (e) => {
    if (e.altKey && e.key === "ArrowLeft") { e.preventDefault(); navigateHistory(-1); }
    if (e.altKey && e.key === "ArrowRight") { e.preventDefault(); navigateHistory(1); }
  });
  document.addEventListener("mouseup", (e) => {
    if (e.button === 3) navigateHistory(-1);
    if (e.button === 4) navigateHistory(1);
  });

  // Offline .dtb tester (drag & drop or file picker)
  const dtbBar = document.getElementById("dtb-tester-bar");
  const dtbInput = document.getElementById("file-dtb-test-input");
  document.getElementById("btn-dtb-test-pick").addEventListener("click", () => dtbInput.click());
  document.getElementById("btn-dtb-test-clear").addEventListener("click", () => {
    state.dtbTestResult = null;
    document.getElementById("dtb-tester-result").classList.add("hidden");
    document.getElementById("dtb-tester-result").innerHTML = "";
    document.getElementById("btn-dtb-test-clear").classList.add("hidden");
  });
  dtbInput.addEventListener("change", (e) => {
    if (e.target.files?.[0]) testUploadedDtbFile(e.target.files[0]);
    dtbInput.value = "";
  });
  dtbBar.addEventListener("dragover", (e) => { e.preventDefault(); dtbBar.classList.add("dragover"); });
  dtbBar.addEventListener("dragleave", () => dtbBar.classList.remove("dragover"));
  dtbBar.addEventListener("drop", (e) => {
    e.preventDefault();
    dtbBar.classList.remove("dragover");
    if (e.dataTransfer.files?.[0]) testUploadedDtbFile(e.dataTransfer.files[0]);
  });

  // Welcome screen actions
  document.getElementById("btn-welcome-retry").addEventListener("click", () => runConnectionSequence(false));
  document.getElementById("btn-welcome-pick-roms").addEventListener("click", async () => {
    const p = await pickFolder("Selecionar pasta de ROMs (EASYROMS / EE_ROMS)");
    if (p) {
      setWelcomeStep("wstep-drive", "done", "Pasta manual");
      setWelcomeStep("wstep-dtb", "done", "Opcional");
      setWelcomeStep("wstep-library", "active", "Indexando...");
      await selectRomRoot(p);
      setWelcomeStep("wstep-library", "done", `${state.systemsData?.total_games?.toLocaleString("pt-BR") || 0} jogos`);
      enterWorkspaceSmoothly();
      switchView("library-consoles");
    }
  });
  document.getElementById("btn-welcome-skip").addEventListener("click", () => {
    state.allowOfflineMode = true;
    renderHomeSummary();
    enterWorkspaceSmoothly();
  });

  // Desktop menu bar
  document.querySelectorAll(".menu-trigger").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const grp = btn.closest(".menu-group");
      const wasOpen = grp.classList.contains("open");
      closeAllMenus();
      if (!wasOpen) grp.classList.add("open");
    });
  });

  document.querySelectorAll(".menu-popup [data-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const act = btn.dataset.action;
      closeAllMenus();
      if (act === "scan-drives") await scanDrives();
      else if (act === "eject-sd") await ejectSdCard();
      else if (act === "pick-boot") {
        const p = await pickFolder("Selecionar pasta Boot");
        if (p) { await selectBootRoot(p); enterWorkspaceSmoothly(); switchView("dashboard"); }
      } else if (act === "pick-roms") {
        const p = await pickFolder("Selecionar pasta ROMs");
        if (p) { await selectRomRoot(p); enterWorkspaceSmoothly(); switchView("library-games"); }
      } else if (act === "backup-boot") await backupBootDtb();
      else if (act === "rescan-library") await loadSystems(true);
      else if (act === "goto-settings") { enterWorkspaceSmoothly(); switchView("settings"); }
      else if (act === "win-close") winClose();
      else if (act === "review-changes") openChangesModal();
      else if (act === "discard-changes") discardAllPendingChanges();
      else if (act === "goto-bulk") { enterWorkspaceSmoothly(); switchView("library-bulk"); }
      else if (act === "goto-covers") { enterWorkspaceSmoothly(); switchView("library-covers"); }
      else if (act === "mode-grid") { state.viewMode = "grid"; document.getElementById("btn-view-grid").classList.add("active"); document.getElementById("btn-view-list").classList.remove("active"); renderGames(); }
      else if (act === "mode-list") { state.viewMode = "list"; document.getElementById("btn-view-list").classList.add("active"); document.getElementById("btn-view-grid").classList.remove("active"); renderGames(); }
      else if (act === "toggle-titles") toggleTitlesVisibility();
      else if (act === "toggle-filters") { enterWorkspaceSmoothly(); switchView("library-games"); state.drawerMode === "filters" ? closeDrawer() : renderFiltersDrawer(); }
      else if (act === "open-dtb-modal") openDtbModal();
      else if (act === "open-app-dir") { if (state.health?.app_root) revealPath(state.health.app_root); }
      else if (act === "goto-portmaster") { enterWorkspaceSmoothly(); switchView("portmaster"); }
      else if (act === "goto-flasher") { enterWorkspaceSmoothly(); switchView("flasher"); }
      else if (act === "open-github") openExternalUrl(state.config?.community?.repository_url);
      else if (act === "about") showToast("R36Studio v0.2 · Gerenciador Portátil Open-Source");
    });
  });

  document.addEventListener("click", () => {
    closeAllMenus();
    closeContextMenu();
    closePmContextMenu();
    closeConsoleContextMenu();
  });

  // Custom frosted confirm modal
  document.getElementById("btn-confirm-cancel").addEventListener("click", () => closeConfirmModal(false));
  document.getElementById("btn-confirm-ok").addEventListener("click", () => closeConfirmModal(true));
  document.getElementById("confirm-modal").addEventListener("click", (e) => {
    if (e.target.id === "confirm-modal") closeConfirmModal(false);
  });

  // PortMaster context menu
  document.querySelectorAll("#pm-context-menu [data-pm-ctx]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      handlePmContextAction(btn.dataset.pmCtx);
    });
  });

  document.getElementById("btn-top-eject").addEventListener("click", ejectSdCard);
  document.getElementById("btn-top-pending").addEventListener("click", openChangesModal);
  document.getElementById("btn-downloads-clear-done").addEventListener("click", async () => {
    const done = (state.downloadJobs || []).filter((j) => j.status !== "running");
    for (const j of done) {
      await api(`/api/portmaster/jobs/${encodeURIComponent(j.id)}`, { method: "DELETE" });
    }
    await pollDownloadJobs();
  });
  document.getElementById("btn-games-refresh").addEventListener("click", () => {
    if (state.romRoot) loadSystems(true);
  });

  // Linux es_systems.cfg explorer modal
  document.getElementById("btn-linux-systems-close").addEventListener("click", closeLinuxSystemsModal);
  document.getElementById("linux-systems-modal").addEventListener("click", (e) => {
    if (e.target.id === "linux-systems-modal") closeLinuxSystemsModal();
  });
  bindSearchField({
    inputId: "linux-systems-search",
    clearBtnId: "btn-linux-systems-clear",
    debounceMs: 0,
    onSearch: (val) => renderLinuxSystemsList(val),
  });

  // Sidebar: Library starts COLLAPSED and toggles when clicked
  document.getElementById("btn-toggle-library").addEventListener("click", () => {
    document.getElementById("nav-group-library").classList.toggle("open");
  });
  document.querySelectorAll(".nav-btn[data-view], .nav-sub-btn[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  // Home
  document.getElementById("btn-scan-drives").addEventListener("click", scanDrives);
  document.getElementById("btn-dtb-modal-close").addEventListener("click", closeDtbModal);
  document.getElementById("dtb-modal").addEventListener("click", (e) => { if (e.target.id === "dtb-modal") closeDtbModal(); });

  // Resizable Left Sidebar & Right Floating Drawer
  bindHorizontalResizer({
    handleId: "sidebar-resizer",
    cssVar: "--sidebar-w",
    storageKey: "r36studio_sidebar_w",
    minW: 175,
    maxW: 340,
    defaultW: 224,
    edge: "right",
  });
  bindHorizontalResizer({
    handleId: "drawer-resizer",
    cssVar: "--drawer-w",
    storageKey: "r36studio_drawer_w",
    minW: 280,
    maxW: 560,
    defaultW: 348,
    edge: "left",
  });

  // Games unified search, view mode & zoom
  bindSearchField({
    inputId: "games-search-input",
    clearBtnId: "btn-clear-search",
    debounceMs: 200,
    onSearch: () => { if (state.romRoot) loadGamesPage(1); },
  });
  bindViewAndZoom({
    gridBtnId: "btn-view-grid",
    listBtnId: "btn-view-list",
    zoomId: "cover-zoom-range",
    cssVar: "--cover-w",
    onModeChange: (mode) => { state.viewMode = mode; renderGames(); },
  });

  document.getElementById("select-system-filter").addEventListener("change", (e) => {
    state.selectedSystemId = e.target.value;
    loadGamesPage(1);
  });
  document.getElementById("select-sort-games").addEventListener("change", (e) => {
    state.sortGames = e.target.value;
    loadGamesPage(1);
  });
  document.getElementById("btn-open-filters").addEventListener("click", () => {
    state.drawerMode === "filters" ? closeDrawer() : renderFiltersDrawer();
  });
  document.getElementById("btn-close-drawer").addEventListener("click", closeDrawer);

  document.getElementById("select-quick-filter").addEventListener("change", (e) => {
    state.quickFilter = e.target.value;
    loadGamesPage(1);
  });

  document.getElementById("btn-toggle-titles").addEventListener("click", toggleTitlesVisibility);

  document.getElementById("btn-games-prev").addEventListener("click", () => { if (state.gamesPage > 1) loadGamesPage(state.gamesPage - 1); });
  document.getElementById("btn-games-next").addEventListener("click", () => { if (state.gamesPage < state.gamesTotalPages) loadGamesPage(state.gamesPage + 1); });

  // Unified Single-Target Clickable + Drag-and-Drop ROM Dropzone
  const romInput = document.getElementById("file-rom-input");
  const dz = document.getElementById("dropzone");
  dz.addEventListener("click", () => romInput.click());
  dz.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); romInput.click(); } });
  romInput.addEventListener("change", (e) => { queueRomImports(e.target.files); romInput.value = ""; });
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("dragover"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => { e.preventDefault(); dz.classList.remove("dragover"); queueRomImports(e.dataTransfer.files); });

  // Consoles tabs, unified view/zoom/search, filters, context menu & create modal
  document.querySelectorAll("[data-console-tab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      state.consoleTab = tab.dataset.consoleTab;
      document.querySelectorAll("[data-console-tab]").forEach((t) => t.classList.toggle("active", t === tab));
      renderConsolesGrid();
    });
  });
  bindViewAndZoom({
    gridBtnId: "btn-consoles-grid",
    listBtnId: "btn-consoles-list",
    zoomId: "console-zoom-range",
    onModeChange: (mode) => { state.consoleViewMode = mode; renderConsolesGrid(); },
    onZoom: (val) => applyConsoleZoom(val),
  });
  bindSearchField({
    inputId: "consoles-search-input",
    clearBtnId: "btn-consoles-clear-search",
    debounceMs: 0,
    onSearch: (val) => { state.consoleSearch = val; renderConsolesGrid(); },
  });
  document.getElementById("select-console-mfr").addEventListener("change", (e) => {
    state.consoleMfr = e.target.value;
    renderConsolesGrid();
  });
  document.getElementById("select-console-era").addEventListener("change", (e) => {
    state.consoleEra = e.target.value;
    renderConsolesGrid();
  });
  document.getElementById("select-console-sort").addEventListener("change", (e) => {
    state.consoleSort = e.target.value;
    renderConsolesGrid();
  });
  document.getElementById("chk-hide-unidentified").addEventListener("change", (e) => {
    state.hideUnidentifiedConsoles = e.target.checked;
    renderConsolesGrid();
  });
  document.getElementById("create-console-select").addEventListener("change", renderCreateConsolePreview);
  document.querySelectorAll("#console-context-menu [data-con-ctx]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      handleConsoleContextAction(btn.dataset.conCtx);
    });
  });
  document.getElementById("btn-consoles-read-linux").addEventListener("click", () => {
    if (state.linuxReport?.systems?.length) openLinuxSystemsModal();
    else runLinuxPartitionRead();
  });
  document.getElementById("btn-console-info-close").addEventListener("click", closeConsoleInfoModal);
  document.getElementById("console-info-modal").addEventListener("click", (e) => {
    if (e.target.id === "console-info-modal") closeConsoleInfoModal();
  });
  document.getElementById("btn-open-create-console").addEventListener("click", openCreateConsoleModal);
  document.getElementById("btn-create-console-close").addEventListener("click", closeCreateConsoleModal);
  document.getElementById("btn-create-console-cancel").addEventListener("click", closeCreateConsoleModal);
  document.getElementById("btn-create-console-submit").addEventListener("click", submitCreateConsoleFolder);
  document.getElementById("create-console-modal").addEventListener("click", (e) => {
    if (e.target.id === "create-console-modal") closeCreateConsoleModal();
  });

  document.getElementById("select-profile").addEventListener("change", async (e) => {
    state.profileId = e.target.value;
    if (state.romRoot) await loadSystems(false);
  });
  document.getElementById("btn-rescan-library").addEventListener("click", () => loadSystems(true));

  // Bulk rename
  document.getElementById("btn-bulk-preview").addEventListener("click", generateBulkRenamePreview);
  document.getElementById("btn-bulk-queue").addEventListener("click", queueSelectedBulkRenames);

  // Context menu
  document.querySelectorAll("#context-menu [data-ctx]").forEach((btn) => {
    btn.addEventListener("click", (e) => { e.stopPropagation(); handleContextAction(btn.dataset.ctx); });
  });

  // Pending changes modal
  document.getElementById("btn-changes-modal-close").addEventListener("click", closeChangesModal);
  document.getElementById("btn-changes-cancel").addEventListener("click", closeChangesModal);
  document.getElementById("btn-changes-discard").addEventListener("click", discardAllPendingChanges);
  document.getElementById("btn-changes-apply").addEventListener("click", applyPendingChanges);
  document.getElementById("changes-modal").addEventListener("click", (e) => { if (e.target.id === "changes-modal") closeChangesModal(); });

  // Unified Sistema view (Trocar SO, Backup, Restaurar, Catálogo & Gravar)
  document.querySelectorAll("[data-backup-tab]").forEach((tab) => {
    tab.addEventListener("click", () => setSystemSubtab(tab.dataset.backupTab));
  });
  document.querySelectorAll("[data-bkp-preset]").forEach((btn) => {
    btn.addEventListener("click", () => applyBackupPreset(btn.dataset.bkpPreset));
  });
  document.getElementById("btn-backup-toggle-details").addEventListener("click", () => {
    document.getElementById("backup-custom-details").classList.toggle("hidden");
  });

  // 4-Step OS Upgrade Wizard controls
  document.querySelectorAll("[data-wiz-step]").forEach((btn) => {
    btn.addEventListener("click", () => setWizardStep(btn.dataset.wizStep));
  });
  document.getElementById("btn-wiz-run-1").addEventListener("click", runWizardStep1);
  document.getElementById("btn-wiz-skip-1").addEventListener("click", () => setWizardStep(2));
  document.getElementById("btn-wiz-back-2").addEventListener("click", () => setWizardStep(1));
  document.getElementById("btn-wiz-skip-2").addEventListener("click", () => setWizardStep(3));
  document.getElementById("btn-wiz-run-2").addEventListener("click", runWizardStep2);
  document.getElementById("btn-wiz-pick-image").addEventListener("click", async () => {
    const p = await pickFile("Selecionar imagem de Sistema (.img, .img.gz, .img.xz, .zip)", "image");
    if (p) {
      document.getElementById("wiz-image-input").value = p;
      const ws = state.wizard || loadWizardState();
      ws.imagePath = p;
      saveWizardState(ws);
    }
  });
  document.getElementById("btn-wiz-goto-catalog").addEventListener("click", () => {
    setSystemSubtab("os");
    state.osTab = "compatible";
    document.querySelectorAll("[data-os-tab]").forEach((t) => t.classList.toggle("active", t.dataset.osTab === "compatible"));
    renderOsTab();
  });
  document.getElementById("btn-wiz-refresh-disks")?.addEventListener("click", loadWizardDisks);
  document.getElementById("btn-wiz-back-3").addEventListener("click", () => setWizardStep(2));
  document.getElementById("btn-wiz-eject").addEventListener("click", ejectSdCard);
  document.getElementById("btn-wiz-next-3").addEventListener("click", async () => {
    await scanDrives();
    const ws = state.wizard || loadWizardState();
    ws.done[3] = true;
    saveWizardState(ws);
    setWizardStep(4);
  });
  document.getElementById("btn-wiz-back-4").addEventListener("click", () => setWizardStep(3));
  document.getElementById("btn-wiz-pick-bkp").addEventListener("click", async () => {
    const p = await pickFolder("Selecionar pasta de Backup");
    if (p) {
      document.getElementById("wiz-restore-path").value = p;
      const ws = state.wizard || loadWizardState();
      ws.backupPath = p;
      saveWizardState(ws);
    }
  });
  document.getElementById("btn-wiz-run-4").addEventListener("click", runWizardStep4);
  document.getElementById("btn-wiz-reset").addEventListener("click", () => {
    saveWizardState({ step: 1, done: {}, backupPath: "", imagePath: "" });
    renderWizardUI();
    showToast("Fluxo reiniciado.");
  });
  document.getElementById("btn-backup-rescan").addEventListener("click", loadBackupSources);
  document.getElementById("btn-backup-pick-dest").addEventListener("click", async () => {
    const p = await pickFolder("Selecionar pasta de destino do Backup");
    if (p) document.getElementById("backup-dest-input").value = p;
  });
  document.getElementById("backup-inc-images").addEventListener("change", recalcBackupEstimatedSize);
  document.getElementById("backup-inc-videos").addEventListener("change", recalcBackupEstimatedSize);
  document.getElementById("btn-backup-sel-all-con").addEventListener("click", () => {
    document.querySelectorAll("[data-bkp-con]").forEach((cb) => { cb.checked = true; });
    recalcBackupEstimatedSize();
  });
  document.getElementById("btn-backup-sel-none-con").addEventListener("click", () => {
    document.querySelectorAll("[data-bkp-con]").forEach((cb) => { cb.checked = false; });
    recalcBackupEstimatedSize();
  });
  document.getElementById("btn-backup-start").addEventListener("click", startModularBackup);
  document.getElementById("btn-restore-pick-folder").addEventListener("click", async () => {
    const p = await pickFolder("Selecionar pasta de Backup");
    if (p) await inspectRestoreSource(p);
  });
  document.getElementById("btn-restore-pick-zip").addEventListener("click", async () => {
    const p = await pickFile("Selecionar arquivo de Backup (.zip)", "zip");
    if (p) await inspectRestoreSource(p);
  });
  document.getElementById("btn-restore-start").addEventListener("click", startModularRestore);
  document.getElementById("btn-backup-sys-snapshot").addEventListener("click", startSystemSnapshotFromBackup);

  // Sistema / OS tabs, Native Flasher & GitHub custom repo
  document.querySelectorAll("[data-os-tab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      state.osTab = tab.dataset.osTab;
      document.querySelectorAll("[data-os-tab]").forEach((t) => t.classList.toggle("active", t === tab));
      renderOsTab();
    });
  });
  document.getElementById("btn-github-lookup").addEventListener("click", addCustomGithubOs);
  document.getElementById("btn-os-pick-image").addEventListener("click", async () => {
    const p = await pickFile("Selecionar imagem de Sistema (.img, .img.gz, .img.xz, .zip)", "image");
    if (p) document.getElementById("os-flash-image-input").value = p;
  });
  document.getElementById("btn-os-refresh-disks")?.addEventListener("click", async () => {
    await loadRemovableDisks();
    await loadAssistedFlashers();
  });
  document.getElementById("btn-os-copy-image-path")?.addEventListener("click", copyAssistedImagePath);
  document.getElementById("btn-os-prepare-dtb")?.addEventListener("click", prepareAssistedFlashDtb);
  document.getElementById("btn-os-prepare-clean")?.addEventListener("click", prepareAssistedFlashClean);
  document.getElementById("btn-os-inject-dtb")?.addEventListener("click", () => injectAssistedDtb(false));
  document.getElementById("btn-os-rescan-sd")?.addEventListener("click", async () => {
    await scanDrives();
    await loadRemovableDisks();
    await loadAssistedFlashers();
    showToast("Cartão SD reescaneado.");
  });
  document.getElementById("btn-os-goto-doctor")?.addEventListener("click", () => {
    state.osTab = "doctor";
    document.querySelectorAll("[data-os-tab]").forEach((t) => t.classList.toggle("active", t.dataset.osTab === "doctor"));
    renderOsTab();
  });
  document.getElementById("btn-os-eject-sd")?.addEventListener("click", ejectSdCard);
  const btnSdDocRefresh = document.getElementById("btn-sd-doctor-refresh");
  if (btnSdDocRefresh) btnSdDocRefresh.addEventListener("click", loadSdDoctorDisks);
  document.querySelectorAll("#os-tab-doctor-pane [data-open-url]").forEach((btn) => {
    btn.addEventListener("click", () => openExternalUrl(btn.dataset.openUrl));
  });

  // PortMaster (Explorar / Instalados + unified view/zoom/search engine)
  document.querySelectorAll("[data-pm-tab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      state.pm.tab = tab.dataset.pmTab;
      state.pm.page = 1;
      document.querySelectorAll("[data-pm-tab]").forEach((t) => t.classList.toggle("active", t === tab));
      document.getElementById("pm-hide-installed-wrap").classList.toggle("hidden", state.pm.tab === "installed");
      loadPortMasterCatalog(false);
    });
  });
  document.getElementById("btn-pm-open-site").addEventListener("click", () => openExternalUrl("https://portmaster.games/games.html"));

  bindViewAndZoom({
    gridBtnId: "btn-pm-grid",
    listBtnId: "btn-pm-list",
    zoomId: "pm-zoom-range",
    cssVar: "--pm-w",
    onModeChange: (mode) => { state.pm.viewMode = mode; renderPortMasterGrid(); },
  });
  bindSearchField({
    inputId: "pm-search",
    clearBtnId: "btn-pm-clear-search",
    debounceMs: 250,
    onSearch: () => { state.pm.page = 1; loadPortMasterCatalog(false); },
  });
  ["pm-type-filter", "pm-genre", "pm-sort", "pm-hide-installed"].forEach((id) => {
    document.getElementById(id).addEventListener("change", () => { state.pm.page = 1; loadPortMasterCatalog(false); });
  });
  document.getElementById("btn-pm-refresh").addEventListener("click", () => { state.pm.page = 1; loadPortMasterCatalog(true); });
  document.getElementById("btn-pm-prev").addEventListener("click", () => { if (state.pm.page > 1) { state.pm.page -= 1; loadPortMasterCatalog(false); } });
  document.getElementById("btn-pm-next").addEventListener("click", () => { if (state.pm.page < state.pm.totalPages) { state.pm.page += 1; loadPortMasterCatalog(false); } });
  document.getElementById("btn-pm-modal-close").addEventListener("click", closePortModal);
  document.getElementById("pm-modal").addEventListener("click", (e) => { if (e.target.id === "pm-modal") closePortModal(); });

  // Settings tabs, Explorer path openers, Restore Defaults
  document.querySelectorAll(".pcsx-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      const key = tab.dataset.stab;
      document.querySelectorAll(".pcsx-tab").forEach((t) => t.classList.toggle("active", t === tab));
      document.querySelectorAll(".settings-pane").forEach((p) => p.classList.toggle("active", p.id === `stab-${key}`));
    });
  });
  document.getElementById("cfg-show-titles").addEventListener("change", (e) => {
    state.showTitles = e.target.checked;
    document.getElementById("btn-toggle-titles").classList.toggle("active", state.showTitles);
    renderGames();
  });
  document.getElementById("btn-open-app-root").addEventListener("click", () => {
    if (state.health?.app_root) revealPath(state.health.app_root);
  });
  document.getElementById("btn-open-backups-dir").addEventListener("click", () => {
    if (state.health?.backups_dir) revealPath(state.health.backups_dir);
  });
  document.getElementById("btn-restore-defaults").addEventListener("click", () => {
    document.getElementById("cfg-art-type").value = "Named_Boxarts";
    document.getElementById("cfg-auto-scrape").checked = true;
    document.getElementById("cfg-show-titles").checked = true;
    state.showTitles = true;
    document.getElementById("btn-toggle-titles").classList.add("active");
    document.getElementById("cover-zoom-range").value = "160";
    document.documentElement.style.setProperty("--cover-w", "160px");
    renderGames();
    showToast("Padrões restaurados (clique em Salvar para gravar no config.json).");
  });
  document.getElementById("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const patch = {
      scraper_art_type: document.getElementById("cfg-art-type").value,
      auto_scrape_on_import: document.getElementById("cfg-auto-scrape").checked,
      community: {
        repository_url: document.getElementById("cfg-repo-url").value.trim(),
      },
    };
    state.config = await api("/api/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ patch }),
    });
    showToast("config.json salvo.");
  });

  document.getElementById("btn-open-github").addEventListener("click", () => openExternalUrl(state.config?.community?.repository_url));
}

function toggleTitlesVisibility() {
  state.showTitles = !state.showTitles;
  document.getElementById("btn-toggle-titles").classList.toggle("active", state.showTitles);
  const chk = document.getElementById("cfg-show-titles");
  if (chk) chk.checked = state.showTitles;
  renderGames();
}

async function init() {
  wireEvents();
  updateEjectButtonUI();
  await Promise.all([loadConfigAndProfiles(), loadBackupSummary()]);
  await runConnectionSequence(true);
  startDriveWatcher();
}

init();
