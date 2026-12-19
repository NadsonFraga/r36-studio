/* R36Studio — Home dashboard, DTB diagnostics, Linux partition modal & offline DTB tester */

import { apiClient } from "../api.js";
import { updateEjectButtonUI } from "../drive-watcher.js";
import { consoleIcon, escapeHtml, foldSearchText, formatBytes, labelOf } from "../format.js";
import { switchView } from "../navigation.js";
import { state } from "../state.js";
import { pickFolder, showToast } from "../ui-helpers.js";
import { loadSystems, renderConsolesGrid, selectRomRoot } from "./library.js";

export async function selectBootRoot(path, label = "", rerenderHome = true) {
  if (!path) return;
  state.bootRoot = path;
  state.bootLabel = label;
  updateEjectButtonUI();
  try {
    state.diagnostic = await apiClient.analyzeBoot(path, label);
    if (rerenderHome) renderHomeSummary();
  } catch (err) {
    showToast(`Diagnóstico: ${err.message}`);
  }
}

export async function loadBackupSummary() {
  try {
    state.backupSummary = await apiClient.getBackupSummary();
  } catch {
    state.backupSummary = null;
  }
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

export async function runLinuxPartitionRead() {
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
    const report = await apiClient.readLinuxPartition(drv);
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

export function renderHomeSummary() {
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
  const activeConsoles = state.systemsData ? state.systemsData.systems.filter((s) => s.game_count > 0).length : 0;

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
    if (p) {
      await selectRomRoot(p);
      switchView("library-consoles");
    }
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

export async function testUploadedDtbFile(file) {
  if (!file) return;
  const resultBox = document.getElementById("dtb-tester-result");
  const clearBtn = document.getElementById("btn-dtb-test-clear");
  resultBox.classList.remove("hidden");
  resultBox.innerHTML = `<div class="small muted">Analisando ${escapeHtml(file.name)}...</div>`;

  try {
    const form = new FormData();
    form.append("file", file);
    const res = await apiClient.analyzeDtbUpload(form);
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

export function openDtbModal() {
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

export function closeDtbModal() {
  document.getElementById("dtb-modal").classList.add("hidden");
}

export function openLinuxSystemsModal() {
  if (!state.linuxReport?.systems?.length) {
    showToast("Escaneie a partição Linux primeiro.");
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

export async function backupBootDtb() {
  if (!state.bootRoot) {
    showToast("Nenhuma partição Boot selecionada.");
    return;
  }
  try {
    const res = await apiClient.backupBootDtb(state.bootRoot);
    await loadBackupSummary();
    renderHomeSummary();
    showToast(`Backup salvo (${res.file_count} arquivos) em ${res.backup_path}`);
  } catch (err) {
    showToast(`Backup falhou: ${err.message}`);
  }
}
