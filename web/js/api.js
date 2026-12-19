/* R36Studio — Centralized FastAPI client, route contract & Phase 1A-4 payload builders */

import { resolveHardwareFamily, resolveOsFamily, resolveOsVersion } from "./state.js";

export async function api(path, options = {}) {
  const fetchOpts = { ...options };
  if (typeof fetchOpts.body === "string") {
    const hdrs = { ...(fetchOpts.headers || {}) };
    if (!Object.keys(hdrs).some((k) => k.toLowerCase() === "content-type")) {
      hdrs["Content-Type"] = "application/json";
    }
    fetchOpts.headers = hdrs;
  }
  const resp = await fetch(path, fetchOpts);
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const err = await resp.json();
      if (typeof err.detail === "string") {
        detail = err.detail;
      } else if (Array.isArray(err.detail)) {
        detail = err.detail.map((e) => e?.msg || JSON.stringify(e)).join("; ");
      } else if (err.detail) {
        detail = JSON.stringify(err.detail);
      }
    } catch {}
    const error = new Error(detail);
    error.status = resp.status;
    throw error;
  }
  return resp.json();
}

function buildQuery(params = {}) {
  const qs = new URLSearchParams();
  for (const [key, val] of Object.entries(params)) {
    if (val === undefined || val === null || val === "") continue;
    qs.set(key, String(val));
  }
  const str = qs.toString();
  return str ? `?${str}` : "";
}

