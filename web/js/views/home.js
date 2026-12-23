/* R36Studio — Home dashboard (D2), Technical DTB modal, Linux partition reader & topbar SD pill */

import { apiClient } from "../api.js";
import { scanDrives, updateEjectButtonUI } from "../drive-watcher.js";
import { mountDtbTester } from "../dtb-tester.js";
import { consoleIcon, escapeHtml, foldSearchText, formatBytes, labelOf } from "../format.js";
import { runBlockingOperation } from "../loaders.js";
import { switchView } from "../navigation.js";
import { state } from "../state.js";
import { pickFolder, revealPath, showToast } from "../ui-helpers.js";
import { setSystemSubtab } from "./backup-restore.js";
import { loadSystems, renderConsolesGrid, selectRomRoot } from "./library.js";
import { renderOsTab } from "./os-catalog.js";

const MB = 1024 * 1024;
const GB = 1024 * MB;

let _dtbTesterHandle = null;

/* ==================== PURE D2 DOMAIN HELPERS (NODE-TESTABLE) ==================== */

function normalizePathPrefix(pathStr) {
  return String(pathStr || "").trim().replace(/[\\/]+$/, "").toUpperCase();
}

function extractDriveLetter(pathStr) {
  const m = String(pathStr || "").trim().match(/^([A-Za-z]:)/);
  return m ? m[1].toUpperCase() : "";
}

export function classifyStorageHealth(usedPct, freeBytes) {
  const pct = Number(usedPct || 0);
  const free = Number(freeBytes);
  if (pct >= 95 || (Number.isFinite(free) && free > 0 && free < 512 * MB)) {
    return { level: "danger", label: "Sem espaço" };
  }
  if (pct >= 82 || (Number.isFinite(free) && free > 0 && free < 2 * GB)) {
    return { level: "warn", label: "Limite próximo" };
  }
  return { level: "ok", label: "Normal" };
}

function findMatchingRomDrive(targetState = state) {
  const drives = Array.isArray(targetState?.drives) ? targetState.drives : [];
  const romRoot = String(targetState?.romRoot || "").trim();
  if (!romRoot) return null;

  const normRoot = normalizePathPrefix(romRoot);
  const rootLetter = extractDriveLetter(romRoot);

  const exact = drives.find((d) => {
    const normMount = normalizePathPrefix(d?.mountpoint);
    if (!normMount) return false;
    if (normMount === normRoot) return true;
    const mountLetter = extractDriveLetter(d?.mountpoint);
    return Boolean(rootLetter && mountLetter && rootLetter === mountLetter);
  });
  if (exact) return exact;

  if (targetState?.romSource === "sd") {
    return drives.find((d) => d?.role === "roms" || d?.role === "combined") || null;
  }
  return null;
}

export function resolveHomeScenario(targetState = state) {
  const bootRoot = String(targetState?.bootRoot || "").trim();
  const romRoot = String(targetState?.romRoot || "").trim();

  if (!bootRoot && !romRoot) {
    return "offline";
  }

  if (romRoot && !bootRoot) {
    if (targetState?.romSource === "manual") {
      return "manual";
    }
    if (targetState?.romSource !== "sd") {
      const matched = findMatchingRomDrive(targetState);
      if (!matched) {
        return "manual";
      }
    }
    return "sd_full";
  }

  if (bootRoot && !romRoot) {
    return "boot_linux";
  }

  return "sd_full";
}

export function buildTopbarSdPillModel(targetState = state) {
  const scenario = resolveHomeScenario(targetState);
  if (scenario === "offline") {
    return { visible: false, tone: "neutral", label: "", spaceText: "", title: "" };
  }
  if (scenario === "manual") {
    return {
      visible: true,
      tone: "neutral",
      label: "Pasta local",
      spaceText: "",
      title: String(targetState?.romRoot || "Pasta local"),
    };
  }
  if (scenario === "boot_linux") {
    const bootLetter = extractDriveLetter(targetState?.bootRoot);
    return {
      visible: true,
      tone: "neutral",
      label: bootLetter ? `${bootLetter} BOOT · Linux` : "BOOT · Linux",
      spaceText: "",
      title: "Cartão de sistema Linux conectado",
    };
  }

  const romDrive = findMatchingRomDrive(targetState);
  const romLetter = extractDriveLetter(romDrive?.mountpoint || targetState?.romRoot);
  const volLabel = String(romDrive?.label || "").trim() || "EASYROMS";
  const totalBytes = Number(romDrive?.total_bytes || 0);
  const freeBytes = Number(romDrive?.free_bytes || 0);
  const usedBytes = Math.max(0, totalBytes - freeBytes);
  const usedPct = totalBytes > 0 ? Math.round((usedBytes / totalBytes) * 100) : 0;
  const health = totalBytes > 0 ? classifyStorageHealth(usedPct, freeBytes) : { level: "ok", label: "Normal" };

  return {
    visible: true,
    tone: health.level,
    label: romLetter ? `${romLetter} ${volLabel}` : volLabel,
    spaceText: totalBytes > 0 ? `${formatBytes(freeBytes)} livres` : "",
    title: "Ir para o Início",
  };
}

