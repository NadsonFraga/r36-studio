/* R36Studio — Welcome stage (D1), unknown-drive classification, eject & live hot-plug drive watcher */

import { apiClient } from "./api.js";
import { formatBytes } from "./format.js";
import { getActiveSdDriveLetter, hasActiveTransfers, resetStateForDisconnect, state } from "./state.js";
import { askConfirm, showToast } from "./ui-helpers.js";

export const IGNORED_DRIVES_STORAGE_KEY = "r36studio_ignored_drives_v1";

const DEFAULT_WELCOME_TITLE = "Bem-vindo ao R36Studio";
const DEFAULT_WELCOME_SUB = "Conecte o cartão microSD do seu R36S para começar. A detecção é automática.";

const STEP_SLOT_MAP = {
  "wstep-drive": "slot-drive",
  "wstep-dtb": "slot-dtb",
  "wstep-library": "slot-library",
};

const _watcherHooks = {
  renderHomeSummary: null,
  updateTopbarSdPillUI: null,
  selectBootRoot: null,
  selectRomRoot: null,
  loadCachedLinuxReport: null,
  updatePendingUI: null,
  closeOverlays: null,
};

let _connectionSeqId = 0;
let _enterWorkspaceTimer = null;
let _activeUnknownDrives = [];

export function registerDriveWatcherHooks(hooks) {
  Object.assign(_watcherHooks, hooks);
}

/* ==================== PURE WELCOME / IGNORE HELPERS (NODE-TESTABLE) ==================== */

function getDefaultStorage() {
  try {
    return typeof localStorage !== "undefined" ? localStorage : null;
  } catch {
    return null;
  }
}

export function getDriveIgnoreKey(drive) {
  if (!drive || typeof drive !== "object") return "";
  const token = String(drive.media_token || "").trim();
  if (token) return token;
  const mount = String(drive.mountpoint || "").trim().toUpperCase();
  const totalBytes = Number(drive.total_bytes || 0);
  if (!mount && !totalBytes) return "";
  return `${mount}:${Number.isFinite(totalBytes) ? totalBytes : 0}`;
}

export function loadIgnoredDriveKeys(storage = getDefaultStorage()) {
  const result = new Set();
  if (!storage) return result;
  try {
    const raw = storage.getItem(IGNORED_DRIVES_STORAGE_KEY);
    if (!raw) return result;
    const parsed = JSON.parse(raw);
    if (Array.isArray(parsed)) {
      for (const item of parsed) {
        const key = String(item || "").trim();
        if (key) result.add(key);
      }
    }
  } catch {
    // Ignore malformed storage entries
  }
  return result;
}

export function saveIgnoredDriveKeys(keysSet, storage = getDefaultStorage()) {
  if (!storage) return;
  try {
    const unique = Array.from(new Set(Array.from(keysSet || []).map((k) => String(k || "").trim()).filter(Boolean)));
    storage.setItem(IGNORED_DRIVES_STORAGE_KEY, JSON.stringify(unique));
  } catch {
    // Ignore storage write errors
  }
}

export function ignoreDrive(drive, storage = getDefaultStorage()) {
  const key = getDriveIgnoreKey(drive);
  if (!key) return loadIgnoredDriveKeys(storage);
  const keys = loadIgnoredDriveKeys(storage);
  keys.add(key);
  saveIgnoredDriveKeys(keys, storage);
  return keys;
}

export function clearIgnoredDrives(storage = getDefaultStorage()) {
  saveIgnoredDriveKeys(new Set(), storage);
}

