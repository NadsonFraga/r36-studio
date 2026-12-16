"""Zero-config boxart scraper powered by the official Libretro Thumbnails GitHub repositories."""

from __future__ import annotations

import difflib
import io
import json
import re
import time
import unicodedata
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

import httpx
from PIL import Image

from r36studio.models import ScrapeResult
from r36studio.paths import get_database_dir
from r36studio.services.rom_library import RomLibraryService

GITHUB_TREE_URL = "https://api.github.com/repos/libretro-thumbnails/{repo}/git/trees/master?recursive=1"
GITHUB_RAW_URL = "https://raw.githubusercontent.com/libretro-thumbnails/{repo}/master/{art_type}/{filename}"
INDEX_CACHE_TTL_SECONDS = 7 * 24 * 3600  # 7 days

# Secondary Libretro repos to check when a ROM lives in a related folder (e.g. GB games inside GBC)
FALLBACK_SYSTEMS: dict[str, list[str]] = {
    "Nintendo - Game Boy Color": ["Nintendo - Game Boy"],
    "Nintendo - Game Boy": ["Nintendo - Game Boy Color"],
    "FBNeo - Arcade Games": ["MAME"],
    "MAME": ["FBNeo - Arcade Games"],
}

REGION_PRIORITY = ("(USA)", "(USA, Europe)", "(World)", "(Europe)", "(En)", "(Japan)")
LEADING_NUMBER_PREFIX = re.compile(r"^\s*\d{1,6}[\s._\-]+")
TAG_PATTERN = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]")


def _system_to_github_repo(libretro_system: str) -> str:
    return libretro_system.strip().replace(" ", "_")


def _clean_rom_title(filename: str) -> str:
    """Clean factory/Chinese numbering prefixes and bracketed tags from ROM filenames."""
    stem = Path(filename).stem
    # Remove leading catalog numbers such as "001 Pokemon-Gold Version" or "11524   Game"
    cleaned = LEADING_NUMBER_PREFIX.sub("", stem)
    # Remove parenthesized/bracketed region & dump tags
    cleaned = TAG_PATTERN.sub("", cleaned)
    cleaned = cleaned.replace("_", " ").replace("-", " ")
    return re.sub(r"\s+", " ", cleaned).strip()


def _normalize_match_key(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text)
    ascii_only = "".join(ch for ch in norm if not unicodedata.combining(ch)).lower()
    # Strip tags and leading numbers
    ascii_only = TAG_PATTERN.sub("", ascii_only)
    ascii_only = LEADING_NUMBER_PREFIX.sub("", ascii_only)
    # Normalize punctuation to spaces
    ascii_only = re.sub(r"[^a-z0-9]+", " ", ascii_only)
    return re.sub(r"\s+", " ", ascii_only).strip()


def _pick_best_region(candidates: list[str]) -> str:
    for pref in REGION_PRIORITY:
        for name in candidates:
            if pref in name:
                return name
    return candidates[0]


