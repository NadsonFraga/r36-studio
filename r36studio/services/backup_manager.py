"""Universal modular Backup & Restore service for R36S (cross-OS, folder or ZIP64)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from r36studio.paths import get_backups_dir
from r36studio.services.drive_detector import get_volume_identity
from r36studio.services.dtb_analyzer import DtbAnalyzer
from r36studio.services.io_resilience import (
    MovingAverageSpeed,
    TMP_SUFFIX,
    atomic_replace_with_retry,
    atomic_write_bytes,
    check_free_space,
    cleanup_orphan_tmp_files,
    ensure_parent_dir_safe,
    fsync_file_with_retry,
    is_disk_full_error,
    make_tmp_path,
)
from r36studio.services.os_detectors import detect_boot_os
from r36studio.services.profile_manager import ProfileManager
from r36studio.services.rom_library import RomLibraryService

SAVE_EXTS = {
    ".srm", ".sav", ".rtc", ".state", ".st0", ".st1", ".st2", ".st3", ".st4", ".st5",
    ".mcr", ".mcd", ".eep", ".fla", ".sra",
    ".dsv", ".dss", ".ppst", ".mpk", ".nv", ".hi", ".sram", ".brm", ".vmu",
}
SAVE_PATH_FRAGMENTS = (
    "/ppsspp/psp/savedata/",
    "/ppsspp/psp/ppsspp_state/",
    "/savestates/",
    "/vmu/",
    "/nvram/",
    "/hi/",
)
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".avi", ".mkv", ".webm", ".mov"}
DTB_BOOT_NAMES = {"boot.ini", "extlinux.conf", "config.ini", "uenv.txt"}

MANIFEST_FILENAME = "r36studio_backup.json"
CHECKPOINT_FILENAME = ".r36studio_restore_checkpoint.json"
UNTRUSTED_HW_STATES = {"", "unknown", "ambiguous"}

COPY_BUFFER_BYTES = 1 * 1024 * 1024  # 1 MiB (benchmarked optimal on exFAT/USB SD cards)
RESTORE_SPACE_MARGIN_BYTES = 64 * 1024 * 1024  # Mandatory +64 MiB free-space safety margin
CHECKPOINT_BATCH_FILES = 64
CHECKPOINT_BATCH_BYTES = 32 * 1024 * 1024
CHECKPOINT_SINGLE_LARGE_BYTES = 16 * 1024 * 1024
MAX_RECORDED_FAILED_FILES = 200


def is_save_file(rel_posix_path: str, filename: str, console_id: str = "") -> bool:
    """Return True if a file inside a console folder is an emulator save or savestate."""
    low_name = (filename or "").lower()
    ext = os.path.splitext(low_name)[1]
    if ext in SAVE_EXTS or ".state" in low_name:
        return True
    wrapped = "/" + rel_posix_path.replace("\\", "/").strip("/").lower() + "/"
    if any(frag in wrapped for frag in SAVE_PATH_FRAGMENTS):
        return True
    cid = (console_id or "").strip().lower()
    if cid == "nds" and "/backup/" in wrapped:
        return True
    if cid == "dreamcast" and (low_name.endswith(".a1.bin") or low_name.endswith(".a2.bin")):
        return True
    return False


class MediaMismatchError(RuntimeError):
    """Raised when the mounted SD card changed between inspection and write/restore execution."""


class BackupCancelledError(RuntimeError):
    """Raised when the user cancels an active backup or restore job."""


def detect_os_family(
    os_version: str = "",
    profile_id: str = "",
    boot_root: Optional[str] = None,
) -> str:
    """Identify canonical OS family (darkos, arkos, rocknix, pan4elec, amberelec, emuelec, or unknown).

    Never guesses ArkOS vs dArkOS solely from profile_id='arkos', a generic boot.ini, or the shared
    ArkOS4Clone/dArkOS4Clone BOOT partition without Partition 2 confirmation (fail-closed).
    """
    ver = (os_version or "").strip().lower()
    if ver:
        has_darkos = bool(re.search(r"\bdarkos", ver))
        has_arkos = bool(re.search(r"\barkos", ver))
        # Explicitly ambiguous string like "ArkOS4Clone / dArkOS4Clone" MUST fail closed
        if has_darkos and has_arkos:
            pass
        elif has_darkos:
            return "darkos"
        elif has_arkos:
            return "arkos"
        elif "rocknix" in ver:
            return "rocknix"
        elif "pan4elec" in ver or "p4elec" in ver:
            return "pan4elec"
        elif "amberelec" in ver:
            return "amberelec"
        elif "emuelec" in ver:
            return "emuelec"

    if boot_root:
        bdir = Path(boot_root)
        if bdir.is_dir():
            boot_info = detect_boot_os(bdir)
            fam = str(boot_info.get("os_family") or "unknown").strip().lower()
            if fam and fam != "unknown":
                return fam
            # If BOOT looks like a shared ArkOS4Clone / dArkOS4Clone selector partition, stay fail-closed
            if boot_info.get("os_id") == "arkos4clone":
                return "unknown"

    pid = (profile_id or "").strip().lower()
    if pid == "rocknix":
        return "rocknix"
    if pid == "amberelec":
        return "amberelec"
    if pid in {"emuelec", "emuelec_clone"}:
        return "emuelec"
    return "unknown"


def _scan_dir_stats(path: Path) -> tuple[int, int]:
    """Fast recursive file count and byte total."""
    if not path.is_dir():
        return 0, 0
    files_cnt = 0
    total_bytes = 0
    stack = [str(path)]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    elif e.is_file(follow_symlinks=False):
                        try:
                            total_bytes += e.stat(follow_symlinks=False).st_size
                            files_cnt += 1
                        except OSError:
                            pass
        except OSError:
            pass
    return files_cnt, total_bytes


def _scan_console_breakdown(path: Path, console_id: str = "") -> dict[str, int]:
    """Split a console directory into roms/other, images, videos, and save files."""
    roms_bytes = 0
    images_bytes = 0
    videos_bytes = 0
    saves_bytes = 0
    file_count = 0
    if not path.is_dir():
        return {
            "roms_bytes": 0,
            "images_bytes": 0,
            "videos_bytes": 0,
            "saves_bytes": 0,
            "total_bytes": 0,
            "file_count": 0,
        }
    root_str = str(path)
    stack = [root_str]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    elif e.is_file(follow_symlinks=False):
                        try:
                            sz = e.stat(follow_symlinks=False).st_size
                        except OSError:
                            continue
                        file_count += 1
                        rel = os.path.relpath(e.path, root_str).replace("\\", "/")
                        ext = os.path.splitext(e.name.lower())[1]
                        if ext in VIDEO_EXTS:
                            videos_bytes += sz
                        elif ext in IMAGE_EXTS:
                            images_bytes += sz
                        elif is_save_file(rel, e.name, console_id):
                            saves_bytes += sz
                        else:
                            roms_bytes += sz
        except OSError:
            pass
    return {
        "roms_bytes": roms_bytes,
        "images_bytes": images_bytes,
        "videos_bytes": videos_bytes,
        "saves_bytes": saves_bytes,
        "total_bytes": roms_bytes + images_bytes + videos_bytes + saves_bytes,
        "file_count": file_count,
    }


def _collect_dtb_files(boot_dir: Optional[Path]) -> list[tuple[Path, str]]:
    """Collect .dtb and key boot config files from BOOT partition."""
    if not boot_dir or not boot_dir.is_dir():
        return []
    out: list[tuple[Path, str]] = []
    for root, dirs, files in os.walk(boot_dir):
        rel_root = Path(root).relative_to(boot_dir)
        if len(rel_root.parts) > 2:
            dirs[:] = []
            continue
        for fname in files:
            low = fname.lower()
            if low.endswith(".dtb") or low in DTB_BOOT_NAMES:
                full = Path(root) / fname
                rel = str(full.relative_to(boot_dir)).replace("\\", "/")
                out.append((full, rel))
    return out


class BackupManagerService:
    def __init__(
        self,
        profile_manager: ProfileManager,
        rom_library: RomLibraryService,
    ) -> None:
        self.profile_manager = profile_manager
        self.rom_library = rom_library
        self._jobs: dict[str, dict[str, Any]] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._jobs_lock = threading.Lock()

    def _resolve_profile_and_base(
        self, rom_root: Optional[str], profile_id: Optional[str]
    ) -> tuple[dict[str, Any], Optional[Path]]:
        if not rom_root or not Path(rom_root).exists():
            prof = (
                self.profile_manager.get_profile(profile_id or "arkos")
                or self.profile_manager.list_profiles()[0]
            )
            return prof, None
        root = Path(rom_root)
        inferred_id, _ = self.profile_manager.infer_profile_for_rom_root(root)
        prof = (
            self.profile_manager.get_profile(profile_id or inferred_id)
            or self.profile_manager.get_profile("arkos")
            or self.profile_manager.list_profiles()[0]
        )
        return prof, self.profile_manager.resolve_rom_base(root, prof)

    def scan_backup_sources(
        self,
        boot_root: Optional[str] = None,
        rom_root: Optional[str] = None,
        profile_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Inspect connected SD card and return modular backup inventory with real sizes."""
        profile, rom_base = self._resolve_profile_and_base(rom_root, profile_id)
        boot_dir = Path(boot_root) if boot_root and Path(boot_root).is_dir() else None

        # 1. DTB & Boot
        dtb_files = _collect_dtb_files(boot_dir)
        dtb_bytes = sum(p.stat().st_size for p, _ in dtb_files if p.is_file())
        boot_cnt, boot_bytes = _scan_dir_stats(boot_dir) if boot_dir else (0, 0)

        # 2. BIOS, Ports, Themes, Savestates
        bios_dir = (rom_base / profile.get("bios_folder", "bios")) if rom_base else None
        ports_dir = (rom_base / profile.get("ports_folder", "ports")) if rom_base else None
        themes_dir = (rom_base / "themes") if rom_base else None
        bgm_dir = (rom_base / "BGM") if rom_base else None
        savestates_dir = (rom_base / "savestates") if rom_base else None

        bios_cnt, bios_bytes = _scan_dir_stats(bios_dir) if bios_dir and bios_dir.is_dir() else (0, 0)
        ports_cnt, ports_bytes = _scan_dir_stats(ports_dir) if ports_dir and ports_dir.is_dir() else (0, 0)
        th_cnt, th_bytes = _scan_dir_stats(themes_dir) if themes_dir and themes_dir.is_dir() else (0, 0)
        bgm_cnt, bgm_bytes = _scan_dir_stats(bgm_dir) if bgm_dir and bgm_dir.is_dir() else (0, 0)
        st_cnt, st_bytes = _scan_dir_stats(savestates_dir) if savestates_dir and savestates_dir.is_dir() else (0, 0)

        # 3. Consoles breakdown (real existing folders from RomLibrary)
        consoles: list[dict[str, Any]] = []
        total_saves_bytes = st_bytes
        if rom_root and rom_base and rom_base.is_dir():
            sys_res = self.rom_library.list_systems(rom_root, profile["id"])
            for s in sys_res.get("systems", []):
                if not s.get("exists") or s.get("id") == "ports":
                    continue
                cdir = rom_base / s["folder"]
                if not cdir.is_dir():
                    continue
                bd = _scan_console_breakdown(cdir, s["id"])
                total_saves_bytes += bd["saves_bytes"]
                consoles.append(
                    {
                        "id": s["id"],
                        "name": s["name"],
                        "folder": s["folder"],
                        "game_count": s.get("game_count", 0),
                        "roms_bytes": bd["roms_bytes"],
                        "images_bytes": bd["images_bytes"],
                        "videos_bytes": bd["videos_bytes"],
                        "saves_bytes": bd["saves_bytes"],
                        "total_bytes": bd["total_bytes"],
                        "file_count": bd["file_count"],
                    }
                )
            consoles.sort(key=lambda c: c["total_bytes"], reverse=True)

        modules = [
            {
                "id": "dtb",
                "name": "Arquivos DTB e Configuração de Boot",
                "available": len(dtb_files) > 0,
                "file_count": len(dtb_files),
                "size_bytes": dtb_bytes,
                "recommended": True,
            },
            {
                "id": "boot",
                "name": "Partição BOOT Completa",
                "available": boot_cnt > 0,
                "file_count": boot_cnt,
                "size_bytes": boot_bytes,
                "recommended": False,
            },
            {
                "id": "bios",
                "name": "Arquivos de BIOS",
                "available": bios_cnt > 0,
                "file_count": bios_cnt,
                "size_bytes": bios_bytes,
                "recommended": True,
            },
            {
                "id": "saves",
                "name": "Saves e Save States",
                "available": total_saves_bytes > 0 or st_cnt > 0,
                "file_count": st_cnt,
                "size_bytes": total_saves_bytes,
                "recommended": True,
            },
            {
                "id": "ports",
                "name": "PortMaster (Ports)",
                "available": ports_cnt > 0,
                "file_count": ports_cnt,
                "size_bytes": ports_bytes,
                "recommended": False,
            },
            {
                "id": "themes",
                "name": "Temas e Música de Fundo (BGM)",
                "available": (th_cnt + bgm_cnt) > 0,
                "file_count": th_cnt + bgm_cnt,
                "size_bytes": th_bytes + bgm_bytes,
                "recommended": False,
            },
        ]

        return {
            "profile_id": profile["id"],
            "profile_name": profile["name"],
            "default_destination": str(get_backups_dir()),
            "modules": modules,
            "consoles": consoles,
        }

    def _update_job(self, job_id: str, **updates: Any) -> None:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            if job:
                job.update(updates)
                job["updated_at"] = time.time()

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._jobs_lock:
            jobs = [dict(j) for j in self._jobs.values()]
        jobs.sort(key=lambda j: j.get("created_at", 0), reverse=True)
        return jobs[:10]

    def cancel_job(self, job_id: str) -> bool:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            ev = self._cancel_events.get(job_id)
            if not job or job.get("status") != "running" or ev is None:
                return False
            ev.set()
            job["stage"] = "cancelling"
            job["updated_at"] = time.time()
            return True

    def dismiss_job(self, job_id: str) -> bool:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            if not job or job.get("status") == "running":
                return False
            del self._jobs[job_id]
            self._cancel_events.pop(job_id, None)
            return True

    def start_backup_job(
        self,
        destination_dir: str,
        backup_name: str = "",
        output_format: str = "folder",  # "folder" | "zip"
        boot_root: Optional[str] = None,
        rom_root: Optional[str] = None,
        profile_id: Optional[str] = None,
        modules: Optional[list[str]] = None,
        console_ids: Optional[list[str]] = None,
        include_images: bool = True,
        include_videos: bool = False,
        hardware_class: str = "unknown",
        hardware_family: str = "",
        os_version: str = "",
    ) -> dict[str, Any]:
        eff_hw = (hardware_family or "").strip() or (hardware_class or "").strip() or "unknown"
        dest_parent = Path(destination_dir or str(get_backups_dir())).resolve()
        dest_parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        safe_name = "".join(c for c in (backup_name or f"R36S_Backup_{stamp}") if c not in '<>:"/\\|?*').strip()
        if not safe_name:
            safe_name = f"R36S_Backup_{stamp}"

        fmt = "zip" if str(output_format).lower() == "zip" else "folder"
        selected_modules = [m.lower() for m in (modules or [])]
        selected_consoles = [c.lower() for c in (console_ids or [])]
        if not selected_modules and not selected_consoles:
            raise ValueError("Selecione pelo menos um módulo ou console para o backup.")

        job_id = uuid.uuid4().hex[:10]
        now = time.time()
        output_path = dest_parent / (f"{safe_name}.zip" if fmt == "zip" else safe_name)
        job = {
            "id": job_id,
            "kind": "backup",
            "title": f"Backup · {safe_name}" + (" (.zip)" if fmt == "zip" else ""),
            "status": "running",
            "stage": "collect",
            "percent": 0,
            "files_done": 0,
            "files_total": 0,
            "bytes_done": 0,
            "bytes_total": 0,
            "speed_bps": 0,
            "eta_seconds": None,
            "output_path": str(output_path),
            "error": "",
            "created_at": now,
            "updated_at": now,
        }
        cancel_event = threading.Event()
        with self._jobs_lock:
            self._jobs[job_id] = job
            self._cancel_events[job_id] = cancel_event

        thread = threading.Thread(
            target=self._run_backup_job,
            args=(
                job_id,
                output_path,
                fmt,
                boot_root,
                rom_root,
                profile_id,
                selected_modules,
                selected_consoles,
                include_images,
                include_videos,
                eff_hw,
                os_version,
                cancel_event,
            ),
            daemon=True,
        )
        thread.start()
        return dict(job)

    def _run_backup_job(
        self,
        job_id: str,
        output_path: Path,
        fmt: str,
        boot_root: Optional[str],
        rom_root: Optional[str],
        profile_id: Optional[str],
        selected_modules: list[str],
        selected_consoles: list[str],
        include_images: bool,
        include_videos: bool,
        hardware_class: str,
        os_version: str,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        ev = cancel_event or threading.Event()
        try:
            profile, rom_base = self._resolve_profile_and_base(rom_root, profile_id)
            boot_dir = Path(boot_root) if boot_root and Path(boot_root).is_dir() else None

            # Collect list of (source_file_path, archive_relative_path)
            plan: list[tuple[Path, str]] = []
            included_modules: list[str] = []
            included_consoles: list[dict[str, Any]] = []
            dtb_names: list[str] = []

            def _add_tree(
                src_dir: Path,
                prefix: str,
                skip_imgs: bool = False,
                skip_vids: bool = False,
                only_saves: bool = False,
                console_id: str = "",
            ) -> int:
                added = 0
                if not src_dir.is_dir():
                    return 0
                for root, _dirs, files in os.walk(src_dir):
                    for fname in files:
                        fp = Path(root) / fname
                        rel = str(fp.relative_to(src_dir)).replace("\\", "/")
                        ext = os.path.splitext(fname.lower())[1]
                        if only_saves and not is_save_file(rel, fname, console_id):
                            continue
                        if skip_imgs and ext in IMAGE_EXTS:
                            continue
                        if skip_vids and ext in VIDEO_EXTS:
                            continue
                        plan.append((fp, f"{prefix}/{rel}"))
                        added += 1
                return added

            if "dtb" in selected_modules and boot_dir:
                for fp, rel in _collect_dtb_files(boot_dir):
                    plan.append((fp, f"dtb/{rel}"))
                    if fp.name.lower().endswith(".dtb"):
                        dtb_names.append(fp.name)
                if dtb_names or any(r.startswith("dtb/") for _, r in plan):
                    included_modules.append("dtb")

            if "boot" in selected_modules and boot_dir:
                if _add_tree(boot_dir, "boot") > 0:
                    included_modules.append("boot")

            if "bios" in selected_modules and rom_base:
                bios_dir = rom_base / profile.get("bios_folder", "bios")
                if _add_tree(bios_dir, "bios") > 0:
                    included_modules.append("bios")

            if "ports" in selected_modules and rom_base:
                ports_dir = rom_base / profile.get("ports_folder", "ports")
                if _add_tree(ports_dir, "ports") > 0:
                    included_modules.append("ports")

            if "themes" in selected_modules and rom_base:
                cnt_t = _add_tree(rom_base / "themes", "themes/themes")
                cnt_b = _add_tree(rom_base / "BGM", "themes/BGM")
                if cnt_t + cnt_b > 0:
                    included_modules.append("themes")

            # Resolve existing console directories for saves and/or ROMs
            sys_map: dict[str, dict[str, Any]] = {}
            if rom_root and rom_base and rom_base.is_dir():
                sys_res = self.rom_library.list_systems(rom_root, profile["id"])
                for s in sys_res.get("systems", []):
                    if s.get("exists") and s.get("id") != "ports":
                        sys_map[s["id"].lower()] = s

            if "saves" in selected_modules and rom_base:
                save_added = _add_tree(rom_base / "savestates", "saves/savestates")
                for cid, s in sys_map.items():
                    save_added += _add_tree(
                        rom_base / s["folder"],
                        f"saves/consoles/{cid}",
                        only_saves=True,
                        console_id=cid,
                    )
                if save_added > 0:
                    included_modules.append("saves")

            for cid in selected_consoles:
                s = sys_map.get(cid)
                if not s or not rom_base:
                    continue
                cdir = rom_base / s["folder"]
                cnt = _add_tree(
                    cdir,
                    f"roms/{cid}",
                    skip_imgs=not include_images,
                    skip_vids=not include_videos,
                )
                if cnt > 0:
                    included_consoles.append(
                        {
                            "id": cid,
                            "name": s["name"],
                            "source_folder": s["folder"],
                            "file_count": cnt,
                        }
                    )

            if not plan:
                raise ValueError("Nenhum arquivo encontrado nos módulos selecionados.")

            total_bytes = sum(p.stat().st_size for p, _ in plan if p.is_file())
            total_files = len(plan)

            # Check free space on destination drive
            free_dst = shutil.disk_usage(output_path.parent).free
            if free_dst < total_bytes + 32 * 1024 * 1024:
                raise OSError(
                    f"Espaço insuficiente no destino: necessários {(total_bytes / 1024**3):.2f} GB, "
                    f"disponíveis {(free_dst / 1024**3):.2f} GB."
                )

            src_os_family = detect_os_family(os_version, profile["id"], boot_root)
            manifest = {
                "schema_version": 2,
                "complete": True,
                "created_at": datetime.now().isoformat(timespec="seconds"),
                "source_profile_id": profile["id"],
                "source_profile_name": profile["name"],
                "source_os_version": os_version,
                "source_os_family": src_os_family,
                "hardware_class": hardware_class,
                "hardware_family": hardware_class,
                "dtb_files": sorted(set(dtb_names)),
                "format": fmt,
                "include_images": include_images,
                "include_videos": include_videos,
                "modules": included_modules,
                "consoles": included_consoles,
                "total_files": total_files,
                "total_bytes": total_bytes,
            }
            manifest_bytes = json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8")

            guide_lines = [
                "# R36Studio Universal Backup Manifest",
                "",
                f"- **Created:** {manifest['created_at']}",
                f"- **Source OS / Profile:** {os_version or profile['name']} (`{profile['id']}`)",
                f"- **Hardware Class:** `{hardware_class}`",
                f"- **Modules:** {', '.join(included_modules) or 'None'}",
                f"- **Consoles:** {', '.join(c['id'] for c in included_consoles) or 'None'}",
                f"- **Total:** {total_files:,} files ({total_bytes / 1024**3:.2f} GB)",
                "",
                "Restore this backup inside **R36Studio -> Backup -> Restaurar Backup** to automatically map console folders to any target R36S OS (ArkOS, ArkOS4Clone, EmuELEC, ROCKNIX, AmberELEC).",
            ]
            guide_bytes = "\n".join(guide_lines).encode("utf-8")

            self._update_job(
                job_id,
                stage="copy",
                files_total=total_files,
                bytes_total=total_bytes,
                percent=0,
            )

            bytes_done = 0
            files_done = 0
            speed_meter = MovingAverageSpeed(window_seconds=5.0)
            t_start = time.monotonic()
            speed_meter.record(0, t_start)
            last_emit = 0.0

            def _emit(force: bool = False) -> None:
                nonlocal last_emit
                now = time.monotonic()
                if not force and (now - last_emit) < 0.2:
                    return
                last_emit = now
                speed = speed_meter.record(bytes_done, now)
                if speed <= 0:
                    elapsed = max(0.05, now - t_start)
                    speed = int(bytes_done / elapsed)
                rem = max(0, total_bytes - bytes_done)
                eta = (rem / speed) if speed > 1024 and total_bytes > 0 else None
                pct = int((bytes_done / total_bytes) * 100) if total_bytes > 0 else int((files_done / max(total_files, 1)) * 100)
                self._update_job(
                    job_id,
                    stage="copy",
                    files_done=files_done,
                    bytes_done=bytes_done,
                    percent=min(99, pct),
                    speed_bps=int(speed),
                    eta_seconds=int(eta) if eta is not None else None,
                )

            if fmt == "zip":
                part_zip = output_path.with_suffix(".zip.part")
                try:
                    with zipfile.ZipFile(part_zip, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
                        for src_fp, arc_rel in plan:
                            if ev.is_set():
                                raise BackupCancelledError("Backup cancelado pelo usuário.")
                            if not src_fp.is_file():
                                continue
                            with src_fp.open("rb") as src_h, zf.open(arc_rel, "w", force_zip64=True) as dst_h:
                                while True:
                                    if ev.is_set():
                                        raise BackupCancelledError("Backup cancelado pelo usuário.")
                                    chunk = src_h.read(COPY_BUFFER_BYTES)
                                    if not chunk:
                                        break
                                    dst_h.write(chunk)
                                    bytes_done += len(chunk)
                                    _emit(False)
                            files_done += 1
                            _emit(False)
                        zf.writestr("RESTORE_GUIDE.md", guide_bytes)
                        zf.writestr(MANIFEST_FILENAME, manifest_bytes)
                    atomic_replace_with_retry(part_zip, output_path)
                except Exception:
                    part_zip.unlink(missing_ok=True)
                    raise
            else:
                output_path.mkdir(parents=True, exist_ok=True)
                made_dirs: set[Path] = {output_path}
                for src_fp, arc_rel in plan:
                    if ev.is_set():
                        raise BackupCancelledError("Backup cancelado pelo usuário.")
                    if not src_fp.is_file():
                        continue
                    dst_fp = output_path / arc_rel
                    ensure_parent_dir_safe(dst_fp, made_dirs, base_root=output_path)
                    tmp_fp = make_tmp_path(dst_fp)
                    try:
                        with src_fp.open("rb") as src_h, tmp_fp.open("wb") as dst_h:
                            while True:
                                if ev.is_set():
                                    raise BackupCancelledError("Backup cancelado pelo usuário.")
                                chunk = src_h.read(COPY_BUFFER_BYTES)
                                if not chunk:
                                    break
                                dst_h.write(chunk)
                                bytes_done += len(chunk)
                                _emit(False)
                        atomic_replace_with_retry(tmp_fp, dst_fp)
                    except Exception:
                        tmp_fp.unlink(missing_ok=True)
                        raise
                    files_done += 1
                    _emit(False)
                # Write manifest LAST (atomically + fsync) so interrupted folder backups are clearly incomplete
                atomic_write_bytes(output_path / "RESTORE_GUIDE.md", guide_bytes, do_fsync=False)
                atomic_write_bytes(output_path / MANIFEST_FILENAME, manifest_bytes, do_fsync=True)

            _emit(True)
            self._update_job(
                job_id,
                status="completed",
                stage="done",
                percent=100,
                speed_bps=0,
                eta_seconds=None,
            )
        except BackupCancelledError:
            self._update_job(
                job_id,
                status="cancelled",
                stage="cancelled",
                error="",
                speed_bps=0,
                eta_seconds=None,
            )
        except Exception as exc:
            self._update_job(job_id, status="failed", error=str(exc), speed_bps=0, eta_seconds=None)

    def inspect_backup_source(self, source_path: str) -> dict[str, Any]:
        """Inspect a backup folder OR .zip archive and list its restorable modules and consoles."""
        src = Path(source_path)
        if not src.exists():
            raise FileNotFoundError(f"Backup não encontrado: {source_path}")

        manifest: Optional[dict[str, Any]] = None
        is_zip = src.is_file() and src.suffix.lower() == ".zip"

        if is_zip:
            with zipfile.ZipFile(src, "r") as zf:
                names = [m.filename.replace("\\", "/") for m in zf.infolist() if not m.is_dir()]
                if MANIFEST_FILENAME in names:
                    manifest = json.loads(zf.read(MANIFEST_FILENAME).decode("utf-8"))
                mod_sizes: dict[str, int] = {}
                mod_counts: dict[str, int] = {}
                con_sizes: dict[str, int] = {}
                con_counts: dict[str, int] = {}
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    parts = Path(info.filename.replace("\\", "/")).parts
                    if not parts:
                        continue
                    top = parts[0].lower()
                    if top in {"dtb", "boot", "bios", "saves", "ports", "themes"}:
                        mod_sizes[top] = mod_sizes.get(top, 0) + info.file_size
                        mod_counts[top] = mod_counts.get(top, 0) + 1
                    elif top == "roms" and len(parts) >= 3:
                        cid = parts[1].lower()
                        con_sizes[cid] = con_sizes.get(cid, 0) + info.file_size
                        con_counts[cid] = con_counts.get(cid, 0) + 1
        elif src.is_dir():
            mfile = src / MANIFEST_FILENAME
            if mfile.is_file():
                manifest = json.loads(mfile.read_text(encoding="utf-8"))
            mod_sizes = {}
            mod_counts = {}
            con_sizes = {}
            con_counts = {}
            for top in ("dtb", "boot", "bios", "saves", "ports", "themes"):
                tdir = src / top
                if tdir.is_dir():
                    cnt, sz = _scan_dir_stats(tdir)
                    if cnt > 0:
                        mod_counts[top] = cnt
                        mod_sizes[top] = sz
            roms_sub = src / "roms"
            if roms_sub.is_dir():
                for child in roms_sub.iterdir():
                    if child.is_dir():
                        cnt, sz = _scan_dir_stats(child)
                        if cnt > 0:
                            con_counts[child.name.lower()] = cnt
                            con_sizes[child.name.lower()] = sz
            else:
                # Recognize plain backup folders across ALL OS profiles (ArkOS, ROCKNIX, AmberELEC, EmuELEC)
                catalog_ids: set[str] = set()
                for prof in self.profile_manager.list_profiles():
                    for s in prof.get("systems", []):
                        sid = str(s.get("id") or "").lower()
                        sfold = str(s.get("folder") or "").lower()
                        if sid:
                            catalog_ids.add(sid)
                        if sfold:
                            catalog_ids.add(sfold)
                for child in src.iterdir():
                    if child.is_dir() and child.name.lower() in catalog_ids and child.name.lower() != "ports":
                        cnt, sz = _scan_dir_stats(child)
                        if cnt > 0:
                            con_counts[child.name.lower()] = cnt
                            con_sizes[child.name.lower()] = sz
        else:
            raise ValueError("Selecione uma pasta de backup ou um arquivo .zip válido.")

        mod_labels = {
            "dtb": "Arquivos DTB e Boot",
            "boot": "Partição BOOT Completa",
            "bios": "Arquivos de BIOS",
            "saves": "Saves e Save States",
            "ports": "PortMaster (Ports)",
            "themes": "Temas e BGM",
        }
        modules_out = [
            {
                "id": mid,
                "name": mod_labels[mid],
                "file_count": mod_counts[mid],
                "size_bytes": mod_sizes[mid],
            }
            for mid in ("dtb", "boot", "bios", "saves", "ports", "themes")
            if mid in mod_counts
        ]
        manifest_con_names = {
            c["id"].lower(): c.get("name", c["id"]) for c in (manifest.get("consoles", []) if manifest else [])
        }
        consoles_out = [
            {
                "id": cid,
                "name": manifest_con_names.get(cid, cid.upper()),
                "file_count": con_counts[cid],
                "size_bytes": con_sizes[cid],
            }
            for cid in sorted(con_counts.keys())
        ]

        raw_hw = (
            (manifest.get("hardware_family") or manifest.get("hardware_class") or "unknown")
            if manifest
            else "unknown"
        )
        inferred_from_dtb = False
        hardware_confidence = "manifest" if raw_hw not in UNTRUSTED_HW_STATES else "low"

        # Retroactive DTB inference for legacy backups saved with hardware_class="unknown"
        if raw_hw in UNTRUSTED_HW_STATES:
            inferred_hw, inferred_conf = self._infer_hardware_from_backup_dtbs(src, is_zip)
            if inferred_hw not in UNTRUSTED_HW_STATES:
                raw_hw = inferred_hw
                inferred_from_dtb = True
                hardware_confidence = inferred_conf

        src_os_version = (
            (manifest.get("source_os_version") or "")
            if manifest
            else ""
        )
        src_profile_id = (manifest.get("source_profile_id") or "") if manifest else ""
        src_os_family = (
            (manifest.get("source_os_family") or "")
            if manifest
            else ""
        )
        if not src_os_family or src_os_family == "unknown":
            boot_sub = str(src / "boot") if (not is_zip and (src / "boot").is_dir()) else None
            src_os_family = detect_os_family(src_os_version, src_profile_id, boot_sub)

        incomplete_backup = False
        if manifest is not None and manifest.get("complete") is False:
            incomplete_backup = True
        elif not is_zip and manifest is None:
            has_r36_layout = (src / "roms").is_dir() or (src / "RESTORE_GUIDE.md").is_file() or any(
                (src / top).is_dir() for top in ("dtb", "boot", "bios", "saves", "ports", "themes")
            )
            has_orphan_tmp = any(p.name.endswith(TMP_SUFFIX) for p in src.rglob(f"*{TMP_SUFFIX}"))
            if has_r36_layout or has_orphan_tmp:
                incomplete_backup = True

        return {
            "source_path": str(src),
            "format": "zip" if is_zip else "folder",
            "has_manifest": manifest is not None,
            "incomplete_backup": incomplete_backup,
            "created_at": manifest.get("created_at", "") if manifest else "",
            "source_os": (src_os_version or (manifest.get("source_profile_name") if manifest else "") or ""),
            "source_os_family": src_os_family,
            "hardware_class": raw_hw,
            "hardware_family": raw_hw,
            "inferred_from_dtb": inferred_from_dtb,
            "hardware_confidence": hardware_confidence,
            "dtb_files": manifest.get("dtb_files", []) if manifest else [],
            "modules": modules_out,
            "consoles": consoles_out,
            "total_bytes": sum(m["size_bytes"] for m in modules_out) + sum(c["size_bytes"] for c in consoles_out),
        }

    @staticmethod
    def _infer_hardware_from_backup_dtbs(src: Path, is_zip: bool) -> tuple[str, str]:
        """Inspect .dtb binaries inside a legacy backup folder or ZIP to recover hardware family."""
        dtb_blobs: list[tuple[str, bytes]] = []
        try:
            if is_zip:
                with zipfile.ZipFile(src, "r") as zf:
                    for info in zf.infolist():
                        if info.is_dir() or info.file_size <= 0 or info.file_size > 2 * 1024 * 1024:
                            continue
                        norm = info.filename.replace("\\", "/")
                        parts = Path(norm).parts
                        if len(parts) >= 2 and parts[0].lower() in {"dtb", "boot"} and parts[-1].lower().endswith(".dtb"):
                            dtb_blobs.append((parts[-1], zf.read(info)))
                            if len(dtb_blobs) >= 6:
                                break
            elif src.is_dir():
                for sub in ("dtb", "boot"):
                    sdir = src / sub
                    if not sdir.is_dir():
                        continue
                    for p in sorted(sdir.glob("*.dtb")):
                        if p.is_file() and 0 < p.stat().st_size <= 2 * 1024 * 1024:
                            dtb_blobs.append((p.name, p.read_bytes()))
                            if len(dtb_blobs) >= 6:
                                break
        except Exception:
            return "unknown", "low"

        if not dtb_blobs:
            return "unknown", "low"

        analyzer = DtbAnalyzer()
        families: set[str] = set()
        best_conf = "low"
        for fname, raw in dtb_blobs:
            try:
                res = analyzer.analyze_dtb_bytes(fname, raw)
                fam = str(res.get("hardware_family") or "unknown")
                mtype = str((res.get("dtb") or {}).get("match_type") or "")
                if fam not in UNTRUSTED_HW_STATES:
                    families.add(fam)
                    if mtype == "exact_md5":
                        best_conf = "high"
                    elif best_conf != "high":
                        best_conf = "medium"
            except Exception:
                continue

        if len(families) == 1:
            return next(iter(families)), best_conf
        if len(families) > 1:
            return "ambiguous", "low"
        return "unknown", "low"

    def start_restore_job(
        self,
        source_path: str,
        boot_root: Optional[str] = None,
        rom_root: Optional[str] = None,
        profile_id: Optional[str] = None,
        modules: Optional[list[str]] = None,
        console_ids: Optional[list[str]] = None,
        target_hardware_class: str = "unknown",
        target_hardware_family: str = "",
        target_os_version: str = "",
        target_os_family: str = "",
        allow_hardware_mismatch: bool = False,
        expected_rom_media_token: str = "",
        expected_boot_media_token: str = "",
        resume: bool = True,
    ) -> dict[str, Any]:
        info = self.inspect_backup_source(source_path)
        selected_modules = [m.lower() for m in (modules or [])]
        selected_consoles = [c.lower() for c in (console_ids or [])]
        if not selected_modules and not selected_consoles:
            raise ValueError("Selecione pelo menos um módulo ou console para restaurar.")

        # Media-session guard (fail-closed): abort with MediaMismatchError (HTTP 409) if identity missing or swapped
        if expected_rom_media_token.strip() and rom_root:
            cur_rom = get_volume_identity(rom_root)
            if (
                not cur_rom["exists"]
                or not cur_rom.get("identity_valid", bool(cur_rom.get("media_token")))
                or cur_rom["media_token"] != expected_rom_media_token.strip()
            ):
                raise MediaMismatchError(
                    "O cartão SD de destino (ROMs) foi desconectado, trocado ou teve erro na leitura de identidade. "
                    "Reescaneie o cartão antes de restaurar."
                )
        if expected_boot_media_token.strip() and boot_root:
            cur_boot = get_volume_identity(boot_root)
            if (
                not cur_boot["exists"]
                or not cur_boot.get("identity_valid", bool(cur_boot.get("media_token")))
                or cur_boot["media_token"] != expected_boot_media_token.strip()
            ):
                raise MediaMismatchError(
                    "A partição BOOT do cartão SD foi desconectada, trocada ou teve erro na leitura de identidade. "
                    "Reescaneie o cartão antes de restaurar."
                )

        # Dual Fail-Safe guard for DTB / Boot restoration: checks BOTH Hardware Family AND OS Family.
        # Portable data modules (roms, saves, bios, ports, themes) are NEVER blocked by this guard.
        if not allow_hardware_mismatch and any(m in selected_modules for m in ("dtb", "boot")):
            src_hw = str(info.get("hardware_family") or info.get("hardware_class") or "unknown").strip()
            tgt_hw = (target_hardware_family or "").strip() or (target_hardware_class or "").strip() or "unknown"

            if src_hw in UNTRUSTED_HW_STATES or tgt_hw in UNTRUSTED_HW_STATES:
                raise ValueError(
                    f"Trava de segurança (fail-safe): não é permitido restaurar Boot/DTB automaticamente quando "
                    f"o hardware de origem ('{src_hw}') ou destino ('{tgt_hw}') não está confirmado. "
                    "Desmarque Boot/DTB para restaurar apenas jogos, BIOS, saves e ports com segurança."
                )
            if src_hw != tgt_hw:
                raise ValueError(
                    f"Trava de segurança: este backup de Boot/DTB é de '{src_hw}', mas o cartão conectado é '{tgt_hw}'. "
                    "Desmarque Boot/DTB para restaurar apenas jogos, BIOS, saves e ports com segurança."
                )

            src_os = str(info.get("source_os_family") or "unknown").strip().lower()
            tgt_os = (target_os_family or "").strip().lower() or detect_os_family(
                target_os_version, profile_id or "", boot_root
            )
            if src_os in {"", "unknown"} or tgt_os in {"", "unknown"}:
                raise ValueError(
                    f"Trava de segurança (fail-safe): o sistema operacional de origem ('{src_os or 'unknown'}') "
                    f"ou destino ('{tgt_os or 'unknown'}') não foi identificado — restauração de Boot/DTB bloqueada "
                    "para evitar misturar kernels incompatíveis. Desmarque Boot/DTB para restaurar jogos e saves."
                )
            if src_os != tgt_os:
                raise ValueError(
                    f"Trava de segurança: este backup de Boot/DTB é do sistema '{src_os}', mas o cartão conectado "
                    f"está com '{tgt_os}'. Mesmo no mesmo aparelho, restaurar Boot/DTB entre sistemas diferentes "
                    "causa tela preta ou falha de boot. Desmarque Boot/DTB para restaurar apenas jogos, BIOS e saves."
                )

        job_id = uuid.uuid4().hex[:10]
        now = time.time()
        job = {
            "id": job_id,
            "kind": "restore",
            "title": f"Restauração · {Path(source_path).name}",
            "status": "running",
            "stage": "copy",
            "percent": 0,
            "files_done": 0,
            "files_total": 0,
            "bytes_done": 0,
            "bytes_total": 0,
            "speed_bps": 0,
            "eta_seconds": None,
            "output_path": rom_root or boot_root or "",
            "skipped_resumed_count": 0,
            "failed_count": 0,
            "failed_files": [],
            "warning": "",
            "error": "",
            "created_at": now,
            "updated_at": now,
        }
        cancel_event = threading.Event()
        with self._jobs_lock:
            self._jobs[job_id] = job
            self._cancel_events[job_id] = cancel_event

        initial_rom_token = (
            expected_rom_media_token.strip()
            or (get_volume_identity(rom_root)["media_token"] if rom_root else "")
        )
        initial_boot_token = (
            expected_boot_media_token.strip()
            or (get_volume_identity(boot_root)["media_token"] if boot_root else "")
        )

        thread = threading.Thread(
            target=self._run_restore_job,
            args=(
                job_id,
                Path(source_path),
                boot_root,
                rom_root,
                profile_id,
                selected_modules,
                selected_consoles,
                initial_rom_token,
                initial_boot_token,
                resume,
                cancel_event,
            ),
            daemon=True,
        )
        thread.start()
        return dict(job)

    def _run_restore_job(
        self,
        job_id: str,
        src: Path,
        boot_root: Optional[str],
        rom_root: Optional[str],
        profile_id: Optional[str],
        selected_modules: list[str],
        selected_consoles: list[str],
        expected_rom_token: str = "",
        expected_boot_token: str = "",
        resume: bool = True,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        ev = cancel_event or threading.Event()
        checkpoint_path: Optional[Path] = None
        checkpoint_done: dict[str, int] = {}
        pending_batch: list[tuple[str, Path, int]] = []
        pending_batch_bytes = 0
        restore_signature = ""

        def _flush_checkpoint_batch() -> None:
            nonlocal pending_batch_bytes
            if not pending_batch:
                return
            committed_any = False
            for rk, dp, sz in pending_batch:
                if fsync_file_with_retry(dp):
                    checkpoint_done[rk] = sz
                    committed_any = True
            pending_batch.clear()
            pending_batch_bytes = 0
            if checkpoint_path is not None and committed_any:
                payload = json.dumps(
                    {
                        "version": 1,
                        "signature": restore_signature,
                        "updated_at": time.time(),
                        "done": checkpoint_done,
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                atomic_write_bytes(checkpoint_path, payload, do_fsync=True)

        try:
            profile, rom_base = self._resolve_profile_and_base(rom_root, profile_id)
            boot_dir = Path(boot_root) if boot_root and Path(boot_root).is_dir() else None
            sys_folder_map = {s["id"].lower(): s["folder"] for s in profile.get("systems", [])}
            last_media_check = time.monotonic()

            def _verify_media_in_flight(force: bool = False) -> None:
                nonlocal last_media_check
                now_m = time.monotonic()
                if not force and (now_m - last_media_check) < 1.0:
                    return
                last_media_check = now_m
                if expected_rom_token and rom_root:
                    cur = get_volume_identity(rom_root)
                    if (
                        not cur["exists"]
                        or not cur.get("identity_valid", bool(cur.get("media_token")))
                        or cur["media_token"] != expected_rom_token
                    ):
                        raise MediaMismatchError(
                            "Cartão SD (ROMs) foi removido ou trocado durante a restauração! Operação interrompida."
                        )
                if expected_boot_token and boot_root:
                    cur_b = get_volume_identity(boot_root)
                    if (
                        not cur_b["exists"]
                        or not cur_b.get("identity_valid", bool(cur_b.get("media_token")))
                        or cur_b["media_token"] != expected_boot_token
                    ):
                        raise MediaMismatchError(
                            "Partição BOOT foi removida ou trocada durante a restauração! Operação interrompida."
                        )

            def _map_dest(rel_parts: tuple[str, ...]) -> Optional[tuple[Path, str]]:
                if not rel_parts:
                    return None
                top = rel_parts[0].lower()
                rest = rel_parts[1:]
                if not rest:
                    return None
                if top in {"dtb", "boot"} and top in selected_modules:
                    if not boot_dir:
                        return None
                    return boot_dir / Path(*rest), "boot"
                if not rom_base:
                    return None
                if top == "bios" and "bios" in selected_modules:
                    return rom_base / profile.get("bios_folder", "bios") / Path(*rest), "rom"
                if top == "ports" and "ports" in selected_modules:
                    return rom_base / profile.get("ports_folder", "ports") / Path(*rest), "rom"
                if top == "themes" and "themes" in selected_modules:
                    if rest[0].lower() in {"themes", "bgm"}:
                        return rom_base / Path(*rest), "rom"
                    return rom_base / "themes" / Path(*rest), "rom"
                if top == "saves" and "saves" in selected_modules:
                    if rest[0].lower() == "savestates":
                        return rom_base / Path(*rest), "rom"
                    if rest[0].lower() == "consoles" and len(rest) >= 3:
                        cid = rest[1].lower()
                        target_folder = sys_folder_map.get(cid, cid)
                        return rom_base / target_folder / Path(*rest[2:]), "rom"
                    return None
                if top == "roms" and len(rest) >= 2:
                    cid = rest[0].lower()
                    if cid in selected_consoles:
                        target_folder = sys_folder_map.get(cid, cid)
                        return rom_base / target_folder / Path(*rest[1:]), "rom"
                if top in selected_consoles:
                    target_folder = sys_folder_map.get(top, top)
                    return rom_base / target_folder / Path(*rest), "rom"
                return None

            is_zip = src.is_file() and src.suffix.lower() == ".zip"
            restore_signature = hashlib.sha256(
                json.dumps(
                    {
                        "source": str(src.resolve()),
                        "is_zip": is_zip,
                        "modules": sorted(selected_modules),
                        "consoles": sorted(selected_consoles),
                    },
                    sort_keys=True,
                ).encode("utf-8")
            ).hexdigest()[:16]

            if rom_root and Path(rom_root).is_dir():
                checkpoint_path = Path(rom_root) / CHECKPOINT_FILENAME
            elif boot_dir is not None:
                checkpoint_path = boot_dir / CHECKPOINT_FILENAME

            if resume and checkpoint_path is not None and checkpoint_path.is_file():
                try:
                    cp_data = json.loads(checkpoint_path.read_text(encoding="utf-8"))
                    if cp_data.get("signature") == restore_signature and isinstance(cp_data.get("done"), dict):
                        checkpoint_done = {str(k): int(v) for k, v in cp_data["done"].items()}
                except Exception:
                    checkpoint_done = {}

            # Plan entries uniformly for both ZIP and folder sources: (rel_key, src_item, dest_path, size_bytes, target_kind)
            plan_entries: list[tuple[str, Any, Path, int, str]] = []
            zf_handle: Optional[zipfile.ZipFile] = None
            try:
                if is_zip:
                    zf_handle = zipfile.ZipFile(src, "r")
                    for info in zf_handle.infolist():
                        if info.is_dir():
                            continue
                        norm_rel = info.filename.replace("\\", "/")
                        parts = tuple(p for p in Path(norm_rel).parts if p not in {"", ".", "..", "/"})
                        mapped = _map_dest(parts)
                        if mapped:
                            dest, tkind = mapped
                            plan_entries.append((norm_rel, info, dest, int(info.file_size), tkind))
                else:
                    for root, _dirs, files in os.walk(src):
                        for fname in files:
                            if fname.endswith(TMP_SUFFIX):
                                continue
                            fp = Path(root) / fname
                            rel_posix = str(fp.relative_to(src)).replace("\\", "/")
                            parts = tuple(p for p in fp.relative_to(src).parts if p not in {"", ".", ".."})
                            mapped = _map_dest(parts)
                            if mapped and fp.is_file():
                                dest, tkind = mapped
                                plan_entries.append((rel_posix, fp, dest, int(fp.stat().st_size), tkind))

                # Sweep orphan *.r36tmp left by crashes/unplugs in target parent directories before checking resume
                target_parents = {dest.parent for _, _, dest, _, _ in plan_entries}
                cleanup_orphan_tmp_files(target_parents)

                def _is_resumable(rel_key: str, dest: Path, expected_size: int) -> bool:
                    if not resume:
                        return False
                    cp_sz = checkpoint_done.get(rel_key)
                    if cp_sz is None or cp_sz != expected_size:
                        return False
                    if make_tmp_path(dest).exists():
                        return False
                    try:
                        return dest.is_file() and dest.stat().st_size == expected_size
                    except OSError:
                        return False

                # Free-space pre-check per destination volume (+64 MiB safety margin) before writing a single byte
                needed_by_kind: dict[str, int] = {"rom": 0, "boot": 0}
                for rel_key, _item, dest, sz, tkind in plan_entries:
                    if _is_resumable(rel_key, dest, sz):
                        continue
                    existing_sz = 0
                    try:
                        if dest.is_file():
                            existing_sz = dest.stat().st_size
                    except OSError:
                        existing_sz = 0
                    # Atomic copy temporarily needs sz bytes alongside existing file during replace
                    needed_by_kind[tkind] = needed_by_kind.get(tkind, 0) + max(sz - existing_sz, 0)

                if needed_by_kind["rom"] > 0 and rom_root:
                    fits, free_b, req_b = check_free_space(Path(rom_root), needed_by_kind["rom"], RESTORE_SPACE_MARGIN_BYTES)
                    if not fits:
                        raise OSError(
                            f"Espaço insuficiente no cartão SD (ROMs): necessários {req_b / 1024**3:.2f} GB "
                            f"(incluindo margem de 64 MB), disponíveis {free_b / 1024**3:.2f} GB."
                        )
                if needed_by_kind["boot"] > 0 and boot_dir is not None:
                    fits, free_b, req_b = check_free_space(boot_dir, needed_by_kind["boot"], 8 * 1024 * 1024)
                    if not fits:
                        raise OSError(
                            f"Espaço insuficiente na partição BOOT: necessários {req_b / 1024**2:.1f} MB, "
                            f"disponíveis {free_b / 1024**2:.1f} MB."
                        )

                total_files = len(plan_entries)
                total_bytes = sum(sz for _, _, _, sz, _ in plan_entries)
                bytes_done = 0
                session_copied_bytes = 0
                files_done = 0
                skipped_resumed_count = 0
                failed_count = 0
                failed_files: list[dict[str, str]] = []
                made_dirs: set[Path] = set()
                if rom_base is not None and rom_base.is_dir():
                    made_dirs.add(rom_base)
                if boot_dir is not None and boot_dir.is_dir():
                    made_dirs.add(boot_dir)

                speed_meter = MovingAverageSpeed(window_seconds=5.0)
                t_start = time.monotonic()
                speed_meter.record(0, t_start)
                last_emit = 0.0

                def _emit(force: bool = False) -> None:
                    nonlocal last_emit
                    now = time.monotonic()
                    if not force and (now - last_emit) < 0.2:
                        return
                    last_emit = now
                    speed = speed_meter.record(session_copied_bytes, now)
                    if speed <= 0 and session_copied_bytes > 0:
                        elapsed = max(0.05, now - t_start)
                        speed = int(session_copied_bytes / elapsed)
                    rem = max(0, total_bytes - bytes_done)
                    eta = (rem / speed) if speed > 1024 and total_bytes > 0 else None
                    pct = (
                        int((bytes_done / total_bytes) * 100)
                        if total_bytes > 0
                        else int((files_done / max(total_files, 1)) * 100)
                    )
                    self._update_job(
                        job_id,
                        files_done=files_done,
                        files_total=total_files,
                        bytes_done=bytes_done,
                        bytes_total=total_bytes,
                        skipped_resumed_count=skipped_resumed_count,
                        failed_count=failed_count,
                        percent=min(99, pct),
                        speed_bps=int(speed),
                        eta_seconds=int(eta) if eta is not None else None,
                    )

                _emit(True)

                for rel_key, item, dest, sz, tkind in plan_entries:
                    if ev.is_set():
                        raise BackupCancelledError("Restauração cancelada pelo usuário.")
                    _verify_media_in_flight(False)

                    if _is_resumable(rel_key, dest, sz):
                        skipped_resumed_count += 1
                        files_done += 1
                        bytes_done += sz
                        _emit(False)
                        continue

                    base_root = boot_dir if tkind == "boot" else rom_base
                    tmp_path = make_tmp_path(dest)
                    try:
                        ensure_parent_dir_safe(dest, made_dirs, base_root=base_root)
                        if is_zip and zf_handle is not None:
                            with zf_handle.open(item, "r") as sh, tmp_path.open("wb") as dh:
                                while True:
                                    if ev.is_set():
                                        raise BackupCancelledError("Restauração cancelada pelo usuário.")
                                    chunk = sh.read(COPY_BUFFER_BYTES)
                                    if not chunk:
                                        break
                                    dh.write(chunk)
                                    n = len(chunk)
                                    bytes_done += n
                                    session_copied_bytes += n
                                    _emit(False)
                                dh.flush()
                        else:
                            with item.open("rb") as sh, tmp_path.open("wb") as dh:
                                while True:
                                    if ev.is_set():
                                        raise BackupCancelledError("Restauração cancelada pelo usuário.")
                                    chunk = sh.read(COPY_BUFFER_BYTES)
                                    if not chunk:
                                        break
                                    dh.write(chunk)
                                    n = len(chunk)
                                    bytes_done += n
                                    session_copied_bytes += n
                                    _emit(False)
                                dh.flush()

                        atomic_replace_with_retry(tmp_path, dest)
                        files_done += 1
                        pending_batch.append((rel_key, dest, sz))
                        pending_batch_bytes += sz
                        if (
                            len(pending_batch) >= CHECKPOINT_BATCH_FILES
                            or pending_batch_bytes >= CHECKPOINT_BATCH_BYTES
                            or sz >= CHECKPOINT_SINGLE_LARGE_BYTES
                        ):
                            _flush_checkpoint_batch()
                        _emit(False)
                    except (BackupCancelledError, MediaMismatchError):
                        tmp_path.unlink(missing_ok=True)
                        raise
                    except OSError as exc:
                        tmp_path.unlink(missing_ok=True)
                        if is_disk_full_error(exc):
                            raise
                        # Distinguish real per-file conflict (e.g. WinError 183) from mid-transfer SD unplug
                        _verify_media_in_flight(force=True)
                        failed_count += 1
                        if len(failed_files) < MAX_RECORDED_FAILED_FILES:
                            failed_files.append({"file": str(dest), "error": str(exc)})
                        _emit(False)
                    except Exception as exc:
                        tmp_path.unlink(missing_ok=True)
                        failed_count += 1
                        if len(failed_files) < MAX_RECORDED_FAILED_FILES:
                            failed_files.append({"file": str(dest), "error": str(exc)})
                        _emit(False)

                _flush_checkpoint_batch()
            finally:
                if zf_handle is not None:
                    zf_handle.close()

            if rom_root:
                self.rom_library.invalidate_cache()
            _emit(True)

            if failed_count == 0:
                if checkpoint_path is not None:
                    checkpoint_path.unlink(missing_ok=True)
                self._update_job(
                    job_id,
                    status="completed",
                    stage="done",
                    percent=100,
                    skipped_resumed_count=skipped_resumed_count,
                    failed_count=0,
                    failed_files=[],
                    warning="",
                    speed_bps=0,
                    eta_seconds=None,
                )
            elif files_done > 0:
                first_err = failed_files[0]["error"] if failed_files else "conflito de arquivo"
                self._update_job(
                    job_id,
                    status="completed",
                    stage="done",
                    percent=100,
                    skipped_resumed_count=skipped_resumed_count,
                    failed_count=failed_count,
                    failed_files=failed_files,
                    warning=(
                        f"Restauração concluída com {failed_count} conflito(s)/erro(s) isolado(s) "
                        f"(ex.: {first_err}). Os demais {files_done} arquivo(s) foram restaurados."
                    ),
                    speed_bps=0,
                    eta_seconds=None,
                )
            else:
                first_err = failed_files[0]["error"] if failed_files else "Falha ao restaurar arquivos."
                self._update_job(
                    job_id,
                    status="failed",
                    stage="failed",
                    error=first_err,
                    failed_count=failed_count,
                    failed_files=failed_files,
                    speed_bps=0,
                    eta_seconds=None,
                )
        except BackupCancelledError:
            try:
                _flush_checkpoint_batch()
            except OSError:
                pass
            self._update_job(
                job_id,
                status="cancelled",
                stage="cancelled",
                error="",
                speed_bps=0,
                eta_seconds=None,
            )
        except Exception as exc:
            self._update_job(job_id, status="failed", error=str(exc), speed_bps=0, eta_seconds=None)
