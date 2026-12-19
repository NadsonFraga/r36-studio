/* R36Studio — ES Module entry point, event wiring & bootstrap */

import { apiClient } from "./api.js";
import {
  ejectSdCard,
  enterWorkspaceSmoothly,
  getPrimaryUnknownDrive,
  ignoreActiveUnknownDrive,
  registerDriveWatcherHooks,
  restoreIgnoredUnknownDrives,
  runConnectionSequence,
  scanDrives,
  setWelcomeStep,
  startDriveWatcher,
  updateEjectButtonUI,
} from "./drive-watcher.js";
import { formatBytes } from "./format.js";
import {
  pollBackupJobs,
  pollDownloadJobs,
  pollOsJobs,
  registerJobHooks,
  renderDownloadsUI,
} from "./jobs.js";
import { preloadPixelManifest } from "./loaders.js";
import { navigateHistory, registerNavigationHooks, switchView } from "./navigation.js";
import { loadWizardState, saveWizardState, state } from "./state.js";
import { applyAccentPreset, initTheme } from "./theme.js";
import {
  bindHorizontalResizer,
  bindSearchField,
  bindViewAndZoom,
  closeAllMenus,
  closeConfirmModal,
  handleConfirmModalInput,
  handleConfirmModalKeydown,
  initIntegratedWindowChrome,
  openExternalUrl,
  pickFile,
  pickFolder,
  revealPath,
  showToast,
  winClose,
} from "./ui-helpers.js";
import {
  applyBackupPreset,
  inspectRestoreSource,
  loadBackupSources,
  loadWizardDisks,
  recalcBackupEstimatedSize,
  renderWizardUI,
  runWizardStep1,
  runWizardStep2,
  runWizardStep4,
  setSystemSubtab,
  setWizardStep,
  startModularBackup,
  startModularRestore,
  startWizardGamesBackup,
} from "./views/backup-restore.js";
import {
  backupBootDtb,
  closeDtbModal,
  closeLinuxSystemsModal,
  loadBackupSummary,
  loadCachedLinuxReport,
  openDtbModal,
  openLinuxSystemsModal,
  renderHomeSummary,
  renderLinuxSystemsList,
  runLinuxPartitionRead,
  selectBootRoot,
  testUploadedDtbFile,
} from "./views/home.js";
import {
  applyConsoleZoom,
  closeConsoleContextMenu,
  closeConsoleInfoModal,
  closeContextMenu,
  closeCreateConsoleModal,
  closeDrawer,
  generateBulkRenamePreview,
  handleConsoleContextAction,
  handleContextAction,
  loadGamesPage,
  loadSystems,
  openCreateConsoleModal,
  queueRomImports,
  queueSelectedBulkRenames,
  renderConsolesGrid,
  renderCoversTool,
  renderCreateConsolePreview,
  renderFiltersDrawer,
  renderGames,
  selectRomRoot,
  submitCreateConsoleFolder,
  toggleTitlesVisibility,
} from "./views/library.js";
import {
  addCustomGithubOs,
  copyAssistedImagePath,
  injectAssistedDtb,
  loadAssistedFlashers,
  loadOsCatalog,
  loadRemovableDisks,
  prepareAssistedFlashClean,
  prepareAssistedFlashDtb,
  renderOsTab,
  startSystemSnapshotFromBackup,
} from "./views/os-catalog.js";
import {
  applyPendingChanges,
  closeChangesModal,
  discardAllPendingChanges,
  openChangesModal,
  updatePendingUI,
} from "./views/pending-changes.js";
import {
  closePmContextMenu,
  closePortModal,
  handlePmContextAction,
  loadPortMasterCatalog,
  loadPortMasterEnvStatus,
  openPortModal,
  renderPortMasterGrid,
} from "./views/portmaster.js";
import { loadSdDoctorDisks } from "./views/sd-doctor.js";
import { loadConfigAndProfiles } from "./views/settings.js";