class LibretroScraper:
    def __init__(
        self,
        rom_library: RomLibraryService,
        max_width: int = 512,
        index_cache_dir: Optional[Path] = None,
        portmaster_service: Optional[Any] = None,
    ) -> None:
        self.rom_library = rom_library
        self.max_width = max_width
        self.index_cache_dir = index_cache_dir or (get_database_dir() / "libretro_index")
        self.portmaster_service = portmaster_service
        self._index_memory: dict[tuple[str, str], list[str]] = {}

    def _find_portmaster_cover(
        self, filename: str, art_type: str = "Named_Boxarts"
    ) -> tuple[Optional[str], Optional[str]]:
        """Look up official PortMaster artwork for a game in the Ports system."""
        if not self.portmaster_service:
            return None, None
        try:
            self.portmaster_service.ensure_loaded(force_refresh=False)
            ports = getattr(self.portmaster_service, "_ports", [])
        except Exception:
            return None, None

        lower_file = Path(filename).name.lower()
        target_key = _normalize_match_key(Path(filename).stem)
        best = None

        # 1. Exact .sh item match
        for p in ports:
            if any(Path(item).name.lower() == lower_file for item in (p.items or [])):
                best = p
                break

        # 2. Normalized slug / title exact match
        if not best and target_key:
            for p in ports:
                if _normalize_match_key(p.slug) == target_key or _normalize_match_key(p.title) == target_key:
                    best = p
                    break

        # 3. Fuzzy title match
        if not best and target_key:
            by_key = {_normalize_match_key(p.title): p for p in ports if _normalize_match_key(p.title)}
            close = difflib.get_close_matches(target_key, list(by_key.keys()), n=1, cutoff=0.72)
            if close:
                best = by_key[close[0]]

        if not best:
            return None, None

        url = (best.screenshot_url or best.cover_url) if art_type == "Named_Snaps" else (best.cover_url or best.screenshot_url)
        return (best.title, url) if url else (None, None)

    def _get_repo_index(
        self, client: httpx.Client, libretro_system: str, art_type: str
    ) -> list[str]:
        """Fetch and locally cache the full list of available PNG filenames for a system."""
        repo = _system_to_github_repo(libretro_system)
        mem_key = (repo, art_type)
        if mem_key in self._index_memory:
            return self._index_memory[mem_key]

        self.index_cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file = self.index_cache_dir / f"{repo}__{art_type}.json"
        if cache_file.is_file() and (time.time() - cache_file.stat().st_mtime) < INDEX_CACHE_TTL_SECONDS:
            try:
                names = json.loads(cache_file.read_text(encoding="utf-8"))
                if isinstance(names, list):
                    self._index_memory[mem_key] = names
                    return names
            except Exception:
                pass

        tree_url = GITHUB_TREE_URL.format(repo=quote(repo))
        prefix = f"{art_type}/"
        try:
            resp = client.get(tree_url, timeout=20.0)
            if resp.status_code == 200:
                tree = resp.json().get("tree", [])
                names = [
                    item["path"][len(prefix) :]
                    for item in tree
                    if item.get("path", "").startswith(prefix)
                    and item.get("path", "").lower().endswith(".png")
                ]
                cache_file.write_text(json.dumps(names), encoding="utf-8")
                self._index_memory[mem_key] = names
                return names
        except Exception:
            pass

        # Stale cache fallback if offline or rate-limited
        if cache_file.is_file():
            try:
                names = json.loads(cache_file.read_text(encoding="utf-8"))
                if isinstance(names, list):
                    self._index_memory[mem_key] = names
                    return names
            except Exception:
                pass

        return []

    def _match_in_index(self, rom_name: str, index_files: list[str]) -> Optional[str]:
        if not index_files:
            return None

        target_key = _normalize_match_key(Path(rom_name).stem)
        if not target_key:
            return None

        key_to_files: dict[str, list[str]] = {}
        for fname in index_files:
            k = _normalize_match_key(Path(fname).stem)
            if k:
                key_to_files.setdefault(k, []).append(fname)

        # 1. Exact normalized title match (e.g. "001 Pokemon-Gold Version" -> "Pokemon - Gold Version (USA, Europe)...")
        if target_key in key_to_files:
            return _pick_best_region(key_to_files[target_key])

        # 2. Token-prefix / subtitle match (e.g. "pokemon yellow version" -> "pokemon yellow version special pikachu edition")
        target_tokens = target_key.split()
        if len(target_tokens) >= 2:
            token_matches: list[tuple[int, str]] = []
            for k, files in key_to_files.items():
                k_tokens = k.split()
                if all(tok in k_tokens for tok in target_tokens):
                    extra_tokens = abs(len(k_tokens) - len(target_tokens))
                    token_matches.append((extra_tokens, _pick_best_region(files)))
            if token_matches:
                token_matches.sort(key=lambda pair: pair[0])
                return token_matches[0][1]

        # 3. Fuzzy similarity match
        close = difflib.get_close_matches(target_key, list(key_to_files.keys()), n=1, cutoff=0.72)
        if close:
            return _pick_best_region(key_to_files[close[0]])

        return None

    def _save_resized_png(self, raw_bytes: bytes, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(io.BytesIO(raw_bytes)) as img:
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA")
            if img.width > self.max_width:
                ratio = self.max_width / float(img.width)
                new_height = max(1, int(img.height * ratio))
                img = img.resize((self.max_width, new_height), Image.Resampling.LANCZOS)
            img.save(destination, format="PNG", optimize=True)

    def find_match_preview(
        self, libretro_system: str, filename: str, art_type: str = "Named_Boxarts"
    ) -> tuple[Optional[str], Optional[str], Optional[str]]:
        """Return (matched_repo, matched_png_filename, download_url) without writing anything to disk."""
        systems_to_try = [libretro_system, *FALLBACK_SYSTEMS.get(libretro_system, [])]
        with httpx.Client(follow_redirects=True, headers={"User-Agent": "R36Studio/0.2.0"}) as client:
            for sys_repo_name in systems_to_try:
                index_files = self._get_repo_index(client, sys_repo_name, art_type)
                matched = self._match_in_index(filename, index_files)
                if matched:
                    repo = _system_to_github_repo(sys_repo_name)
                    url = GITHUB_RAW_URL.format(
                        repo=quote(repo),
                        art_type=quote(art_type),
                        filename=quote(matched),
                    )
                    return sys_repo_name, matched, url
        return None, None, None

    def save_cover_from_url(
        self,
        rom_root: str,
        system_id: str,
        filename: str,
        source_url: str,
        matched_name: str = "",
        profile_id: Optional[str] = None,
    ) -> ScrapeResult:
        """Download a previously previewed cover URL, save to SD, and update gamelist.xml."""
        profile, sys_def, sys_dir = self.rom_library.get_system_context(
            rom_root, system_id, profile_id
        )
        clean_rel = filename.strip().replace("\\", "/").lstrip("./")
        stem = Path(clean_rel).stem

        media_folder = profile.get("media_folder", "images")
        if not (sys_dir / media_folder).is_dir() and (sys_dir / "downloaded_images").is_dir():
            media_folder = "downloaded_images"

        image_suffix = profile.get("image_suffix", "-image")
        out_name = f"{stem}{image_suffix}.png"
        out_path = sys_dir / media_folder / out_name
        rel_inside_sys = f"{media_folder}/{out_name}"
        rel_from_root = f"{sys_def['folder']}/{rel_inside_sys}"

        try:
            with httpx.Client(follow_redirects=True, headers={"User-Agent": "R36Studio/0.2.0"}) as client:
                resp = client.get(source_url, timeout=15.0)
                resp.raise_for_status()
                self._save_resized_png(resp.content, out_path)

            self.rom_library.upsert_gamelist_entry(
                system_dir=sys_dir,
                rom_filename=clean_rel,
                title=stem.replace("_", " ").strip(),
                image_rel_path=rel_inside_sys,
                gamelist_filename=profile.get("gamelist_filename", "gamelist.xml"),
                overwrite_title=False,
            )
            self.rom_library.refresh_system_in_cache(rom_root, system_id, profile["id"])
            return ScrapeResult(
                game_filename=clean_rel,
                system_id=system_id,
                success=True,
                matched_name=matched_name or stem,
                cover_relative_path=rel_from_root,
                source_url=source_url,
                message="Capa salva e vinculada ao gamelist.xml.",
            )
        except Exception as exc:
            return ScrapeResult(
                game_filename=clean_rel,
                system_id=system_id,
                success=False,
                message=f"Falha ao baixar a capa selecionada: {exc}",
            )

    def preview_game_cover(
        self,
        rom_root: str,
        system_id: str,
        filename: str,
        profile_id: Optional[str] = None,
        art_type: str = "Named_Boxarts",
    ) -> ScrapeResult:
        """Find matching boxart without writing anything to the SD card."""
        profile, sys_def, sys_dir = self.rom_library.get_system_context(
            rom_root, system_id, profile_id
        )
        libretro_system = sys_def.get("libretro_system", "").strip()
        clean_rel = filename.strip().replace("\\", "/").lstrip("./")
        base_name = Path(clean_rel).name
        stem = Path(clean_rel).stem

        if not libretro_system:
            if system_id == "ports" and self.portmaster_service:
                pm_title, pm_url = self._find_portmaster_cover(base_name, art_type=art_type)
                if pm_title and pm_url:
                    media_folder = profile.get("media_folder", "images")
                    if not (sys_dir / media_folder).is_dir() and (sys_dir / "downloaded_images").is_dir():
                        media_folder = "downloaded_images"
                    image_suffix = profile.get("image_suffix", "-image")
                    rel_from_root = f"{sys_def['folder']}/{media_folder}/{stem}{image_suffix}.png"
                    return ScrapeResult(
                        game_filename=clean_rel,
                        system_id=system_id,
                        success=True,
                        matched_name=pm_title,
                        cover_relative_path=rel_from_root,
                        source_url=pm_url,
                        message="Capa encontrada no PortMaster — adicionada à fila.",
                    )
                return ScrapeResult(
                    game_filename=clean_rel,
                    system_id=system_id,
                    success=False,
                    message="Nenhuma capa correspondente encontrada no catálogo PortMaster.",
                )
            return ScrapeResult(
                game_filename=clean_rel,
                system_id=system_id,
                success=False,
                message=f"Nenhum mapeamento Libretro configurado para '{sys_def['name']}'.",
            )

        matched_sys, matched_png, url = self.find_match_preview(
            libretro_system=libretro_system,
            filename=base_name,
            art_type=art_type,
        )
        if not matched_png or not url:
            return ScrapeResult(
                game_filename=clean_rel,
                system_id=system_id,
                success=False,
                message="Nenhuma capa compatível encontrada no repositório oficial Libretro Thumbnails.",
            )

        media_folder = profile.get("media_folder", "images")
        if not (sys_dir / media_folder).is_dir() and (sys_dir / "downloaded_images").is_dir():
            media_folder = "downloaded_images"
        image_suffix = profile.get("image_suffix", "-image")
        rel_from_root = f"{sys_def['folder']}/{media_folder}/{stem}{image_suffix}.png"

        return ScrapeResult(
            game_filename=clean_rel,
            system_id=system_id,
            success=True,
            matched_name=Path(matched_png).stem,
            cover_relative_path=rel_from_root,
            source_url=url,
            message=f"Capa encontrada ({matched_sys}) — adicionada à fila de alterações (não gravada ainda).",
        )

    def scrape_game(
        self,
        rom_root: str,
        system_id: str,
        filename: str,
        profile_id: Optional[str] = None,
        art_type: str = "Named_Boxarts",
    ) -> ScrapeResult:
        profile, sys_def, sys_dir = self.rom_library.get_system_context(
            rom_root, system_id, profile_id
        )
        libretro_system = sys_def.get("libretro_system", "").strip()
        if not libretro_system:
            return ScrapeResult(
                game_filename=filename,
                system_id=system_id,
                success=False,
                message=f"Nenhum mapeamento Libretro configurado para '{sys_def['name']}'.",
            )

        clean_rel = filename.strip().replace("\\", "/").lstrip("./")
        base_name = Path(clean_rel).name
        stem = Path(clean_rel).stem

        # Prefer the system's existing media folder if downloaded_images already exists, else profile default
        media_folder = profile.get("media_folder", "images")
        if not (sys_dir / media_folder).is_dir() and (sys_dir / "downloaded_images").is_dir():
            media_folder = "downloaded_images"

        image_suffix = profile.get("image_suffix", "-image")
        out_name = f"{stem}{image_suffix}.png"
        out_path = sys_dir / media_folder / out_name
        rel_inside_sys = f"{media_folder}/{out_name}"
        rel_from_root = f"{sys_def['folder']}/{rel_inside_sys}"

        matched_sys, matched_png, url = self.find_match_preview(
            libretro_system=libretro_system,
            filename=base_name,
            art_type=art_type,
        )
        if not matched_png or not url:
            return ScrapeResult(
                game_filename=clean_rel,
                system_id=system_id,
                success=False,
                message="Nenhuma capa compatível encontrada no repositório oficial Libretro Thumbnails.",
            )

        try:
            with httpx.Client(follow_redirects=True, headers={"User-Agent": "R36Studio/0.2.0"}) as client:
                resp = client.get(url, timeout=15.0)
                resp.raise_for_status()
                self._save_resized_png(resp.content, out_path)

            self.rom_library.upsert_gamelist_entry(
                system_dir=sys_dir,
                rom_filename=clean_rel,
                title=stem.replace("_", " ").strip(),
                image_rel_path=rel_inside_sys,
                gamelist_filename=profile.get("gamelist_filename", "gamelist.xml"),
                overwrite_title=False,
            )
            self.rom_library.refresh_system_in_cache(rom_root, system_id, profile["id"])
            return ScrapeResult(
                game_filename=clean_rel,
                system_id=system_id,
                success=True,
                matched_name=Path(matched_png).stem,
                cover_relative_path=rel_from_root,
                source_url=url,
                message=f"Capa baixada ({matched_sys}) e vinculada ao gamelist.xml.",
            )
        except Exception as exc:
            return ScrapeResult(
                game_filename=clean_rel,
                system_id=system_id,
                success=False,
                message=f"Falha ao baixar a capa encontrada: {exc}",
            )
