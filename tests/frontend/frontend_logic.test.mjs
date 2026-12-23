import test from "node:test";
import assert from "node:assert/strict";

import {
  API_CONTRACT,
  api,
  apiClient,
  buildApplyChangesPayload,
  buildBackupRestorePayload,
  buildBackupStartPayload,
  buildCleanDiskConfirmationPhrase,
  buildInjectDtbPayload,
  buildMediaUrl,
  buildSdDoctorCleanPayload,
  buildSdDoctorUnlockPayload,
  buildSystemSnapshotPayload,
  isValidCleanDiskConfirmation,
} from "../../web/js/api.js";
import {
  IGNORED_DRIVES_STORAGE_KEY,
  classifyWelcomeDrives,
  clearIgnoredDrives,
  evaluateWatchTick,
  getDriveIgnoreKey,
  ignoreDrive,
  loadIgnoredDriveKeys,
} from "../../web/js/drive-watcher.js";
import {
  computeJobOverallPercent,
  escapeHtml,
  foldSearchText,
  formatBytes,
  formatEta,
  formatSpeed,
  prettyRomTitle,
} from "../../web/js/format.js";
import { buildSpriteStyle, selectNextCharacterIndex } from "../../web/js/loaders.js";
import {
  createInitialState,
  getActiveSdDriveLetter,
  hasActiveTransfers,
  loadWizardState,
  resetStateForDisconnect,
  resolveHardwareFamily,
  resolveOsFamily,
  resolveOsVersion,
  saveWizardState,
} from "../../web/js/state.js";
import { ACCENT_PRESETS, resolveAccentPreset } from "../../web/js/theme.js";
import {
  buildTopbarSdPillModel,
  classifyStorageHealth,
  resolveHomeScenario,
} from "../../web/js/views/home.js";

/* ==================== STATE TESTS ==================== */

test("createInitialState & resetStateForDisconnect clear media tokens and pending changes", () => {
  const s = createInitialState();
  s.bootRoot = "D:\\";
  s.bootMediaToken = "EC37348F";
  s.romRoot = "E:\\";
  s.romMediaToken = "FBB34262";
  s.diagnostic = { hardware_family: "clone_k36" };
  s.linuxReport = { os_version: "dArkOS4Clone" };
  s.games = [{ id: "1" }];
  s.pendingChanges = [{ id: "chg1" }, { id: "chg2" }];
  s.allowOfflineMode = true;

  const { hadPending } = resetStateForDisconnect(s);

  assert.equal(hadPending, 2);
  assert.equal(s.bootRoot, "");
  assert.equal(s.bootMediaToken, "");
  assert.equal(s.romRoot, "");
  assert.equal(s.romMediaToken, "");
  assert.equal(s.diagnostic, null);
  assert.equal(s.linuxReport, null);
  assert.deepEqual(s.games, []);
  assert.deepEqual(s.pendingChanges, []);
  assert.equal(s.allowOfflineMode, false);
});

test("getActiveSdDriveLetter prioritizes romRoot over bootRoot", () => {
  const s = createInitialState();
  assert.equal(getActiveSdDriveLetter(s), "");
  s.bootRoot = "d:\\";
  assert.equal(getActiveSdDriveLetter(s), "D:");
  s.romRoot = "e:\\roms";
  assert.equal(getActiveSdDriveLetter(s), "E:");
});

test("resolveHardwareFamily / resolveOsFamily / resolveOsVersion handle diagnostic and linuxReport", () => {
  assert.equal(resolveHardwareFamily(null), "unknown");
  assert.equal(resolveHardwareFamily({ hardware_family: "soysauce_y3506" }), "soysauce_y3506");

  assert.equal(
    resolveOsFamily({ detected_os_family: "darkos4clone" }, { os_family: "arkos" }),
    "darkos4clone"
  );
  assert.equal(resolveOsFamily({}, { os_family: "rocknix" }), "rocknix");
  assert.equal(resolveOsFamily(null, null), "");

  assert.equal(
    resolveOsVersion({ installed_os: "ArkOS" }, { os_version: "dArkOS4Clone 2026" }),
    "dArkOS4Clone 2026"
  );
  assert.equal(resolveOsVersion({ installed_os: "ArkOS" }, null), "ArkOS");
});