function registerCrossModuleHooks() {
  registerNavigationHooks({
    onPortMaster: () => loadPortMasterCatalog(false),
    onConsoles: () => renderConsolesGrid(),
    onCovers: () => renderCoversTool(),
    onDownloads: () => renderDownloadsUI(),
    onBackup: (openSystemSubtab) => {
      if (openSystemSubtab) setSystemSubtab(openSystemSubtab);
      loadBackupSources();
      loadOsCatalog();
      pollBackupJobs();
      pollOsJobs();
    },
    onCloseDrawer: () => closeDrawer(),
  });

  registerDriveWatcherHooks({
    renderHomeSummary,
    selectBootRoot,
    selectRomRoot,
    loadCachedLinuxReport,
    updatePendingUI,
    closeOverlays: () => {
      closeDrawer();
      closeChangesModal();
      closeDtbModal();
      closeContextMenu();
      closePmContextMenu();
      closeConsoleContextMenu();
      closeCreateConsoleModal();
      closeConsoleInfoModal();
      closeLinuxSystemsModal();
    },
  });

  registerJobHooks({
    loadPortMasterCatalog,
    loadPortMasterEnvStatus,
    openPortModal,
    loadSystems,
    renderWizardUI,
    startWizardGamesBackup,
    setSystemSubtab,
    renderOsTab,
  });
}

