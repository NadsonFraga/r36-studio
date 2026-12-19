/* R36Studio — OS Catalog, Assisted Flashers (Rufus / Imager), System Snapshot & Custom GitHub OS */

import {
  apiClient,
  buildInjectDtbPayload,
  buildSystemSnapshotPayload,
} from "../api.js";
import { escapeHtml, formatBytes } from "../format.js";
import { ensureOsJobsPolling, pollOsJobs } from "../jobs.js";
import { state } from "../state.js";
import { askConfirm, openExternalUrl, showToast } from "../ui-helpers.js";
import { cleanSdDoctorDisk, loadSdDoctorDisks, setSdDoctorDisks } from "./sd-doctor.js";

let _assistedFlashers = null;

export async function loadOsCatalog() {
  const family = state.diagnostic?.hardware_family || "unknown";
  try {
    state.osCatalog = await apiClient.getOsCatalog(family);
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

export function renderOsTab() {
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
        const groups =
          Array.isArray(rel.asset_groups) && rel.asset_groups.length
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
                      ${firstUrl ? `<button class="btn btn-surface btn-sm" data-open-url="${escapeHtml(g.is_multipart ? rel.release_url || firstUrl : firstUrl)}">${g.is_multipart ? "Release ↗" : "Navegador ↗"}</button>` : ""}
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
        const rel = await apiClient.getOsRelease(repo, true);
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
      await apiClient.deleteCustomOsRepo(btn.dataset.delCustomOs);
      showToast("Repositório removido.");
      await loadOsCatalog();
    });
  });
}

export async function loadRemovableDisks() {
  const sel = document.getElementById("os-flash-disk-select");
  if (!sel) return [];
  sel.innerHTML = `<option value="">Buscando cartões SD removíveis...</option>`;
  try {
    const res = await apiClient.getRemovableDisks();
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
  } catch {
    sel.innerHTML = `<option value="">Erro ao listar unidades removíveis</option>`;
    return [];
  }
}

export async function startOsImageDownload(url, filename) {
  try {
    await apiClient.downloadOsImage(url, filename);
    showToast(`Baixando ${filename}...`);
    await pollOsJobs();
    ensureOsJobsPolling();
  } catch (err) {
    showToast(`Erro ao baixar imagem: ${err.message}`);
  }
}

export async function startOsBundleDownload(repoKey, groupIdx) {
  const rel = state.osReleases[repoKey];
  const group = rel?.asset_groups?.[groupIdx];
  if (!group || !group.parts?.length) {
    showToast("Grupo de download não encontrado. Atualize a release e tente novamente.");
    return;
  }
  try {
    await apiClient.downloadOsBundle({
      bundle_name: group.base_name,
      parts: group.parts.map((p) => ({
        url: p.download_url,
        filename: p.name,
        size_bytes: p.size_bytes || 0,
      })),
      auto_extract: true,
      delete_parts_after_extract: true,
    });
    showToast(`Baixando ${group.base_name} (${group.part_count} partes)...`);
    await pollOsJobs();
    ensureOsJobsPolling();
  } catch (err) {
    showToast(`Erro ao baixar partes: ${err.message}`);
  }
}

export async function loadAssistedFlashers() {
  const box = document.getElementById("os-external-flashers-box");
  if (!box) return;
  try {
    _assistedFlashers = await apiClient.getOsFlashers();
    renderAssistedFlashersUI();
  } catch (err) {
    box.innerHTML = `<div class="empty-inline">Erro ao detectar gravadores externos: ${escapeHtml(err.message)}</div>`;
  }
}

export function renderAssistedFlashersUI() {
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
        .map(
          (b) =>
            `<option value="${escapeHtml(b.path)}">${escapeHtml(b.name)} (${escapeHtml(b.created_display)} · ${escapeHtml((b.dtb_files || []).join(", "))})</option>`
        )
        .join("");
      if (prevVal && backups.some((b) => b.path === prevVal)) dtbSel.value = prevVal;
    }
  }
}

export async function downloadPortableRufus(btn) {
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Baixando Rufus...";
  try {
    const res = await apiClient.downloadPortableRufus();
    showToast(`Rufus portátil baixado: ${res.name}`);
    await loadAssistedFlashers();
  } catch (err) {
    showToast(err.message);
    btn.disabled = false;
    btn.textContent = old;
  }
}

export async function prepareAssistedFlashDtb() {
  const statusEl = document.getElementById("os-prepare-status");
  if (!state.bootRoot) {
    showToast("Nenhuma partição BOOT detectada agora. Conecte o SD ou reescaneie primeiro.");
    return;
  }
  try {
    const res = await apiClient.prepareAssistedFlash(state.bootRoot);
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

export async function prepareAssistedFlashClean() {
  const diskVal = document.getElementById("os-flash-disk-select")?.value;
  if (!diskVal) {
    showToast("Selecione um cartão SD na Etapa 1 primeiro.");
    return;
  }
  const diskNum = Number(diskVal);
  const res = await apiClient.getSdDoctorDisks();
  setSdDoctorDisks(res.disks || []);
  await cleanSdDoctorDisk(diskNum);
  await loadRemovableDisks();
}

export async function launchAssistedFlasher(tool) {
  const imagePath = document.getElementById("os-flash-image-input")?.value.trim() || "";
  try {
    const res = await apiClient.launchAssistedFlasher({ tool, image_path: imagePath, reveal_image: true });
    showToast(res.message || "Gravador externo aberto!");
  } catch (err) {
    showToast(`Erro ao abrir gravador: ${err.message}`);
  }
}

export async function injectAssistedDtb(allowMismatch = false) {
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
    const res = await apiClient.injectAssistedDtb(
      buildInjectDtbPayload({
        dtbBackupDir: dtbDir,
        bootRoot: state.bootRoot,
        allowMismatch,
        expectedBootMediaToken: state.bootMediaToken || "",
      })
    );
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

export async function copyAssistedImagePath() {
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

export async function startSystemSnapshotFromBackup(stayInWizard = false) {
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
    await apiClient.startOsSnapshot(
      buildSystemSnapshotPayload({
        disk: target,
        destinationDir: destDir || null,
      })
    );
    showToast("Confirme o UAC para iniciar a cópia do sistema.");
    await pollOsJobs();
    ensureOsJobsPolling();
  } catch (err) {
    showToast(`Erro ao iniciar cópia do sistema: ${err.message}`);
  }
}

export async function addCustomGithubOs() {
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
    const res = await apiClient.addCustomOsRepo({ repo_url: repoUrl, target_hardware: [target] });
    state.osReleases[res.release.repo.toLowerCase()] = res.release;
    input.value = "";
    showToast(`Adicionado "${res.entry.name}" (${res.release.tag_name || "sem release"})!`);
    state.osTab = "compatible";
    document
      .querySelectorAll("[data-os-tab]")
      .forEach((t) => t.classList.toggle("active", t.dataset.osTab === "compatible"));
    await loadOsCatalog();
  } catch (err) {
    showToast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
}