test("loadWizardState & saveWizardState persist through storage", () => {
  const bag = new Map();
  const mockStorage = {
    getItem: (k) => (bag.has(k) ? bag.get(k) : null),
    setItem: (k, v) => bag.set(k, v),
  };

  const def = loadWizardState(mockStorage);
  assert.deepEqual(def, { step: 1, done: {}, backupPath: "", imagePath: "" });

  saveWizardState({ step: 3, done: { 1: true, 2: true }, backupPath: "C:\\bkp", imagePath: "C:\\img.xz" }, mockStorage);
  const loaded = loadWizardState(mockStorage);
  assert.equal(loaded.step, 3);
  assert.equal(loaded.done[2], true);
  assert.equal(loaded.backupPath, "C:\\bkp");
});

/* ==================== DRIVE WATCHER & MEDIA_TOKEN TESTS ==================== */

test("evaluateWatchTick skips polling while connecting or flashing", () => {
  const s = createInitialState();
  s.connecting = true;
  assert.equal(evaluateWatchTick(s, { signature: "abc", mounts: [] }).action, "skip");

  s.connecting = false;
  s.osFlashActive = true;
  assert.equal(evaluateWatchTick(s, { signature: "abc", mounts: [] }).action, "skip");
});

test("evaluateWatchTick detects silent ROM media_token swap on same drive letter", () => {
  const s = createInitialState();
  s.bootRoot = "D:\\";
  s.bootMediaToken = "EC37348F";
  s.romRoot = "E:\\";
  s.romMediaToken = "FBB34262";
  s.lastDriveSignature = "D:|E:";

  const decision = evaluateWatchTick(s, {
    boot_alive: true,
    rom_alive: true,
    boot_media_token: "EC37348F",
    rom_media_token: "DEAD9999",
    signature: "D:|E:",
    mounts: ["D:\\", "E:\\"],
  });

  assert.equal(decision.action, "media_swapped");
  assert.equal(decision.swapDetected, true);
  assert.equal(decision.romTokenSwapped, true);
  assert.equal(decision.bootTokenSwapped, false);
});

test("evaluateWatchTick detects silent BOOT media_token swap on same drive letter", () => {
  const s = createInitialState();
  s.bootRoot = "D:\\";
  s.bootMediaToken = "EC37348F";
  s.lastDriveSignature = "D:";

  const decision = evaluateWatchTick(s, {
    boot_alive: true,
    rom_alive: false,
    boot_media_token: "AAAA1111",
    rom_media_token: "",
    signature: "D:",
    mounts: ["D:\\"],
  });

  assert.equal(decision.action, "media_swapped");
  assert.equal(decision.swapDetected, true);
  assert.equal(decision.bootTokenSwapped, true);
});

test("evaluateWatchTick detects physical disconnect when active drive disappears", () => {
  const s = createInitialState();
  s.romRoot = "E:\\";
  s.romMediaToken = "FBB34262";
  s.lastDriveSignature = "E:";

  const decision = evaluateWatchTick(s, {
    boot_alive: false,
    rom_alive: false,
    boot_media_token: "",
    rom_media_token: "",
    signature: "",
    mounts: [],
  });

  assert.equal(decision.action, "disconnected");
  assert.equal(decision.swapDetected, false);
});

test("evaluateWatchTick adopts missing tokens and triggers connect_new_drive on hot-plug", () => {
  const s = createInitialState();
  s.lastDriveSignature = "";

  const plugged = evaluateWatchTick(s, {
    boot_alive: false,
    rom_alive: false,
    signature: "D:|E:",
    mounts: ["D:\\", "E:\\"],
  });
  assert.equal(plugged.action, "connect_new_drive");
  assert.equal(plugged.nextSignature, "D:|E:");

  const s2 = createInitialState();
  s2.bootRoot = "D:\\";
  s2.romRoot = "E:\\";
  s2.lastDriveSignature = "D:|E:";
  const adopted = evaluateWatchTick(s2, {
    boot_alive: true,
    rom_alive: true,
    boot_media_token: "BOOT1234",
    rom_media_token: "ROMS5678",
    signature: "D:|E:",
    mounts: ["D:\\", "E:\\"],
  });
  assert.equal(adopted.action, "noop");
  assert.equal(adopted.adoptedTokens.bootMediaToken, "BOOT1234");
  assert.equal(adopted.adoptedTokens.romMediaToken, "ROMS5678");
});

