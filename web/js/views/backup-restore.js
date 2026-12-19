/* R36Studio — Universal Modular Backup, Restore & 4-Step OS Upgrade Wizard */

import {
  apiClient,
  buildBackupRestorePayload,
  buildBackupStartPayload,
} from "../api.js";
import { escapeHtml, formatBytes } from "../format.js";
import { ensureBackupJobsPolling, pollBackupJobs } from "../jobs.js";
import { loadWizardState, saveWizardState, state } from "../state.js";
import { askConfirm, showToast } from "../ui-helpers.js";
import { loadRemovableDisks, renderOsTab, startSystemSnapshotFromBackup } from "./os-catalog.js";

export function setSystemSubtab(tabKey) {
  state.backup.tab = tabKey;
  document
    .querySelectorAll("[data-backup-tab]")
    .forEach((t) => t.classList.toggle("active", t.dataset.backupTab === tabKey));
  document.getElementById("backup-pane-wizard").classList.toggle("hidden", tabKey !== "wizard");
  document.getElementById("backup-pane-create").classList.toggle("hidden", tabKey !== "create");
  document.getElementById("backup-pane-restore").classList.toggle("hidden", tabKey !== "restore");
  document.getElementById("backup-pane-os").classList.toggle("hidden", tabKey !== "os");
  if (tabKey === "wizard") renderWizardUI();
  if (tabKey === "os") renderOsTab();
}