export function classifyWelcomeDrives(drives, ignoredKeys = new Set()) {
  const list = Array.isArray(drives) ? drives : [];
  const bootDrive = list.find((d) => d?.role === "boot" || d?.role === "combined") || null;
  const romDrive = list.find((d) => d?.role === "roms" || d?.role === "combined") || null;

  if (bootDrive || romDrive) {
    return {
      kind: "r36s",
      bootDrive,
      romDrive,
      unknownDrives: [],
      ignoredUnknownCount: 0,
    };
  }

  const ignored = ignoredKeys instanceof Set ? ignoredKeys : new Set(ignoredKeys || []);
  const unknownAll = list.filter((d) => d?.role === "unknown");
  const visibleUnknown = [];
  let ignoredUnknownCount = 0;

  for (const drive of unknownAll) {
    const key = getDriveIgnoreKey(drive);
    if (key && ignored.has(key)) {
      ignoredUnknownCount += 1;
    } else {
      visibleUnknown.push(drive);
    }
  }

  return {
    kind: visibleUnknown.length ? "unknown_only" : "none",
    bootDrive: null,
    romDrive: null,
    unknownDrives: visibleUnknown,
    ignoredUnknownCount,
  };
}

/**
 * Pure decision function for a single `/api/drives/watch` poll tick.
 * Kept DOM-free so hot-plug and media_token swap logic can be unit-tested directly.
 */
export function evaluateWatchTick(currentState, status) {
  if (currentState.connecting || currentState.osFlashActive) {
    return { action: "skip" };
  }

  const hadBoot = Boolean(currentState.bootRoot);
  const hadRom = Boolean(currentState.romRoot);
  const bootTokenSwapped = Boolean(
    hadBoot &&
      currentState.bootMediaToken &&
      status.boot_media_token &&
      status.boot_media_token !== currentState.bootMediaToken
  );
  const romTokenSwapped = Boolean(
    hadRom &&
      currentState.romMediaToken &&
      status.rom_media_token &&
      status.rom_media_token !== currentState.romMediaToken
  );

  if (
    (hadBoot && !status.boot_alive) ||
    (hadRom && !status.rom_alive) ||
    bootTokenSwapped ||
    romTokenSwapped
  ) {
    const swapDetected = bootTokenSwapped || romTokenSwapped;
    return {
      action: swapDetected ? "media_swapped" : "disconnected",
      swapDetected,
      bootTokenSwapped,
      romTokenSwapped,
      nextSignature: status.signature,
      reasonTitle: swapDetected ? "Cartão SD trocado — reescaneando" : "Cartão microSD desconectado",
    };
  }

  const adoptedTokens = {};
  if (hadBoot && status.boot_media_token && !currentState.bootMediaToken) {
    adoptedTokens.bootMediaToken = status.boot_media_token;
  }
  if (hadRom && status.rom_media_token && !currentState.romMediaToken) {
    adoptedTokens.romMediaToken = status.rom_media_token;
  }

  if (currentState.lastDriveSignature === null) {
    return {
      action: "init_signature",
      nextSignature: status.signature,
      adoptedTokens,
    };
  }

  if (status.signature !== currentState.lastDriveSignature) {
    const mounts = Array.isArray(status.mounts) ? status.mounts : [];
    const shouldConnect = !currentState.bootRoot && !currentState.romRoot && mounts.length > 0;
    return {
      action: shouldConnect ? "connect_new_drive" : "signature_changed",
      nextSignature: status.signature,
      adoptedTokens,
    };
  }

  return {
    action: "noop",
    adoptedTokens,
  };
}

/* ==================== WELCOME UI HELPERS ==================== */

function clearPendingWorkspaceTransition() {
  if (_enterWorkspaceTimer !== null) {
    clearTimeout(_enterWorkspaceTimer);
    _enterWorkspaceTimer = null;
  }
}

function setWelcomeError(message = "") {
  const wrap = document.getElementById("welcome-error-wrap");
  const textEl = document.getElementById("welcome-error-text");
  const retryBtn = document.getElementById("btn-welcome-retry");
  const welcome = document.getElementById("welcome-screen");
  const hasError = Boolean(message);

  if (textEl) textEl.textContent = message;
  if (wrap) wrap.classList.toggle("revealed", hasError);
  if (retryBtn) retryBtn.classList.toggle("hidden", !hasError);
  if (welcome) welcome.classList.toggle("error-state", hasError);
}