/* ==================== PHASE 1A-4 CRITICAL PAYLOAD TESTS ==================== */

test("buildSdDoctorUnlockPayload includes disk_fingerprint and partition geometry guards", () => {
  const payload = buildSdDoctorUnlockPayload({
    disk: {
      disk_number: 2,
      friendly_name: "Generic USB SD Reader",
      size_bytes: 63864569856,
      disk_fingerprint: "sha256:disk-fp-001",
    },
    part: {
      number: 3,
      offset: 5368709120,
      size: 58495860736,
    },
  });

  assert.deepEqual(payload, {
    disk_number: 2,
    partition_number: 3,
    expected_model: "Generic USB SD Reader",
    expected_size_bytes: 63864569856,
    expected_disk_fingerprint: "sha256:disk-fp-001",
    expected_part_offset: 5368709120,
    expected_part_size: 58495860736,
  });

  const fallback = buildSdDoctorUnlockPayload({ disk: null, part: null, diskNumber: 1, partitionNumber: 2 });
  assert.equal(fallback.expected_part_offset, -1);
  assert.equal(fallback.expected_part_size, -1);
  assert.equal(fallback.expected_disk_fingerprint, "");
});

test("buildSdDoctorCleanPayload & LIMPAR <N> phrase validation enforce Phase 1A safety", () => {
  assert.equal(buildCleanDiskConfirmationPhrase(2), "LIMPAR 2");
  assert.equal(isValidCleanDiskConfirmation(2, "LIMPAR 2"), true);
  assert.equal(isValidCleanDiskConfirmation(2, "  limpar 2  "), true);
  assert.equal(isValidCleanDiskConfirmation(2, "LIMPAR 1"), false);
  assert.equal(isValidCleanDiskConfirmation(2, "LIMPAR"), false);
  assert.equal(isValidCleanDiskConfirmation(2, ""), false);

  const riskyDisk = {
    disk_number: 3,
    friendly_name: "SanDisk Extreme 512GB",
    size_bytes: 512110190592,
    disk_fingerprint: "fp-512gb-xyz",
    is_large_external_disk: true,
    requires_extra_confirmation: true,
  };

  const payload = buildSdDoctorCleanPayload({
    disk: riskyDisk,
    confirmRiskyDisk: true,
    confirmationPhrase: " LIMPAR 3 ",
  });

  assert.deepEqual(payload, {
    disk_number: 3,
    expected_model: "SanDisk Extreme 512GB",
    expected_size_bytes: 512110190592,
    expected_disk_fingerprint: "fp-512gb-xyz",
    confirm_risky_disk: true,
    confirmation_phrase: "LIMPAR 3",
  });
});

test("buildSystemSnapshotPayload propagates expected_disk_fingerprint", () => {
  const payload = buildSystemSnapshotPayload({
    disk: {
      disk_number: 1,
      friendly_name: "USB SD Card",
      size_bytes: 64000000000,
      disk_fingerprint: "fp-snap-1",
    },
    destinationDir: "C:\\Backups",
    snapshotName: "snap_k36",
  });

  assert.equal(payload.disk_number, 1);
  assert.equal(payload.expected_disk_fingerprint, "fp-snap-1");
  assert.equal(payload.destination_dir, "C:\\Backups");
  assert.equal(payload.snapshot_name, "snap_k36");
});

