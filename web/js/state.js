/* R36Studio — Central application state & pure state helpers */

export const WIZ_STORAGE_KEY = "r36studio_os_wizard_v1";

export function createInitialState() {
  return {
    currentView: "dashboard",
    navHistory: ["dashboard"],
    navIndex: 0,
    dtbTestResult: null,
    config: null,
    health: null,
    profiles: [],
    drives: [],
    bootRoot: "",
    bootLabel: "",
    bootMediaToken: "",
    bootDigest: "",
    romRoot: "",
    romMediaToken: "",
    romSource: "",
    profileId: "",
    lastDriveSignature: null,
    connecting: false,
    inWelcome: true,
    allowOfflineMode: false,
    osFlashActive: false,
    systemsData: null,
    selectedSystemId: "all",
    consoleTab: "installed",
    consoleViewMode: "grid",
    consoleMfr: "",
    consoleEra: "",
    consoleSort: "games_desc",
    hideUnidentifiedConsoles: true,
    consoleSearch: "",
    contextConsole: null,
    viewMode: "grid",
    showTitles: true,
    quickFilter: "all",
    filterGenre: "",
    filterSubfolder: "",
    sortGames: "title",
    availableGenres: [],
    availableSubfolders: [],
    games: [],
    gamesPage: 1,
    gamesTotalPages: 1,
    gamesTotalFiltered: 0,
    gamesCacheBust: 0,
    pendingChanges: [],
    bulkSuggestions: [],
    diagnostic: null,
    linuxReport: null,
    backupSummary: null,
    osCatalog: null,
    osTab: "compatible",
    osReleases: {},
    drawerMode: null,
    activeGame: null,
    contextGame: null,
    pm: {
      loaded: false,
      tab: "explore",
      viewMode: "grid",
      page: 1,
      totalPages: 1,
      items: [],
      genresPopulated: false,
      activePort: null,
      contextPort: null,
    },
    downloadJobs: [],
    osJobs: [],
    backup: {
      tab: "create",
      scanData: null,
      restoreInfo: null,
      jobs: [],
      pollTimer: null,
      notifiedJobs: {},
    },
    downloadsPopupOpen: false,
    downloadsPollTimer: null,
    notifiedJobs: {},
    wizard: null,
  };
}

export const state = createInitialState();

export function resetStateForDisconnect(targetState = state) {
  const hadPending = targetState.pendingChanges.length;
  targetState.bootRoot = "";
  targetState.bootLabel = "";
  targetState.bootMediaToken = "";
  targetState.bootDigest = "";
  targetState.romRoot = "";
  targetState.romMediaToken = "";
  targetState.romSource = "";
  targetState.profileId = "";
  targetState.drives = [];
  targetState.diagnostic = null;
  targetState.linuxReport = null;
  targetState.systemsData = null;
  targetState.games = [];
  targetState.gamesTotalFiltered = 0;
  targetState.gamesTotalPages = 1;
  targetState.gamesPage = 1;
  targetState.selectedSystemId = "all";
  targetState.pendingChanges = [];
  targetState.bulkSuggestions = [];
  targetState.allowOfflineMode = false;
  return { hadPending };
}

export function getActiveSdDriveLetter(targetState = state) {
  const candidate = targetState.romRoot || targetState.bootRoot || "";
  const m = candidate.match(/^([A-Za-z]:)/);
  return m ? m[1].toUpperCase() : "";
}

export function hasActiveTransfers(targetState = state) {
  if (!targetState) return false;
  if (targetState.osFlashActive) return true;
  const lists = [targetState.downloadJobs, targetState.backup?.jobs, targetState.osJobs];
  return lists.some((list) => Array.isArray(list) && list.some((job) => job?.status === "running"));
}

export function resolveHardwareFamily(diagnostic) {
  return diagnostic?.hardware_family || "unknown";
}

export function resolveOsFamily(diagnostic, linuxReport) {
  return diagnostic?.detected_os_family || linuxReport?.os_family || "";
}

export function resolveOsVersion(diagnostic, linuxReport) {
  return linuxReport?.os_version || diagnostic?.installed_os || "";
}

export function loadWizardState(storage = typeof localStorage !== "undefined" ? localStorage : null) {
  try {
    const raw = storage?.getItem(WIZ_STORAGE_KEY);
    if (raw) return JSON.parse(raw);
  } catch {}
  return { step: 1, done: {}, backupPath: "", imagePath: "" };
}

export function saveWizardState(ws, storage = typeof localStorage !== "undefined" ? localStorage : null) {
  state.wizard = ws;
  try {
    storage?.setItem(WIZ_STORAGE_KEY, JSON.stringify(ws));
  } catch {}
}
