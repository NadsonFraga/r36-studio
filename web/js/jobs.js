/* R36Studio — Unified polling & rendering for PortMaster, Backup/Restore, and OS jobs */

import { apiClient } from "./api.js";
import { computeJobOverallPercent, escapeHtml, formatBytes, formatEta, formatSpeed } from "./format.js";
import { loadWizardState, saveWizardState, state } from "./state.js";
import { revealPath, showToast } from "./ui-helpers.js";

const _jobHooks = {
  loadPortMasterCatalog: null,
  loadPortMasterEnvStatus: null,
  openPortModal: null,
  loadSystems: null,
  renderWizardUI: null,
  startWizardGamesBackup: null,
  setSystemSubtab: null,
  renderOsTab: null,
  onBackupSummaryDirty: null,
};

export function registerJobHooks(hooks) {
  Object.assign(_jobHooks, hooks);
}

/* ==================== PORTMASTER DOWNLOAD JOBS ==================== */

export function ensureDownloadsPolling() {
  if (state.downloadsPollTimer) return;
  state.downloadsPollTimer = setInterval(pollDownloadJobs, 450);
}

export async function pollDownloadJobs() {
  try {
    const res = await apiClient.getPortMasterJobs();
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
      await _jobHooks.loadPortMasterCatalog?.(false);
      await _jobHooks.loadSystems?.(false);
      if (updaterCompleted) await _jobHooks.loadPortMasterEnvStatus?.();
      if (newlyCompletedNeedsFilesSlug && state.romRoot) {
        try {
          const qs = new URLSearchParams({ rom_root: state.romRoot });
          if (state.profileId) qs.set("profile_id", state.profileId);
          const fresh = await apiClient.getPortDetail(newlyCompletedNeedsFilesSlug, qs);
          _jobHooks.openPortModal?.(fresh, true);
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

export function renderJobCardsHtml(jobs) {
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

export function wireDismissJobButtons(container) {
  if (!container) return;
  container.querySelectorAll("[data-dismiss-job]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await apiClient.dismissPortMasterJob(btn.dataset.dismissJob);
      await pollDownloadJobs();
    });
  });
}

export function renderDownloadsUI() {
  const jobs = state.downloadJobs || [];
  const running = jobs.filter((j) => j.status === "running");

  const sbBadge = document.getElementById("nav-downloads-badge");
  const sbLive = document.getElementById("sb-dl-live");
  const sbStatus = document.getElementById("sb-dl-status");
  const sbFill = document.getElementById("sb-dl-bar-fill");

  if (sbBadge) {
    sbBadge.classList.toggle("hidden", jobs.length === 0);
    sbBadge.textContent = running.length ? `${computeJobOverallPercent(running[0])}%` : String(jobs.length);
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

/* ==================== BACKUP & RESTORE JOBS ==================== */

export function ensureBackupJobsPolling() {
  if (state.backup.pollTimer) return;
  state.backup.pollTimer = setInterval(pollBackupJobs, 500);
}

export async function cancelBackupJobById(jobId) {
  const res = await apiClient.cancelBackupJob(jobId);
  await pollBackupJobs();
  return res;
}

export async function pollBackupJobs() {
  try {
    const res = await apiClient.getBackupJobs();
    state.backup.jobs = res.jobs || [];
    let anyRunning = false;
    let restoredDone = false;
    let backupSummaryDirty = false;

    for (const j of state.backup.jobs) {
      if (j.status === "running") anyRunning = true;
      else if (!state.backup.notifiedJobs[j.id]) {
        state.backup.notifiedJobs[j.id] = true;
        if (j.status === "completed" || j.status === "done") {
          showToast(`${j.title} concluído!`, "ok");
          if (j.kind === "restore") restoredDone = true;
          if (j.kind === "backup") backupSummaryDirty = true;
          const ws = state.wizard || loadWizardState();
          if (j.kind === "backup" && ws.pendingBackupJobId === j.id) {
            ws.done[1] = true;
            ws.backupPath = j.output_path || ws.backupPath;
            ws.pendingBackupJobId = null;
            ws.step = 2;
            saveWizardState(ws);
            _jobHooks.renderWizardUI?.();
          }
        } else if (j.status === "failed" || j.status === "error") {
          if (j.kind === "backup") backupSummaryDirty = true;
          showToast(`Erro em ${j.title}: ${j.error}`, "danger");
        } else if (j.status === "cancelled") {
          if (j.kind === "backup") backupSummaryDirty = true;
        }
      }
    }

    renderBackupJobsUI();
    if (backupSummaryDirty) await _jobHooks.onBackupSummaryDirty?.();
    if (restoredDone && state.romRoot) await _jobHooks.loadSystems?.(true);
    if (!anyRunning && state.backup.pollTimer) {
      clearInterval(state.backup.pollTimer);
      state.backup.pollTimer = null;
    }
  } catch {}
}

export function renderBackupJobsUI() {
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
      await apiClient.dismissBackupJob(btn.dataset.bkpDismiss);
      await pollBackupJobs();
    });
  });
}

