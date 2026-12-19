/* R36Studio — Shared DOM UI helpers (toast, confirm modal, search/zoom/resizers, OS dialogs) */

import { apiClient } from "./api.js";

export function showToast(message) {
  const container = document.getElementById("toast-container");
  if (!container) return;
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => el.remove(), 3600);
}

let _confirmResolve = null;

export function askConfirm(title, message, okLabel = "Confirmar") {
  return new Promise((resolve) => {
    _confirmResolve = resolve;
    document.getElementById("confirm-modal-title").textContent = title;
    document.getElementById("confirm-modal-message").textContent = message;
    document.getElementById("btn-confirm-ok").textContent = okLabel;
    document.getElementById("confirm-modal").classList.remove("hidden");
  });
}

export function closeConfirmModal(accepted) {
  document.getElementById("confirm-modal").classList.add("hidden");
  if (_confirmResolve) {
    const fn = _confirmResolve;
    _confirmResolve = null;
    fn(Boolean(accepted));
  }
}

export function bindSearchField({ inputId, clearBtnId, debounceMs = 200, onSearch }) {
  const input = document.getElementById(inputId);
  const clearBtn = document.getElementById(clearBtnId);
  if (!input) return;
  let timer = null;

  input.addEventListener("input", () => {
    if (clearBtn) clearBtn.classList.toggle("hidden", !input.value);
    clearTimeout(timer);
    if (debounceMs > 0) {
      timer = setTimeout(() => onSearch(input.value.trim()), debounceMs);
    } else {
      onSearch(input.value.trim());
    }
  });

  if (clearBtn) {
    clearBtn.addEventListener("click", () => {
      input.value = "";
      clearBtn.classList.add("hidden");
      clearTimeout(timer);
      onSearch("");
    });
  }
}

export function bindViewAndZoom({ gridBtnId, listBtnId, zoomId, cssVar, onModeChange, onZoom }) {
  const gridBtn = document.getElementById(gridBtnId);
  const listBtn = document.getElementById(listBtnId);
  const zoomEl = document.getElementById(zoomId);

  if (gridBtn && listBtn) {
    gridBtn.addEventListener("click", () => {
      gridBtn.classList.add("active");
      listBtn.classList.remove("active");
      onModeChange("grid");
    });
    listBtn.addEventListener("click", () => {
      listBtn.classList.add("active");
      gridBtn.classList.remove("active");
      onModeChange("list");
    });
  }
  if (zoomEl) {
    zoomEl.addEventListener("input", (e) => {
      const val = Number(e.target.value);
      if (onZoom) onZoom(val);
      else if (cssVar) document.documentElement.style.setProperty(cssVar, `${val}px`);
    });
  }
}

export function bindHorizontalResizer({ handleId, cssVar, storageKey, minW, maxW, defaultW, edge = "right" }) {
  const handle = document.getElementById(handleId);
  if (!handle) return;

  try {
    const saved = Number(localStorage.getItem(storageKey));
    if (saved >= minW && saved <= maxW) {
      document.documentElement.style.setProperty(cssVar, `${saved}px`);
    }
  } catch {}

  let active = false;
  handle.addEventListener("mousedown", (e) => {
    e.preventDefault();
    active = true;
    handle.classList.add("dragging");
    document.body.classList.add("resizing-col");
  });

  window.addEventListener("mousemove", (e) => {
    if (!active) return;
    const rawW = edge === "right" ? e.clientX : window.innerWidth - e.clientX;
    const clamped = Math.max(minW, Math.min(maxW, Math.round(rawW)));
    document.documentElement.style.setProperty(cssVar, `${clamped}px`);
  });

  window.addEventListener("mouseup", () => {
    if (!active) return;
    active = false;
    handle.classList.remove("dragging");
    document.body.classList.remove("resizing-col");
    const cur = parseInt(getComputedStyle(document.documentElement).getPropertyValue(cssVar), 10);
    if (!Number.isNaN(cur)) {
      try {
        localStorage.setItem(storageKey, String(cur));
      } catch {}
    }
  });

  handle.addEventListener("dblclick", () => {
    document.documentElement.style.setProperty(cssVar, `${defaultW}px`);
    try {
      localStorage.setItem(storageKey, String(defaultW));
    } catch {}
  });
}

export function winClose() {
  if (window.pywebview?.api?.close) {
    window.pywebview.api.close();
  } else {
    window.close();
  }
}

export async function openExternalUrl(url) {
  if (!url) return;
  try {
    await apiClient.openUrl(url);
  } catch {
    window.open(url, "_blank");
  }
}

export async function pickFile(title, kind = "any") {
  try {
    const res = await apiClient.pickFile(title, kind);
    return res.path || "";
  } catch {
    return "";
  }
}

export async function pickFolder(title) {
  try {
    const res = await apiClient.pickFolder(title);
    return res.path || "";
  } catch {
    return "";
  }
}

export async function revealPath(path) {
  if (!path) return;
  try {
    await apiClient.revealInExplorer(path);
  } catch (err) {
    showToast(`Erro ao abrir pasta: ${err.message}`);
  }
}

export function closeAllMenus() {
  document.querySelectorAll(".menu-group.open").forEach((g) => g.classList.remove("open"));
}
