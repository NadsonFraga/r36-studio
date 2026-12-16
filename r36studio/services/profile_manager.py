"""Loads external JSON OS profiles and merges them with the unified R36S console catalog."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from r36studio.paths import get_database_dir, get_profiles_dir


class ProfileManager:
    def __init__(
        self,
        profiles_dir: Optional[Path] = None,
        database_dir: Optional[Path] = None,
    ) -> None:
        self.profiles_dir = profiles_dir or get_profiles_dir()
        self.database_dir = database_dir or get_database_dir()
        self._cache: dict[str, dict[str, Any]] = {}
        self._unified_consoles: list[dict[str, Any]] = []
        self._ignored_folders: set[str] = set()
        self.reload()

    def _load_unified_catalog(self) -> None:
        cat_path = self.database_dir / "consoles_catalog.json"
        if not cat_path.is_file():
            self._unified_consoles = []
            self._ignored_folders = set()
            return
        try:
            with cat_path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            self._unified_consoles = list(data.get("consoles", []))
            self._ignored_folders = {str(f).strip().lower() for f in data.get("ignored_folders", []) if f}
        except Exception:
            self._unified_consoles = []
            self._ignored_folders = set()

    def _merge_systems_with_catalog(self, profile_systems: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Ensure every OS profile exposes the complete ~55+ R36S console catalog while respecting overrides."""
        if not self._unified_consoles:
            return profile_systems

        by_id: dict[str, dict[str, Any]] = {}
        ordered_ids: list[str] = []

        for cat_entry in self._unified_consoles:
            cid = cat_entry["id"]
            by_id[cid] = dict(cat_entry)
            ordered_ids.append(cid)

        # Merge any profile-specific overrides or extra custom systems
        for p_sys in profile_systems:
            sid = p_sys.get("id")
            if not sid:
                continue
            if sid in by_id:
                merged = dict(by_id[sid])
                # Preserve unified metadata (manufacturer, aliases, signature_extensions)
                # while keeping profile folder override if present
                for k, v in p_sys.items():
                    if v is not None and v != "":
                        merged[k] = v
                by_id[sid] = merged
            else:
                extra = dict(p_sys)
                extra.setdefault("manufacturer", "Outros")
                extra.setdefault("aliases", [])
                extra.setdefault("signature_extensions", [])
                by_id[sid] = extra
                ordered_ids.append(sid)

        return [by_id[cid] for cid in ordered_ids]

    def reload(self) -> None:
        self._cache.clear()
        self._load_unified_catalog()
        if not self.profiles_dir.exists():
            return
        for file_path in sorted(self.profiles_dir.glob("*.json")):
            try:
                with file_path.open("r", encoding="utf-8") as fh:
                    data = json.load(fh)
                profile_id = data.get("id") or file_path.stem
                data["id"] = profile_id
                data["systems"] = self._merge_systems_with_catalog(data.get("systems", []))
                self._cache[profile_id] = data
            except Exception:
                continue

    def get_ignored_folders(self) -> set[str]:
        return set(self._ignored_folders)

    def get_unified_consoles(self) -> list[dict[str, Any]]:
        return list(self._unified_consoles)

    def list_profiles(self) -> list[dict[str, Any]]:
        return list(self._cache.values())

    def get_profile(self, profile_id: str) -> Optional[dict[str, Any]]:
        return self._cache.get(profile_id)

    def resolve_rom_base(self, root: Path, profile: dict[str, Any]) -> Path:
        subpath = profile.get("rom_subpath", "").strip("/\\")
        if subpath:
            candidate = root / subpath
            if candidate.exists():
                return candidate
        return root

    def infer_profile_for_rom_root(
        self, root: Path, label: str = ""
    ) -> tuple[str, int]:
        """Infer the best matching OS profile for a ROM root directory."""
        upper_label = label.strip().upper()
        best_id = "arkos"
        best_score = -1
        best_folder_matches = 0

        for profile_id, profile in self._cache.items():
            score = 0
            rom_labels = [lbl.upper() for lbl in profile.get("rom_labels", [])]
            if upper_label and upper_label in rom_labels:
                # Prefer arkos on EASYROMS label tie-break
                score += 12 if (profile_id == "arkos" and upper_label == "EASYROMS") else 10

            rom_base = self.resolve_rom_base(root, profile)
            if profile.get("rom_subpath") and (root / profile["rom_subpath"]).is_dir():
                score += 6

            folder_matches = 0
            for sys_def in profile.get("systems", []):
                if (rom_base / sys_def["folder"]).is_dir():
                    folder_matches += 1
            score += folder_matches * 2

            if score > best_score or (score == best_score and profile_id == "arkos"):
                best_score = score
                best_id = profile_id
                best_folder_matches = folder_matches

        return best_id, best_folder_matches

    def infer_profile_for_boot_label(self, label: str) -> Optional[str]:
        upper_label = label.strip().upper()
        if not upper_label:
            return None
        for profile_id, profile in self._cache.items():
            boot_labels = [lbl.upper() for lbl in profile.get("boot_labels", [])]
            if upper_label in boot_labels:
                return profile_id
        return None
