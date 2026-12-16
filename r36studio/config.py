"""Portable JSON configuration management."""

from __future__ import annotations

import json
from typing import Any

from r36studio.paths import get_config_path

DEFAULT_CONFIG: dict[str, Any] = {
    "app_name": "R36Studio",
    "version": "0.1.0",
    "theme": "dark",
    "auto_backup_dtb": True,
    "auto_scrape_on_import": True,
    "scraper_source": "libretro",
    "scraper_art_type": "Named_Boxarts",
    "last_selected_rom_root": "",
    "last_selected_boot_root": "",
    "custom_os_repos": [],
    "community": {
        "repository_url": "https://github.com/your-username/R36Studio",
        "issues_url": "https://github.com/your-username/R36Studio/issues",
    },
}


def load_config() -> dict[str, Any]:
    path = get_config_path()
    if not path.exists():
        save_config(DEFAULT_CONFIG)
        return dict(DEFAULT_CONFIG)
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        merged = dict(DEFAULT_CONFIG)
        merged.update(data)
        if "community" in data and isinstance(data["community"], dict):
            merged["community"] = {**DEFAULT_CONFIG["community"], **data["community"]}
        return merged
    except Exception:
        return dict(DEFAULT_CONFIG)


def save_config(config: dict[str, Any]) -> dict[str, Any]:
    path = get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(config, fh, indent=2, ensure_ascii=False)
    return config


def update_config(patch: dict[str, Any]) -> dict[str, Any]:
    current = load_config()
    for key, value in patch.items():
        if key == "community" and isinstance(value, dict):
            current["community"] = {**current.get("community", {}), **value}
        else:
            current[key] = value
    return save_config(current)
