/* R36Studio — Pending changes queue & review modal */

import { apiClient, buildApplyChangesPayload } from "../api.js";
import { escapeHtml, formatBytes, pendingKey, prettyRomTitle } from "../format.js";
import { state } from "../state.js";
import { askConfirm, showToast } from "../ui-helpers.js";
import { loadSystems, renderGames } from "./library.js";

export function buildStagedImportGame(imp) {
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

export function getStagedImportGamesForCurrentView() {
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

export function getPendingForGame(systemId, sysRel) {
  const lower = sysRel.toLowerCase();
  return {
    del: state.pendingChanges.find(
      (c) => c.action === "delete_rom" && c.system_id === systemId && c.filename.toLowerCase() === lower
    ),
    cov: state.pendingChanges.find(
      (c) => c.action === "scrape_cover" && c.system_id === systemId && c.filename.toLowerCase() === lower
    ),
    edit: state.pendingChanges.find(
      (c) => c.action === "edit_metadata" && c.system_id === systemId && c.filename.toLowerCase() === lower
    ),
    imp: state.pendingChanges.find(
      (c) => c.action === "import_rom" && c.system_id === systemId && c.filename.toLowerCase() === lower
    ),
  };
}

export function addPendingChange(changeObj, rerender = true) {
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

export function removePendingChangeById(changeId) {
  state.pendingChanges = state.pendingChanges.filter((c) => c.id !== changeId);
  updatePendingUI();
  renderGames();
  if (!document.getElementById("changes-modal").classList.contains("hidden")) {
    renderChangesModalList();
    if (!state.pendingChanges.length) closeChangesModal();
  }
}

export async function discardAllPendingChanges() {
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

export function updatePendingUI() {
  const count = state.pendingChanges.length;
  document.getElementById("btn-top-pending").classList.toggle("hidden", count === 0);
  document.getElementById("nav-pending-badge").classList.toggle("hidden", count === 0);
  document.getElementById("nav-pending-badge").textContent = String(count);
  document.getElementById("top-pending-text").textContent =
    count === 1 ? "1 alteração · Revisar e Salvar" : `${count} alterações · Revisar e Salvar`;
}

export function openChangesModal() {
  if (!state.pendingChanges.length) {
    showToast("Nenhuma alteração pendente.");
    return;
  }
  renderChangesModalList();
  document.getElementById("changes-modal").classList.remove("hidden");
}

export function closeChangesModal() {
  document.getElementById("changes-modal").classList.add("hidden");
}

export function renderChangesModalList() {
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

export async function applyPendingChanges() {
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
        await apiClient.importRoms(form);
        okCount += 1;
        doneIds.add(imp.id);
      } catch (err) {
        failCount += 1;
        showToast(`Erro ao importar ${imp.filename}: ${err.message}`);
      }
    }

    if (jsonChanges.length) {
      const res = await apiClient.applyChanges(
        buildApplyChangesPayload({
          romRoot: state.romRoot,
          profileId: state.profileId || null,
          expectedRomMediaToken: state.romMediaToken || "",
          changes: jsonChanges,
        })
      );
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