function formatDriveMountLetter(mountpoint) {
  const m = String(mountpoint || "").match(/^([A-Za-z]:)/);
  return m ? m[1].toUpperCase() : String(mountpoint || "").trim() || "Unidade";
}

function renderUnknownDrivesPanel(unknownDrives, ignoredUnknownCount) {
  _activeUnknownDrives = Array.isArray(unknownDrives) ? unknownDrives : [];
  const wrap = document.getElementById("welcome-unknown-wrap");
  const titleEl = document.getElementById("welcome-unknown-title");
  const metaEl = document.getElementById("welcome-unknown-meta");
  const ignoredNote = document.getElementById("welcome-ignored-note");
  const ignoredText = document.getElementById("welcome-ignored-text");

  if (wrap) {
    if (_activeUnknownDrives.length > 0) {
      const primary = _activeUnknownDrives[0];
      const letters = _activeUnknownDrives.map((d) => formatDriveMountLetter(d.mountpoint)).join(" · ");
      if (titleEl) {
        titleEl.textContent =
          _activeUnknownDrives.length === 1
            ? "Unidade removível sem biblioteca R36S"
            : `${_activeUnknownDrives.length} unidades removíveis sem biblioteca R36S`;
      }
      if (metaEl) {
        const sizeTxt = primary?.total_bytes ? formatBytes(primary.total_bytes) : "";
        metaEl.textContent = [letters, sizeTxt, "Nenhum sistema ou pasta de jogos encontrado"]
          .filter(Boolean)
          .join(" · ");
      }
      wrap.classList.add("revealed");
    } else {
      wrap.classList.remove("revealed");
    }
  }

  if (ignoredNote && ignoredText) {
    const count = Number(ignoredUnknownCount || 0);
    if (count > 0) {
      ignoredText.textContent =
        count === 1 ? "1 unidade removível ignorada" : `${count} unidades removíveis ignoradas`;
      ignoredNote.classList.remove("hidden");
    } else {
      ignoredNote.classList.add("hidden");
    }
  }
}

export function getPrimaryUnknownDrive() {
  return _activeUnknownDrives[0] || null;
}

export function ignoreActiveUnknownDrive() {
  const primary = getPrimaryUnknownDrive();
  if (!primary) return;
  ignoreDrive(primary);
  const classification = classifyWelcomeDrives(state.drives, loadIgnoredDriveKeys());
  renderUnknownDrivesPanel(classification.unknownDrives, classification.ignoredUnknownCount);
  showToast(`Unidade ${formatDriveMountLetter(primary.mountpoint)} ignorada.`, "accent");
}

export function restoreIgnoredUnknownDrives() {
  clearIgnoredDrives();
  const classification = classifyWelcomeDrives(state.drives, loadIgnoredDriveKeys());
  renderUnknownDrivesPanel(classification.unknownDrives, classification.ignoredUnknownCount);
  showToast("Unidades ignoradas restauradas.", "ok");
}

export function setWelcomeStep(stepId, status, detail = "", revealed = null) {
  const el = document.getElementById(stepId);
  if (!el) return;
  el.classList.remove("active", "done", "waiting", "error");
  if (status) el.classList.add(status);

  const indicator = document.getElementById(`${stepId}-indicator`) || el.querySelector(".wstep-indicator");
  if (indicator) {
    if (status === "waiting") {
      indicator.innerHTML = '<span class="wstep-dot"></span>';
    } else if (status === "active") {
      indicator.innerHTML =
        '<span class="abxy-mini" aria-hidden="true"><span></span><span></span><span></span><span></span></span>';
    } else if (status === "done") {
      indicator.innerHTML =
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"><path d="M5 13l4 4L19 7"/></svg>';
    } else if (status === "error") {
      indicator.innerHTML =
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="7" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>';
    } else {
      indicator.innerHTML = "";
    }
  }

  const detEl = document.getElementById(`${stepId}-detail`);
  if (detEl) detEl.textContent = detail;

  if (typeof revealed === "boolean") {
    const slotId = STEP_SLOT_MAP[stepId];
    const slotEl = slotId ? document.getElementById(slotId) : null;
    if (slotEl) slotEl.classList.toggle("revealed", revealed);
  }
}

