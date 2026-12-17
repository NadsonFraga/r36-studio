"""Portable path resolution for both source runs and PyInstaller builds."""

from __future__ import annotations

import sys
from pathlib import Path


def get_app_root() -> Path:
    """Return the root directory where external portable files live.

    When frozen by PyInstaller (--onedir or --onefile), external folders like
    `profiles/`, `database/`, `backups/`, and `config.json` live next to the
    executable so users can edit them freely without rebuilding.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_bundle_root() -> Path:
    """Return the directory containing bundled static assets (e.g. `web/`)."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass).resolve()
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_config_path() -> Path:
    return get_app_root() / "config.json"


def get_profiles_dir() -> Path:
    return get_app_root() / "profiles"


def get_database_dir() -> Path:
    return get_app_root() / "database"


def get_user_state_path() -> Path:
    return get_database_dir() / "user_state.json"


def get_backups_dir() -> Path:
    path = get_app_root() / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_tools_dir() -> Path:
    path = get_app_root() / "tools"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_web_dir() -> Path:
    external_web = get_app_root() / "web"
    if external_web.exists():
        return external_web
    return get_bundle_root() / "web"