export function updateTopbarSdPillUI(targetState = state) {
  const pill = document.getElementById("btn-top-sd-pill");
  if (!pill) return;
  const model = buildTopbarSdPillModel(targetState);

  pill.classList.toggle("hidden", !model.visible);
  if (!model.visible) return;

  pill.dataset.tone = model.tone;
  pill.title = model.title || "Ir para o Início";

  const labelEl = document.getElementById("top-sd-pill-label");
  const sepEl = document.getElementById("top-sd-pill-sep");
  const spaceEl = document.getElementById("top-sd-pill-space");

  if (labelEl) labelEl.textContent = model.label;
  if (spaceEl) {
    spaceEl.textContent = model.spaceText;
    spaceEl.classList.toggle("hidden", !model.spaceText);
  }
  if (sepEl) {
    sepEl.classList.toggle("hidden", !model.spaceText);
  }
}

/* ==================== BOOT / BACKUP / LINUX LOADERS ==================== */

export async function selectBootRoot(path, label = "", rerenderHome = true) {
  if (!path) return;
  state.bootRoot = path;
  state.bootLabel = label;
  updateEjectButtonUI();
  updateTopbarSdPillUI();
  try {
    state.diagnostic = await apiClient.analyzeBoot(path, label);
    if (rerenderHome) renderHomeSummary();
  } catch (err) {
    showToast(`Diagnóstico: ${err.message}`, "danger");
  }
}

export async function loadBackupSummary() {
  try {
    state.backupSummary = await apiClient.getBackupSummary();
  } catch {
    state.backupSummary = null;
  }
}

export async function refreshDashboardData() {
  await loadBackupSummary();
  renderHomeSummary();
  updateTopbarSdPillUI();
}

