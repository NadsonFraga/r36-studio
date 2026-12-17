"""High-performance cached ROM library scanner, global search, validator, and gamelist.xml manager."""

from __future__ import annotations

import hashlib
import io
import os
import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from r36studio.models import GameItem, SystemSummary
from r36studio.services.drive_detector import get_volume_identity
from r36studio.services.io_resilience import atomic_write_bytes, check_free_space
from r36studio.services.profile_manager import ProfileManager

IMPORT_SPACE_MARGIN_BYTES = 16 * 1024 * 1024  # +16 MiB free-space safety margin for ROM imports

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
DEFAULT_MEDIA_FOLDERS = [
    "images",
    "downloaded_images",
    "image",
    "media/images",
    "media/box2d",
    "media",
    "snap",
]
IGNORED_SUBDIRS = {
    "images",
    "image",
    "downloaded_images",
    "downloaded_videos",
    "media",
    "videos",
    "snap",
    "wheel",
    "artwork",
    "marquee",
    "boxart",
    "backup",
    "backups",
    "savestates",
    "saves",
    "cheats",
    "bg",
    "optional",
    "ppsspp",
    "fbneo",
    "fba",
    "mame2003-plus",
    "mame2010",
    "cfg",
    "hi",
    "nvram",
    "folders",
    "system volume information",
}


def _make_game_id(system_id: str, sys_rel_path: str) -> str:
    raw = f"{system_id}::{sys_rel_path.lower()}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:12]


def _normalize_es_relpath(path_text: str) -> str:
    cleaned = path_text.strip().replace("\\", "/")
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _pretty_title(filename: str) -> str:
    stem = Path(filename).stem
    return stem.replace("_", " ").strip()


def _fold_search_text(text: str) -> str:
    """Lowercase and strip diacritics so 'pokemon' matches 'Pokémon' instantaneously."""
    norm = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in norm if not unicodedata.combining(ch)).lower()


def _indent_xml(elem: ET.Element, level: int = 0) -> None:
    indent = "\n" + level * "  "
    if len(elem):
        if not elem.text or not elem.text.strip():
            elem.text = indent + "  "
        if not elem.tail or not elem.tail.strip():
            elem.tail = indent
        for child in elem:
            _indent_xml(child, level + 1)
        if not elem[-1].tail or not elem[-1].tail.strip():
            elem[-1].tail = indent
    else:
        if level and (not elem.tail or not elem.tail.strip()):
            elem.tail = indent


@dataclass
class _LibraryCacheEntry:
    rom_root: str
    rom_base: str
    profile_id: str
    profile_name: str
    systems: list[SystemSummary] = field(default_factory=list)
    sys_defs: dict[str, dict[str, Any]] = field(default_factory=dict)
    games_by_system: dict[str, list[GameItem]] = field(default_factory=dict)
    search_index_by_system: dict[str, list[tuple[str, GameItem]]] = field(default_factory=dict)
    all_search_index: list[tuple[str, GameItem]] = field(default_factory=list)
    total_games: int = 0
    total_scraped: int = 0
    total_issues: int = 0
    scan_duration_ms: int = 0
    built_at: float = 0.0

GENERIC_ROM_EXTS = [
    ".zip", ".7z", ".rom", ".bin", ".iso", ".chd", ".cue", ".img", ".pbp", ".cso",
    ".sfc", ".smc", ".nes", ".gba", ".gbc", ".gb", ".nds", ".n64", ".z64", ".v64",
    ".md", ".smd", ".gen", ".sms", ".gg", ".pce", ".a26", ".a78", ".lnx", ".ws", ".wsc",
    ".ngp", ".ngc", ".sh", ".pak", ".p8", ".tic", ".adf", ".d64", ".prg",
]