/* ==================== OS DOWNLOAD & SNAPSHOT JOBS ==================== */

let _osJobsTimer = null;
const _osNotifiedJobs = {};

export function ensureOsJobsPolling() {
  if (_osJobsTimer) return;
  _osJobsTimer = setInterval(pollOsJobs, 600);
}

export async function cancelOsJobById(jobId) {
  const res = await apiClient.cancelOsJob(jobId);
  await pollOsJobs();
  return res;
}

export async function pollOsJobs() {
  try {
    const res = await apiClient.getOsJobs();
    const jobs = res.jobs || [];
    state.osJobs = jobs;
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
            _jobHooks.renderWizardUI?.();
          } else if (j.kind === "system_snapshot" && ws.queuedGamesBackup) {
            ws.queuedGamesBackup = false;
            saveWizardState(ws);
            _jobHooks.startWizardGamesBackup?.();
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

export function renderOsJobsUI(jobs) {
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
        j.bytes_done
          ? j.total_bytes
            ? `${formatBytes(j.bytes_done)} / ${formatBytes(j.total_bytes)}`
            : formatBytes(j.bytes_done)
          : "",
        spd,
        eta ? `${eta} restantes` : "",
      ]
        .filter(Boolean)
        .join(" · ");
      const canUseInFlasher =
        j.status === "completed" && j.output_path && (j.kind === "os_download" || j.kind === "system_snapshot");
      return `
        <div class="dl-job-card">
          <div class="dl-job-top">
            <span class="dl-job-title">${escapeHtml(j.name)}</span>
            <div style="display:flex; align-items:center; gap:6px;">
              ${canUseInFlasher ? `<button class="btn btn-white btn-sm" data-use-os-img="${escapeHtml(j.output_path)}">Usar no Gravador</button>` : ""}
              ${
                j.status === "running"
                  ? `<span class="count-tag">${pct}%</span>${j.kind === "os_download" ? `<button class="btn btn-ghost btn-sm sd-doc-danger-btn" data-cancel-os-job="${escapeHtml(j.id)}">Cancelar</button>` : ""}`
                  : j.status === "completed"
                  ? `<span class="count-tag">✓ Concluído</span><button class="icon-btn" data-dismiss-os-job="${escapeHtml(j.id)}">×</button>`
                  : j.status === "cancelled"
                  ? `<span class="count-tag">Cancelado</span><button class="icon-btn" data-dismiss-os-job="${escapeHtml(j.id)}">×</button>`
                  : `<span class="count-tag" style="color:#ff9c96;">Erro</span><button class="icon-btn" data-dismiss-os-job="${escapeHtml(j.id)}">×</button>`
              }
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
      _jobHooks.setSystemSubtab?.("os");
      state.osTab = "flash";
      document.querySelectorAll("[data-os-tab]").forEach((t) => t.classList.toggle("active", t.dataset.osTab === "flash"));
      _jobHooks.renderOsTab?.();
    });
  });
  wrap.querySelectorAll("[data-cancel-os-job]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      btn.textContent = "Cancelando...";
      await cancelOsJobById(btn.dataset.cancelOsJob);
    });
  });
  wrap.querySelectorAll("[data-dismiss-os-job]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await apiClient.dismissOsJob(btn.dataset.dismissOsJob);
      await pollOsJobs();
    });
  });
}
