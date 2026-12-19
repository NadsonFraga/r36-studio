"""Portable JSON configuration management with separated gitignored runtime user state."""

from __future__ import annotations

import json
from typing import Any

from r36studio import __version__
from r36studio.paths import get_config_path, get_user_state_path

RUNTIME_STATE_KEYS = {"last_selected_rom_root", "last_selected_boot_root"}

DEFAULT_CONFIG: dict[str, Any] = {
    "app_name": "R36Studio",
    "version": __version__,
    "theme": "dark",
    "ui_accent": "purple",
    "loader_style": "pixel",
    "abxy_colors": "accent",
    "auto_backup_dtb": True,
    "auto_scrape_on_import": True,
    "scraper_source": "libretro",
    "scraper_art_type": "Named_Boxarts",
    "last_selected_rom_root": "",
    "last_selected_boot_root": "",
    "custom_os_repos": [],
    "community": {
        "repository_url": "https://github.com/NadsonFraga/r36-studio",
        "issues_url": "https://github.com/NadsonFraga/r36-studio/issues",
    },
}


def load_user_state() -> dict[str, Any]:
    path = get_user_state_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_user_state(state_patch: dict[str, Any]) -> dict[str, Any]:
    current = load_user_state()
    current.update(state_patch)
    path = get_user_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(current, indent=2, ensure_ascii=False), encoding="utf-8")
    return current


def load_config() -> dict[str, Any]:
    path = get_config_path()
    merged = dict(DEFAULT_CONFIG)
    if path.exists():
        try:
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                merged.update(data)
                if "community" in data and isinstance(data["community"], dict):
                    merged["community"] = {**DEFAULT_CONFIG["community"], **data["community"]}
        except Exception:
            pass
    else:
        save_config({k: v for k, v in DEFAULT_CONFIG.items() if k not in RUNTIME_STATE_KEYS})

    # Overlay gitignored runtime state (last selected roots) without mutating config.json
    user_state = load_user_state()
    for key in RUNTIME_STATE_KEYS:
        if key in user_state:
            merged[key] = user_state[key]
    merged["version"] = __version__
    return merged


def save_config(config: dict[str, Any]) -> dict[str, Any]:
    path = get_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = {k: v for k, v in config.items() if k not in RUNTIME_STATE_KEYS}
    with path.open("w", encoding="utf-8") as fh:
        json.dump(clean, fh, indent=2, ensure_ascii=False)
    return config


def update_config(patch: dict[str, Any]) -> dict[str, Any]:
    runtime_patch = {k: v for k, v in patch.items() if k in RUNTIME_STATE_KEYS}
    pref_patch = {k: v for k, v in patch.items() if k not in RUNTIME_STATE_KEYS}

    if runtime_patch:
        save_user_state(runtime_patch)

    if pref_patch:
        current = load_config()
        for key, value in pref_patch.items():
            if key == "community" and isinstance(value, dict):
                current["community"] = {**current.get("community", {}), **value}
            else:
                current[key] = value
        save_config(current)

    return load_config()
