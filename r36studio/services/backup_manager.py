"""Universal modular Backup & Restore service for R36S (cross-OS, folder or ZIP64)."""

from __future__ import annotations

import json
import os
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
UNTRUSTED_HW_STATES = {"", "unknown", "ambiguous"}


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


def detect_os_family(
    os_version: str = "",
    profile_id: str = "",
    boot_root: Optional[str] = None,
) -> str:
    """Identify canonical OS family (darkos, arkos, rocknix, pan4elec, amberelec, emuelec, or unknown).

    Never guesses ArkOS vs dArkOS solely from profile_id='arkos' or a generic boot.ini,
    keeping fail-safe protection intact when the exact OS is unknown.
    """
    ver = (os_version or "").strip().lower()
    if ver:
        if "darkos" in ver:
            return "darkos"
        if "arkos" in ver:
            return "arkos"
        if "rocknix" in ver:
            return "rocknix"
        if "pan4elec" in ver or "p4elec" in ver:
            return "pan4elec"
        if "amberelec" in ver:
            return "amberelec"
        if "emuelec" in ver:
            return "emuelec"

    if boot_root:
        bdir = Path(boot_root)
        if bdir.is_dir():
            for rel in ("extlinux/extlinux.conf", "boot.ini"):
                cfg = bdir / rel
                if cfg.is_file():
                    try:
                        txt = cfg.read_text(encoding="utf-8", errors="ignore").lower()
                        if "darkos" in txt:
                            return "darkos"
                        if "rocknix" in txt:
                            return "rocknix"
                        if "pan4elec" in txt or "p4elec" in txt:
                            return "pan4elec"
                        if "amberelec" in txt:
                            return "amberelec"
                        if "emuelec" in txt:
                            return "emuelec"
                        if "arkos" in txt:
                            return "arkos"
                    except OSError:
                        pass
            if (bdir / "KERNEL").is_file() and (bdir / "SYSTEM").is_file():
                if (bdir / "ee_version").exists() or any(bdir.glob("*emuelec*")):
                    return "emuelec"
                if any("rocknix" in p.name.lower() for p in bdir.iterdir() if p.is_file()):
                    return "rocknix"
                if any("amberelec" in p.name.lower() for p in bdir.iterdir() if p.is_file()):
                    return "amberelec"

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

    def dismiss_job(self, job_id: str) -> bool:
        with self._jobs_lock:
            job = self._jobs.get(job_id)
            if not job or job.get("status") == "running":
                return False
            del self._jobs[job_id]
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
        with self._jobs_lock:
            self._jobs[job_id] = job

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
    ) -> None:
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
            t_start = time.monotonic()
            last_emit = 0.0

            def _emit(force: bool = False) -> None:
                nonlocal last_emit
                now = time.monotonic()
                if not force and (now - last_emit) < 0.2:
                    return
                last_emit = now
                elapsed = max(0.05, now - t_start)
                speed = bytes_done / elapsed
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
                        zf.writestr(MANIFEST_FILENAME, manifest_bytes)
                        zf.writestr("RESTORE_GUIDE.md", guide_bytes)
                        for src_fp, arc_rel in plan:
                            if not src_fp.is_file():
                                continue
                            with src_fp.open("rb") as src_h, zf.open(arc_rel, "w", force_zip64=True) as dst_h:
                                while True:
                                    chunk = src_h.read(256 * 1024)
                                    if not chunk:
                                        break
                                    dst_h.write(chunk)
                                    bytes_done += len(chunk)
                                    _emit(False)
                            files_done += 1
                            _emit(False)
                    os.replace(part_zip, output_path)
                except Exception:
                    part_zip.unlink(missing_ok=True)
                    raise
            else:
                output_path.mkdir(parents=True, exist_ok=True)
                (output_path / MANIFEST_FILENAME).write_bytes(manifest_bytes)
                (output_path / "RESTORE_GUIDE.md").write_bytes(guide_bytes)
                for src_fp, arc_rel in plan:
                    if not src_fp.is_file():
                        continue
                    dst_fp = output_path / arc_rel
                    dst_fp.parent.mkdir(parents=True, exist_ok=True)
                    with src_fp.open("rb") as src_h, dst_fp.open("wb") as dst_h:
                        while True:
                            chunk = src_h.read(256 * 1024)
                            if not chunk:
                                break
                            dst_h.write(chunk)
                            bytes_done += len(chunk)
                            _emit(False)
                    files_done += 1
                    _emit(False)

            _emit(True)
            self._update_job(
                job_id,
                status="completed",
                stage="done",
                percent=100,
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

        return {
            "source_path": str(src),
            "format": "zip" if is_zip else "folder",
            "has_manifest": manifest is not None,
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
            "error": "",
            "created_at": now,
            "updated_at": now,
        }
        with self._jobs_lock:
            self._jobs[job_id] = job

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
    ) -> None:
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

            def _map_dest(rel_parts: tuple[str, ...]) -> Optional[Path]:
                if not rel_parts:
                    return None
                top = rel_parts[0].lower()
                rest = rel_parts[1:]
                if not rest:
                    return None
                if top in {"dtb", "boot"} and top in selected_modules:
                    if not boot_dir:
                        return None
                    return boot_dir / Path(*rest)
                if not rom_base:
                    return None
                if top == "bios" and "bios" in selected_modules:
                    return rom_base / profile.get("bios_folder", "bios") / Path(*rest)
                if top == "ports" and "ports" in selected_modules:
                    return rom_base / profile.get("ports_folder", "ports") / Path(*rest)
                if top == "themes" and "themes" in selected_modules:
                    if rest[0].lower() in {"themes", "bgm"}:
                        return rom_base / Path(*rest)
                    return rom_base / "themes" / Path(*rest)
                if top == "saves" and "saves" in selected_modules:
                    if rest[0].lower() == "savestates":
                        return rom_base / Path(*rest)
                    if rest[0].lower() == "consoles" and len(rest) >= 3:
                        cid = rest[1].lower()
                        target_folder = sys_folder_map.get(cid, cid)
                        return rom_base / target_folder / Path(*rest[2:])
                    return None
                if top == "roms" and len(rest) >= 2:
                    cid = rest[0].lower()
                    if cid in selected_consoles:
                        # Cross-OS canonical ID -> target OS folder translation!
                        target_folder = sys_folder_map.get(cid, cid)
                        return rom_base / target_folder / Path(*rest[1:])
                if top in selected_consoles:
                    target_folder = sys_folder_map.get(top, top)
                    return rom_base / target_folder / Path(*rest)
                return None

            is_zip = src.is_file() and src.suffix.lower() == ".zip"
            t_start = time.monotonic()
            last_emit = 0.0
            bytes_done = 0
            files_done = 0
            total_bytes = 0
            total_files = 0

            def _emit(force: bool = False) -> None:
                nonlocal last_emit
                now = time.monotonic()
                if not force and (now - last_emit) < 0.2:
                    return
                last_emit = now
                elapsed = max(0.05, now - t_start)
                speed = bytes_done / elapsed
                rem = max(0, total_bytes - bytes_done)
                eta = (rem / speed) if speed > 1024 and total_bytes > 0 else None
                pct = int((bytes_done / total_bytes) * 100) if total_bytes > 0 else int((files_done / max(total_files, 1)) * 100)
                self._update_job(
                    job_id,
                    files_done=files_done,
                    files_total=total_files,
                    bytes_done=bytes_done,
                    bytes_total=total_bytes,
                    percent=min(99, pct),
                    speed_bps=int(speed),
                    eta_seconds=int(eta) if eta is not None else None,
                )

            if is_zip:
                with zipfile.ZipFile(src, "r") as zf:
                    entries: list[tuple[zipfile.ZipInfo, Path]] = []
                    for info in zf.infolist():
                        if info.is_dir():
                            continue
                        parts = tuple(p for p in Path(info.filename.replace("\\", "/")).parts if p not in {"", ".", "..", "/"})
                        dest = _map_dest(parts)
                        if dest:
                            entries.append((info, dest))
                    total_files = len(entries)
                    total_bytes = sum(i.file_size for i, _ in entries)
                    _emit(True)
                    for info, dest in entries:
                        _verify_media_in_flight(False)
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(info, "r") as sh, dest.open("wb") as dh:
                            while True:
                                chunk = sh.read(256 * 1024)
                                if not chunk:
                                    break
                                dh.write(chunk)
                                bytes_done += len(chunk)
                                _emit(False)
                        files_done += 1
                        _emit(False)
            else:
                file_entries: list[tuple[Path, Path]] = []
                for root, _dirs, files in os.walk(src):
                    for fname in files:
                        fp = Path(root) / fname
                        parts = tuple(p for p in fp.relative_to(src).parts if p not in {"", ".", ".."})
                        dest = _map_dest(parts)
                        if dest:
                            file_entries.append((fp, dest))
                total_files = len(file_entries)
                total_bytes = sum(fp.stat().st_size for fp, _ in file_entries if fp.is_file())
                _emit(True)
                for fp, dest in file_entries:
                    _verify_media_in_flight(False)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with fp.open("rb") as sh, dest.open("wb") as dh:
                        while True:
                            chunk = sh.read(256 * 1024)
                            if not chunk:
                                break
                            dh.write(chunk)
                            bytes_done += len(chunk)
                            _emit(False)
                    files_done += 1
                    _emit(False)

            if rom_root:
                self.rom_library.invalidate_cache()
            _emit(True)
            self._update_job(
                job_id,
                status="completed",
                stage="done",
                percent=100,
                speed_bps=0,
                eta_seconds=None,
            )
        except Exception as exc:
            self._update_job(job_id, status="failed", error=str(exc), speed_bps=0, eta_seconds=None)