export function showWelcomeScreen(title = DEFAULT_WELCOME_TITLE, subtitle = DEFAULT_WELCOME_SUB, waitingIdle = true) {
  clearPendingWorkspaceTransition();
  state.inWelcome = true;
  document.body.classList.add("in-welcome");

  const welcome = document.getElementById("welcome-screen");
  const workspace = document.getElementById("app-workspace");
  if (welcome) {
    welcome.classList.remove("hidden", "leaving", "connected", "error-state");
  }
  if (workspace) {
    workspace.classList.add("workspace-hidden");
  }

  const titleEl = document.getElementById("welcome-title");
  const subEl = document.getElementById("welcome-sub");
  if (titleEl) titleEl.textContent = title;
  if (subEl) subEl.textContent = subtitle;

  setWelcomeError("");
  renderUnknownDrivesPanel([], 0);
  setWelcomeStep(
    "wstep-drive",
    waitingIdle ? "waiting" : "active",
    waitingIdle ? "Aguardando conexão do cartão..." : "Verificando unidades...",
    true
  );
  setWelcomeStep("wstep-dtb", "", "", false);
  setWelcomeStep("wstep-library", "", "", false);
}

export function enterWorkspaceSmoothly() {
  clearPendingWorkspaceTransition();
  const welcome = document.getElementById("welcome-screen");
  const workspace = document.getElementById("app-workspace");
  if (!state.inWelcome) return;
  state.inWelcome = false;
  if (welcome) {
    welcome.classList.add("connected", "leaving");
  }
  _enterWorkspaceTimer = setTimeout(() => {
    _enterWorkspaceTimer = null;
    if (welcome) {
      welcome.classList.add("hidden");
      welcome.classList.remove("leaving");
    }
    document.body.classList.remove("in-welcome");
    if (workspace) {
      workspace.classList.remove("workspace-hidden");
    }
  }, 260);
}

export function updateEjectButtonUI() {
  const isManualOnly = Boolean(state.romRoot) && !state.bootRoot && state.romSource === "manual";
  const letter = isManualOnly ? "" : getActiveSdDriveLetter(state);
  const btn = document.getElementById("btn-top-eject");
  const lbl = document.getElementById("top-eject-label");
  const menuAct = document.getElementById("menu-act-eject-sd");
  if (btn) btn.classList.toggle("hidden", !letter);
  if (lbl) lbl.textContent = letter ? `Ejetar ${letter}` : "Ejetar SD";
  if (menuAct) menuAct.disabled = !letter;
  _watcherHooks.updateTopbarSdPillUI?.();
}

export async function resetDisconnectedState(reasonTitle = "Cartão microSD desconectado") {
  _connectionSeqId += 1;
  clearPendingWorkspaceTransition();
  const { hadPending } = resetStateForDisconnect(state);

  updateEjectButtonUI();
  _watcherHooks.updatePendingUI?.();
  _watcherHooks.closeOverlays?.();

  document.getElementById("sb-total-games").textContent = "0";
  document.getElementById("sb-total-consoles").textContent = "0";
  document.getElementById("lib-status-left").textContent = "0 jogos";
  document.getElementById("games-grid").innerHTML = `<div class="empty-inline">Cartão SD desconectado.</div>`;
  document.getElementById("consoles-grid").innerHTML = `<div class="empty-inline">Cartão SD desconectado.</div>`;
  document.getElementById("covers-overview").innerHTML = `<div class="empty-inline">Cartão SD desconectado.</div>`;
  document.getElementById("bulk-preview-list").innerHTML = `<div class="empty-inline">Conecte o cartão SD para continuar.</div>`;
  document.getElementById("btn-rescan-library").disabled = true;
  document.getElementById("btn-open-create-console").disabled = true;
  document.getElementById("btn-consoles-read-linux").disabled = true;
  document.getElementById("btn-consoles-linux-label").textContent = "Escanear Linux";

  try {
    await apiClient.clearLibraryCache();
  } catch {}

  _watcherHooks.renderHomeSummary?.();
  showWelcomeScreen(reasonTitle, DEFAULT_WELCOME_SUB, true);

  if (hadPending > 0) {
    showToast(`Cartão microSD desconectado (${hadPending} alteração(ões) pendente(s) descartada(s)).`, "warn");
  } else {
    showToast("Cartão microSD desconectado.", "warn");
  }
}

