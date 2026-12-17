"""PortMaster catalog sync, local caching, 1-click installer, and PC data uploader."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, BinaryIO, Optional
from urllib.parse import quote

import httpx

from r36studio.models import PortMasterItem
from r36studio.paths import get_database_dir
from r36studio.services.profile_manager import ProfileManager
from r36studio.services.rom_library import RomLibraryService

PORTS_CATALOG_URL = (
    "https://raw.githubusercontent.com/PortsMaster/PortMaster-Info/main/ports.json"
)
IMAGE_REPO_BASES = {
    "main": "https://raw.githubusercontent.com/PortsMaster/PortMaster-New/main/ports",
    "multiverse": "https://raw.githubusercontent.com/PortsMaster-MV/PortMaster-MV-New/main/ports",
}
CACHE_TTL_SECONDS = 6 * 3600  # 6 hours
MIN_FREE_MARGIN_BYTES = 16 * 1024 * 1024  # 16 MB safety margin on SD card

_PC_SOURCE_PREFIXES = (
    "steam/",
    "steamapps/",
    "program files",
    "c:",
    "d:",
    "e:",
    "appdata/",
    "users/",
    "gog",
    "epic",
    "itch",
    "~/.local",
    "~/",
    "http://",
    "https://",
)


PORTMASTER_UPDATER_SCRIPT = """#!/bin/bash
# R36Studio Offline PortMaster Updater (zero /tmp usage - safe even on tight ext4 partitions)

PORTS_DIR="$(cd "$(dirname "$0")" && pwd)"
ZIP_FILE="$PORTS_DIR/PortMaster.zip"
LOG_FILE="$PORTS_DIR/pm_update_log.txt"

exec > >(tee "$LOG_FILE") 2>&1

CUR_TTY=/dev/tty0
sudo chmod 666 "$CUR_TTY" 2>/dev/null || true
show_msg() {
  echo "$1"
  printf "%s\n" "$1" > "$CUR_TTY" 2>/dev/null || true
}

printf "\033c" > "$CUR_TTY" 2>/dev/null || true
show_msg "=== R36Studio: Atualizador Offline do PortMaster ==="
show_msg "Aguarde 1 a 2 minutos (nao desligue o console)..."
date
echo "Ports dir: $PORTS_DIR"
df -h /

if [ ! -f "$ZIP_FILE" ]; then
  echo "ERRO: $ZIP_FILE nao encontrado."
  sleep 3
  exit 1
fi

ESUDO=""
if sudo -n true 2>/dev/null || sudo echo "" >/dev/null 2>&1; then
  ESUDO="sudo"
fi

if [ -d "/opt/system/Tools" ]; then
  TOOLS_DIR="/opt/system/Tools"
elif [ -d "/opt/tools" ]; then
  TOOLS_DIR="/opt/tools"
else
  TOOLS_DIR="$PORTS_DIR"
fi

echo "Destino: $TOOLS_DIR"
TMP_LIBS="$PORTS_DIR/.pm_tmp_libs"
mkdir -p "$TMP_LIBS"

if [ -d "$TOOLS_DIR/PortMaster/libs" ]; then
  echo "Preservando runtimes (.squashfs)..."
  $ESUDO mv "$TOOLS_DIR/PortMaster/libs/"*.squashfs "$TMP_LIBS/" 2>/dev/null || true
fi

echo "Removendo PortMaster antigo de $TOOLS_DIR..."
$ESUDO rm -rf "$TOOLS_DIR/PortMaster" "$TOOLS_DIR/PortMaster.sh"

echo "Extraindo PortMaster.zip..."
cd "$TOOLS_DIR" || exit 1
$ESUDO unzip -o "$ZIP_FILE" -d "$TOOLS_DIR"
UNZIP_RC=$?
if [ "$UNZIP_RC" -ne 0 ]; then
  echo "ERRO ao descompactar PortMaster.zip (exit=$UNZIP_RC)."
  sleep 4
  exit "$UNZIP_RC"
fi

if [ -f "$TOOLS_DIR/PortMaster/PortMaster.sh" ]; then
  $ESUDO mv -f "$TOOLS_DIR/PortMaster/PortMaster.sh" "$TOOLS_DIR/PortMaster.sh"
fi

$ESUDO mkdir -p "$TOOLS_DIR/PortMaster/libs"
$ESUDO mv "$TMP_LIBS/"*.squashfs "$TOOLS_DIR/PortMaster/libs/" 2>/dev/null || true
rm -rf "$TMP_LIBS"

# Universal PortMaster 2025/2026 ARG_MAX (E2BIG) guard across ALL RK3326 handhelds (Original R36S, R36H, K36, SoySauce, G80C)
# Prevents 472 KB gamecontrollerdb.txt from overflowing Linux 128 KB env limit while preserving the active device's gamepad(s).
CTRL_FILE="$TOOLS_DIR/PortMaster/control.txt"
GCDB_FILE="$TOOLS_DIR/PortMaster/gamecontrollerdb.txt"
PLAY_LINE="19000f6a706c61795f6a6f7973746900,play_joystick,a:b0,b:b1,x:b2,y:b3,back:b8,guide:b10,start:b9,leftstick:b11,rightstick:b12,leftshoulder:b4,rightshoulder:b5,dpup:b14,dpdown:b15,dpleft:b16,dpright:b17,leftx:a0,lefty:a1,rightx:a2,righty:a3,lefttrigger:b6,righttrigger:b7,crc:6a0f,platform:Linux"
if [ -f "$GCDB_FILE" ] && ! grep -q "19000f6a706c61795f6a6f7973746900" "$GCDB_FILE" 2>/dev/null; then
  printf "\n%s\n" "$PLAY_LINE" | $ESUDO tee -a "$GCDB_FILE" >/dev/null
fi
if [ -f "$CTRL_FILE" ] && ! grep -q "R36STUDIO_ARGMAX_GUARD_V2" "$CTRL_FILE" 2>/dev/null; then
  $ESUDO python3 - "$CTRL_FILE" << 'PYEOF' 2>/dev/null || true
import sys
p = sys.argv[1]
txt = open(p, "r", encoding="utf-8", errors="ignore").read()
old = 'sdl_controllerconfig="$(< "${SDL_GAMECONTROLLERCONFIG_FILE}")"'
new = '''# R36STUDIO_ARGMAX_GUARD_V2: universal ARG_MAX protection for all RK3326 gamepads (Original & Clones)
  if [ "$(wc -c < "${SDL_GAMECONTROLLERCONFIG_FILE}" 2>/dev/null || echo 0)" -gt 65536 ]; then
    _r36_pad_pat="$(for _js in /sys/class/input/js*/device/name; do [ -r "$_js" ] && cat "$_js"; done 2>/dev/null | tr '\n' '|' | sed 's/|$//')"
    if [ -n "$_r36_pad_pat" ]; then
      sdl_controllerconfig="$(grep -iE "$_r36_pad_pat" "${SDL_GAMECONTROLLERCONFIG_FILE}" 2>/dev/null | head -n 8)"
    fi
    if [ -z "$sdl_controllerconfig" ]; then
      sdl_controllerconfig="$(grep -iE 'OpenSimHardware|GO-Super|retrogame_joypad|play_joystick|odroidgo|r36s|rg351|rk3326' "${SDL_GAMECONTROLLERCONFIG_FILE}" 2>/dev/null | head -n 16)"
    fi
  else
    sdl_controllerconfig="$(< "${SDL_GAMECONTROLLERCONFIG_FILE}")"
  fi'''
if old in txt:
    open(p, "w", encoding="utf-8", newline="\n").write(txt.replace(old, new, 1))
PYEOF
fi

$ESUDO chmod -R +x "$TOOLS_DIR/PortMaster" "$TOOLS_DIR/PortMaster.sh" 2>/dev/null || true

show_msg "Versao instalada: $(cat "$TOOLS_DIR/PortMaster/version" 2>/dev/null || echo ok)"
df -h /

# Remove installer artifacts so Ports menu stays clean
rm -f "$ZIP_FILE" "$PORTS_DIR/Install.PortMaster.sh" "$PORTS_DIR/Install.Full.PortMaster.sh" "$0"
show_msg "Concluido com sucesso! Reiniciando EmulationStation..."
sleep 2