test("buildBackupStartPayload & buildBackupRestorePayload propagate hardware_family, target_os_family, media tokens and resume", () => {
  const diag = {
    hardware_family: "clone_k36",
    detected_os_family: "darkos4clone",
    installed_os: "dArkOS4Clone",
  };
  const linux = { os_version: "dArkOS4Clone 2026-12" };

  const startPayload = buildBackupStartPayload({
    destinationDir: "C:\\Backups",
    backupName: "R36S_Test",
    bootRoot: "D:\\",
    romRoot: "E:\\",
    profileId: "arkos",
    modules: ["dtb", "saves", "bios"],
    consoleIds: ["snes", "gba"],
    includeImages: true,
    includeVideos: false,
    diagnostic: diag,
    linuxReport: linux,
  });

  assert.equal(startPayload.hardware_family, "clone_k36");
  assert.equal(startPayload.hardware_class, "clone_k36");
  assert.equal(startPayload.os_version, "dArkOS4Clone 2026-12");

  const restorePayload = buildBackupRestorePayload({
    sourcePath: "C:\\Backups\\R36S_Test",
    bootRoot: "D:\\",
    romRoot: "E:\\",
    profileId: "arkos",
    modules: ["saves", "bios"],
    consoleIds: ["snes"],
    diagnostic: diag,
    linuxReport: linux,
    allowHardwareMismatch: false,
    expectedRomMediaToken: "FBB34262",
    expectedBootMediaToken: "EC37348F",
    resume: true,
  });

  assert.equal(restorePayload.target_hardware_family, "clone_k36");
  assert.equal(restorePayload.target_hardware_class, "clone_k36");
  assert.equal(restorePayload.target_os_family, "darkos4clone");
  assert.equal(restorePayload.target_os_version, "dArkOS4Clone 2026-12");
  assert.equal(restorePayload.expected_rom_media_token, "FBB34262");
  assert.equal(restorePayload.expected_boot_media_token, "EC37348F");
  assert.equal(restorePayload.resume, true);

  const noResumePayload = buildBackupRestorePayload({
    sourcePath: "C:\\Backups\\R36S_Test",
    resume: false,
  });
  assert.equal(noResumePayload.resume, false);
});

test("buildInjectDtbPayload & buildApplyChangesPayload propagate media tokens", () => {
  const dtbPayload = buildInjectDtbPayload({
    dtbBackupDir: "C:\\Backups\\dtb",
    bootRoot: "D:\\",
    allowMismatch: false,
    expectedBootMediaToken: "EC37348F",
  });
  assert.equal(dtbPayload.expected_boot_media_token, "EC37348F");
  assert.equal(dtbPayload.allow_mismatch, false);

  const applyPayload = buildApplyChangesPayload({
    romRoot: "E:\\",
    profileId: "arkos",
    expectedRomMediaToken: "FBB34262",
    changes: [{ id: "1", action: "delete_rom", system_id: "gba", filename: "test.gba" }],
  });
  assert.equal(applyPayload.expected_rom_media_token, "FBB34262");
  assert.equal(applyPayload.changes.length, 1);
  assert.equal(applyPayload.changes[0].source_url, null);
});