export function updateLinuxUiBadge() {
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

export async function loadCachedLinuxReport() {
  const drv = state.romRoot || state.bootRoot;
  if (!drv) {
    state.linuxReport = null;
    updateLinuxUiBadge();
    return;
  }
  try {
    const res = await apiClient.getLinuxCache(drv);
    state.linuxReport = res.cached ? res.report : null;
  } catch {
    state.linuxReport = null;
  }
  updateLinuxUiBadge();
}

function isUacCancelledError(err) {
  if (!err) return false;
  if (err.status === 403) return true;
  const msg = String(err.message || "").toLowerCase();
  return msg.includes("cancelad") || msg.includes("uac") || msg.includes("administrador");
}

export async function runLinuxPartitionRead() {
  const drv = state.romRoot || state.bootRoot;
  if (!drv) {
    showToast("Conecte um cartão SD primeiro.", "warn");
    return;
  }
  const btn = document.getElementById("btn-consoles-read-linux");
  const lbl = document.getElementById("btn-consoles-linux-label");
  if (btn) btn.disabled = true;
  if (lbl) lbl.textContent = "Escaneando...";

  try {
    const report = await runBlockingOperation(
      {
        title: "Lendo partição Linux",
        message: "Inspecionando a partição Linux (ext4/BTRFS) do cartão microSD em modo somente leitura.",
        hint: "Aguardando resposta do Windows (UAC). Não remova o cartão SD.",
        abxyColors: state.config?.abxy_colors || "accent",
      },
      () => apiClient.readLinuxPartition(drv)
    );
    state.linuxReport = report;
    updateLinuxUiBadge();
    renderHomeSummary();
    renderConsolesGrid();
    const modal = document.getElementById("dtb-modal");
    if (modal && !modal.classList.contains("hidden")) {
      const acc = document.getElementById("dtb-modal-tester-accordion");
      openDtbModal({ openTester: Boolean(acc?.open) });
    }
    const coresPart = report.cores_count ? ` · ${report.cores_count} núcleos` : "";
    showToast(
      `Partição Linux lida: ${report.os_version || "Linux"} · ${report.system_count} sistemas${coresPart}.`,
      "ok"
    );
  } catch (err) {
    if (isUacCancelledError(err)) {
      showToast("Leitura da partição Linux cancelada.", "accent");
    } else {
      showToast(`Erro ao ler partição Linux: ${err.message}`, "danger");
    }
    updateLinuxUiBadge();
  }
}

/* ==================== HOME DASHBOARD RENDER (D2 — 2 ZONES, 4 SCENARIOS) ==================== */

function resolveHardwareHeadline(diag) {
  if (!diag) return "R36S Conectado";
  if (diag.hardware_family === "original_r36s") return "R36S Original";
  if (diag.hardware_family === "clone_k36") return "R36S Clone · K36";
  if (diag.hardware_family === "soysauce_y3506") return "SoySauce · Y3506";
  if (diag.hardware_family === "clone_g80c") return "Clone · G80C/G80CA";
  if (diag.hardware_family === "r36_variants") return "Derivado RK3326";
  if (diag.hardware_family === "incompatible_fake") return "Modelo Incompatível";
  if (diag.hardware_family === "ambiguous") return "Hardware Ambíguo";
  return "R36S Conectado";
}

function navigateToSystemDoctor() {
  switchView("backup");
  setSystemSubtab("os");
  state.osTab = "doctor";
  document
    .querySelectorAll("[data-os-tab]")
    .forEach((t) => t.classList.toggle("active", t.dataset.osTab === "doctor"));
  renderOsTab();
}

function navigateToSystemTab(subtab) {
  switchView("backup");
  setSystemSubtab(subtab);
}

async function promptManualRomFolder() {
  const p = await pickFolder("Selecionar pasta de ROMs (EASYROMS / EE_ROMS)");
  if (!p) return;
  await selectRomRoot(p, "", true, "manual");
  updateTopbarSdPillUI();
}

function renderHeroHtml(scenario) {
  const diag = state.diagnostic;
  const osName = state.linuxReport?.os_version || diag?.installed_os || "Não identificado";
  const bootLetter = extractDriveLetter(state.bootRoot);
  const romLetter = extractDriveLetter(state.romRoot);
  const mountsText = [bootLetter, romLetter].filter((v, i, a) => v && a.indexOf(v) === i).join(" · ");

  if (scenario === "offline") {
    return `
      <div class="home-hero hero-surface">
        <div class="home-hero-main">
          <img class="home-hero-img is-offline" src="/assets/r36s_device.png" alt="R36S" />
          <div class="home-hero-copy">
            <div class="home-hero-status"><span class="status-dot neutral"></span><span>Nenhum cartão conectado</span></div>
            <h2 class="home-hero-title">Conecte o cartão microSD do R36S</h2>
            <p class="home-hero-sub">Detecção automática ativa.</p>
          </div>
        </div>
        <div class="home-hero-actions">
          <button id="btn-home-detect" type="button" class="btn btn-surface btn-sm">Detectar cartão</button>
          <button id="btn-home-pick-folder" type="button" class="btn btn-ghost btn-sm">Selecionar pasta</button>
        </div>
      </div>
    `;
  }

  if (scenario === "manual") {
    return `
      <div class="home-hero hero-surface">
        <div class="home-hero-main">
          <img class="home-hero-img" src="/assets/r36s_device.png" alt="R36S" />
          <div class="home-hero-copy">
            <div class="home-hero-status"><span class="status-dot accent"></span><span>Modo pasta local</span></div>
            <h2 class="home-hero-title">Pasta local de ROMs</h2>
            <p class="home-hero-sub"><code class="home-path-code" title="${escapeHtml(state.romRoot)}">${escapeHtml(state.romRoot)}</code></p>
          </div>
        </div>
        <div class="home-hero-actions">
          <button id="btn-home-change-folder" type="button" class="btn btn-surface btn-sm">Trocar pasta</button>
        </div>
      </div>
    `;
  }

  const hwTitle = resolveHardwareHeadline(diag);
  const statusLine =
    scenario === "boot_linux"
      ? `Conectado · ${bootLetter || "SD"} BOOT`
      : mountsText
      ? `Conectado · ${mountsText}`
      : "Conectado";

  return `
    <div class="home-hero hero-surface">
      <div class="home-hero-main">
        <img class="home-hero-img" src="/assets/r36s_device.png" alt="R36S" />
        <div class="home-hero-copy">
          <div class="home-hero-status"><span class="status-dot ok"></span><span class="num">${escapeHtml(statusLine)}</span></div>
          <h2 class="home-hero-title">${escapeHtml(hwTitle)}</h2>
          <p class="home-hero-sub">Sistema: <strong>${escapeHtml(osName)}</strong></p>
        </div>
      </div>
      <div class="home-hero-actions">
        <button id="btn-home-dtb" type="button" class="btn btn-surface btn-sm">Detalhes técnicos</button>
      </div>
    </div>
  `;
}

function renderStorageCardHtml(scenario) {
  const ico =
    '<svg class="home-card-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M6 2h9l5 5v13a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2z"/><line x1="9" y1="6" x2="9" y2="9"/><line x1="12" y1="6" x2="12" y2="9"/><line x1="15" y1="6" x2="15" y2="9"/></svg>';

  if (scenario === "offline") {
    return `
      <article class="home-card">
        <header class="home-card-head">
          <div class="home-card-title-wrap">${ico}<h3>Armazenamento</h3></div>
          <span class="home-inline-status neutral">Desconectado</span>
        </header>
        <div class="home-card-body">
          <p class="home-card-empty">Conecte um cartão microSD para ver o espaço disponível.</p>
        </div>
        <footer class="home-card-foot">
          <button id="btn-home-install-os" type="button" class="btn btn-surface btn-sm">Instalar sistema ›</button>
        </footer>
      </article>
    `;
  }

  if (scenario === "manual") {
    return `
      <article class="home-card">
        <header class="home-card-head">
          <div class="home-card-title-wrap">${ico}<h3>Armazenamento</h3></div>
          <span class="home-inline-status accent">Pasta local</span>
        </header>
        <div class="home-card-body">
          <p class="home-card-empty">Espaço do cartão não aplicável em pasta local.</p>
        </div>
        <footer class="home-card-foot">
          <button id="btn-home-storage-change-folder" type="button" class="btn btn-surface btn-sm">Trocar pasta</button>
        </footer>
      </article>
    `;
  }

  if (scenario === "boot_linux") {
    const ext4Free = state.linuxReport?.ext4_free_bytes;
    const ext4Total = state.linuxReport?.ext4_total_bytes;
    if (typeof ext4Free === "number" && typeof ext4Total === "number" && ext4Total > 0) {
      const usedBytes = Math.max(0, ext4Total - ext4Free);
      const usedPct = Math.round((usedBytes / ext4Total) * 100);
      const health = classifyStorageHealth(usedPct, ext4Free);
      return `
        <article class="home-card">
          <header class="home-card-head">
            <div class="home-card-title-wrap">${ico}<h3>Armazenamento</h3></div>
            <span class="home-inline-status ${health.level}"><span class="status-dot ${health.level}"></span>${escapeHtml(health.label)}</span>
          </header>
          <div class="home-card-body">
            <div class="home-metric-lg num">${escapeHtml(formatBytes(ext4Free))} livres</div>
            <div class="small muted num">Partição Linux · ${usedPct}% de ${escapeHtml(formatBytes(ext4Total))}</div>
            <div class="progress-track home-progress"><div class="progress-fill ${health.level}" style="width:${usedPct}%"></div></div>
          </div>
          <footer class="home-card-foot">
            <button id="btn-home-open-linux-tech" type="button" class="btn btn-surface btn-sm">Detalhes técnicos ›</button>
          </footer>
        </article>
      `;
    }
    return `
      <article class="home-card">
        <header class="home-card-head">
          <div class="home-card-title-wrap">${ico}<h3>Armazenamento</h3></div>
          <span class="home-inline-status accent">Linux ext4</span>
        </header>
        <div class="home-card-body">
          <p class="home-card-empty">Partição Linux (ext4/BTRFS) invisível no Windows. Não formate.</p>
        </div>
        <footer class="home-card-foot">
          <button id="btn-home-open-linux-tech" type="button" class="btn btn-surface btn-sm">Ler partição Linux</button>
        </footer>
      </article>
    `;
  }

  // sd_full
  const romDrive = findMatchingRomDrive(state);
  const totalBytes = Number(romDrive?.total_bytes || 0);
  const freeBytes = Number(romDrive?.free_bytes || 0);
  const usedBytes = Math.max(0, totalBytes - freeBytes);
  const usedPct = totalBytes > 0 ? Math.round((usedBytes / totalBytes) * 100) : 0;
  const health = classifyStorageHealth(usedPct, freeBytes);
  const romLetter = extractDriveLetter(romDrive?.mountpoint || state.romRoot);
  const volLabel = String(romDrive?.label || "").trim() || "EASYROMS";

  return `
    <article class="home-card">
      <header class="home-card-head">
        <div class="home-card-title-wrap">${ico}<h3>Armazenamento</h3></div>
        <span class="home-inline-status ${health.level}"><span class="status-dot ${health.level}"></span>${escapeHtml(health.label)}</span>
      </header>
      <div class="home-card-body">
        ${
          totalBytes > 0
            ? `<div class="home-metric-lg num">${escapeHtml(formatBytes(freeBytes))} livres</div>
               <div class="small muted num">${escapeHtml(romLetter)} ${escapeHtml(volLabel)} · ${usedPct}% de ${escapeHtml(formatBytes(totalBytes))}</div>
               <div class="progress-track home-progress"><div class="progress-fill ${health.level}" style="width:${usedPct}%"></div></div>`
            : `<p class="home-card-empty">Informações de espaço indisponíveis para esta unidade.</p>`
        }
      </div>
      <footer class="home-card-foot">
        <button id="btn-home-manage-sd" type="button" class="btn btn-surface btn-sm">Gerenciar cartão ›</button>
      </footer>
    </article>
  `;
}

function renderLibraryCardHtml(scenario) {
  const ico =
    '<svg class="home-card-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20"/></svg>';

  if (scenario === "offline") {
    return `
      <article class="home-card">
        <header class="home-card-head">
          <div class="home-card-title-wrap">${ico}<h3>Biblioteca</h3></div>
        </header>
        <div class="home-card-body">
          <p class="home-card-empty">Nenhuma biblioteca carregada.</p>
        </div>
        <footer class="home-card-foot">
          <button id="btn-home-lib-pick-folder" type="button" class="btn btn-surface btn-sm">Selecionar pasta manualmente</button>
        </footer>
      </article>
    `;
  }

  if (scenario === "boot_linux") {
    const sysCount = Number(state.linuxReport?.system_count || 0);
    if (sysCount > 0) {
      return `
        <article class="home-card">
          <header class="home-card-head">
            <div class="home-card-title-wrap">${ico}<h3>Biblioteca</h3></div>
            <span class="home-inline-status ok"><span class="status-dot ok"></span>Linux lido</span>
          </header>
          <div class="home-card-body">
            <div class="home-metric-md num">${sysCount.toLocaleString("pt-BR")} sistemas configurados na partição Linux.</div>
          </div>
          <footer class="home-card-foot">
            <button id="btn-home-open-linux-systems" type="button" class="btn btn-surface btn-sm">Ver sistemas Linux</button>
          </footer>
        </article>
      `;
    }
    return `
      <article class="home-card">
        <header class="home-card-head">
          <div class="home-card-title-wrap">${ico}<h3>Biblioteca</h3></div>
        </header>
        <div class="home-card-body">
          <p class="home-card-empty">Jogos na partição Linux. Faça a leitura para listar os emuladores.</p>
        </div>
        <footer class="home-card-foot">
          <button id="btn-home-lib-tech" type="button" class="btn btn-surface btn-sm">Detalhes técnicos ›</button>
        </footer>
      </article>
    `;
  }

  // sd_full & manual
  const totalGames = Number(state.systemsData?.total_games || 0);
  const totalScraped = Number(state.systemsData?.total_scraped || 0);
  const activeConsoles = state.systemsData
    ? state.systemsData.systems.filter((s) => s.game_count > 0).length
    : 0;
  const coverPct = totalGames > 0 ? Math.round((totalScraped / totalGames) * 100) : 0;

  return `
    <article class="home-card">
      <header class="home-card-head">
        <div class="home-card-title-wrap">${ico}<h3>Biblioteca</h3></div>
        <button id="btn-home-refresh-lib" type="button" class="home-card-refresh" title="Atualizar biblioteca" aria-label="Atualizar biblioteca">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.64-6.36L21 8"/><path d="M21 3v5h-5"/></svg>
        </button>
      </header>
      <div class="home-card-body">
        <div class="home-lib-stats">
          <div class="home-lib-stat">
            <strong class="num">${totalGames.toLocaleString("pt-BR")}</strong>
            <span>Jogos</span>
          </div>
          <div class="home-lib-stat">
            <strong class="num">${activeConsoles.toLocaleString("pt-BR")}</strong>
            <span>Consoles</span>
          </div>
          <div class="home-lib-stat">
            <strong class="num">${totalScraped.toLocaleString("pt-BR")}</strong>
            <span>Capas</span>
          </div>
        </div>
        ${totalGames > 0 ? `<div class="small muted num">${coverPct}% com capa</div>` : ""}
      </div>
      <footer class="home-card-foot">
        <button id="btn-home-open-library" type="button" class="btn btn-surface btn-sm">Abrir biblioteca ›</button>
      </footer>
    </article>
  `;
}

function renderBackupCardHtml() {
  const ico =
    '<svg class="home-card-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/></svg>';
  const lastBackup = state.backupSummary?.last_backup || null;

  if (!lastBackup) {
    return `
      <article class="home-card">
        <header class="home-card-head">
          <div class="home-card-title-wrap">${ico}<h3>Último backup no PC</h3></div>
          <span class="home-inline-status neutral">Sem backup</span>
        </header>
        <div class="home-card-body">
          <p class="home-card-empty">Nenhum backup salvo neste computador.</p>
        </div>
        <footer class="home-card-foot">
          <button id="btn-home-goto-backup" type="button" class="btn btn-surface btn-sm">Fazer backup</button>
        </footer>
      </article>
    `;
  }

  const isIncomplete = Boolean(lastBackup.incomplete_backup);
  const statusCls = isIncomplete ? "warn" : "ok";
  const statusLabel = isIncomplete ? "Incompleto" : "Salvo no PC";
  const originText = lastBackup.origin_label || lastBackup.name || "Backup salvo";
  const sizeText =
    Number(lastBackup.size_bytes || 0) > 0
      ? formatBytes(lastBackup.size_bytes)
      : lastBackup.file_count
      ? `${Number(lastBackup.file_count).toLocaleString("pt-BR")} arquivos`
      : "—";

  return `
    <article class="home-card">
      <header class="home-card-head">
        <div class="home-card-title-wrap">${ico}<h3>Último backup no PC</h3></div>
        <span class="home-inline-status ${statusCls}"><span class="status-dot ${statusCls}"></span>${statusLabel}</span>
      </header>
      <div class="home-card-body">
        <div class="home-backup-rows">
          <div class="home-backup-row">
            <span class="home-backup-key">Data</span>
            <span class="home-backup-val num" title="${escapeHtml(lastBackup.created_display || "")}">${escapeHtml(lastBackup.created_display || "—")}</span>
          </div>
          <div class="home-backup-row">
            <span class="home-backup-key">Origem</span>
            <span class="home-backup-val" title="${escapeHtml(originText)}">${escapeHtml(originText)}</span>
          </div>
          <div class="home-backup-row">
            <span class="home-backup-key">Tamanho</span>
            <span class="home-backup-val num" title="${escapeHtml(sizeText)}">${escapeHtml(sizeText)}</span>
          </div>
        </div>
      </div>
      <footer class="home-card-foot">
        <button id="btn-home-goto-backup" type="button" class="btn btn-surface btn-sm">Fazer backup</button>
        <button id="btn-home-open-backup-dir" type="button" class="btn btn-ghost btn-sm" title="${escapeHtml(lastBackup.path || "")}">Abrir pasta</button>
      </footer>
    </article>
  `;
}

export function renderHomeSummary() {
  const card = document.getElementById("home-device-summary");
  if (!card) return;

  const scenario = resolveHomeScenario(state);
  updateTopbarSdPillUI(state);

  card.innerHTML = `
    ${renderHeroHtml(scenario)}
    <div class="home-cards-grid">
      ${renderStorageCardHtml(scenario)}
      ${renderLibraryCardHtml(scenario)}
      ${renderBackupCardHtml()}
    </div>
  `;

  document.getElementById("btn-home-dtb")?.addEventListener("click", () => openDtbModal());
  document.getElementById("btn-home-detect")?.addEventListener("click", () => scanDrives());
  document.getElementById("btn-home-pick-folder")?.addEventListener("click", promptManualRomFolder);
  document.getElementById("btn-home-change-folder")?.addEventListener("click", promptManualRomFolder);
  document.getElementById("btn-home-storage-change-folder")?.addEventListener("click", promptManualRomFolder);
  document.getElementById("btn-home-lib-pick-folder")?.addEventListener("click", promptManualRomFolder);
  document.getElementById("btn-home-manage-sd")?.addEventListener("click", navigateToSystemDoctor);
  document.getElementById("btn-home-install-os")?.addEventListener("click", () => navigateToSystemTab("wizard"));
  document.getElementById("btn-home-open-library")?.addEventListener("click", () => switchView("library-games"));
  document.getElementById("btn-home-open-linux-systems")?.addEventListener("click", openLinuxSystemsModal);
  document.getElementById("btn-home-open-linux-tech")?.addEventListener("click", () => openDtbModal({ focusLinux: true }));
  document.getElementById("btn-home-lib-tech")?.addEventListener("click", () => openDtbModal({ focusLinux: true }));
  document.getElementById("btn-home-goto-backup")?.addEventListener("click", () => navigateToSystemTab("create"));

  const lastBackup = state.backupSummary?.last_backup;
  document.getElementById("btn-home-open-backup-dir")?.addEventListener("click", () => {
    if (lastBackup?.path) revealPath(lastBackup.path);
  });

  const refreshLibBtn = document.getElementById("btn-home-refresh-lib");
  refreshLibBtn?.addEventListener("click", async () => {
    if (!state.romRoot || refreshLibBtn.disabled) return;
    refreshLibBtn.disabled = true;
    refreshLibBtn.classList.add("spinning");
    try {
      await loadSystems(true, true);
    } finally {
      refreshLibBtn.classList.remove("spinning");
      refreshLibBtn.disabled = false;
    }
  });
}

/* ==================== TECHNICAL DTB MODAL (DESKTOP CLEAN + SHARED TESTER) ==================== */

export function openDtbModal({ openTester = false, focusLinux = false } = {}) {
  const body = document.getElementById("dtb-modal-body");
  if (!body) return;

  if (_dtbTesterHandle) {
    _dtbTesterHandle.destroy();
    _dtbTesterHandle = null;
  }

  const diag = state.diagnostic;
  const dtbs = diag?.dtb_files || [];
  const primaryDtb = dtbs[0] || null;
  const hasAnyDrive = Boolean(state.romRoot || state.bootRoot);

  const familyText = diag ? resolveHardwareHeadline(diag) : "Nenhuma partição Boot analisada";
  const matchText = primaryDtb ? labelOf("match_type", primaryDtb.match_type) : diag ? diag.confidence_level || "—" : "—";
  const signatureText =
    primaryDtb?.fdt_model ||
    primaryDtb?.fdt_compatible?.join(", ") ||
    primaryDtb?.detected_strings?.[0] ||
    diag?.classification ||
    "—";
  const driverText = primaryDtb?.panel_drivers?.join(", ") || diag?.panel_summary || "—";

  const dtbsHtml = dtbs.length
    ? dtbs
        .map(
          (f, idx) => `
      <div class="tech-dtb-row">
        <div class="tech-dtb-info">
          <div class="tech-dtb-title-row">
            <strong>${escapeHtml(f.filename)}</strong>
            <span class="count-tag">${escapeHtml(labelOf("match_type", f.match_type))}</span>
          </div>
          <div class="small muted num">MD5: <code>${escapeHtml(f.md5)}</code></div>
          <div class="small muted num">SHA-256: <code>${escapeHtml((f.sha256 || "").slice(0, 32))}...</code></div>
        </div>
        <div class="tech-dtb-actions">
          <button type="button" class="btn btn-ghost btn-sm" data-copy-md5="${idx}">Copiar MD5</button>
          <button type="button" class="btn btn-surface btn-sm" data-copy-pr="${idx}">Copiar JSON PR</button>
        </div>
      </div>`
        )
        .join("")
    : `<div class="small muted">Nenhum arquivo .dtb analisado na partição Boot.</div>`;

  const drivesHtml = (state.drives || []).length
    ? (state.drives || [])
        .map(
          (d) => `
      <div class="tech-list-row">
        <span><strong>${escapeHtml(d.mountpoint)}</strong> ${d.label ? `(${escapeHtml(d.label)})` : ""} · ${escapeHtml(d.fstype || "—")}</span>
        <span class="small muted num">${escapeHtml(labelOf("role", d.role))} · ${formatBytes(d.free_bytes || 0)} livres</span>
      </div>`
        )
        .join("")
    : "";

  const compatSystems = (diag?.compatibility_matrix || []).filter(
    (c) => c.status === "recommended" || c.status === "compatible"
  );
  const compatHtml = compatSystems.length
    ? `<div class="tech-subblock">
         <div class="tech-kv-label">Sistemas compatíveis</div>
         <div class="chip-row">${compatSystems
           .map(
             (c) =>
               `<button type="button" class="field-chip clickable ${c.status === "recommended" ? "strong" : ""}" data-tech-goto-os>${escapeHtml(c.name)}</button>`
           )
           .join("")}</div>
       </div>`
    : "";

  const linuxRep = state.linuxReport;
  const linuxContentHtml = linuxRep
    ? `
      <div class="tech-kv-grid">
        <div class="tech-kv-item">
          <span class="tech-kv-label">Sistema detectado</span>
          <div class="tech-kv-value"><strong>${escapeHtml(linuxRep.os_version || "Linux")}</strong></div>
        </div>
        <div class="tech-kv-item">
          <span class="tech-kv-label">Emuladores e núcleos</span>
          <div class="tech-kv-value num">${Number(linuxRep.system_count || 0)} sistemas${linuxRep.cores_count ? ` · ${Number(linuxRep.cores_count)} núcleos` : ""}</div>
        </div>
        ${
          typeof linuxRep.ext4_free_bytes === "number"
            ? `<div class="tech-kv-item">
                 <span class="tech-kv-label">Espaço livre (Linux)</span>
                 <div class="tech-kv-value num">${escapeHtml(formatBytes(linuxRep.ext4_free_bytes))}${linuxRep.ext4_total_bytes ? ` de ${escapeHtml(formatBytes(linuxRep.ext4_total_bytes))}` : ""}</div>
               </div>`
            : ""
        }
      </div>
      <div class="tech-linux-actions">
        <button id="btn-tech-open-linux-systems" type="button" class="btn btn-surface btn-sm">Ver sistemas</button>
        <button id="btn-tech-read-linux" type="button" class="btn btn-ghost btn-sm">Reescanear</button>
      </div>
    `
    : `
      <div class="tech-linux-empty">
        <span class="small muted">A partição Linux ainda não foi inspecionada para este cartão.</span>
        <button id="btn-tech-read-linux" type="button" class="btn btn-surface btn-sm" ${hasAnyDrive ? "" : "disabled"}>Escanear partição Linux</button>
      </div>
    `;

  body.innerHTML = `
    <section class="tech-section">
      <div class="tech-section-head">
        <h3>Hardware e painel</h3>
      </div>
      <div class="tech-kv-grid">
        <div class="tech-kv-item">
          <span class="tech-kv-label">Família de hardware</span>
          <div class="tech-kv-value"><strong>${escapeHtml(familyText)}</strong></div>
        </div>
        <div class="tech-kv-item">
          <span class="tech-kv-label">Verificação</span>
          <div class="tech-kv-value">${escapeHtml(matchText)}</div>
        </div>
        <div class="tech-kv-item">
          <span class="tech-kv-label">Assinatura FDT / Placa</span>
          <div class="tech-kv-value">${escapeHtml(signatureText)}</div>
        </div>
        <div class="tech-kv-item">
          <span class="tech-kv-label">Driver do painel</span>
          <div class="tech-kv-value"><code>${escapeHtml(driverText)}</code></div>
        </div>
      </div>
    </section>

    <section class="tech-section">
      <div class="tech-section-head">
        <h3>Arquivo DTB e partições</h3>
        <span class="info-tip" tabindex="0" aria-label="Sobre JSON PR">i
          <span class="info-tip-pop">JSON PR gera um resumo técnico anônimo do arquivo .dtb (hashes e assinatura do painel, sem dados pessoais) para cadastrar placas novas no catálogo do GitHub.</span>
        </span>
      </div>
      <div class="tech-dtb-list">${dtbsHtml}</div>
      ${
        drivesHtml
          ? `<div class="tech-subblock">
               <div class="tech-kv-label">Partições montadas</div>
               <div class="tech-list">${drivesHtml}</div>
             </div>`
          : ""
      }
      ${compatHtml}
    </section>

    <section class="tech-section${focusLinux ? " is-highlighted" : ""}" id="tech-linux-section">
      <div class="tech-section-head">
        <h3>Partição Linux (ext4 / BTRFS)</h3>
        <span class="info-tip" tabindex="0" aria-label="Sobre a leitura da partição Linux">i
          <span class="info-tip-pop">O Windows solicitará permissão de Administrador (UAC) uma única vez para ler os arquivos de sistema da partição Linux em modo estritamente somente leitura.</span>
        </span>
      </div>
      ${linuxContentHtml}
    </section>

    <details class="dtb-accordion" id="dtb-modal-tester-accordion" ${openTester ? "open" : ""}>
      <summary class="dtb-accordion-summary">
        <span>Testador de arquivo .dtb (offline)</span>
        <svg class="dtb-accordion-chev" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 6l3.5 3.5L11.5 6"/></svg>
      </summary>
      <div class="dtb-accordion-body" id="dtb-modal-tester-host"></div>
    </details>
  `;

  body.querySelectorAll("[data-copy-md5]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const f = dtbs[Number(btn.dataset.copyMd5)];
      if (!f?.md5) return;
      try {
        await navigator.clipboard.writeText(f.md5);
        showToast(`MD5 copiado: ${f.md5}`, "ok");
      } catch {
        showToast(f.md5, "accent");
      }
    });
  });

  body.querySelectorAll("[data-copy-pr]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const f = dtbs[Number(btn.dataset.copyPr)];
      if (!f?.pr_snippet) return;
      const snippet = JSON.stringify(f.pr_snippet, null, 2);
      try {
        await navigator.clipboard.writeText(snippet);
        showToast("JSON do DTB copiado para envio de Pull Request.", "ok");
      } catch {
        showToast("Não foi possível copiar para a área de transferência.", "warn");
      }
    });
  });

  body.querySelectorAll("[data-tech-goto-os]").forEach((btn) => {
    btn.addEventListener("click", () => {
      closeDtbModal();
      switchView("flasher");
    });
  });

  document.getElementById("btn-tech-read-linux")?.addEventListener("click", runLinuxPartitionRead);
  document.getElementById("btn-tech-open-linux-systems")?.addEventListener("click", openLinuxSystemsModal);

  const testerHost = document.getElementById("dtb-modal-tester-host");
  if (testerHost) {
    _dtbTesterHandle = mountDtbTester(testerHost, {
      onOpenCatalog: () => {
        closeDtbModal();
        switchView("flasher");
      },
    });
  }

  document.getElementById("dtb-modal")?.classList.remove("hidden");
  if (focusLinux) {
    document.getElementById("tech-linux-section")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }
}

