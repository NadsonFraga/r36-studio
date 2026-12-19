/* R36Studio — Design System v2.0 · Official Accent Theme Manager */

const STORAGE_KEY = "r36studio_accent";
const DEFAULT_ACCENT = "purple";

export const ACCENT_PRESETS = Object.freeze({
  purple: Object.freeze({
    id: "purple",
    label: "Roxo R36S",
    swatch: "#584B8D",
  }),
  blue: Object.freeze({
    id: "blue",
    label: "Azul Cobalto",
    swatch: "#3B82F6",
  }),
  emerald: Object.freeze({
    id: "emerald",
    label: "Verde Esmeralda",
    swatch: "#1E8E68",
  }),
  teal: Object.freeze({
    id: "teal",
    label: "Verde Petróleo",
    swatch: "#0D9488",
  }),
  white: Object.freeze({
    id: "white",
    label: "Branco",
    swatch: "#EAEAEA",
  }),
});

export function resolveAccentPreset(id) {
  if (typeof id === "string") {
    const normalized = id.trim().toLowerCase();
    if (Object.prototype.hasOwnProperty.call(ACCENT_PRESETS, normalized)) {
      return normalized;
    }
  }
  return DEFAULT_ACCENT;
}

export function applyAccentPreset(id) {
  const resolved = resolveAccentPreset(id);
  if (typeof document !== "undefined" && document.documentElement) {
    document.documentElement.dataset.accent = resolved;
  }
  try {
    if (typeof localStorage !== "undefined") {
      localStorage.setItem(STORAGE_KEY, resolved);
    }
  } catch {
    // Ignore storage access errors in restricted contexts
  }
  return resolved;
}

export function initTheme(config) {
  let stored = "";
  try {
    if (typeof localStorage !== "undefined") {
      stored = localStorage.getItem(STORAGE_KEY) || "";
    }
  } catch {
    stored = "";
  }
  const chosen = config?.ui_accent || stored || DEFAULT_ACCENT;
  return applyAccentPreset(chosen);
}