function wireEvents() {
  // App icon + History Back / Forward arrows
  document.getElementById("btn-app-home").addEventListener("click", () => {
    if (!state.inWelcome) switchView("dashboard");
  });
  document.getElementById("btn-nav-back").addEventListener("click", () => navigateHistory(-1));
  document.getElementById("btn-nav-forward").addEventListener("click", () => navigateHistory(1));
  document.addEventListener("keydown", (e) => {
    if (e.altKey && e.key === "ArrowLeft") {
      e.preventDefault();
      navigateHistory(-1);
    }
    if (e.altKey && e.key === "ArrowRight") {
      e.preventDefault();
      navigateHistory(1);
    }
  });
  document.addEventListener("mouseup", (e) => {
    if (e.button === 3) navigateHistory(-1);
    if (e.button === 4) navigateHistory(1);
  });

  // Offline .dtb tester (drag & drop or file picker)
  const dtbBar = document.getElementById("dtb-tester-bar");
  const dtbInput = document.getElementById("file-dtb-test-input");
  document.getElementById("btn-dtb-test-pick").addEventListener("click", () => dtbInput.click());
  document.getElementById("btn-dtb-test-clear").addEventListener("click", () => {
    state.dtbTestResult = null;
    document.getElementById("dtb-tester-result").classList.add("hidden");
    document.getElementById("dtb-tester-result").innerHTML = "";
    document.getElementById("btn-dtb-test-clear").classList.add("hidden");
  });
  dtbInput.addEventListener("change", (e) => {
    if (e.target.files?.[0]) testUploadedDtbFile(e.target.files[0]);
    dtbInput.value = "";
  });
  dtbBar.addEventListener("dragover", (e) => {
    e.preventDefault();
    dtbBar.classList.add("dragover");
  });
  dtbBar.addEventListener("dragleave", () => dtbBar.classList.remove("dragover"));
  dtbBar.addEventListener("drop", (e) => {
    e.preventDefault();
    dtbBar.classList.remove("dragover");
    if (e.dataTransfer.files?.[0]) testUploadedDtbFile(e.dataTransfer.files[0]);
  });

  // Welcome screen actions
  document.getElementById("btn-welcome-retry").addEventListener("click", () => runConnectionSequence(false));
  document.getElementById("btn-welcome-pick-roms").addEventListener("click", async () => {
    const p = await pickFolder("Selecionar pasta de ROMs (EASYROMS / EE_ROMS)");
    if (p) {
      setWelcomeStep("wstep-drive", "done", "Pasta manual", true);
      setWelcomeStep("wstep-dtb", "done", "Ignorada", true);
      setWelcomeStep("wstep-library", "active", "Lendo biblioteca...", true);
      await selectRomRoot(p);
      setWelcomeStep(
        "wstep-library",
        "done",
        `${state.systemsData?.total_games?.toLocaleString("pt-BR") || 0} jogos`,
        true
      );
      enterWorkspaceSmoothly();
      switchView("dashboard");
    }
  });
  document.getElementById("btn-welcome-skip").addEventListener("click", () => {
    state.allowOfflineMode = true;
    renderHomeSummary();
    enterWorkspaceSmoothly();
  });

  // Welcome unknown removable drive actions & 2-Choice-Card modal
  const welcomeCardOptModal = document.getElementById("welcome-card-options-modal");
  let selectedWelcomeCardChoice = "install";

  const setWelcomeCardChoice = (choice) => {
    selectedWelcomeCardChoice = choice === "doctor" ? "doctor" : "install";
    document.querySelectorAll("[data-welcome-card-choice]").forEach((btn) => {
      const isSelected = btn.dataset.welcomeCardChoice === selectedWelcomeCardChoice;
      btn.classList.toggle("selected", isSelected);
      btn.setAttribute("aria-checked", isSelected ? "true" : "false");
    });
  };

  const closeWelcomeCardOptionsModal = () => {
    welcomeCardOptModal?.classList.add("hidden");
  };

  const openWelcomeCardOptionsModal = () => {
    const drive = getPrimaryUnknownDrive();
    const mountMatch = String(drive?.mountpoint || "").match(/^([A-Za-z]:)/);
    const letter = mountMatch ? mountMatch[1].toUpperCase() : drive?.mountpoint || "removível";
    const sizeText = drive?.total_bytes ? formatBytes(drive.total_bytes) : "capacidade desconhecida";

    const titleEl = document.getElementById("welcome-card-opt-title");
    const subEl = document.getElementById("welcome-card-opt-sub");
    if (titleEl) titleEl.textContent = `Opções para a unidade ${letter}`;
    if (subEl) {
      subEl.textContent = `Esta unidade removível (${sizeText}) não possui sistema ou pastas de jogos do R36S visíveis no Windows. Escolha como deseja prosseguir:`;
    }
    setWelcomeCardChoice("install");
    welcomeCardOptModal?.classList.remove("hidden");
  };

  const confirmWelcomeCardChoice = () => {
    closeWelcomeCardOptionsModal();
    state.allowOfflineMode = true;
    renderHomeSummary();
    enterWorkspaceSmoothly();
    switchView("backup");
    if (selectedWelcomeCardChoice === "doctor") {
      setSystemSubtab("os");
      state.osTab = "doctor";
      document
        .querySelectorAll("[data-os-tab]")
        .forEach((t) => t.classList.toggle("active", t.dataset.osTab === "doctor"));
      renderOsTab();
    } else {
      setSystemSubtab("wizard");
    }
  };

  document.getElementById("btn-welcome-unknown-options")?.addEventListener("click", openWelcomeCardOptionsModal);
  document.getElementById("btn-welcome-unknown-ignore")?.addEventListener("click", ignoreActiveUnknownDrive);
  document.getElementById("btn-welcome-restore-ignored")?.addEventListener("click", restoreIgnoredUnknownDrives);
  document.getElementById("btn-welcome-card-opt-cancel")?.addEventListener("click", closeWelcomeCardOptionsModal);
  document.getElementById("btn-welcome-card-opt-continue")?.addEventListener("click", confirmWelcomeCardChoice);
  welcomeCardOptModal?.addEventListener("click", (e) => {
    if (e.target === welcomeCardOptModal) closeWelcomeCardOptionsModal();
  });
  document.querySelectorAll("[data-welcome-card-choice]").forEach((btn) => {
    btn.addEventListener("click", () => setWelcomeCardChoice(btn.dataset.welcomeCardChoice));
    btn.addEventListener("dblclick", () => {
      setWelcomeCardChoice(btn.dataset.welcomeCardChoice);
      confirmWelcomeCardChoice();
    });
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && welcomeCardOptModal && !welcomeCardOptModal.classList.contains("hidden")) {
      e.preventDefault();
      closeWelcomeCardOptionsModal();
    }
  });

  // Desktop menu bar (legacy — kept intact for M0 zero visual change)
  document.querySelectorAll(".menu-trigger").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const grp = btn.closest(".menu-group");
      const wasOpen = grp.classList.contains("open");
      closeAllMenus();
      if (!wasOpen) grp.classList.add("open");
    });
  });

  document.querySelectorAll(".menu-popup [data-action]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const act = btn.dataset.action;
      closeAllMenus();
      if (act === "scan-drives") await scanDrives();
      else if (act === "eject-sd") await ejectSdCard();
      else if (act === "pick-boot") {
        const p = await pickFolder("Selecionar pasta Boot");
        if (p) {
          await selectBootRoot(p);
          enterWorkspaceSmoothly();
          switchView("dashboard");
        }
      } else if (act === "pick-roms") {
        const p = await pickFolder("Selecionar pasta ROMs");
        if (p) {
          await selectRomRoot(p);
          enterWorkspaceSmoothly();
          switchView("library-games");
        }
      } else if (act === "backup-boot") await backupBootDtb();
      else if (act === "rescan-library") await loadSystems(true);
      else if (act === "goto-settings") {
        enterWorkspaceSmoothly();
        switchView("settings");
      } else if (act === "win-close") winClose();
      else if (act === "review-changes") openChangesModal();
      else if (act === "discard-changes") discardAllPendingChanges();
      else if (act === "goto-bulk") {
        enterWorkspaceSmoothly();
        switchView("library-bulk");
      } else if (act === "goto-covers") {
        enterWorkspaceSmoothly();
        switchView("library-covers");
      } else if (act === "mode-grid") {
        state.viewMode = "grid";
        document.getElementById("btn-view-grid").classList.add("active");
        document.getElementById("btn-view-list").classList.remove("active");
        renderGames();
      } else if (act === "mode-list") {
        state.viewMode = "list";
        document.getElementById("btn-view-list").classList.add("active");
        document.getElementById("btn-view-grid").classList.remove("active");
        renderGames();
      } else if (act === "toggle-titles") toggleTitlesVisibility();
      else if (act === "toggle-filters") {
        enterWorkspaceSmoothly();
        switchView("library-games");
        state.drawerMode === "filters" ? closeDrawer() : renderFiltersDrawer();
      } else if (act === "open-dtb-modal") openDtbModal();
      else if (act === "open-app-dir") {
        if (state.health?.app_root) revealPath(state.health.app_root);
      } else if (act === "goto-portmaster") {
        enterWorkspaceSmoothly();
        switchView("portmaster");
      } else if (act === "goto-flasher") {
        enterWorkspaceSmoothly();
        switchView("flasher");
      } else if (act === "open-github") openExternalUrl(state.config?.community?.repository_url);
      else if (act === "about") showToast("R36Studio v0.2 · Gerenciador Portátil Open-Source");
    });
  });

  document.addEventListener("click", () => {
    closeAllMenus();
    closeContextMenu();
    closePmContextMenu();
    closeConsoleContextMenu();
  });

  // Unified Desktop Clean confirm modal
  document.getElementById("btn-confirm-cancel").addEventListener("click", () => closeConfirmModal(false));
  document.getElementById("btn-confirm-ok").addEventListener("click", () => closeConfirmModal(true));
  document.getElementById("confirm-phrase-input")?.addEventListener("input", handleConfirmModalInput);
  document.getElementById("confirm-modal").addEventListener("click", (e) => {
    if (e.target.id === "confirm-modal") closeConfirmModal(false);
  });
  document.addEventListener("keydown", handleConfirmModalKeydown);

  // PortMaster context menu
  document.querySelectorAll("#pm-context-menu [data-pm-ctx]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      handlePmContextAction(btn.dataset.pmCtx);
    });
  });

  document.getElementById("btn-top-eject").addEventListener("click", ejectSdCard);
  document.getElementById("btn-top-pending").addEventListener("click", openChangesModal);
  document.getElementById("btn-downloads-clear-done").addEventListener("click", async () => {
    const done = (state.downloadJobs || []).filter((j) => j.status !== "running");
    for (const j of done) {
      await apiClient.dismissPortMasterJob(j.id);
    }
    await pollDownloadJobs();
  });
  document.getElementById("btn-games-refresh").addEventListener("click", () => {
    if (state.romRoot) loadSystems(true);
  });

  // Linux es_systems.cfg explorer modal
  document.getElementById("btn-linux-systems-close").addEventListener("click", closeLinuxSystemsModal);
  document.getElementById("linux-systems-modal").addEventListener("click", (e) => {
    if (e.target.id === "linux-systems-modal") closeLinuxSystemsModal();
  });
  bindSearchField({
    inputId: "linux-systems-search",
    clearBtnId: "btn-linux-systems-clear",
    debounceMs: 0,
    onSearch: (val) => renderLinuxSystemsList(val),
  });

  // Sidebar
  document.getElementById("btn-toggle-library").addEventListener("click", () => {
    document.getElementById("nav-group-library").classList.toggle("open");
  });
  document.querySelectorAll(".nav-btn[data-view], .nav-sub-btn[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  // Home
  document.getElementById("btn-scan-drives").addEventListener("click", scanDrives);
  document.getElementById("btn-dtb-modal-close").addEventListener("click", closeDtbModal);
  document.getElementById("dtb-modal").addEventListener("click", (e) => {
    if (e.target.id === "dtb-modal") closeDtbModal();
  });

  // Resizable Left Sidebar & Right Floating Drawer
  bindHorizontalResizer({
    handleId: "sidebar-resizer",
    cssVar: "--sidebar-w",
    storageKey: "r36studio_sidebar_w",
    minW: 175,
    maxW: 340,
    defaultW: 224,
    edge: "right",
  });
  bindHorizontalResizer({
    handleId: "drawer-resizer",
    cssVar: "--drawer-w",
    storageKey: "r36studio_drawer_w",
    minW: 280,
    maxW: 560,
    defaultW: 348,
    edge: "left",
  });

  // Games unified search, view mode & zoom
  bindSearchField({
    inputId: "games-search-input",
    clearBtnId: "btn-clear-search",
    debounceMs: 200,
    onSearch: () => {
      if (state.romRoot) loadGamesPage(1);
    },
  });
  bindViewAndZoom({
    gridBtnId: "btn-view-grid",
    listBtnId: "btn-view-list",
    zoomId: "cover-zoom-range",
    cssVar: "--cover-w",
    onModeChange: (mode) => {
      state.viewMode = mode;
      renderGames();
    },
  });

  document.getElementById("select-system-filter").addEventListener("change", (e) => {
    state.selectedSystemId = e.target.value;
    loadGamesPage(1);
  });
  document.getElementById("select-sort-games").addEventListener("change", (e) => {
    state.sortGames = e.target.value;
    loadGamesPage(1);
  });
  document.getElementById("btn-open-filters").addEventListener("click", () => {
    state.drawerMode === "filters" ? closeDrawer() : renderFiltersDrawer();
  });
  document.getElementById("btn-close-drawer").addEventListener("click", closeDrawer);

  document.getElementById("select-quick-filter").addEventListener("change", (e) => {
    state.quickFilter = e.target.value;
    loadGamesPage(1);
  });

  document.getElementById("btn-toggle-titles").addEventListener("click", toggleTitlesVisibility);

  document.getElementById("btn-games-prev").addEventListener("click", () => {
    if (state.gamesPage > 1) loadGamesPage(state.gamesPage - 1);
  });
  document.getElementById("btn-games-next").addEventListener("click", () => {
    if (state.gamesPage < state.gamesTotalPages) loadGamesPage(state.gamesPage + 1);
  });

  // Unified Single-Target Clickable + Drag-and-Drop ROM Dropzone
  const romInput = document.getElementById("file-rom-input");
  const dz = document.getElementById("dropzone");
  dz.addEventListener("click", () => romInput.click());
  dz.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      romInput.click();
    }
  });
  romInput.addEventListener("change", (e) => {
    queueRomImports(e.target.files);
    romInput.value = "";
  });
  dz.addEventListener("dragover", (e) => {
    e.preventDefault();
    dz.classList.add("dragover");
  });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    queueRomImports(e.dataTransfer.files);
  });

  // Consoles tabs, unified view/zoom/search, filters, context menu & create modal
  document.querySelectorAll("[data-console-tab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      state.consoleTab = tab.dataset.consoleTab;
      document.querySelectorAll("[data-console-tab]").forEach((t) => t.classList.toggle("active", t === tab));
      renderConsolesGrid();
    });
  });
  bindViewAndZoom({
    gridBtnId: "btn-consoles-grid",
    listBtnId: "btn-consoles-list",
    zoomId: "console-zoom-range",
    onModeChange: (mode) => {
      state.consoleViewMode = mode;
      renderConsolesGrid();
    },
    onZoom: (val) => applyConsoleZoom(val),
  });
  bindSearchField({
    inputId: "consoles-search-input",
    clearBtnId: "btn-consoles-clear-search",
    debounceMs: 0,
    onSearch: (val) => {
      state.consoleSearch = val;
      renderConsolesGrid();
    },
  });
  document.getElementById("select-console-mfr").addEventListener("change", (e) => {
    state.consoleMfr = e.target.value;
    renderConsolesGrid();
  });
  document.getElementById("select-console-era").addEventListener("change", (e) => {
    state.consoleEra = e.target.value;
    renderConsolesGrid();
  });
  document.getElementById("select-console-sort").addEventListener("change", (e) => {
    state.consoleSort = e.target.value;
    renderConsolesGrid();
  });
  document.getElementById("chk-hide-unidentified").addEventListener("change", (e) => {
    state.hideUnidentifiedConsoles = e.target.checked;
    renderConsolesGrid();
  });
  document.getElementById("create-console-select").addEventListener("change", renderCreateConsolePreview);
  document.querySelectorAll("#console-context-menu [data-con-ctx]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      handleConsoleContextAction(btn.dataset.conCtx);
    });
  });
  document.getElementById("btn-consoles-read-linux").addEventListener("click", () => {
    if (state.linuxReport?.systems?.length) openLinuxSystemsModal();
    else runLinuxPartitionRead();
  });
  document.getElementById("btn-console-info-close").addEventListener("click", closeConsoleInfoModal);
  document.getElementById("console-info-modal").addEventListener("click", (e) => {
    if (e.target.id === "console-info-modal") closeConsoleInfoModal();
  });
  document.getElementById("btn-open-create-console").addEventListener("click", openCreateConsoleModal);
  document.getElementById("btn-create-console-close").addEventListener("click", closeCreateConsoleModal);
  document.getElementById("btn-create-console-cancel").addEventListener("click", closeCreateConsoleModal);
  document.getElementById("btn-create-console-submit").addEventListener("click", submitCreateConsoleFolder);
  document.getElementById("create-console-modal").addEventListener("click", (e) => {
    if (e.target.id === "create-console-modal") closeCreateConsoleModal();
  });

  document.getElementById("select-profile").addEventListener("change", async (e) => {
    state.profileId = e.target.value;
    if (state.romRoot) await loadSystems(false);
  });
  document.getElementById("btn-rescan-library").addEventListener("click", () => loadSystems(true));

  // Bulk rename
  document.getElementById("btn-bulk-preview").addEventListener("click", generateBulkRenamePreview);
  document.getElementById("btn-bulk-queue").addEventListener("click", queueSelectedBulkRenames);

  // Context menu
  document.querySelectorAll("#context-menu [data-ctx]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      handleContextAction(btn.dataset.ctx);
    });
  });

  // Pending changes modal
  document.getElementById("btn-changes-modal-close").addEventListener("click", closeChangesModal);
  document.getElementById("btn-changes-cancel").addEventListener("click", closeChangesModal);
  document.getElementById("btn-changes-discard").addEventListener("click", discardAllPendingChanges);
  document.getElementById("btn-changes-apply").addEventListener("click", applyPendingChanges);
  document.getElementById("changes-modal").addEventListener("click", (e) => {
    if (e.target.id === "changes-modal") closeChangesModal();
  });

  // Unified Sistema view (Trocar SO, Backup, Restaurar, Catálogo & Gravar)
  document.querySelectorAll("[data-backup-tab]").forEach((tab) => {
    tab.addEventListener("click", () => setSystemSubtab(tab.dataset.backupTab));
  });
  document.querySelectorAll("[data-bkp-preset]").forEach((btn) => {
    btn.addEventListener("click", () => applyBackupPreset(btn.dataset.bkpPreset));
  });
  document.getElementById("btn-backup-toggle-details").addEventListener("click", () => {
    document.getElementById("backup-custom-details").classList.toggle("hidden");
  });

  // 4-Step OS Upgrade Wizard controls
  document.querySelectorAll("[data-wiz-step]").forEach((btn) => {
    btn.addEventListener("click", () => setWizardStep(btn.dataset.wizStep));
  });
  document.getElementById("btn-wiz-run-1").addEventListener("click", runWizardStep1);
  document.getElementById("btn-wiz-skip-1").addEventListener("click", () => setWizardStep(2));
  document.getElementById("btn-wiz-back-2").addEventListener("click", () => setWizardStep(1));
  document.getElementById("btn-wiz-skip-2").addEventListener("click", () => setWizardStep(3));
  document.getElementById("btn-wiz-run-2").addEventListener("click", runWizardStep2);
  document.getElementById("btn-wiz-pick-image").addEventListener("click", async () => {
    const p = await pickFile("Selecionar imagem de Sistema (.img, .img.gz, .img.xz, .zip)", "image");
    if (p) {
      document.getElementById("wiz-image-input").value = p;
      const ws = state.wizard || loadWizardState();
      ws.imagePath = p;
      saveWizardState(ws);
    }
  });
  document.getElementById("btn-wiz-goto-catalog").addEventListener("click", () => {
    setSystemSubtab("os");
    state.osTab = "compatible";
    document
      .querySelectorAll("[data-os-tab]")
      .forEach((t) => t.classList.toggle("active", t.dataset.osTab === "compatible"));
    renderOsTab();
  });
  document.getElementById("btn-wiz-refresh-disks")?.addEventListener("click", loadWizardDisks);
  document.getElementById("btn-wiz-back-3").addEventListener("click", () => setWizardStep(2));
  document.getElementById("btn-wiz-eject").addEventListener("click", ejectSdCard);
  document.getElementById("btn-wiz-next-3").addEventListener("click", async () => {
    await scanDrives();
    const ws = state.wizard || loadWizardState();
    ws.done[3] = true;
    saveWizardState(ws);
    setWizardStep(4);
  });
  document.getElementById("btn-wiz-back-4").addEventListener("click", () => setWizardStep(3));
  document.getElementById("btn-wiz-pick-bkp").addEventListener("click", async () => {
    const p = await pickFolder("Selecionar pasta de Backup");
    if (p) {
      document.getElementById("wiz-restore-path").value = p;
      const ws = state.wizard || loadWizardState();
      ws.backupPath = p;
      saveWizardState(ws);
    }
  });
  document.getElementById("btn-wiz-run-4").addEventListener("click", runWizardStep4);
  document.getElementById("btn-wiz-reset").addEventListener("click", () => {
    saveWizardState({ step: 1, done: {}, backupPath: "", imagePath: "" });
    renderWizardUI();
    showToast("Fluxo reiniciado.");
  });
  document.getElementById("btn-backup-rescan").addEventListener("click", loadBackupSources);
  document.getElementById("btn-backup-pick-dest").addEventListener("click", async () => {
    const p = await pickFolder("Selecionar pasta de destino do Backup");
    if (p) document.getElementById("backup-dest-input").value = p;
  });
  document.getElementById("backup-inc-images").addEventListener("change", recalcBackupEstimatedSize);
  document.getElementById("backup-inc-videos").addEventListener("change", recalcBackupEstimatedSize);
  document.getElementById("btn-backup-sel-all-con").addEventListener("click", () => {
    document.querySelectorAll("[data-bkp-con]").forEach((cb) => {
      cb.checked = true;
    });
    recalcBackupEstimatedSize();
  });
  document.getElementById("btn-backup-sel-none-con").addEventListener("click", () => {
    document.querySelectorAll("[data-bkp-con]").forEach((cb) => {
      cb.checked = false;
    });
    recalcBackupEstimatedSize();
  });
  document.getElementById("btn-backup-start").addEventListener("click", startModularBackup);
  document.getElementById("btn-restore-pick-folder").addEventListener("click", async () => {
    const p = await pickFolder("Selecionar pasta de Backup");
    if (p) await inspectRestoreSource(p);
  });
  document.getElementById("btn-restore-pick-zip").addEventListener("click", async () => {
    const p = await pickFile("Selecionar arquivo de Backup (.zip)", "zip");
    if (p) await inspectRestoreSource(p);
  });
  document.getElementById("btn-restore-start").addEventListener("click", startModularRestore);
  document.getElementById("btn-backup-sys-snapshot").addEventListener("click", startSystemSnapshotFromBackup);

  // Sistema / OS tabs, Native Flasher & GitHub custom repo
  document.querySelectorAll("[data-os-tab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      state.osTab = tab.dataset.osTab;
      document.querySelectorAll("[data-os-tab]").forEach((t) => t.classList.toggle("active", t === tab));
      renderOsTab();
    });
  });
  document.getElementById("btn-github-lookup").addEventListener("click", addCustomGithubOs);
  document.getElementById("btn-os-pick-image").addEventListener("click", async () => {
    const p = await pickFile("Selecionar imagem de Sistema (.img, .img.gz, .img.xz, .zip)", "image");
    if (p) document.getElementById("os-flash-image-input").value = p;
  });
  document.getElementById("btn-os-refresh-disks")?.addEventListener("click", async () => {
    await loadRemovableDisks();
    await loadAssistedFlashers();
  });
  document.getElementById("btn-os-copy-image-path")?.addEventListener("click", copyAssistedImagePath);
  document.getElementById("btn-os-prepare-dtb")?.addEventListener("click", prepareAssistedFlashDtb);
  document.getElementById("btn-os-prepare-clean")?.addEventListener("click", prepareAssistedFlashClean);
  document.getElementById("btn-os-inject-dtb")?.addEventListener("click", () => injectAssistedDtb(false));
  document.getElementById("btn-os-rescan-sd")?.addEventListener("click", async () => {
    await scanDrives();
    await loadRemovableDisks();
    await loadAssistedFlashers();
    showToast("Cartão SD reescaneado.");
  });
  document.getElementById("btn-os-goto-doctor")?.addEventListener("click", () => {
    state.osTab = "doctor";
    document.querySelectorAll("[data-os-tab]").forEach((t) => t.classList.toggle("active", t.dataset.osTab === "doctor"));
    renderOsTab();
  });
  document.getElementById("btn-os-eject-sd")?.addEventListener("click", ejectSdCard);
  const btnSdDocRefresh = document.getElementById("btn-sd-doctor-refresh");
  if (btnSdDocRefresh) btnSdDocRefresh.addEventListener("click", loadSdDoctorDisks);
  document.querySelectorAll("#os-tab-doctor-pane [data-open-url]").forEach((btn) => {
    btn.addEventListener("click", () => openExternalUrl(btn.dataset.openUrl));
  });

  // PortMaster (Explorar / Instalados + unified view/zoom/search engine)
  document.querySelectorAll("[data-pm-tab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      state.pm.tab = tab.dataset.pmTab;
      state.pm.page = 1;
      document.querySelectorAll("[data-pm-tab]").forEach((t) => t.classList.toggle("active", t === tab));
      document.getElementById("pm-hide-installed-wrap").classList.toggle("hidden", state.pm.tab === "installed");
      loadPortMasterCatalog(false);
    });
  });
  document
    .getElementById("btn-pm-open-site")
    .addEventListener("click", () => openExternalUrl("https://portmaster.games/games.html"));

  bindViewAndZoom({
    gridBtnId: "btn-pm-grid",
    listBtnId: "btn-pm-list",
    zoomId: "pm-zoom-range",
    cssVar: "--pm-w",
    onModeChange: (mode) => {
      state.pm.viewMode = mode;
      renderPortMasterGrid();
    },
  });
  bindSearchField({
    inputId: "pm-search",
    clearBtnId: "btn-pm-clear-search",
    debounceMs: 250,
    onSearch: () => {
      state.pm.page = 1;
      loadPortMasterCatalog(false);
    },
  });
  ["pm-type-filter", "pm-genre", "pm-sort", "pm-hide-installed"].forEach((id) => {
    document.getElementById(id).addEventListener("change", () => {
      state.pm.page = 1;
      loadPortMasterCatalog(false);
    });
  });
  document.getElementById("btn-pm-refresh").addEventListener("click", () => {
    state.pm.page = 1;
    loadPortMasterCatalog(true);
  });
  document.getElementById("btn-pm-prev").addEventListener("click", () => {
    if (state.pm.page > 1) {
      state.pm.page -= 1;
      loadPortMasterCatalog(false);
    }
  });
  document.getElementById("btn-pm-next").addEventListener("click", () => {
    if (state.pm.page < state.pm.totalPages) {
      state.pm.page += 1;
      loadPortMasterCatalog(false);
    }
  });
  document.getElementById("btn-pm-modal-close").addEventListener("click", closePortModal);
  document.getElementById("pm-modal").addEventListener("click", (e) => {
    if (e.target.id === "pm-modal") closePortModal();
  });

  // Settings tabs, Explorer path openers, Restore Defaults
  document.querySelectorAll(".pcsx-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      const key = tab.dataset.stab;
      document.querySelectorAll(".pcsx-tab").forEach((t) => t.classList.toggle("active", t === tab));
      document.querySelectorAll(".settings-pane").forEach((p) => p.classList.toggle("active", p.id === `stab-${key}`));
    });
  });
  document.getElementById("cfg-show-titles").addEventListener("change", (e) => {
    state.showTitles = e.target.checked;
    document.getElementById("btn-toggle-titles").classList.toggle("active", state.showTitles);
    renderGames();
  });
  document.getElementById("btn-open-app-root").addEventListener("click", () => {
    if (state.health?.app_root) revealPath(state.health.app_root);
  });
  document.getElementById("btn-open-backups-dir").addEventListener("click", () => {
    if (state.health?.backups_dir) revealPath(state.health.backups_dir);
  });
  document.getElementById("btn-restore-defaults").addEventListener("click", () => {
    document.getElementById("cfg-art-type").value = "Named_Boxarts";
    document.getElementById("cfg-auto-scrape").checked = true;
    document.getElementById("cfg-show-titles").checked = true;
    state.showTitles = true;
    document.getElementById("btn-toggle-titles").classList.add("active");
    document.getElementById("cover-zoom-range").value = "160";
    document.documentElement.style.setProperty("--cover-w", "160px");
    renderGames();
    showToast("Padrões restaurados (clique em Salvar para gravar no config.json).");
  });
  document.getElementById("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const patch = {
      scraper_art_type: document.getElementById("cfg-art-type").value,
      auto_scrape_on_import: document.getElementById("cfg-auto-scrape").checked,
      community: {
        repository_url: document.getElementById("cfg-repo-url").value.trim(),
      },
    };
    state.config = await apiClient.patchConfig(patch);
    showToast("config.json salvo.");
  });

  document
    .getElementById("btn-open-github")
    .addEventListener("click", () => openExternalUrl(state.config?.community?.repository_url));
}

async function init() {
  initTheme(null);
  if (typeof window !== "undefined") {
    window.applyAccentPreset = applyAccentPreset;
  }
  initIntegratedWindowChrome();
  preloadPixelManifest();
  registerCrossModuleHooks();
  wireEvents();
  updateEjectButtonUI();
  await Promise.all([loadConfigAndProfiles(), loadBackupSummary()]);
  initTheme(state.config);
  await runConnectionSequence(true);
  startDriveWatcher();
}

init();