async function isDriveRemovedMidRead(bootDrive, romDrive) {
  try {
    const status = await apiClient.watchDrives(bootDrive?.mountpoint || "", romDrive?.mountpoint || "");
    if (bootDrive && !status.boot_alive) return true;
    if (romDrive && !status.rom_alive) return true;
    return false;
  } catch {
    return false;
  }
}

function handleInterruptedConnectionRead() {
  clearPendingWorkspaceTransition();
  resetStateForDisconnect(state);
  updateEjectButtonUI();
  _watcherHooks.renderHomeSummary?.();

  if (state.inWelcome) {
    const welcome = document.getElementById("welcome-screen");
    welcome?.classList.remove("connected", "leaving", "error-state");
    setWelcomeError("");
    renderUnknownDrivesPanel([], 0);
    document.getElementById("welcome-title").textContent = "Cartão microSD desconectado";
    document.getElementById("welcome-sub").textContent =
      "A leitura foi interrompida. Conecte o cartão novamente para continuar.";
    setWelcomeStep("wstep-drive", "waiting", "Aguardando conexão do cartão...", true);
    setWelcomeStep("wstep-dtb", "", "", false);
    setWelcomeStep("wstep-library", "", "", false);
  }
  showToast("A leitura foi interrompida porque o cartão microSD foi removido.", "warn");
}

