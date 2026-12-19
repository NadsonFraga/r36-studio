/* R36Studio — SD Partition Doctor (inspect, unlock, clean) */

import {
  apiClient,
  buildCleanDiskConfirmationPhrase,
  buildSdDoctorCleanPayload,
  buildSdDoctorUnlockPayload,
  isValidCleanDiskConfirmation,
} from "../api.js";
import { scanDrives } from "../drive-watcher.js";
import { escapeHtml, formatBytes } from "../format.js";
import { showToast } from "../ui-helpers.js";

let _sdDoctorDisks = [];

export function setSdDoctorDisks(disks) {
  _sdDoctorDisks = Array.isArray(disks) ? disks : [];
}

export async function loadSdDoctorDisks() {
  const container = document.getElementById("sd-doctor-disks-container");
  if (!container) return;
  container.innerHTML = `<div class="empty-inline">Escaneando discos externos USB/SD...</div>`;
  try {
    const res = await apiClient.getSdDoctorDisks();
    _sdDoctorDisks = res.disks || [];
    renderSdDoctorUI();
  } catch (err) {
    container.innerHTML = `<div class="empty-inline">Erro ao listar discos: ${escapeHtml(err.message)}</div>`;
  }
}

export function renderSdDoctorUI() {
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

export async function inspectSdDoctorDisk(diskNumber, btn) {
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Inspecionando...";
  try {
    const res = await apiClient.inspectSdDoctorDisk(diskNumber);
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

export async function unlockSdDoctorPartition(diskNumber, partNumber, btn) {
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
    const res = await apiClient.unlockSdDoctorPartition(
      buildSdDoctorUnlockPayload({
        disk,
        part,
        diskNumber,
        partitionNumber: partNumber,
      })
    );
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

export async function cleanSdDoctorDisk(diskNumber) {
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
    const expectedPhrase = buildCleanDiskConfirmationPhrase(disk.disk_number);
    const typed = window.prompt(
      `Confirmação reforçada obrigatória: digite ${expectedPhrase} para confirmar a limpeza do disco '${disk.friendly_name}':`
    );
    confirmPhrase = (typed || "").trim();
    if (!isValidCleanDiskConfirmation(disk.disk_number, confirmPhrase)) {
      showToast("Limpeza cancelada na confirmação reforçada.");
      return;
    }
  }

  try {
    const res = await apiClient.cleanSdDoctorDisk(
      buildSdDoctorCleanPayload({
        disk,
        confirmRiskyDisk: needsExtra,
        confirmationPhrase: confirmPhrase,
      })
    );
    showToast(res.message || `Disco ${diskNumber} limpo com sucesso!`);
    await loadSdDoctorDisks();
    await scanDrives();
  } catch (err) {
    showToast(`Limpeza cancelada/falhou: ${err.message}`);
  }
}