export async function loadBackupSources() {
  const modGrid = document.getElementById("backup-modules-grid");
  const conGrid = document.getElementById("backup-consoles-grid");
  const btn = document.getElementById("btn-backup-rescan");
  if (!modGrid || !conGrid) return;

  const targetEl = document.getElementById("restore-target-info");
  if (targetEl) {
    targetEl.textContent =
      [state.bootRoot ? `BOOT: ${state.bootRoot}` : "", state.romRoot ? `ROMS: ${state.romRoot}` : ""]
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
    const data = await apiClient.scanBackup(qs);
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

export function applyBackupPreset(preset) {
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
    document.querySelectorAll("[data-bkp-mod]").forEach((cb) => {
      cb.checked = !cb.disabled && cb.dataset.bkpMod === "dtb";
    });
    document.querySelectorAll("[data-bkp-con]").forEach((cb) => {
      cb.checked = false;
    });
  } else if (preset === "games") {
    const wanted = new Set(["dtb", "bios", "saves", "ports", "themes"]);
    document.querySelectorAll("[data-bkp-mod]").forEach((cb) => {
      cb.checked = !cb.disabled && wanted.has(cb.dataset.bkpMod);
    });
    document.querySelectorAll("[data-bkp-con]").forEach((cb) => {
      cb.checked = true;
    });
    document.getElementById("backup-inc-images").checked = true;
    document.getElementById("backup-inc-videos").checked = false;
  } else if (preset === "full") {
    document.querySelectorAll("[data-bkp-mod]").forEach((cb) => {
      cb.checked = !cb.disabled;
    });
    document.querySelectorAll("[data-bkp-con]").forEach((cb) => {
      cb.checked = true;
    });
    document.getElementById("backup-inc-images").checked = true;
    document.getElementById("backup-inc-videos").checked = true;
  }
  recalcBackupEstimatedSize();
}

export function setWizardStep(step) {
  const ws = state.wizard || loadWizardState();
  ws.step = Math.min(4, Math.max(1, Number(step) || 1));
  saveWizardState(ws);
  renderWizardUI();
}

export function renderWizardUI() {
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

  const data = state.backup.scanData;
  const szEl = document.getElementById("wiz-games-size");
  if (szEl && data) {
    const modSum = (data.modules || [])
      .filter((m) => m.available && m.id !== "boot")
      .reduce((a, m) => a + (m.size_bytes || 0), 0);
    const conSum = (data.consoles || []).reduce(
      (a, c) => a + (c.roms_bytes || 0) + (c.saves_bytes || 0) + (c.images_bytes || 0),
      0
    );
    szEl.textContent = formatBytes(modSum + conSum);
  }
  const s1 = document.getElementById("wiz-s1-status");
  if (s1) s1.textContent = ws.done[1] ? "✓ Concluído" : "Pendente";
  const s2 = document.getElementById("wiz-s2-status");
  if (s2) s2.textContent = ws.done[2] ? "✓ Gravado" : "Pendente";
  const s3 = document.getElementById("wiz-s3-status");
  if (s3) s3.textContent = ws.done[3] ? "✓ Pronto" : state.romRoot ? "SD conectado" : "Aguardando SD";
  const s4 = document.getElementById("wiz-s4-status");
  if (s4) s4.textContent = ws.done[4] ? "✓ Restaurado" : "Pronto";

  const imgIn = document.getElementById("wiz-image-input");
  if (imgIn && ws.imagePath && !imgIn.value) imgIn.value = ws.imagePath;
  const bkpIn = document.getElementById("wiz-restore-path");
  if (bkpIn && ws.backupPath) bkpIn.value = ws.backupPath;
  if (ws.step === 2) loadWizardDisks();
}

export async function loadWizardDisks() {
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

export async function startWizardGamesBackup() {
  const data = state.backup.scanData;
  if (!data) return;
  const dest = document.getElementById("backup-dest-input")?.value.trim() || data?.default_destination || "";
  const modules = (data.modules || []).filter((m) => m.available && m.id !== "boot").map((m) => m.id);
  const consoleIds = (data.consoles || []).map((c) => c.id);
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  const name = `R36S_Upgrade_${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  try {
    const job = await apiClient.startBackup(
      buildBackupStartPayload({
        destinationDir: dest,
        backupName: name,
        outputFormat: "folder",
        bootRoot: state.bootRoot || null,
        romRoot: state.romRoot || null,
        profileId: state.profileId || null,
        modules,
        consoleIds,
        includeImages: true,
        includeVideos: false,
        diagnostic: state.diagnostic,
        linuxReport: state.linuxReport,
      })
    );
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

export async function runWizardStep1() {
  const incGames = !!document.getElementById("wiz-inc-games")?.checked;
  const incSys = !!document.getElementById("wiz-inc-sys")?.checked;
  if (!incGames && !incSys) {
    showToast("Marque pelo menos uma opção ou clique em Avançar.");
    return;
  }

  if (incSys) {
    const ws = state.wizard || loadWizardState();
    ws.queuedGamesBackup = !!incGames;
    saveWizardState(ws);
    await startSystemSnapshotFromBackup(true);
    return;
  }
  if (incGames) {
    await startWizardGamesBackup();
  }
}

export async function runWizardStep2() {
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

export async function runWizardStep4() {
  const src = document.getElementById("wiz-restore-path").value.trim();
  if (!src) {
    showToast("Selecione a pasta ou arquivo .ZIP de backup.");
    return;
  }
  if (!state.romRoot) {
    showToast("Conecte o cartão SD com o novo sistema primeiro.");
    return;
  }
  try {
    const info = await apiClient.inspectBackup(src);
    const safeMods = (info.modules || []).map((m) => m.id).filter((id) => id !== "dtb" && id !== "boot");
    const consoles = (info.consoles || []).map((c) => c.id);
    if (!safeMods.length && !consoles.length) {
      showToast("Nenhum jogo ou módulo portável encontrado neste backup.");
      return;
    }
    await apiClient.restoreBackup(
      buildBackupRestorePayload({
        sourcePath: src,
        bootRoot: state.bootRoot || null,
        romRoot: state.romRoot || null,
        profileId: state.profileId || null,
        modules: safeMods,
        consoleIds: consoles,
        diagnostic: state.diagnostic,
        linuxReport: state.linuxReport,
        allowHardwareMismatch: false,
        expectedRomMediaToken: state.romMediaToken || "",
        expectedBootMediaToken: state.bootMediaToken || "",
        resume: true,
      })
    );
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

export function renderBackupCreateUI() {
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

export function recalcBackupEstimatedSize() {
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

export async function startModularBackup() {
  const modules = Array.from(document.querySelectorAll("[data-bkp-mod]:checked")).map((cb) => cb.dataset.bkpMod);
  const consoleIds = Array.from(document.querySelectorAll("[data-bkp-con]:checked")).map((cb) => cb.dataset.bkpCon);
  if (!modules.length && !consoleIds.length) {
    showToast("Selecione pelo menos um módulo ou console.");
    return;
  }
  const dest = document.getElementById("backup-dest-input").value.trim();
  const name = document.getElementById("backup-name-input").value.trim();
  const fmt = document.getElementById("backup-format-select").value || "folder";
  try {
    await apiClient.startBackup(
      buildBackupStartPayload({
        destinationDir: dest,
        backupName: name,
        outputFormat: fmt,
        bootRoot: state.bootRoot || null,
        romRoot: state.romRoot || null,
        profileId: state.profileId || null,
        modules,
        consoleIds,
        includeImages: !!document.getElementById("backup-inc-images")?.checked,
        includeVideos: !!document.getElementById("backup-inc-videos")?.checked,
        diagnostic: state.diagnostic,
        linuxReport: state.linuxReport,
      })
    );
    showToast("Backup iniciado!");
    await pollBackupJobs();
    ensureBackupJobsPolling();
  } catch (err) {
    showToast(`Erro no backup: ${err.message}`);
  }
}

export async function inspectRestoreSource(path) {
  if (!path) return;
  document.getElementById("restore-source-input").value = path;
  const metaRow = document.getElementById("restore-meta-row");
  const hwWarn = document.getElementById("restore-hw-warn");
  const wrap = document.getElementById("restore-content-wrap");
  try {
    const info = await apiClient.inspectBackup(path);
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

export async function startModularRestore() {
  const src = document.getElementById("restore-source-input").value.trim();
  if (!src) {
    showToast("Selecione a origem do backup.");
    return;
  }
  if (!state.romRoot && !state.bootRoot) {
    showToast("Conecte o cartão SD de destino primeiro.");
    return;
  }
  const modules = Array.from(document.querySelectorAll("[data-rst-mod]:checked")).map((cb) => cb.dataset.rstMod);
  const consoleIds = Array.from(document.querySelectorAll("[data-rst-con]:checked")).map((cb) => cb.dataset.rstCon);
  if (!modules.length && !consoleIds.length) {
    showToast("Selecione pelo menos um módulo ou console para restaurar.");
    return;
  }

  const ok = await askConfirm(
    "Restaurar Backup no Cartão SD",
    `Restaurar ${modules.length} módulo(s) e ${consoleIds.length} console(s) no cartão conectado?`,
    "Restaurar"
  );
  if (!ok) return;

  try {
    await apiClient.restoreBackup(
      buildBackupRestorePayload({
        sourcePath: src,
        bootRoot: state.bootRoot || null,
        romRoot: state.romRoot || null,
        profileId: state.profileId || null,
        modules,
        consoleIds,
        diagnostic: state.diagnostic,
        linuxReport: state.linuxReport,
        allowHardwareMismatch: false,
        expectedRomMediaToken: state.romMediaToken || "",
        expectedBootMediaToken: state.bootMediaToken || "",
        resume: true,
      })
    );
    showToast("Restauração iniciada!");
    await pollBackupJobs();
    ensureBackupJobsPolling();
  } catch (err) {
    showToast(`Erro na restauração: ${err.message}`);
  }
}