export async function runConnectionSequence(isStartup = false) {
  if (state.connecting) return;
  state.connecting = true;
  _connectionSeqId += 1;
  const seqId = _connectionSeqId;
  clearPendingWorkspaceTransition();

  try {
    if (state.inWelcome) {
      const welcome = document.getElementById("welcome-screen");
      welcome?.classList.remove("connected", "leaving", "error-state");
      setWelcomeError("");
      renderUnknownDrivesPanel([], 0);
      if (isStartup) {
        document.getElementById("welcome-title").textContent = DEFAULT_WELCOME_TITLE;
        document.getElementById("welcome-sub").textContent = DEFAULT_WELCOME_SUB;
      }
      setWelcomeStep("wstep-drive", "active", "Verificando unidades...", true);
      setWelcomeStep("wstep-dtb", "", "", false);
      setWelcomeStep("wstep-library", "", "", false);
    }

    const data = await apiClient.getDrives(false);
    if (seqId !== _connectionSeqId) return;
    state.drives = data.drives || [];

    const classification = classifyWelcomeDrives(state.drives, loadIgnoredDriveKeys());

    if (classification.kind !== "r36s") {
      if (state.bootRoot || (state.romRoot && state.romSource !== "manual")) {
        await resetDisconnectedState("Cartão microSD desconectado");
        return;
      }
      if (state.inWelcome) {
        document.getElementById("welcome-title").textContent = DEFAULT_WELCOME_TITLE;
        document.getElementById("welcome-sub").textContent = DEFAULT_WELCOME_SUB;
        setWelcomeStep("wstep-drive", "waiting", "Aguardando conexão do cartão...", true);
        setWelcomeStep("wstep-dtb", "", "", false);
        setWelcomeStep("wstep-library", "", "", false);
        renderUnknownDrivesPanel(classification.unknownDrives, classification.ignoredUnknownCount);
      }
      _watcherHooks.renderHomeSummary?.();
      return;
    }

    const { bootDrive, romDrive } = classification;
    const mountsDesc = [bootDrive?.mountpoint, romDrive?.mountpoint]
      .filter((v, i, a) => v && a.indexOf(v) === i)
      .map((m) => formatDriveMountLetter(m))
      .join(" · ");

    if (state.inWelcome) {
      renderUnknownDrivesPanel([], 0);
      document.getElementById("welcome-title").textContent = "Cartão microSD detectado";
      document.getElementById("welcome-sub").textContent = "Preparando o ambiente do seu R36S...";
      setWelcomeStep("wstep-drive", "done", mountsDesc, true);
      setWelcomeStep("wstep-dtb", "active", "Identificando placa e tela...", true);
    }

    if (bootDrive) {
      state.bootMediaToken = bootDrive.media_token || "";
      await _watcherHooks.selectBootRoot?.(bootDrive.mountpoint, bootDrive.label, false);
      if (seqId !== _connectionSeqId) return;
      if (!state.diagnostic && (await isDriveRemovedMidRead(bootDrive, romDrive))) {
        handleInterruptedConnectionRead();
        return;
      }
      const hwLabel =
        state.diagnostic?.hardware_family === "clone_k36"
          ? "Clone K36"
          : state.diagnostic?.hardware_family === "original_r36s"
          ? "R36S Original"
          : "Placa identificada";
      if (state.inWelcome) setWelcomeStep("wstep-dtb", "done", hwLabel, true);
    } else if (state.inWelcome) {
      setWelcomeStep("wstep-dtb", "done", "Somente jogos", true);
    }

    if (romDrive) {
      state.romMediaToken = romDrive.media_token || "";
      if (state.inWelcome) setWelcomeStep("wstep-library", "active", "Lendo biblioteca...", true);
      await _watcherHooks.selectRomRoot?.(romDrive.mountpoint, romDrive.detected_profile_id || "", false, "sd");
      if (seqId !== _connectionSeqId) return;
      if (!state.systemsData && (await isDriveRemovedMidRead(bootDrive, romDrive))) {
        handleInterruptedConnectionRead();
        return;
      }
      const total = state.systemsData ? `${state.systemsData.total_games.toLocaleString("pt-BR")} jogos` : "Pronto";
      if (state.inWelcome) setWelcomeStep("wstep-library", "done", total, true);
    } else if (state.inWelcome) {
      const bootNotes = Array.isArray(bootDrive?.notes)
        ? bootDrive.notes.join(" ").toLowerCase()
        : String(bootDrive?.notes || "").toLowerCase();
      const bootProf = String(bootDrive?.detected_profile_id || "").toLowerCase();
      const isLinuxExt4 = bootNotes.includes("ext4") || bootProf === "rocknix" || bootProf === "amberelec";
      setWelcomeStep("wstep-library", "done", isLinuxExt4 ? "Partição Linux (ext4)" : "Sem pasta de jogos", true);
    }

    if (await isDriveRemovedMidRead(bootDrive, romDrive)) {
      handleInterruptedConnectionRead();
      return;
    }

    await _watcherHooks.loadCachedLinuxReport?.();
    if (seqId !== _connectionSeqId) return;

    _watcherHooks.renderHomeSummary?.();
    updateEjectButtonUI();

    if (state.inWelcome) {
      document.getElementById("welcome-screen")?.classList.add("connected");
      document.getElementById("welcome-title").textContent = "Tudo pronto";
      document.getElementById("welcome-sub").textContent = "Abrindo o R36Studio...";
      _enterWorkspaceTimer = setTimeout(() => {
        _enterWorkspaceTimer = null;
        if (seqId === _connectionSeqId) {
          enterWorkspaceSmoothly();
        }
      }, 420);
    } else {
      showToast(`Cartão microSD conectado (${mountsDesc}).`, "ok");
    }
  } catch (err) {
    if (seqId !== _connectionSeqId) return;
    if (state.inWelcome) {
      if (await isDriveRemovedMidRead(state.bootRoot ? { mountpoint: state.bootRoot } : null, state.romRoot ? { mountpoint: state.romRoot } : null)) {
        handleInterruptedConnectionRead();
        return;
      }
      setWelcomeStep("wstep-drive", "error", "Falha na verificação", true);
      setWelcomeStep("wstep-dtb", "", "", false);
      setWelcomeStep("wstep-library", "", "", false);
      setWelcomeError(`Não foi possível verificar as unidades do sistema: ${err.message}`);
    } else {
      showToast(`Erro ao escanear: ${err.message}`, "danger");
    }
  } finally {
    state.connecting = false;
  }
}

