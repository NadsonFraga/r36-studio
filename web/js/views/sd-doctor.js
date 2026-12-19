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
import { runBlockingOperation } from "../loaders.js";
import { state } from "../state.js";
import { askConfirm, showToast } from "../ui-helpers.js";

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
    const res = await runBlockingOperation(
      {
        title: "Inspeção profunda do disco",
        message: `Lendo assinaturas e geometria de partições do Disco ${diskNumber} em modo somente leitura.`,
        hint: "Aguardando resposta do Windows (UAC). Não remova o cartão SD.",
        abxyColors: state.config?.abxy_colors || "accent",
      },
      () => apiClient.inspectSdDoctorDisk(diskNumber)
    );
    if (res?.disk) {
      _sdDoctorDisks = _sdDoctorDisks.map((d) => (d.disk_number === diskNumber ? res.disk : d));
      renderSdDoctorUI();
      showToast(`Inspeção profunda concluída no Disco ${diskNumber}.`, "ok");
    }
  } catch (err) {
    showToast(`Inspeção cancelada ou falhou: ${err.message}`, "danger");
    btn.disabled = false;
    btn.textContent = old;
  }
}

export async function unlockSdDoctorPartition(diskNumber, partNumber, btn) {
  const disk = _sdDoctorDisks.find((d) => d.disk_number === diskNumber);
  const part = (disk?.partitions || []).find((p) => Number(p.number) === Number(partNumber));
  const ok = await askConfirm({
    title: `Destravar Partição ${partNumber} no Windows`,
    message:
      "Esta operação ajusta apenas o tipo e os atributos da partição (MBR/GPT) e atribui uma letra de unidade no Windows, sem formatar nem apagar dados.\n\nO Windows solicitará confirmação de Administrador (UAC).",
    okLabel: "Destravar partição",
    cancelLabel: "Cancelar",
    variant: "warn",
    details: [
      { label: "Disco físico", value: `Disco ${diskNumber}` },
      { label: "Modelo", value: disk?.friendly_name || "Disco externo" },
      { label: "Partição", value: `Partição ${partNumber}` },
      ...(part?.size ? [{ label: "Tamanho", value: formatBytes(part.size) }] : []),
    ],
  });
  if (!ok) return;

  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Destravando...";
  try {
    const res = await runBlockingOperation(
      {
        title: "Destravando partição no Windows",
        message: `Atualizando atributos da Partição ${partNumber} no Disco ${diskNumber} e solicitando montagem.`,
        hint: "Aguardando resposta do Windows (UAC). Não remova o cartão SD.",
        abxyColors: state.config?.abxy_colors || "accent",
      },
      () =>
        apiClient.unlockSdDoctorPartition(
          buildSdDoctorUnlockPayload({
            disk,
            part,
            diskNumber,
            partitionNumber: partNumber,
          })
        )
    );
    if (res?.disk) {
      _sdDoctorDisks = _sdDoctorDisks.map((d) => (d.disk_number === diskNumber ? res.disk : d));
      renderSdDoctorUI();
    }
    const letterTxt = res?.drive_letter ? ` (${res.drive_letter})` : "";
    showToast(`Partição ${partNumber} destravada com sucesso${letterTxt}.`, "ok");
    await scanDrives();
  } catch (err) {
    showToast(`Erro ao destravar partição: ${err.message}`, "danger");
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
  const expectedPhrase = needsExtra ? buildCleanDiskConfirmationPhrase(disk.disk_number) : "";

  const riskLines = needsExtra
    ? [
        "",
        "Atenção adicional (alto risco):",
        ...(reasons.length
          ? reasons.map((r) => `- ${r}`)
          : ["- Disco acima de 256 GiB ou possível unidade externa pessoal."]),
      ].join("\n")
    : "";

  const confirmed = await askConfirm({
    title: "Limpar disco físico (diskpart clean)",
    message:
      "Esta ação removerá a tabela de partições (MBR e GPT primário/backup) para preparar o cartão SD antes da gravação no Rufus ou Raspberry Pi Imager. Todos os dados armazenados neste disco serão apagados permanentemente." +
      riskLines,
    okLabel: "Limpar disco",
    cancelLabel: "Cancelar",
    variant: "danger",
    requiredPhrase: expectedPhrase,
    details: [
      { label: "Disco físico", value: `Disco ${disk.disk_number}` },
      { label: "Modelo", value: disk.friendly_name || "Disco externo" },
      { label: "Capacidade", value: `${formatBytes(disk.size_bytes)} (${disk.size_bytes} bytes)` },
      { label: "Barramento", value: `${disk.bus_type} (${disk.media_type || "Unspecified"})` },
      { label: "Letras atuais", value: letters },
    ],
  });
  if (!confirmed) return;

  const confirmPhrase = needsExtra ? expectedPhrase : "";
  if (needsExtra && !isValidCleanDiskConfirmation(disk.disk_number, confirmPhrase)) {
    showToast("Limpeza cancelada na confirmação reforçada.", "warn");
    return;
  }

  try {
    const res = await runBlockingOperation(
      {
        title: "Executando limpeza do disco",
        message: `Removendo tabela de partições do Disco ${disk.disk_number} via diskpart clean.`,
        hint: "Aguardando resposta do Windows (UAC). Não remova o cartão SD.",
        abxyColors: state.config?.abxy_colors || "accent",
      },
      () =>
        apiClient.cleanSdDoctorDisk(
          buildSdDoctorCleanPayload({
            disk,
            confirmRiskyDisk: needsExtra,
            confirmationPhrase: confirmPhrase,
          })
        )
    );
    showToast(res?.message || `Disco ${diskNumber} limpo com sucesso.`, "ok");
    await loadSdDoctorDisks();
    await scanDrives();
  } catch (err) {
    showToast(`Limpeza cancelada ou falhou: ${err.message}`, "danger");
  }
}