function postJson(path, payload) {
  return api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

/* ==================== PURE PAYLOAD BUILDERS (PHASES 1A-4) ==================== */

export function buildCleanDiskConfirmationPhrase(diskNumber) {
  return `LIMPAR ${Number(diskNumber)}`;
}

export function isValidCleanDiskConfirmation(diskNumber, typed) {
  const expected = buildCleanDiskConfirmationPhrase(diskNumber).toUpperCase();
  return String(typed || "").trim().toUpperCase() === expected;
}

export function buildSdDoctorUnlockPayload({ disk, part, diskNumber, partitionNumber }) {
  const resolvedDiskNum = diskNumber ?? disk?.disk_number;
  const resolvedPartNum = partitionNumber ?? part?.number;
  return {
    disk_number: Number(resolvedDiskNum),
    partition_number: Number(resolvedPartNum),
    expected_model: disk?.friendly_name || "",
    expected_size_bytes: disk?.size_bytes || 0,
    expected_disk_fingerprint: disk?.disk_fingerprint || "",
    expected_part_offset: part ? Number(part.offset ?? -1) : -1,
    expected_part_size: part ? Number(part.size ?? -1) : -1,
  };
}

export function buildSdDoctorCleanPayload({ disk, confirmRiskyDisk = false, confirmationPhrase = "" }) {
  const needsRisky = Boolean(confirmRiskyDisk || disk?.requires_extra_confirmation || disk?.is_large_external_disk);
  return {
    disk_number: Number(disk.disk_number),
    expected_model: disk.friendly_name || "",
    expected_size_bytes: Number(disk.size_bytes),
    expected_disk_fingerprint: disk.disk_fingerprint || "",
    confirm_risky_disk: needsRisky,
    confirmation_phrase: String(confirmationPhrase || "").trim(),
  };
}

export function buildSystemSnapshotPayload({ disk, destinationDir = null, snapshotName = "" }) {
  return {
    disk_number: Number(disk.disk_number),
    destination_dir: destinationDir || null,
    snapshot_name: snapshotName || "",
    expected_model: disk.friendly_name || "",
    expected_size_bytes: disk.size_bytes || 0,
    expected_disk_fingerprint: disk.disk_fingerprint || "",
  };
}

export function buildBackupStartPayload({
  destinationDir = "",
  backupName = "",
  outputFormat = "folder",
  bootRoot = null,
  romRoot = null,
  profileId = null,
  modules = [],
  consoleIds = [],
  includeImages = true,
  includeVideos = false,
  diagnostic = null,
  linuxReport = null,
}) {
  const hwFamily = resolveHardwareFamily(diagnostic);
  return {
    destination_dir: destinationDir,
    backup_name: backupName,
    output_format: outputFormat || "folder",
    boot_root: bootRoot || null,
    rom_root: romRoot || null,
    profile_id: profileId || null,
    modules: [...modules],
    console_ids: [...consoleIds],
    include_images: Boolean(includeImages),
    include_videos: Boolean(includeVideos),
    hardware_class: hwFamily,
    hardware_family: hwFamily,
    os_version: resolveOsVersion(diagnostic, linuxReport),
  };
}

export function buildBackupRestorePayload({
  sourcePath,
  bootRoot = null,
  romRoot = null,
  profileId = null,
  modules = [],
  consoleIds = [],
  diagnostic = null,
  linuxReport = null,
  allowHardwareMismatch = false,
  expectedRomMediaToken = "",
  expectedBootMediaToken = "",
  resume = true,
}) {
  const hwFamily = resolveHardwareFamily(diagnostic);
  return {
    source_path: sourcePath,
    boot_root: bootRoot || null,
    rom_root: romRoot || null,
    profile_id: profileId || null,
    modules: [...modules],
    console_ids: [...consoleIds],
    target_hardware_class: hwFamily,
    target_hardware_family: hwFamily,
    target_os_version: resolveOsVersion(diagnostic, linuxReport),
    target_os_family: resolveOsFamily(diagnostic, linuxReport),
    allow_hardware_mismatch: Boolean(allowHardwareMismatch),
    expected_rom_media_token: expectedRomMediaToken || "",
    expected_boot_media_token: expectedBootMediaToken || "",
    resume: Boolean(resume),
  };
}

export function buildInjectDtbPayload({
  dtbBackupDir,
  bootRoot,
  allowMismatch = false,
  expectedBootMediaToken = "",
}) {
  return {
    dtb_backup_dir: dtbBackupDir,
    boot_root: bootRoot,
    allow_mismatch: Boolean(allowMismatch),
    expected_boot_media_token: expectedBootMediaToken || "",
  };
}

export function buildApplyChangesPayload({
  romRoot,
  profileId = null,
  expectedRomMediaToken = "",
  changes = [],
}) {
  return {
    rom_root: romRoot,
    profile_id: profileId || null,
    expected_rom_media_token: expectedRomMediaToken || "",
    changes: changes.map((c) => ({
      id: c.id,
      action: c.action,
      system_id: c.system_id,
      filename: c.filename,
      source_url: c.source_url ?? null,
      matched_name: c.matched_name ?? null,
      title: c.title ?? null,
      description: c.description ?? null,
      genre: c.genre ?? null,
      developer: c.developer ?? null,
      favorite: c.favorite ?? null,
      hidden: c.hidden ?? null,
    })),
  };
}

export function buildMediaUrl({ romRoot, relPath, profileId = "", cacheBust = "" }) {
  const qs = new URLSearchParams({
    rom_root: romRoot || "",
    rel_path: relPath || "",
    profile_id: profileId || "",
  });
  if (cacheBust) qs.set("v", String(cacheBust));
  return `/api/media?${qs.toString()}`;
}

/* ==================== DECLARATIVE CONTRACT REGISTRY ==================== */

export const API_CONTRACT = Object.freeze({
  health: { method: "GET", path: "/api/health" },
  getConfig: { method: "GET", path: "/api/config" },
  patchConfig: { method: "POST", path: "/api/config", bodyFields: ["patch"] },
  openUrl: { method: "POST", path: "/api/open-url", bodyFields: ["url"] },
  pickFolder: { method: "POST", path: "/api/dialog/folder", queryParams: ["title"] },
  pickFile: { method: "POST", path: "/api/dialog/file", queryParams: ["title", "kind"] },
  getProfiles: { method: "GET", path: "/api/profiles" },
  getDrives: { method: "GET", path: "/api/drives", queryParams: ["include_fixed"] },
  watchDrives: { method: "GET", path: "/api/drives/watch", queryParams: ["boot_root", "rom_root"] },
  ejectDrive: { method: "POST", path: "/api/drives/eject", bodyFields: ["drive_path"] },
  clearLibraryCache: { method: "POST", path: "/api/library/clear-cache" },
  analyzeBoot: { method: "POST", path: "/api/diagnostics/analyze", bodyFields: ["boot_path", "volume_label"] },
  analyzeDtbUpload: { method: "POST", path: "/api/diagnostics/analyze-dtb-upload", multipart: true },
  backupBootDtb: { method: "POST", path: "/api/diagnostics/backup", bodyFields: ["boot_path"] },
  getBackupSummary: { method: "GET", path: "/api/backups/summary" },
  getLinuxCache: { method: "GET", path: "/api/diagnostics/linux-cache", queryParams: ["drive_path"] },
  readLinuxPartition: { method: "POST", path: "/api/diagnostics/read-linux-partition", queryParams: ["drive_path"] },
  getOsCatalog: { method: "GET", path: "/api/os/catalog", queryParams: ["hardware_family"] },
  getOsRelease: { method: "GET", path: "/api/os/release", queryParams: ["repo", "force_refresh"] },
  addCustomOsRepo: {
    method: "POST",
    path: "/api/os/custom-repo",
    bodyFields: ["repo_url", "target_hardware", "display_name"],
  },
  deleteCustomOsRepo: { method: "DELETE", path: "/api/os/custom-repo", queryParams: ["repo_id"] },
  getSystems: {
    method: "GET",
    path: "/api/library/systems",
    queryParams: ["rom_root", "profile_id", "force_refresh"],
  },
  createConsole: {
    method: "POST",
    path: "/api/library/create-console",
    bodyFields: ["rom_root", "system_id", "custom_folder", "profile_id"],
  },
  getGames: {
    method: "GET",
    path: "/api/library/games",
    queryParams: [
      "rom_root",
      "system_id",
      "profile_id",
      "search",
      "only_missing_cover",
      "only_issues",
      "only_favorites",
      "only_hidden",
      "genre",
      "subfolder",
      "sort",
      "page",
      "page_size",
    ],
  },
  bulkRenamePreview: {
    method: "POST",
    path: "/api/library/bulk-rename-preview",
    bodyFields: [
      "rom_root",
      "system_id",
      "profile_id",
      "strip_numbers",
      "strip_tags",
      "fix_separators",
      "limit",
    ],
  },
  revealInExplorer: { method: "POST", path: "/api/library/reveal-in-explorer", bodyFields: ["path"] },
  importRoms: { method: "POST", path: "/api/library/import", multipart: true },
  previewCoverGame: {
    method: "POST",
    path: "/api/scraper/preview-game",
    bodyFields: ["rom_root", "system_id", "filename", "profile_id", "art_type"],
  },
  previewCoverSystem: {
    method: "POST",
    path: "/api/scraper/preview-system",
    bodyFields: ["rom_root", "system_id", "profile_id", "only_missing", "art_type"],
  },
  applyChanges: {
    method: "POST",
    path: "/api/library/apply-changes",
    bodyFields: ["rom_root", "profile_id", "changes", "expected_rom_media_token"],
  },
  media: { method: "GET", path: "/api/media", queryParams: ["rom_root", "rel_path", "profile_id"] },
  getPortMasterCatalog: {
    method: "GET",
    path: "/api/portmaster/catalog",
    queryParams: [
      "rom_root",
      "profile_id",
      "search",
      "genre",
      "type_filter",
      "r36s_only",
      "installed_only",
      "hide_installed",
      "sort",
      "page",
      "page_size",
      "force_refresh",
    ],
  },
  installPortAsync: {
    method: "POST",
    path: "/api/portmaster/install-async",
    bodyFields: ["slug", "rom_root", "profile_id"],
  },
  getPortMasterJobs: { method: "GET", path: "/api/portmaster/jobs" },
  dismissPortMasterJob: { method: "DELETE", path: "/api/portmaster/jobs/{job_id}" },
  getPortMasterEnvStatus: {
    method: "GET",
    path: "/api/portmaster/env-status",
    queryParams: ["rom_root", "profile_id"],
  },
  getPortDetail: {
    method: "GET",
    path: "/api/portmaster/port/{slug}",
    queryParams: ["rom_root", "profile_id"],
  },
  getPortLog: {
    method: "GET",
    path: "/api/portmaster/log",
    queryParams: ["slug", "rom_root", "profile_id"],
  },
  installPortMasterUpdater: {
    method: "POST",
    path: "/api/portmaster/install-updater",
    bodyFields: ["rom_root", "profile_id"],
  },
  downloadPortMasterRuntime: {
    method: "POST",
    path: "/api/portmaster/download-runtime",
    bodyFields: ["runtime_name", "rom_root", "profile_id"],
  },
  uploadPortData: { method: "POST", path: "/api/portmaster/upload-data", multipart: true },
  uninstallPort: {
    method: "DELETE",
    path: "/api/portmaster/uninstall",
    queryParams: ["slug", "rom_root", "profile_id"],
  },
  scanBackup: {
    method: "GET",
    path: "/api/backup/scan",
    queryParams: ["boot_root", "rom_root", "profile_id"],
  },
  startBackup: {
    method: "POST",
    path: "/api/backup/start",
    bodyFields: [
      "destination_dir",
      "backup_name",
      "output_format",
      "boot_root",
      "rom_root",
      "profile_id",
      "modules",
      "console_ids",
      "include_images",
      "include_videos",
      "hardware_class",
      "hardware_family",
      "os_version",
    ],
  },
  inspectBackup: { method: "POST", path: "/api/backup/inspect", bodyFields: ["source_path"] },
  restoreBackup: {
    method: "POST",
    path: "/api/backup/restore",
    bodyFields: [
      "source_path",
      "boot_root",
      "rom_root",
      "profile_id",
      "modules",
      "console_ids",
      "target_hardware_class",
      "target_hardware_family",
      "target_os_version",
      "target_os_family",
      "allow_hardware_mismatch",
      "expected_rom_media_token",
      "expected_boot_media_token",
      "resume",
    ],
  },
  getBackupJobs: { method: "GET", path: "/api/backup/jobs" },
  cancelBackupJob: { method: "POST", path: "/api/backup/jobs/{job_id}/cancel" },
  dismissBackupJob: { method: "DELETE", path: "/api/backup/jobs/{job_id}" },
  getRemovableDisks: { method: "GET", path: "/api/os/removable-disks" },
  downloadOsImage: { method: "POST", path: "/api/os/download-image", bodyFields: ["url", "filename"] },
  downloadOsBundle: {
    method: "POST",
    path: "/api/os/download-bundle",
    bodyFields: ["bundle_name", "parts", "auto_extract", "delete_parts_after_extract"],
  },
  getOsFlashers: { method: "GET", path: "/api/os/flashers" },
  downloadPortableRufus: { method: "POST", path: "/api/os/flashers/download-rufus" },
  prepareAssistedFlash: { method: "POST", path: "/api/os/flashers/prepare", bodyFields: ["boot_root"] },
  launchAssistedFlasher: {
    method: "POST",
    path: "/api/os/flashers/launch",
    bodyFields: ["tool", "image_path", "reveal_image"],
  },
  injectAssistedDtb: {
    method: "POST",
    path: "/api/os/flashers/inject-dtb",
    bodyFields: ["dtb_backup_dir", "boot_root", "allow_mismatch", "expected_boot_media_token"],
  },
  startOsSnapshot: {
    method: "POST",
    path: "/api/os/snapshot",
    bodyFields: [
      "disk_number",
      "destination_dir",
      "snapshot_name",
      "expected_model",
      "expected_size_bytes",
      "expected_disk_fingerprint",
    ],
  },
  getOsJobs: { method: "GET", path: "/api/os/jobs" },
  cancelOsJob: { method: "POST", path: "/api/os/jobs/{job_id}/cancel" },
  dismissOsJob: { method: "DELETE", path: "/api/os/jobs/{job_id}" },
  getSdDoctorDisks: { method: "GET", path: "/api/sd-doctor/disks" },
  inspectSdDoctorDisk: { method: "POST", path: "/api/sd-doctor/inspect", bodyFields: ["disk_number"] },
  unlockSdDoctorPartition: {
    method: "POST",
    path: "/api/sd-doctor/unlock-partition",
    bodyFields: [
      "disk_number",
      "partition_number",
      "expected_model",
      "expected_size_bytes",
      "expected_disk_fingerprint",
      "expected_part_offset",
      "expected_part_size",
    ],
  },
  cleanSdDoctorDisk: {
    method: "POST",
    path: "/api/sd-doctor/clean-disk",
    bodyFields: [
      "disk_number",
      "expected_model",
      "expected_size_bytes",
      "expected_disk_fingerprint",
      "confirm_risky_disk",
      "confirmation_phrase",
    ],
  },
});

/* ==================== TYPED API CLIENT ==================== */

export const apiClient = {
  getHealth: () => api("/api/health"),
  getConfig: () => api("/api/config"),
  patchConfig: (patch) => postJson("/api/config", { patch }),
  openUrl: (url) => postJson("/api/open-url", { url }),
  pickFolder: (title) => api(`/api/dialog/folder${buildQuery({ title })}`, { method: "POST" }),
  pickFile: (title, kind = "any") => api(`/api/dialog/file${buildQuery({ title, kind })}`, { method: "POST" }),
  getProfiles: () => api("/api/profiles"),
  getDrives: (includeFixed = false) => api(`/api/drives?include_fixed=${includeFixed ? "true" : "false"}`),
  watchDrives: (bootRoot = "", romRoot = "") => {
    const qs = new URLSearchParams({ boot_root: bootRoot, rom_root: romRoot });
    return api(`/api/drives/watch?${qs.toString()}`);
  },
  ejectDrive: (drivePath) => postJson("/api/drives/eject", { drive_path: drivePath }),
  clearLibraryCache: () => api("/api/library/clear-cache", { method: "POST" }),

  analyzeBoot: (bootPath, volumeLabel = "") =>
    postJson("/api/diagnostics/analyze", { boot_path: bootPath, volume_label: volumeLabel }),
  analyzeDtbUpload: (formData) => api("/api/diagnostics/analyze-dtb-upload", { method: "POST", body: formData }),
  backupBootDtb: (bootPath) => postJson("/api/diagnostics/backup", { boot_path: bootPath }),
  getBackupSummary: () => api("/api/backups/summary"),
  getLinuxCache: (drivePath) => api(`/api/diagnostics/linux-cache?drive_path=${encodeURIComponent(drivePath)}`),
  readLinuxPartition: (drivePath) =>
    api(`/api/diagnostics/read-linux-partition?drive_path=${encodeURIComponent(drivePath)}`, { method: "POST" }),

  getOsCatalog: (hardwareFamily) => api(`/api/os/catalog?hardware_family=${encodeURIComponent(hardwareFamily)}`),
  getOsRelease: (repo, forceRefresh = true) =>
    api(`/api/os/release?repo=${encodeURIComponent(repo)}&force_refresh=${forceRefresh ? "true" : "false"}`),
  addCustomOsRepo: (payload) => postJson("/api/os/custom-repo", payload),
  deleteCustomOsRepo: (repoId) =>
    api(`/api/os/custom-repo?repo_id=${encodeURIComponent(repoId)}`, { method: "DELETE" }),

  getSystems: (params) => api(`/api/library/systems${buildQuery(params)}`),
  createConsole: (payload) => postJson("/api/library/create-console", payload),
  getGames: (qs) => api(`/api/library/games?${qs.toString()}`),
  bulkRenamePreview: (payload) => postJson("/api/library/bulk-rename-preview", payload),
  revealInExplorer: (path) => postJson("/api/library/reveal-in-explorer", { path }),
  importRoms: (formData) => api("/api/library/import", { method: "POST", body: formData }),
  previewCoverGame: (payload) => postJson("/api/scraper/preview-game", payload),
  previewCoverSystem: (payload) => postJson("/api/scraper/preview-system", payload),
  applyChanges: (payload) => postJson("/api/library/apply-changes", payload),

  getPortMasterCatalog: (qs) => api(`/api/portmaster/catalog?${qs.toString()}`),
  installPortAsync: (payload) => postJson("/api/portmaster/install-async", payload),
  getPortMasterJobs: () => api("/api/portmaster/jobs"),
  dismissPortMasterJob: (jobId) => api(`/api/portmaster/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE" }),
  getPortMasterEnvStatus: (qs) => api(`/api/portmaster/env-status?${qs.toString()}`),
  getPortDetail: (slug, qs) => api(`/api/portmaster/port/${encodeURIComponent(slug)}?${qs.toString()}`),
  getPortLog: (qs) => api(`/api/portmaster/log?${qs.toString()}`),
  installPortMasterUpdater: (payload) => postJson("/api/portmaster/install-updater", payload),
  downloadPortMasterRuntime: (payload) => postJson("/api/portmaster/download-runtime", payload),
  uninstallPort: (qs) => api(`/api/portmaster/uninstall?${qs.toString()}`, { method: "DELETE" }),

  scanBackup: (qs) => api(`/api/backup/scan?${qs.toString()}`),
  startBackup: (payload) => postJson("/api/backup/start", payload),
  inspectBackup: (sourcePath) => postJson("/api/backup/inspect", { source_path: sourcePath }),
  restoreBackup: (payload) => postJson("/api/backup/restore", payload),
  getBackupJobs: () => api("/api/backup/jobs"),
  cancelBackupJob: (jobId) => api(`/api/backup/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" }),
  dismissBackupJob: (jobId) => api(`/api/backup/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE" }),

  getRemovableDisks: () => api("/api/os/removable-disks"),
  downloadOsImage: (url, filename) => postJson("/api/os/download-image", { url, filename }),
  downloadOsBundle: (payload) => postJson("/api/os/download-bundle", payload),
  getOsFlashers: () => api("/api/os/flashers"),
  downloadPortableRufus: () => api("/api/os/flashers/download-rufus", { method: "POST" }),
  prepareAssistedFlash: (bootRoot) => postJson("/api/os/flashers/prepare", { boot_root: bootRoot }),
  launchAssistedFlasher: (payload) => postJson("/api/os/flashers/launch", payload),
  injectAssistedDtb: (payload) => postJson("/api/os/flashers/inject-dtb", payload),
  startOsSnapshot: (payload) => postJson("/api/os/snapshot", payload),
  getOsJobs: () => api("/api/os/jobs"),
  cancelOsJob: (jobId) => api(`/api/os/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" }),
  dismissOsJob: (jobId) => api(`/api/os/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE" }),

  getSdDoctorDisks: () => api("/api/sd-doctor/disks"),
  inspectSdDoctorDisk: (diskNumber) => postJson("/api/sd-doctor/inspect", { disk_number: diskNumber }),
  unlockSdDoctorPartition: (payload) => postJson("/api/sd-doctor/unlock-partition", payload),
  cleanSdDoctorDisk: (payload) => postJson("/api/sd-doctor/clean-disk", payload),
};