export function closeDtbModal() {
  document.getElementById("dtb-modal")?.classList.add("hidden");
  if (_dtbTesterHandle) {
    _dtbTesterHandle.destroy();
    _dtbTesterHandle = null;
  }
}

export function openLinuxSystemsModal() {
  if (!state.linuxReport?.systems?.length) {
    showToast("Escaneie a partição Linux primeiro.", "warn");
    return;
  }
  const rep = state.linuxReport;
  document.getElementById("linux-systems-title").textContent = `${rep.os_version || "Linux"} · ${rep.system_count} sistemas`;
  document.getElementById("linux-systems-sub").textContent = `${rep.es_systems_path || "/etc/emulationstation/es_systems.cfg"}${rep.cores_count ? ` · ${rep.cores_count} núcleos RetroArch` : ""}`;
  document.getElementById("linux-systems-search").value = "";
  document.getElementById("btn-linux-systems-clear").classList.add("hidden");
  renderLinuxSystemsList("");
  document.getElementById("linux-systems-modal").classList.remove("hidden");
}

export function closeLinuxSystemsModal() {
  const m = document.getElementById("linux-systems-modal");
  if (m) m.classList.add("hidden");
}

export function renderLinuxSystemsList(query = "") {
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
        await apiClient.createConsole({
          rom_root: state.romRoot,
          custom_folder: folder,
          profile_id: state.profileId || null,
        });
        showToast(`Pasta /${folder} criada no cartão SD.`, "ok");
        await loadSystems(true);
        renderLinuxSystemsList(document.getElementById("linux-systems-search").value.trim());
      } catch (err) {
        showToast(`Erro: ${err.message}`, "danger");
        btn.disabled = false;
        btn.textContent = "Criar pasta";
      }
    });
  });
}

export async function backupBootDtb() {
  if (!state.bootRoot) {
    showToast("Nenhuma partição Boot selecionada.", "warn");
    return;
  }
  try {
    const res = await apiClient.backupBootDtb(state.bootRoot);
    await loadBackupSummary();
    renderHomeSummary();
    showToast(`Backup salvo (${res.file_count} arquivos) em ${res.backup_path}`, "ok");
  } catch (err) {
    showToast(`Backup falhou: ${err.message}`, "danger");
  }
}