class RomLibraryService:
    def __init__(self, profile_manager: ProfileManager) -> None:
        self.profile_manager = profile_manager
        self._cache: dict[tuple[str, str, str], _LibraryCacheEntry] = {}

    def _get_profile_or_default(self, profile_id: Optional[str]) -> dict[str, Any]:
        if profile_id:
            prof = self.profile_manager.get_profile(profile_id)
            if prof:
                return prof
        return self.profile_manager.get_profile("arkos") or self.profile_manager.list_profiles()[0]

    def _cache_key(self, rom_root: str, profile_id: str) -> tuple[str, str, str]:
        media_tok = get_volume_identity(rom_root).get("media_token", "")
        return (str(Path(rom_root).resolve()).lower(), profile_id, media_tok)

    def invalidate_cache(self, rom_root: Optional[str] = None) -> None:
        if not rom_root:
            self._cache.clear()
            return
        norm = str(Path(rom_root).resolve()).lower()
        for key in list(self._cache.keys()):
            if key[0] == norm:
                del self._cache[key]

    def _read_gamelist(self, system_dir: Path, filename: str = "gamelist.xml") -> dict[str, dict[str, str]]:
        gamelist_path = system_dir / filename
        entries: dict[str, dict[str, str]] = {}
        if not gamelist_path.is_file():
            return entries
        try:
            tree = ET.parse(gamelist_path)
            root = tree.getroot()
            for game_el in root.findall("game"):
                path_el = game_el.find("path")
                if path_el is None or not path_el.text:
                    continue
                rel = _normalize_es_relpath(path_el.text)
                name_el = game_el.find("name")
                image_el = game_el.find("image")
                desc_el = game_el.find("desc")
                genre_el = game_el.find("genre")
                dev_el = game_el.find("developer")
                rel_date_el = game_el.find("releasedate")
                fav_el = game_el.find("favorite")
                hid_el = game_el.find("hidden")
                raw_date = (rel_date_el.text or "").strip() if rel_date_el is not None else ""
                year = raw_date[:4] if len(raw_date) >= 4 and raw_date[:4].isdigit() else ""
                entries[rel.lower()] = {
                    "path": rel,
                    "name": (name_el.text or "").strip() if name_el is not None else "",
                    "image": _normalize_es_relpath(image_el.text) if (image_el is not None and image_el.text) else "",
                    "desc": (desc_el.text or "").strip() if desc_el is not None else "",
                    "genre": (genre_el.text or "").strip() if genre_el is not None else "",
                    "developer": (dev_el.text or "").strip() if dev_el is not None else "",
                    "release_year": year,
                    "favorite": ((fav_el.text or "").strip().lower() == "true") if fav_el is not None else False,
                    "hidden": ((hid_el.text or "").strip().lower() == "true") if hid_el is not None else False,
                }
        except Exception:
            pass
        return entries

    def upsert_gamelist_entry(
        self,
        system_dir: Path,
        rom_filename: str,
        title: str,
        image_rel_path: Optional[str] = None,
        description: Optional[str] = None,
        gamelist_filename: str = "gamelist.xml",
        overwrite_title: bool = True,
        genre: Optional[str] = None,
        developer: Optional[str] = None,
        favorite: Optional[bool] = None,
        hidden: Optional[bool] = None,
    ) -> Path:
        gamelist_path = system_dir / gamelist_filename
        if gamelist_path.exists():
            try:
                tree = ET.parse(gamelist_path)
                root = tree.getroot()
            except Exception:
                root = ET.Element("gameList")
                tree = ET.ElementTree(root)
        else:
            root = ET.Element("gameList")
            tree = ET.ElementTree(root)

        clean_rom = _normalize_es_relpath(rom_filename)
        target_es_path = f"./{clean_rom}"
        target_norm = clean_rom.lower()
        game_el: Optional[ET.Element] = None

        for existing in root.findall("game"):
            p_el = existing.find("path")
            if p_el is not None and p_el.text and _normalize_es_relpath(p_el.text).lower() == target_norm:
                game_el = existing
                break

        if game_el is None:
            game_el = ET.SubElement(root, "game")
            p_el = ET.SubElement(game_el, "path")
            p_el.text = target_es_path

        name_el = game_el.find("name")
        if name_el is None:
            name_el = ET.SubElement(game_el, "name")
            name_el.text = title
        elif overwrite_title or not (name_el.text or "").strip():
            name_el.text = title

        def set_optional_tag(tag: str, val: Optional[str]) -> None:
            if val is None:
                return
            el = game_el.find(tag)
            if el is None:
                el = ET.SubElement(game_el, tag)
            el.text = val

        if image_rel_path:
            clean_img = _normalize_es_relpath(image_rel_path)
            set_optional_tag("image", f"./{clean_img}")

        set_optional_tag("desc", description)
        set_optional_tag("genre", genre)
        set_optional_tag("developer", developer)
        if favorite is not None:
            set_optional_tag("favorite", "true" if favorite else "false")
        if hidden is not None:
            set_optional_tag("hidden", "true" if hidden else "false")

        _indent_xml(root)
        buf = io.BytesIO()
        tree.write(buf, encoding="utf-8", xml_declaration=True)
        atomic_write_bytes(gamelist_path, buf.getvalue(), do_fsync=True)
        return gamelist_path

    def remove_gamelist_entry(
        self, system_dir: Path, rom_filename: str, gamelist_filename: str = "gamelist.xml"
    ) -> None:
        gamelist_path = system_dir / gamelist_filename
        if not gamelist_path.exists():
            return
        try:
            tree = ET.parse(gamelist_path)
            root = tree.getroot()
            target_norm = _normalize_es_relpath(rom_filename).lower()
            removed = False
            for existing in list(root.findall("game")):
                p_el = existing.find("path")
                if p_el is not None and p_el.text and _normalize_es_relpath(p_el.text).lower() == target_norm:
                    root.remove(existing)
                    removed = True
            if removed:
                _indent_xml(root)
                buf = io.BytesIO()
                tree.write(buf, encoding="utf-8", xml_declaration=True)
                atomic_write_bytes(gamelist_path, buf.getvalue(), do_fsync=True)
        except Exception:
            pass

    def _build_media_index(
        self, system_dir: Path, profile: dict[str, Any]
    ) -> tuple[dict[str, str], dict[str, str]]:
        """Index cover images in a single os.scandir pass per media folder for O(1) lookup."""
        media_folders = profile.get("media_folders") or DEFAULT_MEDIA_FOLDERS
        primary = profile.get("media_folder", "images")
        ordered_folders: list[str] = []
        for f in [primary, *media_folders]:
            if f and f not in ordered_folders:
                ordered_folders.append(f)

        suffix = (profile.get("image_suffix") or "-image").lower()
        by_rel: dict[str, str] = {}
        by_stem: dict[str, str] = {}

        for rel_folder in ordered_folders:
            folder_path = system_dir / rel_folder
            if not folder_path.is_dir():
                continue
            norm_folder = rel_folder.replace("\\", "/").strip("/")
            try:
                with os.scandir(folder_path) as it:
                    for entry in it:
                        if not entry.is_file():
                            continue
                        name = entry.name
                        dot = name.rfind(".")
                        if dot <= 0:
                            continue
                        ext = name[dot:].lower()
                        if ext not in IMAGE_EXTS:
                            continue
                        rel_img = f"{norm_folder}/{name}"
                        by_rel.setdefault(rel_img.lower(), rel_img)

                        stem_lower = name[:dot].lower()
                        by_stem.setdefault(stem_lower, rel_img)
                        if suffix and stem_lower.endswith(suffix):
                            base_stem = stem_lower[: -len(suffix)]
                            if base_stem:
                                by_stem.setdefault(base_stem, rel_img)
            except OSError:
                continue

        return by_rel, by_stem

    def _collect_rom_entries(
        self,
        system_dir: Path,
        allowed_exts: set[str],
        max_depth: int,
    ) -> list[tuple[str, str, str, int, str]]:
        """Recursively collect ROM files using fast Win32 os.scandir without extra stat calls.

        Returns tuples of: (sys_rel_path, filename, subfolder, size_bytes, ext_lower)
        """
        collected: list[tuple[str, str, str, int, str]] = []

        def walk(current_dir: Path, rel_prefix: str, depth: int) -> None:
            try:
                with os.scandir(current_dir) as it:
                    for entry in it:
                        name = entry.name
                        if name.startswith("."):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if depth < max_depth and name.lower() not in IGNORED_SUBDIRS:
                                next_prefix = f"{rel_prefix}/{name}" if rel_prefix else name
                                walk(Path(entry.path), next_prefix, depth + 1)
                        elif entry.is_file(follow_symlinks=False):
                            low_name = name.lower()
                            if low_name.startswith("scan_for_new_games"):
                                continue
                            dot = name.rfind(".")
                            if dot <= 0:
                                continue
                            ext = name[dot:].lower()
                            if ext not in allowed_exts:
                                continue
                            sys_rel = f"{rel_prefix}/{name}" if rel_prefix else name
                            try:
                                size = entry.stat(follow_symlinks=False).st_size
                            except OSError:
                                size = 0
                            collected.append((sys_rel, name, rel_prefix, size, ext))
            except OSError:
                return

        walk(system_dir, "", 0)
        collected.sort(key=lambda item: item[0].lower())
        return collected

    def _scan_system_games(
        self,
        rom_base: Path,
        profile: dict[str, Any],
        sys_def: dict[str, Any],
    ) -> list[GameItem]:
        system_dir = rom_base / sys_def["folder"]
        if not system_dir.is_dir():
            return []

        allowed_exts = {ext.lower() for ext in sys_def.get("extensions", [])}
        # Ports only launch root .sh files; other emulators may organize ROMs in subfolders (e.g. # PT-BR #)
        max_depth = 0 if sys_def["id"] == "ports" else 2
        entries = self._collect_rom_entries(system_dir, allowed_exts, max_depth=max_depth)
        if not entries:
            return []

        gamelist = self._read_gamelist(system_dir, profile.get("gamelist_filename", "gamelist.xml"))
        media_by_rel, media_by_stem = self._build_media_index(system_dir, profile)
        requires_cue = bool(sys_def.get("requires_cue_for_bin", False))

        cue_stems: set[str] = set()
        cue_referenced_bins: set[str] = set()
        if requires_cue:
            for sys_rel, fname, subfolder, _size, ext in entries:
                if ext == ".cue":
                    stem_key = f"{subfolder}/{Path(fname).stem}".lower() if subfolder else Path(fname).stem.lower()
                    cue_stems.add(stem_key)
                    try:
                        text = (system_dir / sys_rel).read_text(encoding="utf-8", errors="ignore")
                        for line in text.splitlines():
                            stripped = line.strip()
                            if stripped.upper().startswith("FILE "):
                                parts = stripped.split('"')
                                if len(parts) >= 2:
                                    ref = parts[1].lower()
                                    cue_referenced_bins.add(
                                        f"{subfolder}/{ref}".lower() if subfolder else ref
                                    )
                    except Exception:
                        pass

        sys_folder = sys_def["folder"]
        sys_id = sys_def["id"]
        sys_name = sys_def["name"]
        games: list[GameItem] = []

        for sys_rel, fname, subfolder, size_bytes, ext in entries:
            stem = Path(fname).stem
            stem_key = f"{subfolder}/{stem}".lower() if subfolder else stem.lower()

            if requires_cue and ext == ".bin" and (
                sys_rel.lower() in cue_referenced_bins or stem_key in cue_stems
            ):
                continue

            issues: list[str] = []
            if requires_cue and ext == ".bin":
                issues.append(
                    "Arquivo .bin sem arquivo .cue correspondente (o EmulationStation/RetroArch pode falhar ao abrir; adicione o .cue ou converta para .chd)."
                )

            meta = gamelist.get(sys_rel.lower()) or gamelist.get(fname.lower()) or {}
            title = meta.get("name") or _pretty_title(fname)
            description = meta.get("desc", "")

            cover_rel: Optional[str] = None
            meta_img = meta.get("image", "")
            if meta_img:
                hit = media_by_rel.get(meta_img.lower())
                if hit:
                    cover_rel = f"{sys_folder}/{hit}"
                elif (system_dir / meta_img).is_file():
                    cover_rel = f"{sys_folder}/{meta_img}"

            if not cover_rel:
                hit = media_by_stem.get(stem.lower())
                if hit:
                    cover_rel = f"{sys_folder}/{hit}"

            games.append(
                GameItem(
                    id=_make_game_id(sys_id, sys_rel),
                    system_id=sys_id,
                    system_name=sys_name,
                    filename=fname,
                    title=title,
                    path=str(system_dir / sys_rel),
                    relative_path=f"{sys_folder}/{sys_rel}",
                    system_relative_path=sys_rel,
                    subfolder=subfolder,
                    size_bytes=size_bytes,
                    extension=ext,
                    has_cover=cover_rel is not None,
                    cover_relative_path=cover_rel,
                    description=description,
                    genre=str(meta.get("genre") or ""),
                    developer=str(meta.get("developer") or ""),
                    release_year=str(meta.get("release_year") or ""),
                    favorite=bool(meta.get("favorite", False)),
                    hidden=bool(meta.get("hidden", False)),
                    issues=issues,
                )
            )

        return games

    @staticmethod
    def _build_search_pairs(games: list[GameItem]) -> list[tuple[str, GameItem]]:
        pairs: list[tuple[str, GameItem]] = []
        for g in games:
            raw = f"{g.title} {g.filename} {g.subfolder} {g.system_name} {g.system_id} {g.genre} {g.release_year}"
            pairs.append((_fold_search_text(raw), g))
        return pairs

    @staticmethod
    def _fingerprint_folder_by_extensions(
        folder_path: Path, catalog_systems: list[dict[str, Any]]
    ) -> tuple[Optional[dict[str, Any]], bool]:
        """Sample files in a custom-named folder to identify its console by unique ROM extensions.

        Returns (matched_sys_def_or_None, has_any_non_media_files).
        """
        ext_counts: dict[str, int] = {}
        has_candidate_files = False
        sampled = 0
        try:
            with os.scandir(folder_path) as it:
                for entry in it:
                    if sampled >= 50:
                        break
                    if entry.is_file():
                        name_lower = entry.name.lower()
                        if name_lower.startswith(".") or name_lower == "gamelist.xml":
                            continue
                        dot = name_lower.rfind(".")
                        if dot <= 0:
                            continue
                        ext = name_lower[dot:]
                        if ext in IMAGE_EXTS or ext in {".txt", ".xml", ".cfg", ".ini", ".mp4", ".avi", ".mkv", ".srm", ".sav", ".state", ".rtc"}:
                            continue
                        has_candidate_files = True
                        ext_counts[ext] = ext_counts.get(ext, 0) + 1
                        sampled += 1
        except OSError:
            return None, False

        if not ext_counts:
            return None, has_candidate_files

        best_sys: Optional[dict[str, Any]] = None
        best_hits = 0
        for sdef in catalog_systems:
            sig_exts = {e.lower() for e in sdef.get("signature_extensions", [])}
            if not sig_exts:
                continue
            hits = sum(cnt for ext, cnt in ext_counts.items() if ext in sig_exts)
            if hits > best_hits:
                best_hits = hits
                best_sys = sdef

        return best_sys, has_candidate_files

    @staticmethod
    def _index_bios_files(rom_base: Path, profile: dict[str, Any]) -> set[str]:
        """Fast scan of /bios directory (up to depth 2) returning lowercase filenames and relpaths."""
        bios_folder = profile.get("bios_folder", "bios")
        bios_dir = rom_base / bios_folder
        found: set[str] = set()
        if not bios_dir.is_dir():
            return found
        try:
            with os.scandir(bios_dir) as it:
                for entry in it:
                    if entry.is_file():
                        found.add(entry.name.lower())
                    elif entry.is_dir() and not entry.name.startswith("."):
                        sub_prefix = entry.name.lower()
                        try:
                            with os.scandir(entry.path) as sub_it:
                                for sub_entry in sub_it:
                                    if sub_entry.is_file():
                                        found.add(sub_entry.name.lower())
                                        found.add(f"{sub_prefix}/{sub_entry.name.lower()}")
                        except OSError:
                            continue
        except OSError:
            pass
        return found

    @staticmethod
    def _check_bios_status(
        bios_files: list[str], available_bios: set[str], system_dir: Optional[Path] = None
    ) -> str:
        if not bios_files:
            return "not_required"
        for req in bios_files:
            low = req.lower().replace("\\", "/")
            fname = Path(low).name
            if low in available_bios or fname in available_bios:
                return "ok"
            # Some arcade/SNK systems (e.g., neogeo.zip) also keep BIOS inside the ROM folder itself
            if system_dir and system_dir.is_dir() and (system_dir / fname).is_file():
                return "ok"
        return "missing"

    def _get_or_build_index(
        self,
        rom_root: str,
        profile_id: Optional[str] = None,
        force_refresh: bool = False,
    ) -> _LibraryCacheEntry:
        root = Path(rom_root)
        if not root.exists():
            raise FileNotFoundError(f"ROM root does not exist: {rom_root}")

        inferred_id, _ = self.profile_manager.infer_profile_for_rom_root(root)
        profile = self._get_profile_or_default(profile_id or inferred_id)
        key = self._cache_key(rom_root, profile["id"])

        if not force_refresh and key in self._cache:
            return self._cache[key]

        t0 = time.perf_counter()
        rom_base = self.profile_manager.resolve_rom_base(root, profile)
        available_bios = self._index_bios_files(rom_base, profile)

        # Discover all existing top-level folders in rom_base once
        disk_dirs: dict[str, Path] = {}
        try:
            with os.scandir(rom_base) as it:
                for entry in it:
                    if entry.is_dir() and not entry.name.startswith("."):
                        disk_dirs[entry.name.lower()] = Path(entry.path)
        except OSError:
            pass

        ignored_folders = self.profile_manager.get_ignored_folders()
        claimed_folders: set[str] = set()
        summaries: list[SystemSummary] = []
        sys_defs_map: dict[str, dict[str, Any]] = {}
        games_by_system: dict[str, list[GameItem]] = {}
        search_index_by_system: dict[str, list[tuple[str, GameItem]]] = {}
        all_search_index: list[tuple[str, GameItem]] = []
        total_games = 0
        total_scraped = 0
        total_issues = 0

        catalog_systems = profile.get("systems", [])
        canonical_folders_lower = {s["folder"].lower() for s in catalog_systems}

        # Layer 1: Unified catalog + OS aliases
        for base_def in catalog_systems:
            sys_def = dict(base_def)
            folder_name = sys_def["folder"]
            detected_by = "catalog"

            if folder_name.lower() in disk_dirs:
                actual_dir = disk_dirs[folder_name.lower()]
                folder_name = actual_dir.name
                claimed_folders.add(folder_name.lower())
                exists = True
            else:
                # Try known aliases only if they aren't claimed as another system's canonical folder
                matched_alias = None
                for alias in sys_def.get("aliases", []):
                    al = alias.lower()
                    if al in disk_dirs and al not in claimed_folders and al not in canonical_folders_lower:
                        matched_alias = disk_dirs[al]
                        break
                if matched_alias is not None:
                    actual_dir = matched_alias
                    folder_name = matched_alias.name
                    claimed_folders.add(folder_name.lower())
                    detected_by = "alias"
                    exists = True
                else:
                    actual_dir = rom_base / folder_name
                    exists = actual_dir.is_dir()

            sys_def["folder"] = folder_name
            sys_id = sys_def["id"]
            sys_defs_map[sys_id] = sys_def

            games = self._scan_system_games(rom_base, profile, sys_def) if exists else []
            scraped = sum(1 for g in games if g.has_cover)
            issues = sum(len(g.issues) for g in games)
            total_games += len(games)
            total_scraped += scraped
            total_issues += issues

            games_by_system[sys_id] = games
            pairs = self._build_search_pairs(games)
            search_index_by_system[sys_id] = pairs
            all_search_index.extend(pairs)

            bios_files = list(sys_def.get("bios_files", []))
            bios_status = self._check_bios_status(bios_files, available_bios, actual_dir if exists else None)

            summaries.append(
                SystemSummary(
                    id=sys_id,
                    name=sys_def["name"],
                    folder=folder_name,
                    full_path=str(actual_dir),
                    exists=exists,
                    game_count=len(games),
                    scraped_count=scraped,
                    issues_count=issues,
                    extensions=sys_def.get("extensions", []),
                    libretro_system=sys_def.get("libretro_system", ""),
                    manufacturer=sys_def.get("manufacturer", "Outros"),
                    unidentified=False,
                    detected_by=detected_by,
                    icon_id=sys_id,
                    release_year=int(sys_def.get("release_year") or 0),
                    requires_bios=bool(bios_files),
                    bios_files=bios_files,
                    bios_status=bios_status,
                    supported_os=list(sys_def.get("supported_os", [])),
                )
            )

        # Layer 2 & 3: Extra / custom-named folders on disk (extension fingerprinting + unidentified, including empty folders)
        for lower_name, dir_path in sorted(disk_dirs.items()):
            if lower_name in claimed_folders or lower_name in ignored_folders:
                continue

            matched_sys, _has_files = self._fingerprint_folder_by_extensions(dir_path, catalog_systems)
            slug = re.sub(r"[^a-z0-9]+", "_", lower_name).strip("_") or "folder"
            dyn_id = f"custom_{slug}"
            if dyn_id in sys_defs_map:
                continue

            if matched_sys:
                bios_files = list(matched_sys.get("bios_files", []))
                dyn_def = {
                    "id": dyn_id,
                    "name": f"{dir_path.name} ({matched_sys['name']})",
                    "folder": dir_path.name,
                    "extensions": matched_sys.get("extensions", GENERIC_ROM_EXTS),
                    "libretro_system": matched_sys.get("libretro_system", ""),
                    "requires_cue_for_bin": matched_sys.get("requires_cue_for_bin", False),
                    "manufacturer": matched_sys.get("manufacturer", "Outros"),
                    "release_year": int(matched_sys.get("release_year") or 0),
                    "bios_files": bios_files,
                    "supported_os": list(matched_sys.get("supported_os", [])),
                }
                unidentified = False
                detected_by = "extension"
                icon_id = matched_sys["id"]
            else:
                bios_files = []
                dyn_def = {
                    "id": dyn_id,
                    "name": dir_path.name,
                    "folder": dir_path.name,
                    "extensions": GENERIC_ROM_EXTS,
                    "libretro_system": "",
                    "requires_cue_for_bin": False,
                    "manufacturer": "Não identificado",
                    "release_year": 0,
                    "bios_files": [],
                    "supported_os": [],
                }
                unidentified = True
                detected_by = "unidentified"
                icon_id = "default"

            games = self._scan_system_games(rom_base, profile, dyn_def)
            sys_defs_map[dyn_id] = dyn_def
            scraped = sum(1 for g in games if g.has_cover)
            issues = sum(len(g.issues) for g in games)
            total_games += len(games)
            total_scraped += scraped
            total_issues += issues

            games_by_system[dyn_id] = games
            pairs = self._build_search_pairs(games)
            search_index_by_system[dyn_id] = pairs
            all_search_index.extend(pairs)

            summaries.append(
                SystemSummary(
                    id=dyn_id,
                    name=dyn_def["name"],
                    folder=dir_path.name,
                    full_path=str(dir_path),
                    exists=True,
                    game_count=len(games),
                    scraped_count=scraped,
                    issues_count=issues,
                    extensions=dyn_def["extensions"],
                    libretro_system=dyn_def["libretro_system"],
                    manufacturer=dyn_def["manufacturer"],
                    unidentified=unidentified,
                    detected_by=detected_by,
                    icon_id=icon_id,
                    release_year=int(dyn_def.get("release_year") or 0),
                    requires_bios=bool(bios_files),
                    bios_files=bios_files,
                    bios_status=self._check_bios_status(bios_files, available_bios, dir_path),
                    supported_os=list(dyn_def.get("supported_os", [])),
                )
            )

        summaries.sort(key=lambda s: (-s.game_count, not s.exists, s.name.lower()))
        all_search_index.sort(key=lambda pair: pair[1].title.lower())
        duration_ms = int((time.perf_counter() - t0) * 1000)

        entry = _LibraryCacheEntry(
            rom_root=str(root),
            rom_base=str(rom_base),
            profile_id=profile["id"],
            profile_name=profile["name"],
            systems=summaries,
            sys_defs=sys_defs_map,
            games_by_system=games_by_system,
            search_index_by_system=search_index_by_system,
            all_search_index=all_search_index,
            total_games=total_games,
            total_scraped=total_scraped,
            total_issues=total_issues,
            scan_duration_ms=duration_ms,
            built_at=time.time(),
        )
        self._cache[key] = entry
        return entry

    def refresh_system_in_cache(
        self, rom_root: str, system_id: str, profile_id: Optional[str] = None
    ) -> None:
        """Incrementally refresh just one system in cache after import/delete/scrape."""
        root = Path(rom_root)
        inferred_id, _ = self.profile_manager.infer_profile_for_rom_root(root)
        profile = self._get_profile_or_default(profile_id or inferred_id)
        key = self._cache_key(rom_root, profile["id"])
        entry = self._cache.get(key)
        if not entry:
            return

        sys_def = entry.sys_defs.get(system_id) or next(
            (s for s in profile.get("systems", []) if s["id"] == system_id), None
        )
        if not sys_def:
            return

        rom_base = Path(entry.rom_base)
        sys_dir = rom_base / sys_def["folder"]
        exists = sys_dir.is_dir()
        games = self._scan_system_games(rom_base, profile, sys_def) if exists else []
        entry.games_by_system[system_id] = games
        entry.search_index_by_system[system_id] = self._build_search_pairs(games)

        scraped = sum(1 for g in games if g.has_cover)
        issues = sum(len(g.issues) for g in games)
        for idx, summary in enumerate(entry.systems):
            if summary.id == system_id:
                entry.systems[idx] = summary.model_copy(
                    update={
                        "exists": exists,
                        "game_count": len(games),
                        "scraped_count": scraped,
                        "issues_count": issues,
                    }
                )
                break

        entry.systems.sort(key=lambda s: (-s.game_count, not s.exists, s.name.lower()))
        entry.total_games = sum(s.game_count for s in entry.systems)
        entry.total_scraped = sum(s.scraped_count for s in entry.systems)
        entry.total_issues = sum(s.issues_count for s in entry.systems)

        merged: list[tuple[str, GameItem]] = []
        for pairs in entry.search_index_by_system.values():
            merged.extend(pairs)
        merged.sort(key=lambda pair: pair[1].title.lower())
        entry.all_search_index = merged

    def list_systems(
        self,
        rom_root: str,
        profile_id: Optional[str] = None,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        entry = self._get_or_build_index(rom_root, profile_id, force_refresh=force_refresh)
        return {
            "rom_root": entry.rom_root,
            "rom_base": entry.rom_base,
            "profile_id": entry.profile_id,
            "profile_name": entry.profile_name,
            "total_games": entry.total_games,
            "total_scraped": entry.total_scraped,
            "total_issues": entry.total_issues,
            "scan_duration_ms": entry.scan_duration_ms,
            "systems": [s.model_dump() for s in entry.systems],
        }

    def list_games(
        self, rom_root: str, system_id: str, profile_id: Optional[str] = None
    ) -> list[GameItem]:
        entry = self._get_or_build_index(rom_root, profile_id, force_refresh=False)
        if system_id == "all":
            return [pair[1] for pair in entry.all_search_index]
        if system_id not in entry.games_by_system:
            raise ValueError(f"Unknown system '{system_id}' in profile '{entry.profile_id}'")
        return entry.games_by_system[system_id]

    def query_games(
        self,
        rom_root: str,
        system_id: str = "all",
        profile_id: Optional[str] = None,
        search: str = "",
        only_missing_cover: bool = False,
        only_issues: bool = False,
        only_favorites: bool = False,
        only_hidden: bool = False,
        genre: str = "",
        subfolder: str = "",
        sort: str = "title",
        page: int = 1,
        page_size: int = 48,
    ) -> dict[str, Any]:
        entry = self._get_or_build_index(rom_root, profile_id, force_refresh=False)

        if system_id == "all":
            pool = entry.all_search_index
        else:
            if system_id not in entry.search_index_by_system:
                raise ValueError(f"Unknown system '{system_id}' in profile '{entry.profile_id}'")
            pool = entry.search_index_by_system[system_id]

        tokens = [t for t in _fold_search_text(search).split() if t]
        genre_fold = _fold_search_text(genre).strip()
        sub_fold = subfolder.strip().lower()

        genres_set: set[str] = set()
        subfolders_set: set[str] = set()
        for _hay, g in pool:
            if g.genre:
                genres_set.add(g.genre)
            if g.subfolder:
                subfolders_set.add(g.subfolder)

        has_filters = bool(
            tokens or only_missing_cover or only_issues or only_favorites or only_hidden or genre_fold or sub_fold
        )
        if not has_filters:
            matched_items = [pair[1] for pair in pool]
        else:
            matched_items = []
            for haystack, game in pool:
                if only_missing_cover and game.has_cover:
                    continue
                if only_issues and not game.issues:
                    continue
                if only_favorites and not game.favorite:
                    continue
                if only_hidden and not game.hidden:
                    continue
                if genre_fold and genre_fold not in _fold_search_text(game.genre):
                    continue
                if sub_fold and game.subfolder.lower() != sub_fold:
                    continue
                if tokens and not all(tok in haystack for tok in tokens):
                    continue
                matched_items.append(game)

        if sort == "title_desc":
            matched_items = sorted(matched_items, key=lambda g: g.title.lower(), reverse=True)
        elif sort == "size_desc":
            matched_items = sorted(matched_items, key=lambda g: (-g.size_bytes, g.title.lower()))
        elif sort == "size_asc":
            matched_items = sorted(matched_items, key=lambda g: (g.size_bytes, g.title.lower()))
        elif sort == "system":
            matched_items = sorted(matched_items, key=lambda g: (g.system_name.lower(), g.title.lower()))

        total_filtered = len(matched_items)
        safe_page_size = max(1, min(page_size, 120))
        total_pages = max(1, (total_filtered + safe_page_size - 1) // safe_page_size)
        safe_page = max(1, min(page, total_pages))
        start = (safe_page - 1) * safe_page_size
        page_slice = matched_items[start : start + safe_page_size]

        return {
            "system_id": system_id,
            "total_filtered": total_filtered,
            "page": safe_page,
            "page_size": safe_page_size,
            "total_pages": total_pages,
            "available_genres": sorted(genres_set)[:60],
            "available_subfolders": sorted(subfolders_set)[:60],
            "games": [g.model_dump() for g in page_slice],
        }

    def update_game_metadata(
        self,
        rom_root: str,
        system_id: str,
        filename: str,
        profile_id: Optional[str] = None,
        title: Optional[str] = None,
        description: Optional[str] = None,
        genre: Optional[str] = None,
        developer: Optional[str] = None,
        favorite: Optional[bool] = None,
        hidden: Optional[bool] = None,
    ) -> dict[str, Any]:
        profile, _sys_def, sys_dir = self.get_system_context(rom_root, system_id, profile_id)
        clean_rel = _normalize_es_relpath(filename)
        effective_title = (title or "").strip() or _pretty_title(Path(clean_rel).name)
        self.upsert_gamelist_entry(
            system_dir=sys_dir,
            rom_filename=clean_rel,
            title=effective_title,
            description=description,
            genre=genre,
            developer=developer,
            favorite=favorite,
            hidden=hidden,
            gamelist_filename=profile.get("gamelist_filename", "gamelist.xml"),
            overwrite_title=(title is not None and bool(title.strip())),
        )
        self.refresh_system_in_cache(rom_root, system_id, profile["id"])
        return {"system_id": system_id, "filename": clean_rel, "title": effective_title}

    def preview_bulk_rename(
        self,
        rom_root: str,
        system_id: str = "all",
        profile_id: Optional[str] = None,
        strip_numbers: bool = True,
        strip_tags: bool = False,
        fix_separators: bool = True,
        limit: int = 150,
    ) -> dict[str, Any]:
        """Suggest clean display names (for gamelist.xml) without touching any files on disk."""
        games = self.list_games(rom_root, system_id, profile_id)
        suggestions: list[dict[str, Any]] = []
        num_re = re.compile(r"^\s*\d{1,6}[\s._\-]+")
        tag_re = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]")

        for g in games:
            old_title = g.title
            proposed = old_title
            if strip_numbers:
                proposed = num_re.sub("", proposed)
            if strip_tags:
                proposed = tag_re.sub("", proposed)
            if fix_separators:
                proposed = proposed.replace("_", " ")
                proposed = re.sub(r"([A-Za-z0-9])-([A-Za-z0-9])", r"\1 - \2", proposed)
            proposed = re.sub(r"\s+", " ", proposed).strip(" -")
            if proposed and proposed != old_title:
                suggestions.append(
                    {
                        "system_id": g.system_id,
                        "system_name": g.system_name,
                        "filename": g.system_relative_path or g.filename,
                        "old_title": old_title,
                        "new_title": proposed,
                    }
                )
                if len(suggestions) >= limit:
                    break

        return {
            "system_id": system_id,
            "total_suggestions": len(suggestions),
            "suggestions": suggestions,
        }

    def get_system_context(
        self, rom_root: str, system_id: str, profile_id: Optional[str] = None
    ) -> tuple[dict[str, Any], dict[str, Any], Path]:
        root = Path(rom_root)
        inferred_id, _ = self.profile_manager.infer_profile_for_rom_root(root)
        profile = self._get_profile_or_default(profile_id or inferred_id)
        rom_base = self.profile_manager.resolve_rom_base(root, profile)
        key = self._cache_key(rom_root, profile["id"])
        cached_entry = self._cache.get(key)
        sys_def = (
            (cached_entry.sys_defs.get(system_id) if cached_entry else None)
            or next((s for s in profile.get("systems", []) if s["id"] == system_id), None)
        )
        if not sys_def:
            raise ValueError(f"Unknown system '{system_id}' in profile '{profile['id']}'")
        sys_dir = rom_base / sys_def["folder"]
        return profile, sys_def, sys_dir

    def create_console_folder(
        self,
        rom_root: str,
        system_id: str = "",
        custom_folder: str = "",
        profile_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Create a console ROM folder on the SD card so it becomes active on the R36S."""
        root = Path(rom_root)
        if not root.exists():
            raise FileNotFoundError(f"ROM root does not exist: {rom_root}")
        inferred_id, _ = self.profile_manager.infer_profile_for_rom_root(root)
        profile = self._get_profile_or_default(profile_id or inferred_id)
        rom_base = self.profile_manager.resolve_rom_base(root, profile).resolve()

        folder_name = ""
        display_name = ""
        if system_id:
            sys_def = next((s for s in profile.get("systems", []) if s["id"] == system_id), None)
            if not sys_def:
                raise ValueError(f"Console '{system_id}' não encontrado no catálogo.")
            folder_name = sys_def["folder"]
            display_name = sys_def["name"]
        elif custom_folder.strip():
            clean = re.sub(r"[^A-Za-z0-9._\-]", "", custom_folder.strip())
            if not clean or clean in {".", ".."}:
                raise ValueError("Nome de pasta inválido.")
            folder_name = clean
            display_name = clean
        else:
            raise ValueError("Informe um console ou nome de pasta.")

        target = (rom_base / folder_name).resolve()
        try:
            target.relative_to(rom_base)
        except ValueError:
            raise ValueError("Caminho de pasta inválido fora do cartão SD.")

        target.mkdir(parents=True, exist_ok=True)
        self.invalidate_cache()
        return {
            "system_id": system_id or f"custom_{folder_name.lower()}",
            "name": display_name,
            "folder": folder_name,
            "full_path": str(target),
        }

    def import_rom_bytes(
        self,
        rom_root: str,
        system_id: str,
        filename: str,
        content: bytes,
        profile_id: Optional[str] = None,
    ) -> dict[str, Any]:
        profile, sys_def, sys_dir = self.get_system_context(rom_root, system_id, profile_id)
        safe_name = Path(filename).name
        ext = Path(safe_name).suffix.lower()
        allowed_exts = {e.lower() for e in sys_def.get("extensions", [])}

        warnings: list[str] = []
        if allowed_exts and ext not in allowed_exts:
            warnings.append(
                f"A extensão '{ext}' não está na lista recomendada para {sys_def['name']} ({', '.join(sorted(allowed_exts))})."
            )
        if sys_def.get("requires_cue_for_bin") and ext == ".bin":
            warnings.append(
                "Você importou um arquivo .bin. Lembre-se de importar também o arquivo .cue correspondente ou converter para .chd."
            )

        fits, free_b, req_b = check_free_space(sys_dir, len(content), IMPORT_SPACE_MARGIN_BYTES)
        if not fits:
            raise OSError(
                f"Espaço insuficiente no cartão SD para importar '{safe_name}': "
                f"necessários {req_b / 1024**2:.1f} MB (com margem de 16 MB), disponíveis {free_b / 1024**2:.1f} MB."
            )

        sys_dir.mkdir(parents=True, exist_ok=True)
        dest = sys_dir / safe_name
        atomic_write_bytes(dest, content, do_fsync=True)

        self.upsert_gamelist_entry(
            system_dir=sys_dir,
            rom_filename=safe_name,
            title=_pretty_title(safe_name),
            gamelist_filename=profile.get("gamelist_filename", "gamelist.xml"),
        )
        self.refresh_system_in_cache(rom_root, system_id, profile["id"])

        return {
            "filename": safe_name,
            "destination": str(dest),
            "size_bytes": len(content),
            "system_id": system_id,
            "warnings": warnings,
        }

    def delete_rom(
        self,
        rom_root: str,
        system_id: str,
        filename: str,
        profile_id: Optional[str] = None,
        delete_cover: bool = True,
    ) -> dict[str, Any]:
        profile, sys_def, sys_dir = self.get_system_context(rom_root, system_id, profile_id)
        clean_rel = _normalize_es_relpath(filename)
        sys_resolved = sys_dir.resolve()
        target = (sys_resolved / clean_rel).resolve()
        try:
            target.relative_to(sys_resolved)
        except ValueError:
            raise ValueError("Caminho inválido fora da pasta do sistema.")

        if not target.exists():
            raise FileNotFoundError(f"ROM not found: {target}")

        target.unlink()
        self.remove_gamelist_entry(
            sys_dir, clean_rel, profile.get("gamelist_filename", "gamelist.xml")
        )

        removed_cover = False
        if delete_cover:
            media_dir = sys_dir / profile.get("media_folder", "images")
            suffix = profile.get("image_suffix", "-image")
            stem = target.stem
            for ext in (".png", ".jpg", ".jpeg", ".webp"):
                for name in (f"{stem}{suffix}{ext}", f"{stem}{ext}"):
                    img = media_dir / name
                    if img.is_file():
                        img.unlink()
                        removed_cover = True

        self.refresh_system_in_cache(rom_root, system_id, profile["id"])
        return {"deleted": clean_rel, "removed_cover": removed_cover}
