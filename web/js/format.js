/* R36Studio — Pure formatting, escaping & calculation utilities */

export const LABELS_PT = {
  role: { boot: "Boot", roms: "ROMs", combined: "Combinado", unknown: "Removível" },
  match_type: { exact_md5: "MD5 Exato", heuristic: "Heurística", unknown: "Desconhecido" },
  os_status: {
    recommended: "Recomendado",
    compatible: "Compatível",
    incompatible: "Incompatível",
    caution: "Atenção",
  },
};

export function labelOf(group, key) {
  return (LABELS_PT[group] && LABELS_PT[group][key]) || key;
}

export function consoleIcon(sysId) {
  return `/assets/consoles/${encodeURIComponent(sysId || "default")}.png?v=3`;
}

export function escapeHtml(str = "") {
  return String(str)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

export function foldSearchText(str = "") {
  return String(str)
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase();
}

export function formatBytes(bytes) {
  if (!bytes || bytes <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  let val = bytes;
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i++;
  }
  return `${val.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

export function formatEta(seconds) {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) return "";
  const s = Math.max(1, Math.round(seconds));
  if (s < 60) return `~${s}s`;
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return rem ? `~${m}m ${rem}s` : `~${m}m`;
}

export function formatSpeed(bps) {
  if (!bps || bps < 1024) return "";
  return `${formatBytes(bps)}/s`;
}

export function pendingKey(action, systemId, filename) {
  return `${action}::${systemId}::${filename.toLowerCase()}`;
}

export function prettyRomTitle(filename = "") {
  const dot = filename.lastIndexOf(".");
  const stem = dot > 0 ? filename.slice(0, dot) : filename;
  return (
    stem
      .replace(/^\s*\d{1,6}[\s._\-]+/, "")
      .replace(/\s*[\(\[][^\)\]]*[\)\]]/g, "")
      .replace(/_/g, " ")
      .replace(/\s+/g, " ")
      .trim() || stem
  );
}

export function computeJobOverallPercent(j) {
  if (!j) return 0;
  if (j.status === "completed") return 100;
  if (j.job_type === "tool" || j.slug === "__portmaster_updater__") {
    if (j.stage === "lookup") return 3;
    if (j.stage === "download") return 4 + Math.round((j.percent || 0) * 0.92);
    if (j.stage === "finalize") return 98;
    return 4;
  }
  if (j.stage === "download") return Math.round((j.percent || 0) * 0.5);
  if (j.stage === "verify") return 54;
  if (j.stage === "extract") return 55 + Math.round((j.percent || 0) * 0.39);
  if (j.stage === "register") return 96;
  return 4;
}