if [ -e "/usr/share/plymouth/themes/text.plymouth" ]; then
  $ESUDO systemctl restart emulationstation
else
  $ESUDO systemctl restart emustation 2>/dev/null || true
fi
"""

RUNTIME_RELEASE_BASE = (
    "https://github.com/PortsMaster/PortMaster-Runtime/releases/download/runtimes"
)

PORTMASTER_RUNTIME_INSTALLER_SCRIPT = """#!/bin/bash
# R36Studio Offline PortMaster Runtime Installer (.squashfs)

PORTS_DIR="$(cd "$(dirname "$0")" && pwd)"
RT_DIR="$PORTS_DIR/.pm_runtimes"
LOG_FILE="$PORTS_DIR/pm_runtimes_log.txt"
exec > >(tee "$LOG_FILE") 2>&1

CUR_TTY=/dev/tty0
sudo chmod 666 "$CUR_TTY" 2>/dev/null || true
show_msg() {
  echo "$1"
  printf "%s\n" "$1" > "$CUR_TTY" 2>/dev/null || true
}

printf "\033c" > "$CUR_TTY" 2>/dev/null || true
show_msg "=== R36Studio: Instalando Runtimes PortMaster ==="

ESUDO=""
if sudo -n true 2>/dev/null || sudo echo "" >/dev/null 2>&1; then
  ESUDO="sudo"
fi

if [ -d "/opt/system/Tools/PortMaster" ]; then
  LIBS_DIR="/opt/system/Tools/PortMaster/libs"
elif [ -d "/opt/tools/PortMaster" ]; then
  LIBS_DIR="/opt/tools/PortMaster/libs"
else
  LIBS_DIR="$PORTS_DIR/PortMaster/libs"
fi

