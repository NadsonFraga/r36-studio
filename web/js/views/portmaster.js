/* R36Studio — PortMaster store, installed ports, modal & data uploader */

import { API_CONTRACT, apiClient } from "../api.js";
import { escapeHtml, formatBytes } from "../format.js";
import { ensureDownloadsPolling, pollDownloadJobs } from "../jobs.js";
import { switchView } from "../navigation.js";
import { state } from "../state.js";
import { askConfirm, openExternalUrl, revealPath, showToast } from "../ui-helpers.js";
import { closeContextMenu, loadGamesPage, loadSystems, openGamePropertiesDrawer } from "./library.js";

export async function loadPortMasterCatalog(forceRefresh = false) {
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
    const data = await apiClient.getPortMasterCatalog(qs);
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

    document.getElementById("pm-explore-count").textContent = (
      data.total_explore ??
      data.total_catalog ??
      0
    ).toLocaleString("pt-BR");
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

export async function loadPortMasterEnvStatus() {
  const banner = document.getElementById("pm-env-banner");
  if (!banner) return;
  if (!state.romRoot || state.pm.envBannerDismissed) {
    banner.classList.add("hidden");
    return;
  }
  try {
    const qs = new URLSearchParams({ rom_root: state.romRoot });
    if (state.profileId) qs.set("profile_id", state.profileId);
    const env = await apiClient.getPortMasterEnvStatus(qs);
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

export async function startPortMasterOfflineUpdater() {
  if (!state.romRoot) {
    showToast("Conecte o cartão SD primeiro.");
    return;
  }
  try {
    await apiClient.installPortMasterUpdater({ rom_root: state.romRoot, profile_id: state.profileId || null });
    showToast("Baixando PortMaster.zip (24 MB) — acompanhe em Downloads.");
    await pollDownloadJobs();
    ensureDownloadsPolling();
  } catch (err) {
    showToast(`Erro ao baixar atualizador: ${err.message}`);
  }
}

export function renderPortMasterGrid() {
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
        const typeLabel =
          p.installed && p.needs_data_files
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

export function openPmContextMenu(x, y, port) {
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

export function closePmContextMenu() {
  const menu = document.getElementById("pm-context-menu");
  if (menu) menu.classList.add("hidden");
  state.pm.contextPort = null;
}

export async function uninstallPortWithConfirm(port, isLeftoverOnly = false) {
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
    await apiClient.uninstallPort(qs);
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

export async function openPortInLibrary(port) {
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

export async function openGameInPortMaster(game) {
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
      (p.items || []).some((i) => i.toLowerCase() === fnameLower) || (p.title || "").toLowerCase() === titleLower
  );
  if (found) {
    openPortModal(found);
    return;
  }
  state.pm.tab = "explore";
  document.querySelectorAll("[data-pm-tab]").forEach((t) => t.classList.toggle("active", t.dataset.pmTab === "explore"));
  document.getElementById("pm-hide-installed-wrap").classList.remove("hidden");
  document.getElementById("pm-search").value = game.title || "";
  document.getElementById("btn-pm-clear-search").classList.remove("hidden");
  await loadPortMasterCatalog(false);
}

export async function handlePmContextAction(action) {
  const port = state.pm.contextPort;
  closePmContextMenu();
  if (!port) return;
  const pmPageUrl = `https://portmaster.games/detail.html?name=${encodeURIComponent(port.slug)}`;

  if (action === "details") {
    openPortModal(port);
  } else if (action === "install") {
    if (!state.romRoot) {
      showToast("Selecione a pasta de ROMs primeiro.");
      return;
    }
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

export function renderPortMasterPagination() {
  const bar = document.getElementById("pm-pagination");
  bar.classList.toggle("hidden", state.pm.totalPages <= 1);
  document.getElementById("pm-page-info").textContent = `${state.pm.page} / ${state.pm.totalPages}`;
  document.getElementById("btn-pm-prev").disabled = state.pm.page <= 1;
  document.getElementById("btn-pm-next").disabled = state.pm.page >= state.pm.totalPages;
}

export function openPortModal(port, justInstalled = false) {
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
        await apiClient.downloadPortMasterRuntime({
          runtime_name: rt,
          rom_root: state.romRoot,
          profile_id: state.profileId || null,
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
    apiClient
      .getPortDetail(port.slug, qs)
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
      const data = await apiClient.getPortLog(qs);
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
      if (!state.romRoot) {
        showToast("Selecione a pasta de ROMs primeiro.");
        return;
      }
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
        xhr.open("POST", API_CONTRACT.uploadPortData.path);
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
          try {
            data = JSON.parse(xhr.responseText || "{}");
          } catch {}
          if (xhr.status >= 200 && xhr.status < 300) resolve(data);
          else reject(new Error(data.detail || `HTTP ${xhr.status}`));
        };
        xhr.onerror = () => reject(new Error("Falha de rede durante o envio."));
        xhr.send(form);
      });
      if (progPct) progPct.textContent = "100%";
      if (progFill) progFill.style.width = "100%";
      showToast(`${res.saved_count} arquivo(s) copiado(s) para ${res.destination}.`);
      try {
        const qs = new URLSearchParams({ rom_root: state.romRoot });
        if (state.profileId) qs.set("profile_id", state.profileId);
        const fresh = await apiClient.getPortDetail(port.slug, qs);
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
    upBox.addEventListener("dragover", (e) => {
      e.preventDefault();
      upBox.classList.add("dragover");
    });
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

export function closePortModal() {
  document.getElementById("pm-modal").classList.add("hidden");
}

export async function startPortInstallJob(port) {
  try {
    await apiClient.installPortAsync({
      slug: port.slug,
      rom_root: state.romRoot,
      profile_id: state.profileId || null,
    });
    showToast(`Baixando "${port.title}" — acompanhe em Downloads.`);
    await pollDownloadJobs();
    ensureDownloadsPolling();
  } catch (err) {
    showToast(`Falha ao iniciar download: ${err.message}`);
  }
}
