/* R36Studio — Shared DOM UI helpers (toast, unified confirm modal, search/zoom/resizers, window chrome, OS dialogs) */

import { apiClient } from "./api.js";
import { escapeHtml } from "./format.js";

const TOAST_VARIANTS = new Set(["ok", "warn", "danger", "accent"]);

export function showToast(message, variant = "accent") {
  const container = document.getElementById("toast-container");
  if (!container) return;
  const safeVariant = TOAST_VARIANTS.has(variant) ? variant : "accent";
  const el = document.createElement("div");
  el.className = `toast ${safeVariant}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => el.remove(), 3600);
}

/* ==================== UNIFIED CONFIRMATION MODAL ==================== */

const CONFIRM_ICON_SVG = {
  default:
    '<circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/>',
  warn:
    '<path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>',
  danger:
    '<polygon points="7.86 2 16.14 2 22 7.86 22 16.14 16.14 22 7.86 22 2 16.14 2 7.86 7.86 2"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/>',
};

let _confirmResolve = null;
let _confirmRequiredPhrase = "";

function normalizePhrase(val) {
  return String(val || "").trim().toUpperCase();
}

export function isConfirmPhraseValid() {
  if (!_confirmRequiredPhrase) return true;
  const input = document.getElementById("confirm-phrase-input");
  return normalizePhrase(input?.value) === _confirmRequiredPhrase;
}

export function triggerConfirmPhraseShake() {
  const input = document.getElementById("confirm-phrase-input");
  const hint = document.getElementById("confirm-phrase-hint");
  if (!input) return;
  input.classList.add("error");
  input.classList.remove("shake");
  void input.offsetWidth;
  input.classList.add("shake");
  if (hint && _confirmRequiredPhrase) {
    hint.textContent = `Digite exatamente ${_confirmRequiredPhrase} para habilitar a confirmação.`;
  }
  input.focus();
}

export function handleConfirmModalInput() {
  const okBtn = document.getElementById("btn-confirm-ok");
  const input = document.getElementById("confirm-phrase-input");
  const hint = document.getElementById("confirm-phrase-hint");
  if (!okBtn || !_confirmRequiredPhrase) return;
  const matched = isConfirmPhraseValid();
  okBtn.disabled = !matched;
  if (input) input.classList.remove("error", "shake");
  if (hint) hint.textContent = "";
}

export function handleConfirmModalKeydown(e) {
  const modal = document.getElementById("confirm-modal");
  if (!modal || modal.classList.contains("hidden")) return;

  if (e.key === "Escape") {
    e.preventDefault();
    closeConfirmModal(false);
    return;
  }

  if (e.key === "Enter" && e.target?.id === "confirm-phrase-input") {
    e.preventDefault();
    if (isConfirmPhraseValid()) {
      closeConfirmModal(true);
    } else {
      triggerConfirmPhraseShake();
    }
  }
}

export function askConfirm(titleOrOpts, message = "", okLabel = "Confirmar") {
  const opts =
    titleOrOpts && typeof titleOrOpts === "object"
      ? {
          title: titleOrOpts.title || "Confirmar",
          message: titleOrOpts.message || "",
          okLabel: titleOrOpts.okLabel || "Confirmar",
          cancelLabel: titleOrOpts.cancelLabel || "Cancelar",
          variant: titleOrOpts.variant || "default",
          requiredPhrase: titleOrOpts.requiredPhrase || "",
          details: Array.isArray(titleOrOpts.details) ? titleOrOpts.details : [],
        }
      : {
          title: String(titleOrOpts || "Confirmar"),
          message: String(message || ""),
          okLabel: String(okLabel || "Confirmar"),
          cancelLabel: "Cancelar",
          variant: "default",
          requiredPhrase: "",
          details: [],
        };

  const safeVariant = ["default", "warn", "danger"].includes(opts.variant) ? opts.variant : "default";
  _confirmRequiredPhrase = normalizePhrase(opts.requiredPhrase);

  return new Promise((resolve) => {
    _confirmResolve = resolve;

    const modal = document.getElementById("confirm-modal");
    const dialog = document.getElementById("confirm-modal-dialog");
    const iconEl = document.getElementById("confirm-modal-icon");
    const titleEl = document.getElementById("confirm-modal-title");
    const msgEl = document.getElementById("confirm-modal-message");
    const detailsEl = document.getElementById("confirm-modal-details");
    const phraseWrap = document.getElementById("confirm-phrase-wrap");
    const phraseLabel = document.getElementById("confirm-phrase-label");
    const phraseInput = document.getElementById("confirm-phrase-input");
    const phraseHint = document.getElementById("confirm-phrase-hint");
    const cancelBtn = document.getElementById("btn-confirm-cancel");
    const okBtn = document.getElementById("btn-confirm-ok");

    if (dialog) dialog.dataset.variant = safeVariant;
    if (iconEl) iconEl.innerHTML = CONFIRM_ICON_SVG[safeVariant];
    if (titleEl) titleEl.textContent = opts.title;
    if (msgEl) msgEl.textContent = opts.message;
    if (cancelBtn) cancelBtn.textContent = opts.cancelLabel;

    if (okBtn) {
      okBtn.textContent = opts.okLabel;
      okBtn.className = safeVariant === "danger" ? "btn btn-danger-solid" : "btn btn-primary";
      okBtn.disabled = Boolean(_confirmRequiredPhrase);
    }

    if (detailsEl) {
      if (opts.details.length) {
        detailsEl.innerHTML = opts.details
          .map((item) => {
            if (item && typeof item === "object") {
              return `<div class="confirm-detail-row"><span>${escapeHtml(item.label || "")}</span><strong class="num">${escapeHtml(item.value || "")}</strong></div>`;
            }
            return `<div>${escapeHtml(String(item || ""))}</div>`;
          })
          .join("");
        detailsEl.classList.remove("hidden");
      } else {
        detailsEl.innerHTML = "";
        detailsEl.classList.add("hidden");
      }
    }

    if (phraseWrap && phraseInput) {
      if (_confirmRequiredPhrase) {
        if (phraseLabel) {
          phraseLabel.innerHTML = `Confirmação obrigatória: digite <code>${escapeHtml(_confirmRequiredPhrase)}</code> para continuar.`;
        }
        phraseInput.value = "";
        phraseInput.placeholder = _confirmRequiredPhrase;
        phraseInput.classList.remove("error", "shake");
        if (phraseHint) phraseHint.textContent = "";
        phraseWrap.classList.remove("hidden");
      } else {
        phraseInput.value = "";
        phraseInput.classList.remove("error", "shake");
        if (phraseHint) phraseHint.textContent = "";
        phraseWrap.classList.add("hidden");
      }
    }

    if (modal) modal.classList.remove("hidden");
    if (_confirmRequiredPhrase && phraseInput) {
      setTimeout(() => phraseInput.focus(), 30);
    } else if (okBtn && !okBtn.disabled) {
      setTimeout(() => okBtn.focus(), 30);
    }
  });
}

export function closeConfirmModal(accepted) {
  if (accepted && !isConfirmPhraseValid()) {
    triggerConfirmPhraseShake();
    return;
  }
  const modal = document.getElementById("confirm-modal");
  if (modal) modal.classList.add("hidden");
  _confirmRequiredPhrase = "";
  if (_confirmResolve) {
    const fn = _confirmResolve;
    _confirmResolve = null;
    fn(Boolean(accepted));
  }
}

export function askCancelJobConfirm(jobTitle) {
  const label = jobTitle ? ` "${jobTitle}"` : "";
  return askConfirm({
    title: "Cancelar operação em andamento?",
    message: `A operação${label} será interrompida com segurança. Progresso parcial poderá precisar ser retomado posteriormente.`,
    okLabel: "Cancelar operação",
    cancelLabel: "Continuar",
    variant: "warn",
  });
}

/* ==================== SEARCH, VIEW/ZOOM & RESIZERS ==================== */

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

/* ==================== INTEGRATED WINDOW CHROME (PYWEBVIEW) ==================== */

let _windowChromeWired = false;

function updateMaximizeIcon(isMax) {
  const pairs = [
    ["btn-win-max", "win-max-ico"],
    ["btn-welcome-win-max", "welcome-win-max-ico"],
  ];
  const label = isMax ? "Restaurar" : "Maximizar";
  const svgMarkup = isMax
    ? '<path d="M3.5 3.5V2h6.5v6.5h-1.5"/><rect x="2" y="3.5" width="6.5" height="6.5" rx="0.5"/>'
    : '<rect x="2" y="2" width="8" height="8" rx="0.5"/>';

  for (const [btnId, iconId] of pairs) {
    const btn = document.getElementById(btnId);
    const icon = document.getElementById(iconId);
    if (btn) {
      btn.title = label;
      btn.setAttribute("aria-label", label);
    }
    if (icon) {
      icon.innerHTML = svgMarkup;
    }
  }
}

export function winClose() {
  if (window.pywebview?.api?.close) {
    window.pywebview.api.close();
  } else {
    window.close();
  }
}

export function winMinimize() {
  window.pywebview?.api?.minimize?.();
}

export async function winToggleMaximize() {
  if (!window.pywebview?.api?.toggle_maximize) return false;
  try {
    const isMax = Boolean(await window.pywebview.api.toggle_maximize());
    updateMaximizeIcon(isMax);
    return isMax;
  } catch {
    return false;
  }
}

export function winStartDrag() {
  window.pywebview?.api?.start_drag?.();
}

function isInteractiveMenubarTarget(target) {
  if (!target || typeof target.closest !== "function") return true;
  return Boolean(
    target.closest("button, a, input, select, textarea, .menu-popup, .win-ctrls")
  );
}

async function applyWindowChromeMode() {
  const api = window.pywebview?.api;
  if (!api?.get_window_mode) return;

  let mode = "native";
  try {
    mode = (await api.get_window_mode()) || "native";
  } catch {
    mode = "native";
  }

  document.documentElement.dataset.windowMode = mode;
  const ctrls = document.getElementById("win-ctrls");
  if (ctrls) {
    ctrls.classList.toggle("hidden", mode !== "integrated");
  }

  if (mode !== "integrated" || _windowChromeWired) return;
  _windowChromeWired = true;

  document.getElementById("btn-win-min")?.addEventListener("click", () => winMinimize());
  document.getElementById("btn-win-max")?.addEventListener("click", () => winToggleMaximize());
  document.getElementById("btn-win-close")?.addEventListener("click", () => winClose());
  document.getElementById("btn-welcome-win-min")?.addEventListener("click", () => winMinimize());
  document.getElementById("btn-welcome-win-max")?.addEventListener("click", () => winToggleMaximize());
  document.getElementById("btn-welcome-win-close")?.addEventListener("click", () => winClose());

  const dragBars = [
    document.querySelector(".menubar"),
    document.getElementById("welcome-window-bar"),
  ].filter(Boolean);

  for (const bar of dragBars) {
    bar.addEventListener("mousedown", (e) => {
      if (e.button !== 0 || e.detail > 1) return;
      if (isInteractiveMenubarTarget(e.target)) return;
      winStartDrag();
    });
    bar.addEventListener("dblclick", (e) => {
      if (isInteractiveMenubarTarget(e.target)) return;
      winToggleMaximize();
    });
  }

  const syncMaxState = async () => {
    try {
      const maximized = Boolean(await window.pywebview?.api?.is_maximized?.());
      updateMaximizeIcon(maximized);
    } catch {
      // Ignore transient bridge errors during resize
    }
  };
  syncMaxState();
  window.addEventListener("resize", syncMaxState);
}

export function initIntegratedWindowChrome() {
  if (window.pywebview?.api?.get_window_mode) {
    applyWindowChromeMode();
  } else if (typeof document !== "undefined" && document.documentElement) {
    document.documentElement.dataset.windowMode = "browser";
  }
  window.addEventListener("pywebviewready", () => {
    applyWindowChromeMode();
  });
}

/* ==================== OS DIALOGS & MENUS ==================== */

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
    showToast(`Erro ao abrir pasta: ${err.message}`, "danger");
  }
}

export function closeAllMenus() {
  document.querySelectorAll(".menu-group.open").forEach((g) => g.classList.remove("open"));
}