export function startDriveWatcher() {
  return setInterval(async () => {
    if (state.connecting || state.osFlashActive) return;
    try {
      const status = await apiClient.watchDrives(state.bootRoot || "", state.romRoot || "");
      const decision = evaluateWatchTick(state, status);

      if (decision.adoptedTokens?.bootMediaToken) {
        state.bootMediaToken = decision.adoptedTokens.bootMediaToken;
      }
      if (decision.adoptedTokens?.romMediaToken) {
        state.romMediaToken = decision.adoptedTokens.romMediaToken;
      }

      if (decision.action === "disconnected" || decision.action === "media_swapped") {
        state.lastDriveSignature = decision.nextSignature;
        await resetDisconnectedState(decision.reasonTitle);
        if (decision.swapDetected) {
          await runConnectionSequence(false);
        }
        return;
      }

      if (decision.action === "init_signature") {
        state.lastDriveSignature = decision.nextSignature;
        return;
      }

      if (decision.action === "signature_changed") {
        state.lastDriveSignature = decision.nextSignature;
        if (state.inWelcome && !state.bootRoot && !state.romRoot) {
          await runConnectionSequence(false);
        }
        return;
      }

      if (decision.action === "connect_new_drive") {
        state.lastDriveSignature = decision.nextSignature;
        await runConnectionSequence(false);
      }
    } catch {
      // Ignore transient poll errors
    }
  }, 2000);
}

export async function ejectSdCard() {
  if (state.romSource === "manual" && !state.bootRoot) {
    showToast("Não é possível ejetar uma pasta local.", "accent");
    return;
  }
  const targetPath = state.romRoot || state.bootRoot || "";
  const letter = getActiveSdDriveLetter(state);
  if (!letter) {
    showToast("Nenhum cartão SD conectado para ejetar.", "accent");
    return;
  }

  let ok = false;
  if (hasActiveTransfers(state)) {
    ok = await askConfirm({
      title: "Transferência em andamento",
      message: `Há uma operação ativa gravando no cartão (${letter}). Ejetar agora pode interromper o processo e corromper arquivos. Deseja realmente continuar?`,
      okLabel: "Ejetar mesmo assim",
      cancelLabel: "Manter conectado",
      variant: "warn",
    });
  } else {
    const pendingCount = state.pendingChanges.length;
    const msg = pendingCount
      ? `Você possui ${pendingCount} alteração(ões) pendente(s) não salvas na fila. Deseja descartar e ejetar o cartão SD (${letter}) com segurança?`
      : `Ejetar o cartão SD (${letter}) com segurança para remoção?`;
    ok = await askConfirm({
      title: "Ejetar cartão SD",
      message: msg,
      okLabel: "Ejetar",
      cancelLabel: "Cancelar",
      variant: "default",
    });
  }
  if (!ok) return;

  const btn = document.getElementById("btn-top-eject");
  if (btn) btn.disabled = true;
  try {
    const res = await apiClient.ejectDrive(targetPath);
    if (res.ejected) {
      await resetDisconnectedState("Cartão microSD ejetado com segurança");
      showToast(res.message || `Cartão SD (${letter}) ejetado com segurança.`, "ok");
    } else {
      showToast(res.message || `Não foi possível ejetar ${letter}.`, "warn");
    }
  } catch (err) {
    showToast(`Erro ao ejetar: ${err.message}`, "danger");
  } finally {
    if (btn) btn.disabled = false;
  }
}

export async function scanDrives() {
  const btn = document.getElementById("btn-scan-drives") || document.getElementById("btn-home-detect");
  btn?.classList.add("spinning");
  try {
    await runConnectionSequence(false);
  } finally {
    btn?.classList.remove("spinning");
  }
}
