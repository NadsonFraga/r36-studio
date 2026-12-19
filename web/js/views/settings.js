/* R36Studio — Settings & profile loader */

import { apiClient } from "../api.js";
import { escapeHtml } from "../format.js";
import { state } from "../state.js";

export async function loadConfigAndProfiles() {
  const [health, cfg, profiles] = await Promise.all([
    apiClient.getHealth(),
    apiClient.getConfig(),
    apiClient.getProfiles(),
  ]);
  state.health = health;
  state.config = cfg;
  state.profiles = profiles;

  document.getElementById("select-profile").innerHTML = profiles
    .map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)}</option>`)
    .join("");

  document.getElementById("cfg-art-type").value = cfg.scraper_art_type || "Named_Boxarts";
  document.getElementById("covers-art-type").value = cfg.scraper_art_type || "Named_Boxarts";
  document.getElementById("cfg-auto-scrape").checked = !!cfg.auto_scrape_on_import;
  document.getElementById("cfg-show-titles").checked = state.showTitles;
  document.getElementById("cfg-repo-url").value = cfg.community?.repository_url || "";

  document.getElementById("path-app-root").value = health.app_root || "";
  document.getElementById("path-backups-dir").value = health.backups_dir || "";
}