test("cancelBackupJob, cancelOsJob & HTTP 409 error handling via mocked fetch", async () => {
  const calls = [];
  const originalFetch = globalThis.fetch;

  try {
    globalThis.fetch = async (url, opts) => {
      calls.push({ url, opts });
      if (url.includes("409-test")) {
        return {
          ok: false,
          status: 409,
          statusText: "Conflict",
          json: async () => ({ detail: "Mídia SD trocada durante operação" }),
        };
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({ cancelled: true }),
      };
    };

    const resBkp = await apiClient.cancelBackupJob("bkp/123");
    assert.deepEqual(resBkp, { cancelled: true });
    assert.equal(calls[0].url, "/api/backup/jobs/bkp%2F123/cancel");
    assert.equal(calls[0].opts.method, "POST");

    const resOs = await apiClient.cancelOsJob("os-job-7");
    assert.deepEqual(resOs, { cancelled: true });
    assert.equal(calls[1].url, "/api/os/jobs/os-job-7/cancel");
    assert.equal(calls[1].opts.method, "POST");

    await assert.rejects(
      () => api("/api/409-test", { method: "POST", body: JSON.stringify({ ok: 1 }) }),
      (err) => {
        assert.equal(err.status, 409);
        assert.match(err.message, /Mídia SD trocada/);
        return true;
      }
    );
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("buildMediaUrl and formatting helpers behave consistently", () => {
  const url = buildMediaUrl({ romRoot: "E:\\", relPath: "snes/images/mario.png", profileId: "arkos", cacheBust: 99 });
  assert.match(url, /^\/api\/media\?/);
  assert.match(url, /rom_root=E%3A%5C/);
  assert.match(url, /v=99/);

  assert.equal(formatBytes(0), "0 B");
  assert.equal(formatBytes(1024), "1.0 KB");
  assert.equal(formatEta(45), "~45s");
  assert.equal(formatEta(125), "~2m 5s");
  assert.equal(formatSpeed(512), "");
  assert.equal(formatSpeed(2048), "2.0 KB/s");
  assert.equal(escapeHtml('<script>"a&b"</script>'), "&lt;script&gt;&quot;a&amp;b&quot;&lt;/script&gt;");
  assert.equal(foldSearchText("São Paulo · Ação"), "sao paulo · acao");
  assert.equal(prettyRomTitle("001_Super_Mario_World (USA) [!].sfc"), "Super Mario World");
  assert.equal(computeJobOverallPercent({ status: "completed", percent: 10 }), 100);
  assert.equal(computeJobOverallPercent({ status: "running", stage: "download", percent: 50 }), 25);
  assert.ok(API_CONTRACT.cancelBackupJob.path === "/api/backup/jobs/{job_id}/cancel");
});

/* ==================== DESIGN SYSTEM v2.0 THEME & LOADERS TESTS ==================== */

test("ACCENT_PRESETS exposes the 5 official presets and resolveAccentPreset falls back to purple", () => {
  assert.deepEqual(Object.keys(ACCENT_PRESETS), ["purple", "blue", "emerald", "teal", "white"]);
  assert.equal(Object.isFrozen(ACCENT_PRESETS), true);
  assert.equal(ACCENT_PRESETS.purple.swatch, "#584B8D");
  assert.equal(ACCENT_PRESETS.white.swatch, "#EAEAEA");

  assert.equal(resolveAccentPreset("purple"), "purple");
  assert.equal(resolveAccentPreset("blue"), "blue");
  assert.equal(resolveAccentPreset("emerald"), "emerald");
  assert.equal(resolveAccentPreset("teal"), "teal");
  assert.equal(resolveAccentPreset("white"), "white");
  assert.equal(resolveAccentPreset("  BLUE "), "blue");

  assert.equal(resolveAccentPreset("neon-pink"), "purple");
  assert.equal(resolveAccentPreset(""), "purple");
  assert.equal(resolveAccentPreset(null), "purple");
  assert.equal(resolveAccentPreset(undefined), "purple");
});

test("selectNextCharacterIndex cycles safely across sprite character counts", () => {
  assert.equal(selectNextCharacterIndex(0, 14), 1);
  assert.equal(selectNextCharacterIndex(12, 14), 13);
  assert.equal(selectNextCharacterIndex(13, 14), 0);
  assert.equal(selectNextCharacterIndex(-1, 14), 0);
  assert.equal(selectNextCharacterIndex(0, 1), 0);
  assert.equal(selectNextCharacterIndex(0, 0), -1);
  assert.equal(selectNextCharacterIndex(0, -5), -1);
});

test("buildSpriteStyle computes exact CSS sprite sheet dimensions, timing and vars", () => {
  const style = buildSpriteStyle({
    id: "mario-world",
    sprite: "mario-world.png",
    frameWidth: 64,
    frameHeight: 64,
    frames: 12,
    fps: 10,
  });

  assert.equal(style.backgroundImage, 'url("/assets/loaders/pixel/mario-world.png")');
  assert.equal(style.backgroundSize, "768px 64px");
  assert.equal(style.width, "64px");
  assert.equal(style.height, "64px");
  assert.equal(style.frames, 12);
  assert.equal(style.fps, 10);
  assert.equal(style.duration, "1.2s");
  assert.deepEqual(style.cssVars, {
    "--sprite-frame-w": "64px",
    "--sprite-frame-h": "64px",
    "--sprite-width": "768px",
    "--sprite-frames": "12",
    "--sprite-duration": "1.2s",
  });

  const fallback = buildSpriteStyle({});
  assert.equal(fallback.backgroundImage, "none");
  assert.equal(fallback.width, "64px");
  assert.equal(fallback.height, "64px");
  assert.equal(fallback.frames, 1);
});

/* ==================== STAGE D1 WELCOME CLASSIFICATION & IGNORED DRIVES TESTS ==================== */

test("getDriveIgnoreKey prioritizes media_token and falls back deterministically to mountpoint:total_bytes", () => {
  assert.equal(
    getDriveIgnoreKey({ media_token: "ABCD1234", mountpoint: "F:\\", total_bytes: 64000000000 }),
    "ABCD1234"
  );
  assert.equal(
    getDriveIgnoreKey({ media_token: "  tok-99  ", mountpoint: "F:\\", total_bytes: 100 }),
    "tok-99"
  );
  assert.equal(
    getDriveIgnoreKey({ media_token: "", mountpoint: "f:\\", total_bytes: 63864569856 }),
    "F:\\:63864569856"
  );
  assert.equal(getDriveIgnoreKey({ mountpoint: "", total_bytes: 0 }), "");
  assert.equal(getDriveIgnoreKey(null), "");
});

test("ignoreDrive, loadIgnoredDriveKeys and clearIgnoredDrives persist cleanly with mocked memory storage", () => {
  const bag = new Map();
  const mockStorage = {
    getItem: (k) => (bag.has(k) ? bag.get(k) : null),
    setItem: (k, v) => bag.set(k, v),
  };

  assert.equal(loadIgnoredDriveKeys(mockStorage).size, 0);

  const d1 = { mountpoint: "F:\\", media_token: "USB-1111", total_bytes: 32000000000, role: "unknown" };
  const d2 = { mountpoint: "G:\\", media_token: "", total_bytes: 16000000000, role: "unknown" };

  ignoreDrive(d1, mockStorage);
  ignoreDrive(d1, mockStorage); // duplicate should deduplicate
  ignoreDrive(d2, mockStorage);

  const loaded = loadIgnoredDriveKeys(mockStorage);
  assert.equal(loaded.size, 2);
  assert.equal(loaded.has("USB-1111"), true);
  assert.equal(loaded.has("G:\\:16000000000"), true);
  assert.ok(bag.has(IGNORED_DRIVES_STORAGE_KEY));

  clearIgnoredDrives(mockStorage);
  assert.equal(loadIgnoredDriveKeys(mockStorage).size, 0);
});

test("classifyWelcomeDrives handles r36s (combined/roms/boot-only), unknown_only, ignored and empty lists", () => {
  // Empty list -> none
  const empty = classifyWelcomeDrives([], new Set());
  assert.equal(empty.kind, "none");
  assert.equal(empty.bootDrive, null);
  assert.equal(empty.romDrive, null);
  assert.deepEqual(empty.unknownDrives, []);
  assert.equal(empty.ignoredUnknownCount, 0);

  // Combined R36S drive -> r36s
  const combinedDrive = { mountpoint: "E:\\", role: "combined", media_token: "COMB01" };
  const resCombined = classifyWelcomeDrives([combinedDrive], new Set());
  assert.equal(resCombined.kind, "r36s");
  assert.equal(resCombined.bootDrive, combinedDrive);
  assert.equal(resCombined.romDrive, combinedDrive);

  // ROMs-only drive -> r36s
  const romsDrive = { mountpoint: "E:\\", role: "roms", media_token: "ROMS01" };
  const resRoms = classifyWelcomeDrives([romsDrive], new Set());
  assert.equal(resRoms.kind, "r36s");
  assert.equal(resRoms.bootDrive, null);
  assert.equal(resRoms.romDrive, romsDrive);

  // Boot-only R36S drive (Scenario 2: Linux ext4 / hidden ROM partition) -> r36s
  const bootOnly = { mountpoint: "D:\\", role: "boot", media_token: "BOOT01", notes: ["ext4 detected"] };
  const resBoot = classifyWelcomeDrives([bootOnly], new Set());
  assert.equal(resBoot.kind, "r36s");
  assert.equal(resBoot.bootDrive, bootOnly);
  assert.equal(resBoot.romDrive, null);

  // Unknown removable drive (not ignored) -> unknown_only
  const unknownDrive = { mountpoint: "F:\\", role: "unknown", media_token: "UNK-555", total_bytes: 63864569856 };
  const resUnknown = classifyWelcomeDrives([unknownDrive], new Set());
  assert.equal(resUnknown.kind, "unknown_only");
  assert.equal(resUnknown.unknownDrives.length, 1);
  assert.equal(resUnknown.unknownDrives[0], unknownDrive);
  assert.equal(resUnknown.ignoredUnknownCount, 0);

  // Unknown removable drive (ignored) -> none with ignoredUnknownCount = 1
  const resIgnored = classifyWelcomeDrives([unknownDrive], new Set(["UNK-555"]));
  assert.equal(resIgnored.kind, "none");
  assert.equal(resIgnored.unknownDrives.length, 0);
  assert.equal(resIgnored.ignoredUnknownCount, 1);
});

/* ==================== STAGE D2 HOME SCENARIOS, STORAGE HEALTH, TRANSFERS & SD PILL TESTS ==================== */

test("resolveHomeScenario deterministically covers offline, manual, boot_linux and sd_full", () => {
  // 1. Offline
  const sOffline = createInitialState();
  assert.equal(resolveHomeScenario(sOffline), "offline");

  // 2. Manual folder (explicit romSource === 'manual')
  const sManual = createInitialState();
  sManual.romRoot = "C:\\Users\\user\\ROMs";
  sManual.romSource = "manual";
  assert.equal(resolveHomeScenario(sManual), "manual");

  // 2b. Manual folder fallback when romRoot does not match any removable drive
  const sManualFallback = createInitialState();
  sManualFallback.romRoot = "D:\\MeusJogos";
  sManualFallback.drives = [{ mountpoint: "E:\\", role: "roms" }];
  assert.equal(resolveHomeScenario(sManualFallback), "manual");

  // 3. BOOT-only / Linux ext4/BTRFS
  const sBootLinux = createInitialState();
  sBootLinux.bootRoot = "D:\\";
  assert.equal(resolveHomeScenario(sBootLinux), "boot_linux");

  // 4. Full SD (boot + roms or roms matched on SD)
  const sFull = createInitialState();
  sFull.bootRoot = "D:\\";
  sFull.romRoot = "E:\\";
  sFull.romSource = "sd";
  assert.equal(resolveHomeScenario(sFull), "sd_full");

  const sRomsSd = createInitialState();
  sRomsSd.romRoot = "E:\\";
  sRomsSd.drives = [{ mountpoint: "E:\\", role: "roms", label: "EASYROMS" }];
  assert.equal(resolveHomeScenario(sRomsSd), "sd_full");
});

test("classifyStorageHealth covers Normal, Limite próximo and Sem espaço thresholds", () => {
  const GB = 1024 * 1024 * 1024;
  const MB = 1024 * 1024;

  assert.deepEqual(classifyStorageHealth(45, 32 * GB), { level: "ok", label: "Normal" });
  assert.deepEqual(classifyStorageHealth(81, 5 * GB), { level: "ok", label: "Normal" });

  assert.deepEqual(classifyStorageHealth(82, 10 * GB), { level: "warn", label: "Limite próximo" });
  assert.deepEqual(classifyStorageHealth(60, 1.5 * GB), { level: "warn", label: "Limite próximo" });

  assert.deepEqual(classifyStorageHealth(95, 4 * GB), { level: "danger", label: "Sem espaço" });
  assert.deepEqual(classifyStorageHealth(70, 300 * MB), { level: "danger", label: "Sem espaço" });
});

test("hasActiveTransfers detects running jobs across downloadJobs, backup.jobs, osJobs and osFlashActive", () => {
  const s = createInitialState();
  assert.equal(hasActiveTransfers(s), false);

  s.downloadJobs = [{ id: "pm-1", status: "completed" }];
  s.backup.jobs = [{ id: "bkp-1", status: "completed" }];
  s.osJobs = [{ id: "os-1", status: "cancelled" }];
  assert.equal(hasActiveTransfers(s), false);

  s.downloadJobs = [{ id: "pm-2", status: "running" }];
  assert.equal(hasActiveTransfers(s), true);

  s.downloadJobs = [];
  s.backup.jobs = [{ id: "bkp-2", status: "running" }];
  assert.equal(hasActiveTransfers(s), true);

  s.backup.jobs = [];
  s.osJobs = [{ id: "os-2", status: "running" }];
  assert.equal(hasActiveTransfers(s), true);

  s.osJobs = [];
  s.osFlashActive = true;
  assert.equal(hasActiveTransfers(s), true);
});

test("buildTopbarSdPillModel formats offline, manual, boot_linux and sd_full with semantic tones", () => {
  const GB = 1024 * 1024 * 1024;
  const MB = 1024 * 1024;

  // Offline -> hidden
  const pOffline = buildTopbarSdPillModel(createInitialState());
  assert.equal(pOffline.visible, false);

  // Manual -> Pasta local (neutral)
  const sManual = createInitialState();
  sManual.romRoot = "C:\\ROMs";
  sManual.romSource = "manual";
  const pManual = buildTopbarSdPillModel(sManual);
  assert.equal(pManual.visible, true);
  assert.equal(pManual.tone, "neutral");
  assert.equal(pManual.label, "Pasta local");
  assert.equal(pManual.spaceText, "");

  // BOOT-only Linux -> D: BOOT · Linux (neutral)
  const sLinux = createInitialState();
  sLinux.bootRoot = "D:\\";
  const pLinux = buildTopbarSdPillModel(sLinux);
  assert.equal(pLinux.visible, true);
  assert.equal(pLinux.tone, "neutral");
  assert.equal(pLinux.label, "D: BOOT · Linux");
  assert.equal(pLinux.spaceText, "");

  // SD full (ok)
  const sFullOk = createInitialState();
  sFullOk.bootRoot = "D:\\";
  sFullOk.romRoot = "E:\\";
  sFullOk.romSource = "sd";
  sFullOk.drives = [
    { mountpoint: "E:\\", role: "roms", label: "EASYROMS", total_bytes: 64 * GB, free_bytes: 32 * GB },
  ];
  const pOk = buildTopbarSdPillModel(sFullOk);
  assert.equal(pOk.visible, true);
  assert.equal(pOk.tone, "ok");
  assert.equal(pOk.label, "E: EASYROMS");
  assert.match(pOk.spaceText, /livres$/);

  // SD full (warn — 88% used on 64 GB)
  sFullOk.drives[0].free_bytes = 8 * GB;
  assert.equal(buildTopbarSdPillModel(sFullOk).tone, "warn");

  // SD full (danger)
  sFullOk.drives[0].free_bytes = 250 * MB;
  assert.equal(buildTopbarSdPillModel(sFullOk).tone, "danger");
});

test("evaluateWatchTick adopts new token without media_swapped after switching to manual folder", () => {
  const s = createInitialState();
  s.romRoot = "C:\\Users\\user\\ROMs";
  s.romSource = "manual";
  s.romMediaToken = "";
  s.lastDriveSignature = "E:#OLDTOKEN";

  const decision = evaluateWatchTick(s, {
    boot_alive: false,
    rom_alive: true,
    boot_media_token: "",
    rom_media_token: "LOCAL_C_TOKEN",
    signature: "E:#OLDTOKEN",
    mounts: ["E:\\"],
  });

  assert.equal(decision.action, "noop");
  assert.equal(decision.swapDetected, undefined);
  assert.equal(decision.adoptedTokens.romMediaToken, "LOCAL_C_TOKEN");
});
