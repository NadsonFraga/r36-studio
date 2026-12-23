/* R36Studio — Shared Offline .dtb Tester Component (D2 Tech Modal & future D8 SD Card) */

import { apiClient } from "./api.js";
import { escapeHtml, labelOf } from "./format.js";
import { state } from "./state.js";
import { showToast } from "./ui-helpers.js";

function renderDtbResultHtml(res) {
  const dtb = res?.dtb || {};
  const compat = (res?.compatibility_matrix || []).filter(
    (c) => c.status === "recommended" || c.status === "compatible"
  );
  const compatHtml = compat.length
    ? compat
        .map(
          (c) =>
            `<button type="button" class="field-chip clickable ${c.status === "recommended" ? "strong" : ""}" data-dtb-test-open-catalog>${escapeHtml(c.name)}</button>`
        )
        .join("")
    : `<span class="small muted">Nenhum sistema compatível</span>`;

  const driverText = dtb.panel_drivers?.join(", ") || res?.panel_summary || "Não identificado";

  return `
    <div class="tech-kv-grid dtb-tester-kv">
      <div class="tech-kv-item">
        <span class="tech-kv-label">Arquivo</span>
        <div class="tech-kv-value"><code>${escapeHtml(dtb.filename || "arquivo.dtb")}</code> <span class="small muted">· ${escapeHtml(labelOf("match_type", dtb.match_type))}</span></div>
      </div>
      <div class="tech-kv-item">
        <span class="tech-kv-label">Classificação</span>
        <div class="tech-kv-value"><strong>${escapeHtml(res?.classification || "Não identificado")}</strong></div>
      </div>
      <div class="tech-kv-item">
        <span class="tech-kv-label">Painel / Driver</span>
        <div class="tech-kv-value"><code>${escapeHtml(driverText)}</code></div>
      </div>
      <div class="tech-kv-item">
        <span class="tech-kv-label">Hash MD5</span>
        <div class="tech-kv-value dtb-tester-md5-row">
          <code class="num">${escapeHtml(dtb.md5 || "—")}</code>
          ${dtb.md5 ? `<button type="button" class="btn btn-ghost btn-sm" data-dtb-test-copy-md5="${escapeHtml(dtb.md5)}">Copiar</button>` : ""}
        </div>
      </div>
    </div>
    <div class="dtb-tester-compat">
      <span class="tech-kv-label">Sistemas compatíveis</span>
      <div class="chip-row">${compatHtml}</div>
    </div>
  `;
}

export function mountDtbTester(containerEl, { onOpenCatalog } = {}) {
  if (!containerEl) return { destroy() {} };

  containerEl.innerHTML = `
    <div class="dtb-tester-widget">
      <div class="dtb-tester-drop" tabindex="0" role="button" aria-label="Arrastar ou selecionar arquivo .dtb">
        <div class="dtb-tester-drop-copy">
          <span class="small">Arraste um arquivo <code>.dtb</code> aqui ou selecione do computador.</span>
          <span class="small muted">Análise local, sem conexão com o cartão SD.</span>
        </div>
        <div class="dtb-tester-drop-actions">
          <button type="button" class="btn btn-ghost btn-sm hidden" data-dtb-clear>Limpar</button>
          <button type="button" class="btn btn-surface btn-sm" data-dtb-pick>Selecionar .dtb</button>
          <input type="file" accept=".dtb" hidden data-dtb-input />
        </div>
      </div>
      <div class="dtb-tester-output hidden" data-dtb-output></div>
    </div>
  `;

  const dropEl = containerEl.querySelector(".dtb-tester-drop");
  const pickBtn = containerEl.querySelector("[data-dtb-pick]");
  const clearBtn = containerEl.querySelector("[data-dtb-clear]");
  const inputEl = containerEl.querySelector("[data-dtb-input]");
  const outputEl = containerEl.querySelector("[data-dtb-output]");

  const renderResult = (res) => {
    if (!outputEl || !clearBtn) return;
    if (!res) {
      outputEl.classList.add("hidden");
      outputEl.innerHTML = "";
      clearBtn.classList.add("hidden");
      return;
    }
    outputEl.classList.remove("hidden");
    clearBtn.classList.remove("hidden");
    outputEl.innerHTML = renderDtbResultHtml(res);

    outputEl.querySelectorAll("[data-dtb-test-open-catalog]").forEach((btn) => {
      btn.addEventListener("click", () => onOpenCatalog?.());
    });
    outputEl.querySelectorAll("[data-dtb-test-copy-md5]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const md5 = btn.dataset.dtbTestCopyMd5;
        if (!md5) return;
        try {
          await navigator.clipboard.writeText(md5);
          showToast(`MD5 copiado: ${md5}`, "ok");
        } catch {
          showToast(md5, "accent");
        }
      });
    });
  };

  const analyzeFile = async (file) => {
    if (!file || !outputEl) return;
    outputEl.classList.remove("hidden");
    outputEl.innerHTML = `<div class="small muted">Analisando ${escapeHtml(file.name)}...</div>`;
    try {
      const form = new FormData();
      form.append("file", file);
      const res = await apiClient.analyzeDtbUpload(form);
      state.dtbTestResult = res;
      renderResult(res);
    } catch (err) {
      outputEl.innerHTML = `<div class="notice danger"><span>Não foi possível analisar o arquivo: ${escapeHtml(err.message)}</span></div>`;
      clearBtn?.classList.remove("hidden");
    }
  };

  pickBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    inputEl?.click();
  });

  clearBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    state.dtbTestResult = null;
    renderResult(null);
  });

  inputEl?.addEventListener("change", (e) => {
    if (e.target.files?.[0]) analyzeFile(e.target.files[0]);
    inputEl.value = "";
  });

  dropEl?.addEventListener("click", (e) => {
    if (e.target.closest("button")) return;
    inputEl?.click();
  });

  dropEl?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      inputEl?.click();
    }
  });

  dropEl?.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropEl.classList.add("dragover");
  });

  dropEl?.addEventListener("dragleave", () => {
    dropEl.classList.remove("dragover");
  });

  dropEl?.addEventListener("drop", (e) => {
    e.preventDefault();
    dropEl.classList.remove("dragover");
    if (e.dataTransfer?.files?.[0]) analyzeFile(e.dataTransfer.files[0]);
  });

  if (state.dtbTestResult) {
    renderResult(state.dtbTestResult);
  }

  return {
    destroy() {
      if (containerEl) containerEl.innerHTML = "";
    },
  };
}
