/* R36Studio — Welcome stage, eject & live hot-plug drive watcher */

import { apiClient } from "./api.js";
import { getActiveSdDriveLetter, resetStateForDisconnect, state } from "./state.js";
import { askConfirm, showToast } from "./ui-helpers.js";

const _watcherHooks = {
  renderHomeSummary: null,
  selectBootRoot: null,
  selectRomRoot: null,
  loadCachedLinuxReport: null,
  updatePendingUI: null,
  closeOverlays: null,
};

export function registerDriveWatcherHooks(hooks) {
  Object.assign(_watcherHooks, hooks);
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
      reasonTitle: swapDetected ? "Cartão SD trocado — reescaneando" : "Cartão SD desconectado",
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

export function setWelcomeStep(stepId, status, detail = "") {
  const el = document.getElementById(stepId);
  if (!el) return;
  el.classList.remove("active", "done", "waiting");
  if (status) el.classList.add(status);
  const detEl = document.getElementById(`${stepId}-detail`);
  if (detEl) detEl.textContent = detail;
}

export function showWelcomeScreen(title, subtitle, waitingIdle = true) {
  state.inWelcome = true;
  const welcome = document.getElementById("welcome-screen");
  const workspace = document.getElementById("app-workspace");
  welcome.classList.remove("hidden", "leaving", "connected", "idle");
  if (waitingIdle) welcome.classList.add("idle");
  workspace.classList.add("workspace-hidden");
  document.getElementById("welcome-title").textContent = title;
  document.getElementById("welcome-sub").textContent = subtitle;
  document.getElementById("btn-welcome-retry").classList.toggle("hidden", !waitingIdle);
  setWelcomeStep("wstep-drive", waitingIdle ? "waiting" : "active", waitingIdle ? "Não encontrado" : "Escaneando...");
  setWelcomeStep("wstep-dtb", "", "");
  setWelcomeStep("wstep-library", "", "");
}

export function enterWorkspaceSmoothly() {
  const welcome = document.getElementById("welcome-screen");
  const workspace = document.getElementById("app-workspace");
  if (!state.inWelcome) return;
  state.inWelcome = false;
  welcome.classList.add("connected", "leaving");
  setTimeout(() => {
    welcome.classList.add("hidden");
    welcome.classList.remove("leaving");
    workspace.classList.remove("workspace-hidden");
  }, 260);
}

export function updateEjectButtonUI() {
  const letter = getActiveSdDriveLetter(state);
  const btn = document.getElementById("btn-top-eject");
  const lbl = document.getElementById("top-eject-label");
  const menuAct = document.getElementById("menu-act-eject-sd");
  if (btn) btn.classList.toggle("hidden", !letter);
  if (lbl) lbl.textContent = letter ? `Ejetar ${letter}` : "Ejetar SD";
  if (menuAct) menuAct.disabled = !letter;
}

export async function resetDisconnectedState(reasonTitle = "Cartão SD desconectado") {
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
  showWelcomeScreen(
    reasonTitle,
    "Insira o cartão microSD do seu R36S no leitor ou escolha uma pasta manualmente."
  );

  if (hadPending > 0) {
    showToast(`Cartão SD desconectado (${hadPending} alteração(ões) não salva(s) descartada(s)).`);
  } else {
    showToast("Cartão SD desconectado.");
  }
}

export async function runConnectionSequence(isStartup = false) {
  if (state.connecting) return;
  state.connecting = true;

  try {
    if (state.inWelcome) {
      document.getElementById("welcome-screen").classList.remove("idle");
      document.getElementById("btn-welcome-retry").classList.add("hidden");
      document.getElementById("welcome-title").textContent = isStartup
        ? "Bem-vindo ao R36Studio"
        : "Detectando cartão SD...";
      document.getElementById("welcome-sub").textContent = "Verificando unidades removíveis...";
      setWelcomeStep("wstep-drive", "active", "Escaneando...");
      setWelcomeStep("wstep-dtb", "", "");
      setWelcomeStep("wstep-library", "", "");
    }

    const data = await apiClient.getDrives(false);
    state.drives = data.drives || [];

    const bootDrive = state.drives.find((d) => d.role === "boot" || d.role === "combined");
    const romDrive = state.drives.find((d) => d.role === "roms" || d.role === "combined");

    if (!bootDrive && !romDrive) {
      if (state.bootRoot || state.romRoot) {
        await resetDisconnectedState("Cartão SD desconectado");
      } else if (state.inWelcome) {
        document.getElementById("welcome-screen").classList.add("idle");
        document.getElementById("btn-welcome-retry").classList.remove("hidden");
        document.getElementById("welcome-title").textContent = "Nenhum cartão SD encontrado";
        document.getElementById("welcome-sub").textContent =
          "Insira o microSD do seu R36S no leitor (detecção automática ativa).";
        setWelcomeStep("wstep-drive", "waiting", "Não encontrado");
      }
      _watcherHooks.renderHomeSummary?.();
      return;
    }

    const mountsDesc = [bootDrive?.mountpoint, romDrive?.mountpoint]
      .filter((v, i, a) => v && a.indexOf(v) === i)
      .join(" · ");
    if (state.inWelcome) {
      document.getElementById("welcome-title").textContent = "Cartão microSD detectado";
      document.getElementById("welcome-sub").textContent = "Preparando ambiente do seu R36S...";
      setWelcomeStep("wstep-drive", "done", mountsDesc);
      setWelcomeStep("wstep-dtb", "active", "Analisando DTB...");
    }

    if (bootDrive) {
      state.bootMediaToken = bootDrive.media_token || "";
      await _watcherHooks.selectBootRoot?.(bootDrive.mountpoint, bootDrive.label, false);
      const hwLabel =
        state.diagnostic?.hardware_family === "clone_k36"
          ? "Clone K36"
          : state.diagnostic?.hardware_family === "original_r36s"
          ? "R36S Original"
          : "Analisado";
      if (state.inWelcome) setWelcomeStep("wstep-dtb", "done", hwLabel);
    } else if (state.inWelcome) {
      setWelcomeStep("wstep-dtb", "done", "Somente ROMs");
    }

    if (romDrive) {
      state.romMediaToken = romDrive.media_token || "";
      if (state.inWelcome) setWelcomeStep("wstep-library", "active", "Indexando jogos...");
      await _watcherHooks.selectRomRoot?.(romDrive.mountpoint, romDrive.detected_profile_id || "", false);
      const total = state.systemsData ? `${state.systemsData.total_games.toLocaleString("pt-BR")} jogos` : "Pronto";
      if (state.inWelcome) setWelcomeStep("wstep-library", "done", total);
    } else if (state.inWelcome) {
      setWelcomeStep("wstep-library", "done", "Sem partição ROMs");
    }

    await _watcherHooks.loadCachedLinuxReport?.();

    _watcherHooks.renderHomeSummary?.();
    updateEjectButtonUI();

    if (state.inWelcome) {
      setTimeout(() => enterWorkspaceSmoothly(), 420);
    } else {
      showToast(`Cartão SD conectado (${mountsDesc}).`);
    }
  } catch (err) {
    if (state.inWelcome) {
      document.getElementById("welcome-sub").textContent = `Erro na detecção: ${err.message}`;
    } else {
      showToast(`Erro ao escanear: ${err.message}`);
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

      if (decision.action === "init_signature" || decision.action === "signature_changed") {
        state.lastDriveSignature = decision.nextSignature;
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
  const targetPath = state.romRoot || state.bootRoot || "";
  const letter = getActiveSdDriveLetter(state);
  if (!letter) {
    showToast("Nenhum cartão SD conectado para ejetar.");
    return;
  }
  const pendingCount = state.pendingChanges.length;
  const msg = pendingCount
    ? `Você possui ${pendingCount} alteração(ões) pendente(s) não salvas na fila. Deseja descartar e ejetar o cartão SD (${letter}) com segurança?`
    : `Ejetar o cartão SD (${letter}) com segurança para remoção?`;
  const ok = await askConfirm("Ejetar Cartão SD", msg, "Ejetar");
  if (!ok) return;

  const btn = document.getElementById("btn-top-eject");
  if (btn) btn.disabled = true;
  try {
    const res = await apiClient.ejectDrive(targetPath);
    if (res.ejected) {
      await resetDisconnectedState("Cartão SD ejetado com segurança");
      showToast(res.message || `Cartão SD (${letter}) ejetado com segurança.`);
    } else {
      showToast(res.message || `Não foi possível ejetar ${letter}.`);
    }
  } catch (err) {
    showToast(`Erro ao ejetar: ${err.message}`);
  } finally {
    if (btn) btn.disabled = false;
  }
}

export async function scanDrives() {
  const btn = document.getElementById("btn-scan-drives");
  btn?.classList.add("spinning");
  try {
    await runConnectionSequence(false);
  } finally {
    btn?.classList.remove("spinning");
  }
}
