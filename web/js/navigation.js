/* R36Studio — View routing & navigation history */

import { state } from "./state.js";

const _viewHooks = {
  onDashboard: null,
  onPortMaster: null,
  onConsoles: null,
  onCovers: null,
  onDownloads: null,
  onBackup: null,
  onCloseDrawer: null,
};

export function registerNavigationHooks(hooks) {
  Object.assign(_viewHooks, hooks);
}

export function updateHistoryButtons() {
  const backBtn = document.getElementById("btn-nav-back");
  const fwdBtn = document.getElementById("btn-nav-forward");
  if (backBtn) backBtn.disabled = state.navIndex <= 0;
  if (fwdBtn) fwdBtn.disabled = state.navIndex >= state.navHistory.length - 1;
}

export function navigateHistory(delta) {
  const nextIdx = state.navIndex + delta;
  if (nextIdx < 0 || nextIdx >= state.navHistory.length) return;
  state.navIndex = nextIdx;
  switchView(state.navHistory[nextIdx], false);
  updateHistoryButtons();
}

export function switchView(viewName, pushHistory = true) {
  let openSystemSubtab = null;
  if (viewName === "flasher") {
    viewName = "backup";
    openSystemSubtab = "os";
  }
  if (pushHistory && state.currentView !== viewName) {
    state.navHistory = state.navHistory.slice(0, state.navIndex + 1);
    state.navHistory.push(viewName);
    state.navIndex = state.navHistory.length - 1;
  }
  updateHistoryButtons();
  state.currentView = viewName;
  document.querySelectorAll(".view").forEach((sec) => {
    sec.classList.toggle("active", sec.id === `view-${viewName}`);
  });

  const isLibrary = viewName.startsWith("library-");
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.classList.toggle(
      "active",
      btn.dataset.view === viewName || (isLibrary && btn.id === "btn-toggle-library")
    );
  });
  document.querySelectorAll(".nav-sub-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });
  if (isLibrary) {
    document.getElementById("nav-group-library")?.classList.add("open");
  }

  if (viewName === "dashboard") {
    _viewHooks.onDashboard?.();
  }
  if (viewName === "portmaster" && !state.pm.loaded) {
    _viewHooks.onPortMaster?.();
  }
  if (viewName === "library-consoles") {
    _viewHooks.onConsoles?.();
  }
  if (viewName === "library-covers") {
    _viewHooks.onCovers?.();
  }
  if (viewName === "downloads") {
    _viewHooks.onDownloads?.();
  }
  if (viewName === "backup") {
    _viewHooks.onBackup?.(openSystemSubtab);
  }
  if (viewName !== "library-games" && state.drawerMode) {
    _viewHooks.onCloseDrawer?.();
  }
}