$ESUDO mkdir -p "$LIBS_DIR"
COUNT=0
for f in "$RT_DIR"/*.squashfs; do
  [ -f "$f" ] || continue
  fname="$(basename "$f")"
  show_msg "Instalando $fname..."
  $ESUDO mv -f "$f" "$LIBS_DIR/$fname"
  COUNT=$((COUNT + 1))
done

rmdir "$RT_DIR" 2>/dev/null || true
rm -f "$0"
show_msg "Concluido! $COUNT runtime(s) instalado(s) em $LIBS_DIR."
sleep 2
"""


def _format_mb(num_bytes: int) -> str:
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def _guess_data_subpath(slug: str, items: list[str], instructions: str) -> str:
    """Infer the target subfolder inside ports/ where retail PC game assets belong."""
    item_dirs: list[str] = []
    for item in items:
        clean = item.strip().strip("/\\")
        if clean and not clean.lower().endswith(".sh"):
            item_dirs.append(clean)
    item_roots_lower = {d.split("/")[0].lower() for d in item_dirs}
    item_roots_lower.add(slug.lower())

    explicit_ports_hit: Optional[str] = None
    item_root_hit: Optional[str] = None

    # 1. Backticked paths in instructions (highest precision when matching ports/ or item dir)
    for match in re.findall(r"`([^`]+)`", instructions or ""):
        cleaned = match.strip().replace("\\", "/").lstrip("./")
        low = cleaned.lower()
        if not cleaned or "/" not in cleaned or cleaned.startswith("/"):
            continue
        if any(low.startswith(pref) for pref in _PC_SOURCE_PREFIXES):
            continue
        if low.startswith("ports/"):
            sub = cleaned[6:].strip("/")
            if sub:
                explicit_ports_hit = sub
                break
        first_seg = cleaned.split("/", 1)[0].lower()
        if first_seg in item_roots_lower and not item_root_hit:
            item_root_hit = cleaned.rstrip("/")

    # 2. Plain-text "ports/<folder>/<subpath>" mentions (e.g. Quake 2: "to the ports/quake2/baseq2 folder")
    if not explicit_ports_hit and instructions:
        for match in re.findall(r"(?<![A-Za-z0-9_])ports/([A-Za-z0-9._\-]+(?:/[A-Za-z0-9._\-]+)+)", instructions, flags=re.IGNORECASE):
            cleaned = match.strip().strip("/.,;:)")
            if cleaned:
                explicit_ports_hit = cleaned
                break

    if explicit_ports_hit:
        return explicit_ports_hit
    if item_root_hit:
        return item_root_hit
    if item_dirs:
        return item_dirs[0]
    return slug


def _build_image_url(repo: str, slug: str, filename: Optional[str]) -> Optional[str]:
    if not filename:
        return None
    base = IMAGE_REPO_BASES.get(repo, IMAGE_REPO_BASES["main"])
    return f"{base}/{quote(slug)}/{quote(filename)}"


def _is_r36s_compatible(attr: dict[str, Any]) -> bool:
    avail = attr.get("avail") or []
    if avail:
        return any(str(entry).lower().startswith("r36s:") for entry in avail)
    arch = [str(a).lower() for a in (attr.get("arch") or [])]
    if not arch:
        return True
    return "aarch64" in arch or "armhf" in arch


def _parse_port_entry(zip_name: str, raw: dict[str, Any]) -> PortMasterItem:
    slug = Path(zip_name).stem
    attr = raw.get("attr") or {}
    source = raw.get("source") or {}
    rating_obj = raw.get("rating") or {}
    images = attr.get("image") or {}
    repo = str(source.get("repo") or "main")

    covers = images.get("covers") or []
    cover_file = covers[0] if isinstance(covers, list) and covers else images.get("cover")
    screenshot_file = images.get("screenshot")

    items = [str(i) for i in (raw.get("items") or []) if i]
    instructions = str(attr.get("inst") or "").strip()

    raw_runtimes = attr.get("runtime") or []
    if isinstance(raw_runtimes, str):
        runtimes = [raw_runtimes] if raw_runtimes else []
    else:
        runtimes = [str(r) for r in raw_runtimes if r]

    return PortMasterItem(
        slug=slug,
        zip_name=zip_name,
        title=str(attr.get("title") or slug),
        description=str(attr.get("desc") or "").strip(),
        instructions=instructions,
        genres=[str(g).lower() for g in (attr.get("genres") or []) if g],
        porters=[str(p) for p in (attr.get("porter") or []) if p],
        rtr=bool(attr.get("rtr", False)),
        r36s_compatible=_is_r36s_compatible(attr),
        runtimes=runtimes,
        min_glibc=str(attr.get("min_glibc") or "").strip(),
        items=items,
        data_target_subpath=_guess_data_subpath(slug, items, instructions),
        download_url=str(source.get("url") or ""),
        md5=str(source.get("md5") or "").lower(),
        size_bytes=int(source.get("size") or 0),
        date_added=str(source.get("date_added") or ""),
        date_updated=str(source.get("date_updated") or ""),
        rating=float(rating_obj.get("average_rating") or 0.0),
        total_ratings=int(rating_obj.get("total_ratings") or 0),
        cover_url=_build_image_url(repo, slug, cover_file),
        screenshot_url=_build_image_url(repo, slug, screenshot_file),
    )


class PortMasterService:
    def __init__(
        self,
        profile_manager: ProfileManager,
        rom_library: RomLibraryService,
        cache_path: Optional[Path] = None,
    ) -> None:
        self.profile_manager = profile_manager
        self.rom_library = rom_library
        self.cache_path = cache_path or (get_database_dir() / "portmaster_cache.json")
        self._ports: list[PortMasterItem] = []
        self._by_slug: dict[str, PortMasterItem] = {}
        self._loaded_at: float = 0.0
        self._jobs: dict[str, dict[str, Any]] = {}
        self._jobs_lock = threading.Lock()

    def _load_raw_catalog(self, force_refresh: bool = False) -> dict[str, Any]:
        cache_valid = (
            not force_refresh
            and self.cache_path.exists()
            and (time.time() - self.cache_path.stat().st_mtime) < CACHE_TTL_SECONDS
        )
        if cache_valid:
            try:
                with self.cache_path.open("r", encoding="utf-8") as fh:
                    return json.load(fh)
            except Exception:
                pass

        try:
            with httpx.Client(
                follow_redirects=True, headers={"User-Agent": "R36Studio/0.2.0"}
            ) as client:
                resp = client.get(PORTS_CATALOG_URL, timeout=25.0)
                resp.raise_for_status()
                data = resp.json()
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            with self.cache_path.open("w", encoding="utf-8") as fh:
                json.dump(data, fh)
            return data
        except Exception as exc:
            if self.cache_path.exists():
                with self.cache_path.open("r", encoding="utf-8") as fh:
                    return json.load(fh)
            raise RuntimeError(f"Falha ao baixar o catálogo do PortMaster: {exc}") from exc

    def ensure_loaded(self, force_refresh: bool = False) -> None:
        if self._ports and not force_refresh and (time.time() - self._loaded_at) < CACHE_TTL_SECONDS:
            return
        raw = self._load_raw_catalog(force_refresh=force_refresh)
        ports_dict = raw.get("ports", raw) if isinstance(raw, dict) else {}
        parsed: list[PortMasterItem] = []
        by_slug: dict[str, PortMasterItem] = {}
        for zip_name, entry in ports_dict.items():
            if not isinstance(entry, dict):
                continue
            item = _parse_port_entry(zip_name, entry)
            parsed.append(item)
            by_slug[item.slug.lower()] = item
        self._ports = parsed
        self._by_slug = by_slug
        self._loaded_at = time.time()

    def _resolve_ports_dir(self, rom_root: Optional[str], profile_id: Optional[str]) -> Optional[Path]:
        if not rom_root:
            return None
        root = Path(rom_root)
        if not root.exists():
            return None
        inferred_id, _ = self.profile_manager.infer_profile_for_rom_root(root)
        profile = (
            self.profile_manager.get_profile(profile_id or inferred_id)
            or self.profile_manager.get_profile("arkos")
            or self.profile_manager.list_profiles()[0]
        )
        rom_base = self.profile_manager.resolve_rom_base(root, profile)
        ports_folder = profile.get("ports_folder", "ports")
        return rom_base / ports_folder

    @staticmethod
    def _folder_has_user_data(target_dir: Path, is_dedicated_subpath: bool) -> bool:
        """Return True if target_dir contains real game data files (ignoring empty/readme boilerplate)."""
        if not target_dir.is_dir():
            return False
        boilerplate_exts = {".txt", ".md", ".sh", ".json", ".xml", ".gptk", ".png", ".jpg", ".jpeg", ".webp"}
        boilerplate_names = {".gitkeep", "readme", "license", "copying", "log.txt"}
        try:
            for root, _dirs, files in os.walk(target_dir):
                # Keep check shallow (depth <= 2) for speed on slow SD cards
                rel = Path(root).relative_to(target_dir)
                if len(rel.parts) > 2:
                    continue
                for fname in files:
                    low = fname.lower()
                    if low.startswith(".") or low in boilerplate_names or low.startswith("readme"):
                        continue
                    ext = Path(low).suffix
                    if is_dedicated_subpath:
                        if ext in {".txt", ".md"} and low in {"readme.txt", "readme.md", "place_files_here.txt"}:
                            continue
                        return True
                    else:
                        if ext not in boilerplate_exts:
                            return True
        except OSError:
            return False
        return False

    @staticmethod
    def _detect_log_issue(port: PortMasterItem, ports_dir: Optional[Path]) -> Optional[str]:
        """Inspect ports/<dir>/log.txt (fast tail read) for known fatal PortMaster errors."""
        if not ports_dir or not ports_dir.is_dir():
            return None
        dir_candidates = [
            e.strip().rstrip("/") for e in port.items if e.strip() and not e.strip().lower().endswith(".sh")
        ]
        if port.slug not in dir_candidates:
            dir_candidates.append(port.slug)
        for dname in dir_candidates:
            logf = ports_dir / dname / "log.txt"
            if not logf.is_file():
                continue
            try:
                size = logf.stat().st_size
                if size == 0:
                    continue
                with logf.open("rb") as fh:
                    if size > 6144:
                        fh.seek(size - 6144)
                    text = fh.read().decode("utf-8", errors="ignore").lower()
            except OSError:
                continue
            if "pm_platform_helper: command not found" in text or "pm_finish: command not found" in text:
                return "PortMaster desatualizado no R36S (pm_platform_helper / pm_finish ausentes no sistema)."
            if "missing rom files" in text or "pak0" in text or "cannot find game data" in text:
                return "Arquivos do jogo original ausentes ou incompletos (verifique log.txt)."
            if "squashfs" in text and ("failed" in text or "no such file" in text):
                return "Runtime (.squashfs) do PortMaster ausente no portátil."
            return None
        return None

    def get_port_log(
        self, slug: str, rom_root: str, profile_id: Optional[str] = None
    ) -> dict[str, Any]:
        port = self.get_port(slug)
        ports_dir = self._resolve_ports_dir(rom_root, profile_id)
        if not ports_dir or not ports_dir.is_dir():
            return {"exists": False, "path": "", "content": "", "issue": None}
        dir_candidates = [
            e.strip().rstrip("/") for e in port.items if e.strip() and not e.strip().lower().endswith(".sh")
        ]
        if port.slug not in dir_candidates:
            dir_candidates.append(port.slug)
        for dname in dir_candidates:
            logf = ports_dir / dname / "log.txt"
            if logf.is_file():
                try:
                    raw = logf.read_bytes()
                    tail = raw[-8192:].decode("utf-8", errors="replace")
                    return {
                        "exists": True,
                        "path": str(logf),
                        "size_bytes": len(raw),
                        "content": tail,
                        "issue": self._detect_log_issue(port, ports_dir),
                    }
                except OSError:
                    pass
        return {"exists": False, "path": "", "content": "", "issue": None}

    def get_environment_status(
        self, rom_root: Optional[str], profile_id: Optional[str] = None
    ) -> dict[str, Any]:
        """Inspect SD ports/ directory for PortMaster offline updater presence and outdated-PortMaster log clues."""
        ports_dir = self._resolve_ports_dir(rom_root, profile_id)
        if not ports_dir or not ports_dir.is_dir():
            return {
                "ports_dir": "",
                "installer_present": False,
                "installer_path": "",
                "outdated_detected": False,
                "affected_logs": [],
            }

        updater_sh = ports_dir / "Atualizar_PortMaster.sh"
        updater_zip = ports_dir / "PortMaster.zip"
        installer_core = ports_dir / "Install.PortMaster.sh"
        installer_full = ports_dir / "Install.Full.PortMaster.sh"
        has_safe_updater = updater_sh.is_file() and updater_zip.is_file()
        installer_file = (
            updater_sh if has_safe_updater else (installer_core if installer_core.is_file() else installer_full)
        )
        affected: list[str] = []
        try:
            for child in ports_dir.iterdir():
                if not child.is_dir():
                    continue
                logf = child / "log.txt"
                if not logf.is_file():
                    continue
                try:
                    size = logf.stat().st_size
                    if size == 0:
                        continue
                    with logf.open("rb") as fh:
                        if size > 6144:
                            fh.seek(size - 6144)
                        txt = fh.read().decode("utf-8", errors="ignore").lower()
                    if "pm_platform_helper: command not found" in txt or "pm_finish: command not found" in txt:
                        affected.append(child.name)
                except OSError:
                    continue
        except OSError:
            pass

        return {
            "ports_dir": str(ports_dir),
            "installer_present": has_safe_updater or installer_core.is_file(),
            "installer_full_present": installer_full.is_file(),
            "installer_name": installer_file.name if installer_file.is_file() else "",
            "installer_path": str(installer_file) if installer_file.is_file() else "",
            "outdated_detected": len(affected) > 0,
            "affected_logs": sorted(affected),
        }

    def start_portmaster_updater_job(
        self, rom_root: str, profile_id: Optional[str] = None
    ) -> dict[str, Any]:
        """Download latest official Install.Full.PortMaster.sh into ports/ so R36S can update offline."""
        ports_dir = self._resolve_ports_dir(rom_root, profile_id)
        if not ports_dir:
            raise FileNotFoundError("Pasta de ROMs inválida ou não selecionada.")

        with self._jobs_lock:
            for existing in self._jobs.values():
                if existing["slug"] == "__portmaster_updater__" and existing["status"] == "running":
                    return dict(existing)

            job_id = uuid.uuid4().hex[:10]
            now = time.time()
            job = {
                "id": job_id,
                "job_type": "tool",
                "slug": "__portmaster_updater__",
                "title": "Atualizador Offline do PortMaster (24 MB)",
                "rtr": True,
                "status": "running",
                "stage": "lookup",  # lookup | download | finalize | done
                "percent": 0,
                "bytes_downloaded": 0,
                "bytes_total": 0,
                "extracted_bytes": 0,
                "extract_total_bytes": 0,
                "extracted_files": 0,
                "total_files": 0,
                "speed_bps": 0,
                "eta_seconds": None,
                "error": "",
                "created_at": now,
                "updated_at": now,
            }
            self._jobs[job_id] = job

        thread = threading.Thread(
            target=self._run_portmaster_updater_job,
            args=(job_id, ports_dir, rom_root, profile_id),
            daemon=True,
        )
        thread.start()
        return dict(job)

    def _run_portmaster_updater_job(
        self, job_id: str, ports_dir: Path, rom_root: str, profile_id: Optional[str]
    ) -> None:
        part_file: Optional[Path] = None
        try:
            ports_dir.mkdir(parents=True, exist_ok=True)
            self._update_job(job_id, stage="lookup", percent=0)

            with httpx.Client(
                follow_redirects=True, headers={"User-Agent": "R36Studio/0.2.0"}
            ) as client:
                rel_resp = client.get(
                    "https://api.github.com/repos/PortsMaster/PortMaster-GUI/releases/latest",
                    timeout=20.0,
                )
                rel_resp.raise_for_status()
                release = rel_resp.json()
                assets = release.get("assets") or []
                # Download official PortMaster.zip (~24.6 MB) + verify MD5 + write safe zero-/tmp Atualizar_PortMaster.sh
                asset = next(
                    (a for a in assets if str(a.get("name", "")).lower() == "portmaster.zip"),
                    None,
                )
                md5_asset = next(
                    (a for a in assets if str(a.get("name", "")).lower() == "portmaster.zip.md5"),
                    None,
                )
                if not asset or not asset.get("browser_download_url"):
                    raise RuntimeError("Não foi possível localizar PortMaster.zip na release oficial.")

                expected_md5 = ""
                if md5_asset and md5_asset.get("browser_download_url"):
                    try:
                        md5_txt = client.get(str(md5_asset["browser_download_url"]), timeout=15.0).text.strip()
                        if md5_txt:
                            expected_md5 = md5_txt.split()[0].lower()
                    except Exception:
                        expected_md5 = ""

                dl_url = str(asset["browser_download_url"])
                expected_size = int(asset.get("size") or 0)
                if expected_size:
                    self._check_free_space(ports_dir, expected_size)

                dest_zip = ports_dir / "PortMaster.zip"
                part_file = ports_dir / ".PortMaster.zip.part"

                self._update_job(
                    job_id,
                    stage="download",
                    bytes_downloaded=0,
                    bytes_total=expected_size,
                    percent=0,
                    speed_bps=0,
                    eta_seconds=None,
                )
                downloaded = 0
                hasher = hashlib.md5()
                t_start = time.monotonic()
                last_emit = 0.0
                with client.stream("GET", dl_url, timeout=300.0) as resp:
                    resp.raise_for_status()
                    header_len = int(resp.headers.get("content-length") or 0)
                    total_bytes = header_len or expected_size or 0
                    with part_file.open("wb") as fh:
                        for chunk in resp.iter_bytes(chunk_size=128 * 1024):
                            if not chunk:
                                continue
                            fh.write(chunk)
                            hasher.update(chunk)
                            downloaded += len(chunk)
                            now = time.monotonic()
                            if (now - last_emit) >= 0.2:
                                last_emit = now
                                elapsed = max(0.05, now - t_start)
                                speed_bps = downloaded / elapsed
                                remaining = max(0, total_bytes - downloaded)
                                eta_sec = (remaining / speed_bps) if speed_bps > 1024 and total_bytes > 0 else None
                                pct = int((downloaded / total_bytes) * 100) if total_bytes > 0 else 0
                                self._update_job(
                                    job_id,
                                    stage="download",
                                    bytes_downloaded=downloaded,
                                    bytes_total=total_bytes,
                                    percent=min(99, pct),
                                    speed_bps=int(speed_bps),
                                    eta_seconds=int(eta_sec) if eta_sec is not None else None,
                                )

                self._update_job(
                    job_id,
                    stage="finalize",
                    bytes_downloaded=downloaded,
                    bytes_total=downloaded,
                    percent=50,
                    speed_bps=0,
                    eta_seconds=None,
                )
                if expected_md5 and hasher.hexdigest().lower() != expected_md5:
                    raise ValueError("Falha na verificação MD5 do PortMaster.zip.")

                os.replace(part_file, dest_zip)
                part_file = None
                # Write strictly Unix LF script
                (ports_dir / "Atualizar_PortMaster.sh").write_bytes(
                    PORTMASTER_UPDATER_SCRIPT.replace("\r\n", "\n").encode("utf-8")
                )

            self.rom_library.refresh_system_in_cache(rom_root, "ports", profile_id)
            self._update_job(job_id, status="completed", stage="done", percent=100, speed_bps=0, eta_seconds=None)
        except Exception as exc:
            self._update_job(job_id, status="failed", error=str(exc), speed_bps=0, eta_seconds=None)
        finally:
            if part_file and part_file.exists():
                try:
                    part_file.unlink()
                except OSError:
                    pass

    @staticmethod
    def _parse_ver_tuple(ver_str: str) -> tuple[int, ...]:
        nums = re.findall(r"\d+", ver_str or "")
        return tuple(int(n) for n in nums[:3]) if nums else ()

    @classmethod
    def _detect_glibc_warning(
        cls,
        port: PortMasterItem,
        ports_dir: Optional[Path] = None,
        scan_elf: bool = False,
        baseline_glibc: tuple[int, int] = (2, 30),
    ) -> Optional[str]:
        """Warn if a port requires GLIBC newer than ArkOS 19.10 (2.30)."""
        if port.min_glibc:
            vt = cls._parse_ver_tuple(port.min_glibc)
            if len(vt) >= 2 and vt[:2] > baseline_glibc:
                return (
                    f"Este port exige GLIBC {port.min_glibc} — versões antigas do ArkOS (Ubuntu 19.10 / GLIBC 2.30) "
                    "não conseguem executá-lo. Requer firmware atualizado (ex.: ArkOS4Clone ou ROCKNIX)."
                )
        if not scan_elf or not ports_dir or not ports_dir.is_dir():
            return None
        dir_candidates = [
            e.strip().rstrip("/") for e in port.items if e.strip() and not e.strip().lower().endswith(".sh")
        ]
        if port.slug not in dir_candidates:
            dir_candidates.append(port.slug)
        for dname in dir_candidates:
            pdir = ports_dir / dname
            if not pdir.is_dir():
                continue
            try:
                for cand in pdir.iterdir():
                    if not cand.is_file():
                        continue
                    low = cand.name.lower()
                    if low.endswith(".armhf") or low.endswith(".x86_64"):
                        continue
                    sz = cand.stat().st_size
                    if sz < 10_000 or sz > 25_000_000:
                        continue
                    with cand.open("rb") as fh:
                        if fh.read(4) != b"\x7fELF":
                            continue
                        data = fh.read()
                    gs = re.findall(rb"GLIBC_(\d+)\.(\d+)", data)
                    top = max(((int(a), int(b)) for a, b in gs), default=None)
                    if top and top > baseline_glibc:
                        return (
                            f"Binário '{cand.name}' exige GLIBC {top[0]}.{top[1]} — incompatível com ArkOS 19.10 "
                            "(GLIBC 2.30). Requer sistema mais recente (ex.: ArkOS4Clone / ROCKNIX)."
                        )
            except OSError:
                continue
        return None

    def start_runtime_download_job(
        self,
        runtime_name: str,
        rom_root: str,
        profile_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Download an official .squashfs runtime on demand + write Instalar_Runtimes_PortMaster.sh."""
        clean_name = Path(runtime_name.strip()).name
        if not clean_name.endswith(".squashfs"):
            clean_name += ".squashfs"
        ports_dir = self._resolve_ports_dir(rom_root, profile_id)
        if not ports_dir:
            raise FileNotFoundError("Pasta de ROMs inválida ou não selecionada.")

        job_slug = f"__runtime__{clean_name}"
        with self._jobs_lock:
            for existing in self._jobs.values():
                if existing["slug"] == job_slug and existing["status"] == "running":
                    return dict(existing)

            job_id = uuid.uuid4().hex[:10]
            now = time.time()
            job = {
                "id": job_id,
                "job_type": "tool",
                "slug": job_slug,
                "title": f"Runtime {clean_name}",
                "rtr": True,
                "status": "running",
                "stage": "lookup",
                "percent": 0,
                "bytes_downloaded": 0,
                "bytes_total": 0,
                "extracted_bytes": 0,
                "extract_total_bytes": 0,
                "extracted_files": 0,
                "total_files": 0,
                "speed_bps": 0,
                "eta_seconds": None,
                "error": "",
                "created_at": now,
                "updated_at": now,
            }
            self._jobs[job_id] = job

        thread = threading.Thread(
            target=self._run_runtime_download_job,
            args=(job_id, clean_name, ports_dir, rom_root, profile_id),
            daemon=True,
        )
        thread.start()
        return dict(job)

    def _run_runtime_download_job(
        self,
        job_id: str,
        runtime_name: str,
        ports_dir: Path,
        rom_root: str,
        profile_id: Optional[str],
    ) -> None:
        part_file: Optional[Path] = None
        try:
            rt_dir = ports_dir / ".pm_runtimes"
            rt_dir.mkdir(parents=True, exist_ok=True)
            dl_url = f"{RUNTIME_RELEASE_BASE}/{quote(runtime_name)}"
            md5_url = f"{dl_url}.md5"

            with httpx.Client(
                follow_redirects=True, headers={"User-Agent": "R36Studio/0.2.0"}
            ) as client:
                expected_md5 = ""
                try:
                    mr = client.get(md5_url, timeout=15.0)
                    if mr.status_code == 200 and mr.text.strip():
                        expected_md5 = mr.text.strip().split()[0].lower()
                except Exception:
                    expected_md5 = ""

                dest_file = rt_dir / runtime_name
                part_file = rt_dir / f".{runtime_name}.part"
                self._update_job(job_id, stage="download", percent=0)

                downloaded = 0
                hasher = hashlib.md5()
                t_start = time.monotonic()
                last_emit = 0.0
                with client.stream("GET", dl_url, timeout=300.0) as resp:
                    resp.raise_for_status()
                    total_bytes = int(resp.headers.get("content-length") or 0)
                    if total_bytes:
                        self._check_free_space(ports_dir, total_bytes)
                    with part_file.open("wb") as fh:
                        for chunk in resp.iter_bytes(chunk_size=128 * 1024):
                            if not chunk:
                                continue
                            fh.write(chunk)
                            hasher.update(chunk)
                            downloaded += len(chunk)
                            now = time.monotonic()
                            if (now - last_emit) >= 0.2:
                                last_emit = now
                                elapsed = max(0.05, now - t_start)
                                speed_bps = downloaded / elapsed
                                remaining = max(0, total_bytes - downloaded)
                                eta_sec = (remaining / speed_bps) if speed_bps > 1024 and total_bytes > 0 else None
                                pct = int((downloaded / total_bytes) * 100) if total_bytes > 0 else 0
                                self._update_job(
                                    job_id,
                                    stage="download",
                                    bytes_downloaded=downloaded,
                                    bytes_total=total_bytes,
                                    percent=min(99, pct),
                                    speed_bps=int(speed_bps),
                                    eta_seconds=int(eta_sec) if eta_sec is not None else None,
                                )

                self._update_job(
                    job_id,
                    stage="finalize",
                    bytes_downloaded=downloaded,
                    bytes_total=downloaded,
                    percent=50,
                    speed_bps=0,
                    eta_seconds=None,
                )
                if expected_md5 and hasher.hexdigest().lower() != expected_md5:
                    raise ValueError(f"Falha na verificação MD5 do runtime {runtime_name}.")

                os.replace(part_file, dest_file)
                part_file = None
                (ports_dir / "Instalar_Runtimes_PortMaster.sh").write_bytes(
                    PORTMASTER_RUNTIME_INSTALLER_SCRIPT.replace("\r\n", "\n").encode("utf-8")
                )

            self.rom_library.refresh_system_in_cache(rom_root, "ports", profile_id)
            self._update_job(job_id, status="completed", stage="done", percent=100, speed_bps=0, eta_seconds=None)
        except Exception as exc:
            self._update_job(job_id, status="failed", error=str(exc), speed_bps=0, eta_seconds=None)
        finally:
            if part_file and part_file.exists():
                try:
                    part_file.unlink()
                except OSError:
                    pass

    def _check_installed(
        self, port: PortMasterItem, ports_dir: Optional[Path]
    ) -> tuple[bool, Optional[str], bool, bool]:
        """Return (is_installed, installed_path, has_leftover_files, needs_data_files)."""
        if not ports_dir or not ports_dir.is_dir():
            return False, None, False, False
        sh_entries = [e.strip().rstrip("/") for e in port.items if e.strip().lower().endswith(".sh")]
        non_sh_entries = [
            e.strip().rstrip("/") for e in port.items if e.strip() and not e.strip().lower().endswith(".sh")
        ]

        def _compute_needs_data() -> bool:
            if port.rtr or not port.data_target_subpath:
                return False
            sub_dir = ports_dir / port.data_target_subpath
            is_dedicated = "/" in port.data_target_subpath.strip("/")
            if not is_dedicated:
                return False
            return not self._folder_has_user_data(sub_dir, is_dedicated_subpath=True)

        if sh_entries:
            for sh in sh_entries:
                sh_path = ports_dir / sh
                if sh_path.exists():
                    target = ports_dir / port.data_target_subpath if port.data_target_subpath else sh_path
                    return True, str(target if target.exists() else ports_dir), False, _compute_needs_data()
            has_leftover = any((ports_dir / entry).exists() for entry in non_sh_entries)
            return False, None, has_leftover, False

        for entry in port.items:
            candidate = ports_dir / entry.rstrip("/")
            if candidate.exists():
                target = ports_dir / port.data_target_subpath if port.data_target_subpath else candidate
                return True, str(target if target.exists() else candidate), False, _compute_needs_data()
        return False, None, False, False

    def find_port_by_sh(self, sh_filename: str) -> Optional[PortMasterItem]:
        """Find a PortMaster catalog entry owning a given .sh launcher script."""
        if not sh_filename or not sh_filename.lower().endswith(".sh"):
            return None
        try:
            self.ensure_loaded()
        except Exception:
            return None
        needle = Path(sh_filename).name.lower()
        for port in self._ports:
            for item in port.items:
                if item.strip().lower() == needle:
                    return port
        return None

    def query_catalog(
        self,
        rom_root: Optional[str] = None,
        profile_id: Optional[str] = None,
        search: str = "",
        genre: str = "",
        rtr_only: bool = False,
        type_filter: str = "all",
        r36s_only: bool = True,
        installed_only: bool = False,
        hide_installed: bool = False,
        sort: str = "popular",
        page: int = 1,
        page_size: int = 24,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        self.ensure_loaded(force_refresh=force_refresh)
        ports_dir = self._resolve_ports_dir(rom_root, profile_id)

        q = search.strip().lower()
        g_filter = genre.strip().lower()
        t_filter = type_filter.strip().lower()
        if rtr_only and t_filter == "all":
            t_filter = "complete"

        all_genres: set[str] = set()
        installed_total = 0
        explore_total = 0
        rtr_total = 0
        filtered: list[PortMasterItem] = []

        for port in self._ports:
            for g in port.genres:
                all_genres.add(g)
            if port.rtr:
                rtr_total += 1

            is_inst, inst_path, has_leftover, needs_data = self._check_installed(port, ports_dir)
            if is_inst:
                installed_total += 1

            if r36s_only and not port.r36s_compatible:
                continue
            explore_total += 1

            if t_filter == "complete" and not port.rtr:
                continue
            if t_filter == "needs_files" and port.rtr:
                continue
            if installed_only and not is_inst:
                continue
            if hide_installed and is_inst:
                continue
            if g_filter and g_filter not in port.genres:
                continue
            if q:
                haystack = f"{port.title} {port.slug} {port.description} {' '.join(port.genres)} {' '.join(port.porters)}".lower()
                if q not in haystack:
                    continue

            log_issue = self._detect_log_issue(port, ports_dir) if is_inst else None
            glibc_warn = self._detect_glibc_warning(port, ports_dir, scan_elf=False)
            copy_item = port.model_copy(
                update={
                    "installed": is_inst,
                    "installed_path": inst_path,
                    "has_leftover_files": has_leftover,
                    "needs_data_files": needs_data,
                    "log_issue": log_issue,
                    "glibc_warning": glibc_warn,
                }
            )
            filtered.append(copy_item)

        if sort == "newest":
            filtered.sort(key=lambda p: (p.date_updated or p.date_added, p.title.lower()), reverse=True)
        elif sort in {"title", "title_asc"}:
            filtered.sort(key=lambda p: p.title.lower())
        elif sort == "title_desc":
            filtered.sort(key=lambda p: p.title.lower(), reverse=True)
        elif sort in {"size", "size_asc"}:
            filtered.sort(key=lambda p: (p.size_bytes == 0, p.size_bytes, p.title.lower()))
        elif sort == "size_desc":
            filtered.sort(key=lambda p: (p.size_bytes > 0, p.size_bytes, p.title.lower()), reverse=True)
        else:
            filtered.sort(
                key=lambda p: (p.total_ratings, p.rating, p.rtr, p.date_updated),
                reverse=True,
            )

        total_filtered = len(filtered)
        safe_page_size = max(1, min(page_size, 100))
        total_pages = max(1, (total_filtered + safe_page_size - 1) // safe_page_size)
        safe_page = max(1, min(page, total_pages))
        start = (safe_page - 1) * safe_page_size
        page_items = filtered[start : start + safe_page_size]

        return {
            "total_catalog": len(self._ports),
            "total_explore": explore_total,
            "total_rtr": rtr_total,
            "total_installed": installed_total,
            "total_filtered": total_filtered,
            "page": safe_page,
            "page_size": safe_page_size,
            "total_pages": total_pages,
            "genres": sorted(all_genres),
            "ports_dir": str(ports_dir) if ports_dir else "",
            "items": [p.model_dump() for p in page_items],
        }

    def get_port(self, slug: str) -> PortMasterItem:
        self.ensure_loaded()
        port = self._by_slug.get(slug.strip().lower())
        if not port:
            raise ValueError(f"Port não encontrado no catálogo: '{slug}'")
        return port

    def get_port_status(
        self, slug: str, rom_root: Optional[str] = None, profile_id: Optional[str] = None
    ) -> dict[str, Any]:
        port = self.get_port(slug)
        ports_dir = self._resolve_ports_dir(rom_root, profile_id)
        is_inst, inst_path, has_leftover, needs_data = self._check_installed(port, ports_dir)
        log_issue = self._detect_log_issue(port, ports_dir) if is_inst else None
        glibc_warn = self._detect_glibc_warning(port, ports_dir, scan_elf=is_inst)
        return port.model_copy(
            update={
                "installed": is_inst,
                "installed_path": inst_path,
                "has_leftover_files": has_leftover,
                "needs_data_files": needs_data,
                "log_issue": log_issue,
                "glibc_warning": glibc_warn,
            }
        ).model_dump()

    @staticmethod
    def _check_free_space(dest_dir: Path, needed_bytes: int) -> None:
        if needed_bytes <= 0:
            return
        check_path = dest_dir if dest_dir.exists() else dest_dir.parent
        try:
            free = shutil.disk_usage(check_path).free
        except OSError:
            return
        required = needed_bytes + MIN_FREE_MARGIN_BYTES
        if free < required:
            raise OSError(
                f"Espaço insuficiente no cartão SD: necessários {_format_mb(required)} "
                f"(com margem de segurança), mas há apenas {_format_mb(free)} livres."
            )

    @staticmethod
    def _download_zip_to_temp(
        client: httpx.Client,
        url: str,
        expected_md5: str = "",
        expected_size: int = 0,
        progress_cb: Optional[Any] = None,
    ) -> tuple[Path, int]:
        """Stream ZIP directly to a temporary file while computing MD5 (zero full-ZIP RAM buffering)."""
        tmp = tempfile.NamedTemporaryFile(prefix="r36pm_", suffix=".zip", delete=False)
        tmp_path = Path(tmp.name)
        hasher = hashlib.md5()
        downloaded = 0
        try:
            with tmp:
                if hasattr(client, "stream"):
                    with client.stream("GET", url, timeout=180.0) as resp:
                        resp.raise_for_status()
                        header_len = int(resp.headers.get("content-length") or 0)
                        total_bytes = header_len or expected_size or 0
                        for chunk in resp.iter_bytes(chunk_size=65536):
                            if not chunk:
                                continue
                            tmp.write(chunk)
                            hasher.update(chunk)
                            downloaded += len(chunk)
                            if progress_cb:
                                progress_cb(downloaded, total_bytes)
                else:
                    # Fallback for test doubles implementing only .get()
                    resp = client.get(url, timeout=180.0)
                    resp.raise_for_status()
                    data = resp.content
                    tmp.write(data)
                    hasher.update(data)
                    downloaded = len(data)
                    if progress_cb:
                        progress_cb(downloaded, downloaded)

            if expected_md5:
                actual_md5 = hasher.hexdigest().lower()
                if actual_md5 != expected_md5.lower():
                    raise ValueError(
                        f"Falha na verificação MD5 do pacote ({actual_md5} != {expected_md5})."
                    )
            return tmp_path, downloaded
        except Exception:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise

    def _safe_extract_zip(
        self,
        zip_source: Path | bytes,
        dest_dir: Path,
        progress_cb: Optional[Any] = None,
    ) -> list[str]:
        extracted: list[str] = []
        created_files: list[Path] = []
        created_dirs: list[Path] = []
        dest_resolved = dest_dir.resolve()
        zf_input: Any = zip_source if isinstance(zip_source, Path) else io.BytesIO(zip_source)

        try:
            with zipfile.ZipFile(zf_input) as zf:
                members = [
                    m
                    for m in zf.infolist()
                    if m.filename.replace("\\", "/") and not m.filename.startswith("/")
                ]
                total_uncompressed = sum(max(0, m.file_size) for m in members if not m.is_dir())
                self._check_free_space(dest_resolved, total_uncompressed)

                total_files = sum(1 for m in members if not m.is_dir())
                done_files = 0
                extracted_bytes = 0
                t_start = time.monotonic()
                last_emit = 0.0

                def _emit_progress(force: bool = False) -> None:
                    nonlocal last_emit
                    if not progress_cb:
                        return
                    now = time.monotonic()
                    if not force and (now - last_emit) < 0.18:
                        return
                    last_emit = now
                    elapsed = max(0.05, now - t_start)
                    speed_bps = extracted_bytes / elapsed
                    remaining = max(0, total_uncompressed - extracted_bytes)
                    eta_sec = (remaining / speed_bps) if speed_bps > 1024 and total_uncompressed > 0 else None
                    progress_cb(
                        done_files,
                        max(total_files, 1),
                        extracted_bytes,
                        total_uncompressed,
                        speed_bps,
                        eta_sec,
                    )

                for member in members:
                    member_name = member.filename.replace("\\", "/")
                    target = (dest_resolved / member_name).resolve()
                    try:
                        target.relative_to(dest_resolved)
                    except ValueError:
                        raise ValueError(f"Caminho inválido dentro do ZIP: {member.filename}")

                    if member.is_dir():
                        if not target.exists():
                            target.mkdir(parents=True, exist_ok=True)
                            created_dirs.append(target)
                    else:
                        if not target.parent.exists():
                            target.parent.mkdir(parents=True, exist_ok=True)
                            created_dirs.append(target.parent)
                        existed_before = target.exists()
                        with zf.open(member) as src, target.open("wb") as dst:
                            while True:
                                chunk = src.read(128 * 1024)
                                if not chunk:
                                    break
                                dst.write(chunk)
                                extracted_bytes += len(chunk)
                                _emit_progress(force=False)
                        if not existed_before:
                            created_files.append(target)
                        extracted.append(member_name)
                        done_files += 1
                        _emit_progress(force=True)
            return extracted
        except Exception:
            # Rollback newly written files/dirs on mid-extraction failure (e.g. SD card full)
            for fpath in reversed(created_files):
                try:
                    if fpath.is_file():
                        fpath.unlink()
                except OSError:
                    pass
            for dpath in sorted(created_dirs, key=lambda p: len(p.parts), reverse=True):
                try:
                    if dpath.is_dir() and not any(dpath.iterdir()):
                        dpath.rmdir()
                except OSError:
                    pass
            raise

    def _register_port_in_gamelist(
        self,
        client: httpx.Client,
        port: PortMasterItem,
        ports_dir: Path,
    ) -> bool:
        """Download cover art once and register ALL .sh launchers of this port in ports/gamelist.xml."""
        sh_scripts = [i.strip().rstrip("/") for i in port.items if i.strip().lower().endswith(".sh")]
        if not sh_scripts:
            return False

        art_bytes: Optional[bytes] = None
        art_ext = ".png"
        art_url = port.cover_url or port.screenshot_url
        if art_url:
            try:
                art_resp = client.get(art_url, timeout=15.0)
                if art_resp.status_code == 200 and art_resp.content:
                    art_bytes = art_resp.content
                    ext = Path(art_url).suffix.lower()
                    if ext in {".png", ".jpg", ".jpeg", ".webp"}:
                        art_ext = ext
            except Exception:
                art_bytes = None

        cover_saved = False
        img_dir = ports_dir / "images"
        if art_bytes:
            img_dir.mkdir(parents=True, exist_ok=True)

        for idx, sh_script in enumerate(sh_scripts):
            image_rel: Optional[str] = None
            if art_bytes:
                img_name = f"{Path(sh_script).stem}-image{art_ext}"
                (img_dir / img_name).write_bytes(art_bytes)
                image_rel = f"images/{img_name}"
                cover_saved = True

            entry_title = port.title if len(sh_scripts) == 1 or idx == 0 else Path(sh_script).stem
            self.rom_library.upsert_gamelist_entry(
                system_dir=ports_dir,
                rom_filename=sh_script,
                title=entry_title,
                image_rel_path=image_rel,
                description=port.description,
            )
        return cover_saved

    def _update_job(self, job_id: str, **updates: Any) -> None:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            if job:
                job.update(updates)
                job["updated_at"] = time.time()

    def list_install_jobs(self) -> list[dict[str, Any]]:
        with self._jobs_lock:
            jobs = [dict(j) for j in self._jobs.values()]
        jobs.sort(key=lambda j: j.get("created_at", 0), reverse=True)
        return jobs[:12]

    def dismiss_install_job(self, job_id: str) -> bool:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            if not job or job.get("status") == "running":
                return False
            del self._jobs[job_id]
            return True

    def start_install_job(
        self,
        slug: str,
        rom_root: str,
        profile_id: Optional[str] = None,
    ) -> dict[str, Any]:
        port = self.get_port(slug)
        if not port.download_url:
            raise ValueError(f"O port '{port.title}' não possui URL de download disponível.")
        ports_dir = self._resolve_ports_dir(rom_root, profile_id)
        if not ports_dir:
            raise FileNotFoundError("Pasta de ROMs inválida ou não selecionada.")

        # Early free-space check based on compressed size before starting download
        if port.size_bytes:
            self._check_free_space(ports_dir, port.size_bytes)

        with self._jobs_lock:
            for existing in self._jobs.values():
                if existing["slug"] == port.slug and existing["status"] == "running":
                    return dict(existing)

            job_id = uuid.uuid4().hex[:10]
            now = time.time()
            job = {
                "id": job_id,
                "job_type": "port",
                "slug": port.slug,
                "title": port.title,
                "rtr": port.rtr,
                "status": "running",  # running | completed | failed
                "stage": "download",  # download | verify | extract | register | done
                "percent": 0,
                "bytes_downloaded": 0,
                "bytes_total": port.size_bytes or 0,
                "extracted_bytes": 0,
                "extract_total_bytes": 0,
                "extracted_files": 0,
                "total_files": 0,
                "speed_bps": 0,
                "eta_seconds": None,
                "error": "",
                "created_at": now,
                "updated_at": now,
            }
            self._jobs[job_id] = job

        thread = threading.Thread(
            target=self._run_install_job,
            args=(job_id, port, ports_dir, rom_root, profile_id),
            daemon=True,
        )
        thread.start()
        return dict(job)

    def _run_install_job(
        self,
        job_id: str,
        port: PortMasterItem,
        ports_dir: Path,
        rom_root: str,
        profile_id: Optional[str],
    ) -> None:
        tmp_zip: Optional[Path] = None
        try:
            ports_dir.mkdir(parents=True, exist_ok=True)

            with httpx.Client(
                follow_redirects=True, headers={"User-Agent": "R36Studio/0.2.0"}
            ) as client:
                t_dl_start = time.monotonic()
                last_dl_emit = 0.0

                def _on_download(downloaded: int, total: int) -> None:
                    nonlocal last_dl_emit
                    now = time.monotonic()
                    if (now - last_dl_emit) < 0.18 and downloaded < total:
                        return
                    last_dl_emit = now
                    elapsed = max(0.05, now - t_dl_start)
                    speed_bps = downloaded / elapsed
                    remaining = max(0, total - downloaded)
                    eta_sec = (remaining / speed_bps) if speed_bps > 1024 and total > 0 else None
                    pct = int((downloaded / total) * 100) if total > 0 else 0
                    self._update_job(
                        job_id,
                        stage="download",
                        bytes_downloaded=downloaded,
                        bytes_total=total,
                        percent=min(99, pct),
                        speed_bps=int(speed_bps),
                        eta_seconds=int(eta_sec) if eta_sec is not None else None,
                    )

                tmp_zip, total_downloaded = self._download_zip_to_temp(
                    client,
                    port.download_url,
                    expected_md5=port.md5,
                    expected_size=port.size_bytes,
                    progress_cb=_on_download,
                )
                self._update_job(
                    job_id,
                    stage="verify",
                    bytes_downloaded=total_downloaded,
                    bytes_total=total_downloaded,
                    percent=100,
                    speed_bps=0,
                    eta_seconds=None,
                )

                self._update_job(job_id, stage="extract", percent=0, speed_bps=0, eta_seconds=None)

                def _on_extract(
                    done: int,
                    total: int,
                    ext_bytes: int,
                    ext_total_bytes: int,
                    speed_bps: float,
                    eta_sec: Optional[float],
                ) -> None:
                    pct = (
                        int((ext_bytes / ext_total_bytes) * 100)
                        if ext_total_bytes > 0
                        else int((done / total) * 100)
                    )
                    self._update_job(
                        job_id,
                        stage="extract",
                        extracted_files=done,
                        total_files=total,
                        extracted_bytes=ext_bytes,
                        extract_total_bytes=ext_total_bytes,
                        percent=min(100, pct),
                        speed_bps=int(speed_bps),
                        eta_seconds=int(eta_sec) if eta_sec is not None else None,
                    )

                self._safe_extract_zip(tmp_zip, ports_dir, progress_cb=_on_extract)

                self._update_job(job_id, stage="register", percent=50, speed_bps=0, eta_seconds=None)
                self._register_port_in_gamelist(client, port, ports_dir)

            target_data_dir = ports_dir / port.data_target_subpath
            if not port.rtr and port.data_target_subpath:
                target_data_dir.mkdir(parents=True, exist_ok=True)

            self.rom_library.refresh_system_in_cache(rom_root, "ports", profile_id)
            self._update_job(job_id, status="completed", stage="done", percent=100, speed_bps=0, eta_seconds=None)
        except Exception as exc:
            self._update_job(job_id, status="failed", error=str(exc))
        finally:
            if tmp_zip and tmp_zip.exists():
                try:
                    tmp_zip.unlink()
                except OSError:
                    pass

    def install_port(
        self,
        slug: str,
        rom_root: str,
        profile_id: Optional[str] = None,
    ) -> dict[str, Any]:
        port = self.get_port(slug)
        if not port.download_url:
            raise ValueError(f"O port '{port.title}' não possui URL de download disponível.")

        ports_dir = self._resolve_ports_dir(rom_root, profile_id)
        if not ports_dir:
            raise FileNotFoundError("Pasta de ROMs inválida ou não selecionada.")
        ports_dir.mkdir(parents=True, exist_ok=True)

        tmp_zip: Optional[Path] = None
        try:
            with httpx.Client(
                follow_redirects=True, headers={"User-Agent": "R36Studio/0.2.0"}
            ) as client:
                tmp_zip, _ = self._download_zip_to_temp(
                    client,
                    port.download_url,
                    expected_md5=port.md5,
                    expected_size=port.size_bytes,
                )
                extracted_files = self._safe_extract_zip(tmp_zip, ports_dir)
                cover_saved = self._register_port_in_gamelist(client, port, ports_dir)
        finally:
            if tmp_zip and tmp_zip.exists():
                try:
                    tmp_zip.unlink()
                except OSError:
                    pass

        target_data_dir = ports_dir / port.data_target_subpath
        if not port.rtr and port.data_target_subpath:
            target_data_dir.mkdir(parents=True, exist_ok=True)

        self.rom_library.refresh_system_in_cache(rom_root, "ports", profile_id)

        return {
            "slug": port.slug,
            "title": port.title,
            "rtr": port.rtr,
            "ports_dir": str(ports_dir),
            "extracted_count": len(extracted_files),
            "cover_saved": cover_saved,
            "data_target_subpath": port.data_target_subpath,
            "data_target_full_path": str(target_data_dir),
            "runtimes": port.runtimes,
            "instructions": port.instructions,
        }

    def upload_port_data_stream(
        self,
        slug: str,
        rom_root: str,
        files: list[tuple[str, BinaryIO]],
        subpath_override: Optional[str] = None,
        profile_id: Optional[str] = None,
        strip_root_dir: bool = False,
    ) -> dict[str, Any]:
        """Stream PC retail game files directly to disk without buffering all payloads in RAM."""
        port = self.get_port(slug)
        ports_dir = self._resolve_ports_dir(rom_root, profile_id)
        if not ports_dir or not ports_dir.exists():
            raise FileNotFoundError("Pasta de ports não encontrada no destino selecionado.")

        rel_sub = (subpath_override or port.data_target_subpath or port.slug).strip().strip("/\\")
        ports_resolved = ports_dir.resolve()
        dest_dir = (ports_resolved / rel_sub).resolve()
        try:
            dest_dir.relative_to(ports_resolved)
        except ValueError:
            raise ValueError("Subpasta de destino inválida fora do diretório ports/.")

        # Parse sanitized parts for all incoming items first to detect shared wrapper root dir
        parsed_entries: list[tuple[list[str], BinaryIO]] = []
        for raw_name, stream in files:
            clean_parts = [
                p for p in Path(raw_name.replace("\\", "/")).parts if p not in {"", ".", "..", "/"}
            ]
            if clean_parts:
                parsed_entries.append((clean_parts, stream))

        # When uploading a folder via webkitdirectory / folder drop, strip the outer selected
        # folder wrapper so selecting e.g. "gamedata/" copies into ports/<subpath>/... instead of
        # duplicating ports/<subpath>/gamedata/...
        if strip_root_dir and parsed_entries and all(len(parts) >= 2 for parts, _ in parsed_entries):
            first_roots = {parts[0] for parts, _ in parsed_entries}
            if len(first_roots) == 1:
                parsed_entries = [(parts[1:], stream) for parts, stream in parsed_entries]

        dest_dir.mkdir(parents=True, exist_ok=True)
        saved: list[str] = []
        total_bytes = 0
        for clean_parts, stream in parsed_entries:
            target = (dest_dir / Path(*clean_parts)).resolve()
            try:
                target.relative_to(dest_dir)
            except ValueError:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("wb") as dst:
                shutil.copyfileobj(stream, dst, length=128 * 1024)
            try:
                total_bytes += target.stat().st_size
            except OSError:
                pass
            saved.append(str(target.relative_to(ports_resolved)).replace("\\", "/"))

        return {
            "slug": port.slug,
            "destination": str(dest_dir),
            "saved_count": len(saved),
            "total_bytes": total_bytes,
            "saved_files": saved,
        }

    def upload_port_data_files(
        self,
        slug: str,
        rom_root: str,
        files: list[tuple[str, bytes]],
        subpath_override: Optional[str] = None,
        profile_id: Optional[str] = None,
        strip_root_dir: bool = False,
    ) -> dict[str, Any]:
        streams = [(name, io.BytesIO(content)) for name, content in files]
        return self.upload_port_data_stream(
            slug=slug,
            rom_root=rom_root,
            files=streams,
            subpath_override=subpath_override,
            profile_id=profile_id,
            strip_root_dir=strip_root_dir,
        )

    @staticmethod
    def _force_remove_readonly(func: Any, path: str, _exc: Any) -> None:
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except Exception:
            pass

    @classmethod
    def _rmtree_safe(cls, target: Path) -> None:
        if sys.version_info >= (3, 12):
            shutil.rmtree(target, onexc=cls._force_remove_readonly)
        else:
            shutil.rmtree(target, onerror=cls._force_remove_readonly)

    def uninstall_port(
        self,
        slug: str,
        rom_root: str,
        profile_id: Optional[str] = None,
    ) -> dict[str, Any]:
        port = self.get_port(slug)
        ports_dir = self._resolve_ports_dir(rom_root, profile_id)
        if not ports_dir or not ports_dir.is_dir():
            raise FileNotFoundError("Pasta de ports não encontrada.")

        ports_resolved = ports_dir.resolve()
        removed: list[str] = []

        # Collect catalog items plus data_target_subpath root (in case custom subpath wasn't in items)
        targets_to_clean = list(port.items)
        if port.data_target_subpath:
            sub_root = port.data_target_subpath.strip().strip("/\\").split("/")[0]
            if sub_root and sub_root.lower() not in {t.strip().rstrip("/").lower() for t in targets_to_clean}:
                targets_to_clean.append(sub_root)

        for entry in targets_to_clean:
            clean = entry.strip().rstrip("/")
            if not clean:
                continue
            target = (ports_resolved / clean).resolve()
            try:
                target.relative_to(ports_resolved)
            except ValueError:
                continue
            if target == ports_resolved:
                continue
            if target.is_dir():
                self._rmtree_safe(target)
                removed.append(clean + "/")
            elif target.is_file():
                try:
                    os.chmod(target, stat.S_IWRITE)
                except OSError:
                    pass
                target.unlink()
                removed.append(clean)
                if clean.lower().endswith(".sh"):
                    self.rom_library.remove_gamelist_entry(ports_dir, clean)
                    stem = Path(clean).stem
                    img_dir = ports_dir / "images"
                    if img_dir.is_dir():
                        for ext in (".png", ".jpg", ".jpeg", ".webp"):
                            for cname in (f"{stem}-image{ext}", f"{stem}{ext}"):
                                img_p = img_dir / cname
                                if img_p.is_file():
                                    try:
                                        img_p.unlink()
                                    except OSError:
                                        pass

        self.rom_library.refresh_system_in_cache(rom_root, "ports", profile_id)
        return {
            "slug": port.slug,
            "title": port.title,
            "removed": removed,
        }
