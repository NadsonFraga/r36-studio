"""FastAPI backend serving the REST API and embedded portable Web UI."""

from __future__ import annotations

import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from r36studio import __version__
from r36studio.config import load_config, update_config
from r36studio.paths import get_app_root, get_backups_dir, get_web_dir
from r36studio.services.assisted_flasher import AssistedFlasherService
from r36studio.services.backup_manager import BackupManagerService, MediaMismatchError
from r36studio.services.drive_detector import (
    DriveDetector,
    compute_boot_dir_digest,
    get_volume_identity,
)
from r36studio.services.dtb_analyzer import DtbAnalyzer
from r36studio.services.linux_partition_reader import (
    inspect_linux_partition_with_uac,
    invalidate_linux_cache,
    load_cached_linux_report,
)
from r36studio.services.os_manager import OsManagerService
from r36studio.services.os_flasher import OsFlasherService, list_removable_disks
from r36studio.services.portmaster import PortMasterService
from r36studio.services.profile_manager import ProfileManager
from r36studio.services.rom_library import RomLibraryService
from r36studio.services.scraper import LibretroScraper
from r36studio.services.sd_partition_doctor import SdPartitionDoctorService

ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


class ConfigPatchRequest(BaseModel):
    patch: dict[str, Any]


class DiagnosticRequest(BaseModel):
    boot_path: str
    volume_label: str = ""


class BackupRequest(BaseModel):
    boot_path: str


class ScrapeRequest(BaseModel):
    rom_root: str
    system_id: str
    filename: str
    profile_id: Optional[str] = None
    art_type: str = "Named_Boxarts"


class BatchScrapeRequest(BaseModel):
    rom_root: str
    system_id: str
    profile_id: Optional[str] = None
    only_missing: bool = True
    art_type: str = "Named_Boxarts"


class OpenUrlRequest(BaseModel):
    url: str


class PortInstallRequest(BaseModel):
    slug: str
    rom_root: str
    profile_id: Optional[str] = None


class PendingChangeItem(BaseModel):
    id: str = ""
    action: str  # "scrape_cover" | "delete_rom" | "edit_metadata"
    system_id: str
    filename: str
    source_url: Optional[str] = None
    matched_name: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None
    genre: Optional[str] = None
    developer: Optional[str] = None
    favorite: Optional[bool] = None
    hidden: Optional[bool] = None


class BulkRenamePreviewRequest(BaseModel):
    rom_root: str
    system_id: str = "all"
    profile_id: Optional[str] = None
    strip_numbers: bool = True
    strip_tags: bool = False
    fix_separators: bool = True
    limit: int = 150


class RevealPathRequest(BaseModel):
    path: str


class CustomOsRepoRequest(BaseModel):
    repo_url: str
    target_hardware: list[str] = ["universal"]
    display_name: str = ""


class OsDownloadImageRequest(BaseModel):
    url: str
    filename: str = ""


class OsDownloadBundlePart(BaseModel):
    url: str
    filename: str = ""
    size_bytes: int = 0


class OsDownloadBundleRequest(BaseModel):
    bundle_name: str = ""
    parts: list[OsDownloadBundlePart]
    auto_extract: bool = True
    delete_parts_after_extract: bool = True


class OsFlasherPrepareRequest(BaseModel):
    boot_root: str


class OsFlasherLaunchRequest(BaseModel):
    tool: str  # "rufus" | "rpi_imager"
    image_path: str = ""
    reveal_image: bool = True


class OsFlasherInjectDtbRequest(BaseModel):
    dtb_backup_dir: str
    boot_root: str
    allow_mismatch: bool = False
    expected_boot_media_token: str = ""


class SystemSnapshotRequest(BaseModel):
    disk_number: int
    destination_dir: Optional[str] = None
    snapshot_name: str = ""
    expected_model: str = ""
    expected_size_bytes: int = 0
    expected_disk_fingerprint: str = ""


class SdDoctorInspectRequest(BaseModel):
    disk_number: int


class SdDoctorUnlockRequest(BaseModel):
    disk_number: int
    partition_number: int
    expected_model: str = ""
    expected_size_bytes: int = 0
    expected_disk_fingerprint: str = ""
    expected_part_offset: int = -1
    expected_part_size: int = -1


class SdDoctorCleanRequest(BaseModel):
    disk_number: int
    expected_model: str
    expected_size_bytes: int
    expected_disk_fingerprint: str = ""
    confirm_risky_disk: bool = False
    confirmation_phrase: str = ""


class CreateConsoleRequest(BaseModel):
    rom_root: str
    system_id: str = ""
    custom_folder: str = ""
    profile_id: Optional[str] = None


class ApplyChangesRequest(BaseModel):
    rom_root: str
    profile_id: Optional[str] = None
    changes: list[PendingChangeItem]
    expected_rom_media_token: str = ""


class EjectDriveRequest(BaseModel):
    drive_path: str


class PortUpdaterRequest(BaseModel):
    rom_root: str
    profile_id: Optional[str] = None


class PortRuntimeDownloadRequest(BaseModel):
    runtime_name: str
    rom_root: str
    profile_id: Optional[str] = None


class BackupStartRequest(BaseModel):
    destination_dir: str = ""
    backup_name: str = ""
    output_format: str = "folder"
    boot_root: Optional[str] = None
    rom_root: Optional[str] = None
    profile_id: Optional[str] = None
    modules: list[str] = []
    console_ids: list[str] = []
    include_images: bool = True
    include_videos: bool = False
    hardware_class: str = "unknown"
    hardware_family: str = ""
    os_version: str = ""


class BackupInspectRequest(BaseModel):
    source_path: str


class BackupRestoreRequest(BaseModel):
    source_path: str
    boot_root: Optional[str] = None
    rom_root: Optional[str] = None
    profile_id: Optional[str] = None
    modules: list[str] = []
    console_ids: list[str] = []
    target_hardware_class: str = "unknown"
    target_hardware_family: str = ""
    target_os_version: str = ""
    target_os_family: str = ""
    allow_hardware_mismatch: bool = False
    expected_rom_media_token: str = ""
    expected_boot_media_token: str = ""
    resume: bool = True


def _pick_file_dialog(title: str = "Selecionar arquivo", kind: str = "any") -> str:
    if kind == "image":
        wv_types = ("Imagens de Sistema (*.img;*.img.gz;*.img.xz;*.xz;*.gz;*.zip)", "Todos os arquivos (*.*)")
        tk_types = [("Imagens de Sistema", "*.img *.gz *.xz *.zip"), ("Todos os arquivos", "*.*")]
    elif kind == "zip":
        wv_types = ("Backup ZIP (*.zip)", "Todos os arquivos (*.*)")
        tk_types = [("Backup ZIP", "*.zip"), ("Todos os arquivos", "*.*")]
    else:
        wv_types = ("Todos os arquivos (*.*)",)
        tk_types = [("Todos os arquivos", "*.*")]

    try:
        import webview

        if webview.windows:
            result = webview.windows[0].create_file_dialog(
                webview.FileDialog.OPEN, file_types=wv_types
            )
            if result and len(result) > 0:
                return str(result[0])
            return ""
    except Exception:
        pass
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        fpath = filedialog.askopenfilename(title=title, filetypes=tk_types)
        root.destroy()
        return fpath or ""
    except Exception:
        return ""


def _pick_folder_dialog(title: str = "Selecionar pasta do R36S") -> str:
    """Open a native OS folder chooser dialog (PyWebView window or Tkinter fallback)."""
    try:
        import webview

        if webview.windows:
            result = webview.windows[0].create_file_dialog(webview.FileDialog.FOLDER)
            if result and len(result) > 0:
                return str(result[0])
            return ""
    except Exception:
        pass

    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        folder = filedialog.askdirectory(title=title)
        root.destroy()
        return folder or ""
    except Exception:
        return ""


def create_app() -> FastAPI:
    app = FastAPI(title="R36Studio API", version=__version__)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    profile_manager = ProfileManager()
    drive_detector = DriveDetector(profile_manager)
    dtb_analyzer = DtbAnalyzer()
    rom_library = RomLibraryService(profile_manager)
    portmaster = PortMasterService(profile_manager, rom_library)
    backup_manager = BackupManagerService(profile_manager, rom_library)
    scraper = LibretroScraper(rom_library, portmaster_service=portmaster)
    os_manager = OsManagerService()
    os_flasher = OsFlasherService()
    assisted_flasher = AssistedFlasherService()
    sd_doctor = SdPartitionDoctorService()

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "app_root": str(get_app_root()),
            "backups_dir": str(get_backups_dir()),
        }

    @app.get("/api/config")
    def get_config() -> dict[str, Any]:
        return load_config()

    @app.post("/api/config")
    def patch_config(req: ConfigPatchRequest) -> dict[str, Any]:
        return update_config(req.patch)

    @app.post("/api/open-url")
    def open_external_url(req: OpenUrlRequest) -> dict[str, Any]:
        if not req.url.startswith(("https://", "http://")):
            raise HTTPException(status_code=400, detail="Only http(s) URLs are allowed.")
        webbrowser.open(req.url)
        return {"opened": req.url}

    @app.post("/api/dialog/folder")
    def pick_folder(title: str = Query("Selecionar partição ou pasta do R36S")) -> dict[str, str]:
        selected = _pick_folder_dialog(title)
        return {"path": selected}

    @app.post("/api/dialog/file")
    def pick_file(
        title: str = Query("Selecionar arquivo"),
        kind: str = Query("any"),
    ) -> dict[str, str]:
        selected = _pick_file_dialog(title, kind=kind)
        return {"path": selected}

    @app.get("/api/profiles")
    def get_profiles() -> list[dict[str, Any]]:
        profile_manager.reload()
        return [
            {
                "id": p["id"],
                "name": p["name"],
                "boot_labels": p.get("boot_labels", []),
                "rom_labels": p.get("rom_labels", []),
                "system_count": len(p.get("systems", [])),
            }
            for p in profile_manager.list_profiles()
        ]

    @app.get("/api/drives")
    def scan_drives(include_fixed: bool = False) -> dict[str, Any]:
        drives = drive_detector.scan_drives(include_fixed=include_fixed)
        enriched = []
        for d in drives:
            row = d.model_dump()
            vid = get_volume_identity(d.mountpoint)
            row["volume_serial"] = vid["volume_serial"]
            row["media_token"] = vid["media_token"]
            enriched.append(row)
        return {"drives": enriched}

    @app.get("/api/drives/watch")
    def watch_drives(
        boot_root: str = Query(""),
        rom_root: str = Query(""),
    ) -> dict[str, Any]:
        """Ultra-lightweight hot-plug & media-identity check (includes VolumeSerial + total_bytes)."""
        import psutil

        removable_mounts: list[str] = []
        sig_parts: list[str] = []
        for part in psutil.disk_partitions(all=False):
            m = part.mountpoint
            if not m:
                continue
            if "removable" in part.opts.lower() or Path(m).exists():
                if not m.upper().startswith("C:"):
                    removable_mounts.append(m)

        for m in sorted(removable_mounts):
            vid = get_volume_identity(m)
            sig_parts.append(f"{m}#{vid['media_token']}")

        boot_vid = get_volume_identity(boot_root) if boot_root else {"exists": False, "media_token": ""}
        rom_vid = get_volume_identity(rom_root) if rom_root else {"exists": False, "media_token": ""}
        boot_digest = compute_boot_dir_digest(boot_root) if boot_vid["exists"] else ""
        return {
            "signature": "|".join(sig_parts),
            "mounts": sorted(removable_mounts),
            "boot_alive": bool(boot_vid["exists"]),
            "rom_alive": bool(rom_vid["exists"]),
            "boot_media_token": boot_vid["media_token"],
            "boot_digest": boot_digest,
            "rom_media_token": rom_vid["media_token"],
        }

    @app.post("/api/drives/eject")
    def eject_sd_drive(req: EjectDriveRequest) -> dict[str, Any]:
        # Release any cached references before requesting Windows safe removal
        rom_library.invalidate_cache()
        invalidate_linux_cache(req.drive_path)
        try:
            return drive_detector.eject_drive(req.drive_path)
        except (ValueError, FileNotFoundError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Falha ao ejetar cartão SD: {exc}")

    @app.post("/api/library/clear-cache")
    def clear_library_cache() -> dict[str, str]:
        rom_library.invalidate_cache()
        return {"status": "cleared"}

    @app.post("/api/diagnostics/analyze")
    def analyze_boot(req: DiagnosticRequest) -> dict[str, Any]:
        if not Path(req.boot_path).exists():
            raise HTTPException(status_code=404, detail="Boot path does not exist.")
        dtb_analyzer.reload()
        report = dtb_analyzer.analyze_boot_directory(req.boot_path, req.volume_label)
        update_config({"last_selected_boot_root": req.boot_path})
        return report.model_dump()

    @app.post("/api/diagnostics/analyze-dtb-upload")
    async def analyze_dtb_upload(file: UploadFile = File(...)) -> dict[str, Any]:
        raw = await file.read()
        if not raw:
            raise HTTPException(status_code=400, detail="Arquivo DTB vazio.")
        if len(raw) > 8 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="Arquivo muito grande para um .dtb (máx. 8 MB).")
        dtb_analyzer.reload()
        return dtb_analyzer.analyze_dtb_bytes(file.filename or "device.dtb", raw)

    @app.post("/api/diagnostics/backup")
    def backup_boot(req: BackupRequest) -> dict[str, Any]:
        try:
            return dtb_analyzer.backup_boot_assets(req.boot_path)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.get("/api/backups/summary")
    def backups_summary() -> dict[str, Any]:
        return dtb_analyzer.get_backups_summary()

    @app.get("/api/diagnostics/linux-cache")
    def get_linux_partition_cache(
        drive_path: str = Query(""),
        boot_path: str = Query(""),
    ) -> dict[str, Any]:
        cached = load_cached_linux_report(drive_path, boot_path=boot_path)
        return {"cached": cached is not None, "report": cached}

    @app.post("/api/diagnostics/read-linux-partition")
    def read_linux_partition(drive_path: str = Query(...)) -> dict[str, Any]:
        try:
            return inspect_linux_partition_with_uac(drive_path)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    # -------------------- Community OS & GitHub Releases --------------------

    @app.get("/api/os/catalog")
    def get_os_catalog(hardware_family: str = Query("unknown")) -> dict[str, Any]:
        return os_manager.get_catalog(hardware_family=hardware_family)

    @app.get("/api/os/release")
    def get_os_release(
        repo: str = Query(...),
        force_refresh: bool = Query(False),
    ) -> dict[str, Any]:
        try:
            return os_manager.fetch_github_release(repo, force_refresh=force_refresh)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Falha ao consultar GitHub Releases: {exc}")

    @app.post("/api/os/custom-repo")
    def add_custom_os_repo(req: CustomOsRepoRequest) -> dict[str, Any]:
        try:
            return os_manager.add_custom_repo(
                repo_or_url=req.repo_url,
                target_hardware=req.target_hardware,
                display_name=req.display_name,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Falha ao adicionar repositório: {exc}")

    @app.delete("/api/os/custom-repo")
    def delete_custom_os_repo(repo_id: str = Query(...)) -> dict[str, Any]:
        return os_manager.remove_custom_repo(repo_id)

    @app.get("/api/library/systems")
    def get_systems(
        rom_root: str = Query(...),
        profile_id: Optional[str] = Query(None),
        force_refresh: bool = Query(False),
    ) -> dict[str, Any]:
        try:
            data = rom_library.list_systems(
                rom_root, profile_id, force_refresh=force_refresh
            )
            update_config({"last_selected_rom_root": rom_root})
            return data
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/library/create-console")
    def create_console_folder(req: CreateConsoleRequest) -> dict[str, Any]:
        try:
            return rom_library.create_console_folder(
                rom_root=req.rom_root,
                system_id=req.system_id,
                custom_folder=req.custom_folder,
                profile_id=req.profile_id,
            )
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/library/games")
    def get_games(
        rom_root: str = Query(...),
        system_id: str = Query("all"),
        profile_id: Optional[str] = Query(None),
        search: str = Query(""),
        only_missing_cover: bool = Query(False),
        only_issues: bool = Query(False),
        only_favorites: bool = Query(False),
        only_hidden: bool = Query(False),
        genre: str = Query(""),
        subfolder: str = Query(""),
        sort: str = Query("title"),
        page: int = Query(1),
        page_size: int = Query(48),
    ) -> dict[str, Any]:
        try:
            return rom_library.query_games(
                rom_root=rom_root,
                system_id=system_id,
                profile_id=profile_id,
                search=search,
                only_missing_cover=only_missing_cover,
                only_issues=only_issues,
                only_favorites=only_favorites,
                only_hidden=only_hidden,
                genre=genre,
                subfolder=subfolder,
                sort=sort,
                page=page,
                page_size=page_size,
            )
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/library/bulk-rename-preview")
    def bulk_rename_preview(req: BulkRenamePreviewRequest) -> dict[str, Any]:
        try:
            return rom_library.preview_bulk_rename(
                rom_root=req.rom_root,
                system_id=req.system_id,
                profile_id=req.profile_id,
                strip_numbers=req.strip_numbers,
                strip_tags=req.strip_tags,
                fix_separators=req.fix_separators,
                limit=req.limit,
            )
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/library/reveal-in-explorer")
    def reveal_in_explorer(req: RevealPathRequest) -> dict[str, Any]:
        target = Path(req.path)
        if not target.exists():
            raise HTTPException(status_code=404, detail="Caminho não encontrado.")
        if sys.platform == "win32":
            if target.is_file():
                subprocess.Popen(["explorer", "/select,", str(target)])
            else:
                subprocess.Popen(["explorer", str(target)])
        return {"revealed": str(target)}

    @app.post("/api/library/import")
    async def import_roms(
        rom_root: str = Form(...),
        system_id: str = Form(...),
        profile_id: Optional[str] = Form(None),
        auto_scrape: bool = Form(True),
        files: list[UploadFile] = File(...),
    ) -> dict[str, Any]:
        imported: list[dict[str, Any]] = []
        scraped: list[dict[str, Any]] = []

        for upload in files:
            content = await upload.read()
            try:
                res = rom_library.import_rom_bytes(
                    rom_root=rom_root,
                    system_id=system_id,
                    filename=upload.filename or "unnamed.rom",
                    content=content,
                    profile_id=profile_id,
                )
            except (FileNotFoundError, ValueError, OSError) as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            imported.append(res)

            if auto_scrape:
                scrape_res = scraper.scrape_game(
                    rom_root=rom_root,
                    system_id=system_id,
                    filename=res["filename"],
                    profile_id=profile_id,
                )
                scraped.append(scrape_res.model_dump())

        return {"imported": imported, "scraped": scraped}

    @app.delete("/api/library/game")
    def delete_game(
        rom_root: str = Query(...),
        system_id: str = Query(...),
        filename: str = Query(...),
        profile_id: Optional[str] = Query(None),
    ) -> dict[str, Any]:
        try:
            if system_id == "ports" and filename.lower().endswith(".sh"):
                matched_port = portmaster.find_port_by_sh(filename)
                if matched_port:
                    return portmaster.uninstall_port(matched_port.slug, rom_root, profile_id)
            return rom_library.delete_rom(rom_root, system_id, filename, profile_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/scraper/preview-game")
    def preview_single_game_cover(req: ScrapeRequest) -> dict[str, Any]:
        res = scraper.preview_game_cover(
            rom_root=req.rom_root,
            system_id=req.system_id,
            filename=req.filename,
            profile_id=req.profile_id,
            art_type=req.art_type,
        )
        return res.model_dump()

    @app.post("/api/scraper/preview-system")
    def preview_system_covers(req: BatchScrapeRequest) -> dict[str, Any]:
        games = rom_library.list_games(req.rom_root, req.system_id, req.profile_id)
        targets = [g for g in games if (not g.has_cover if req.only_missing else True)][:25]
        results = []
        found = 0
        for game in targets:
            sys_rel = game.system_relative_path or game.filename
            res = scraper.preview_game_cover(
                rom_root=req.rom_root,
                system_id=req.system_id,
                filename=sys_rel,
                profile_id=req.profile_id,
                art_type=req.art_type,
            )
            if res.success:
                found += 1
            results.append(res.model_dump())
        return {
            "total_checked": len(targets),
            "found": found,
            "results": results,
        }

    def _assert_media_token(
        path_str: str,
        expected_token: str,
        *,
        required: bool,
        label: str,
    ) -> None:
        tok = (expected_token or "").strip()
        if required and not tok:
            raise HTTPException(
                status_code=409,
                detail=f"Trava de segurança (fail-closed): token de identidade da mídia ({label}) é obrigatório. Reescaneie o cartão SD.",
            )
        if tok or required:
            cur = get_volume_identity(path_str)
            if (
                not cur.get("exists")
                or not cur.get("identity_valid", bool(cur.get("media_token")))
                or not cur.get("media_token")
                or cur["media_token"] != tok
            ):
                raise HTTPException(
                    status_code=409,
                    detail=f"A mídia ({label}) foi desconectada, trocada ou não pôde ter sua identidade verificada. Reescaneie antes de continuar.",
                )

    @app.post("/api/library/apply-changes")
    def apply_library_changes(req: ApplyChangesRequest) -> dict[str, Any]:
        rom_drive = Path(req.rom_root).drive.upper()
        sys_drive = (Path.home().drive or "C:").upper()
        is_external_drive = bool(rom_drive) and rom_drive != sys_drive
        _assert_media_token(
            req.rom_root,
            req.expected_rom_media_token,
            required=is_external_drive,
            label="ROMs",
        )
        applied = 0
        failed = 0
        results: list[dict[str, Any]] = []

        for ch in req.changes:
            try:
                if ch.action == "scrape_cover":
                    if ch.source_url:
                        res = scraper.save_cover_from_url(
                            rom_root=req.rom_root,
                            system_id=ch.system_id,
                            filename=ch.filename,
                            source_url=ch.source_url,
                            matched_name=ch.matched_name or "",
                            profile_id=req.profile_id,
                        )
                    else:
                        res = scraper.scrape_game(
                            rom_root=req.rom_root,
                            system_id=ch.system_id,
                            filename=ch.filename,
                            profile_id=req.profile_id,
                        )
                    if res.success:
                        applied += 1
                    else:
                        failed += 1
                    results.append(
                        {
                            "id": ch.id,
                            "action": ch.action,
                            "filename": ch.filename,
                            "success": res.success,
                            "message": res.message,
                        }
                    )
                elif ch.action == "edit_metadata":
                    rom_library.update_game_metadata(
                        rom_root=req.rom_root,
                        system_id=ch.system_id,
                        filename=ch.filename,
                        profile_id=req.profile_id,
                        title=ch.title,
                        description=ch.description,
                        genre=ch.genre,
                        developer=ch.developer,
                        favorite=ch.favorite,
                        hidden=ch.hidden,
                    )
                    applied += 1
                    results.append(
                        {
                            "id": ch.id,
                            "action": ch.action,
                            "filename": ch.filename,
                            "success": True,
                            "message": "Metadados atualizados no gamelist.xml.",
                        }
                    )
                elif ch.action == "delete_rom":
                    matched_port = (
                        portmaster.find_port_by_sh(ch.filename)
                        if ch.system_id == "ports" and ch.filename.lower().endswith(".sh")
                        else None
                    )
                    if matched_port:
                        portmaster.uninstall_port(matched_port.slug, req.rom_root, req.profile_id)
                        del_msg = f"Port '{matched_port.title}' desinstalado por completo (pasta + .sh + capa)."
                    else:
                        rom_library.delete_rom(
                            rom_root=req.rom_root,
                            system_id=ch.system_id,
                            filename=ch.filename,
                            profile_id=req.profile_id,
                        )
                        del_msg = "ROM excluída e removida do gamelist.xml."
                    applied += 1
                    results.append(
                        {
                            "id": ch.id,
                            "action": ch.action,
                            "filename": ch.filename,
                            "success": True,
                            "message": del_msg,
                        }
                    )
                else:
                    failed += 1
                    results.append(
                        {
                            "id": ch.id,
                            "action": ch.action,
                            "filename": ch.filename,
                            "success": False,
                            "message": f"Ação não suportada: {ch.action}",
                        }
                    )
            except Exception as exc:
                failed += 1
                results.append(
                    {
                        "id": ch.id,
                        "action": ch.action,
                        "filename": ch.filename,
                        "success": False,
                        "message": str(exc),
                    }
                )

        return {
            "total": len(req.changes),
            "applied": applied,
            "failed": failed,
            "results": results,
        }

    @app.post("/api/scraper/scrape-game")
    def scrape_single_game(req: ScrapeRequest) -> dict[str, Any]:
        res = scraper.scrape_game(
            rom_root=req.rom_root,
            system_id=req.system_id,
            filename=req.filename,
            profile_id=req.profile_id,
            art_type=req.art_type,
        )
        return res.model_dump()

    @app.post("/api/scraper/scrape-system")
    def scrape_system_games(req: BatchScrapeRequest) -> dict[str, Any]:
        games = rom_library.list_games(req.rom_root, req.system_id, req.profile_id)
        targets = [g for g in games if (not g.has_cover if req.only_missing else True)]
        results = []
        succeeded = 0
        for game in targets:
            res = scraper.scrape_game(
                rom_root=req.rom_root,
                system_id=req.system_id,
                filename=game.filename,
                profile_id=req.profile_id,
                art_type=req.art_type,
            )
            if res.success:
                succeeded += 1
            results.append(res.model_dump())
        return {
            "total_processed": len(targets),
            "succeeded": succeeded,
            "failed": len(targets) - succeeded,
            "results": results,
        }

    @app.get("/api/media")
    def serve_cover_image(
        rom_root: str = Query(...),
        rel_path: str = Query(...),
        profile_id: Optional[str] = Query(None),
    ) -> FileResponse:
        root = Path(rom_root).resolve()
        inferred_id, _ = profile_manager.infer_profile_for_rom_root(root)
        profile = profile_manager.get_profile(profile_id or inferred_id) or profile_manager.list_profiles()[0]
        rom_base = profile_manager.resolve_rom_base(root, profile).resolve()

        target = (rom_base / rel_path).resolve()
        try:
            target.relative_to(rom_base)
        except ValueError:
            raise HTTPException(status_code=403, detail="Access denied outside ROM root.")

        if not target.is_file() or target.suffix.lower() not in ALLOWED_IMAGE_EXTS:
            raise HTTPException(status_code=404, detail="Cover image not found.")
        return FileResponse(target, headers={"Cache-Control": "public, max-age=3600"})

    # -------------------- PortMaster v0.2 --------------------

    @app.get("/api/portmaster/catalog")
    def get_portmaster_catalog(
        rom_root: Optional[str] = Query(None),
        profile_id: Optional[str] = Query(None),
        search: str = Query(""),
        genre: str = Query(""),
        rtr_only: bool = Query(False),
        type_filter: str = Query("all"),
        r36s_only: bool = Query(True),
        installed_only: bool = Query(False),
        hide_installed: bool = Query(False),
        sort: str = Query("popular"),
        page: int = Query(1),
        page_size: int = Query(24),
        force_refresh: bool = Query(False),
    ) -> dict[str, Any]:
        try:
            return portmaster.query_catalog(
                rom_root=rom_root,
                profile_id=profile_id,
                search=search,
                genre=genre,
                rtr_only=rtr_only,
                type_filter=type_filter,
                r36s_only=r36s_only,
                installed_only=installed_only,
                hide_installed=hide_installed,
                sort=sort,
                page=page,
                page_size=page_size,
                force_refresh=force_refresh,
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc))

    @app.post("/api/portmaster/install")
    def install_portmaster_port(req: PortInstallRequest) -> dict[str, Any]:
        try:
            return portmaster.install_port(
                slug=req.slug,
                rom_root=req.rom_root,
                profile_id=req.profile_id,
            )
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Falha ao instalar port: {exc}")

    @app.post("/api/portmaster/install-async")
    def install_portmaster_async(req: PortInstallRequest) -> dict[str, Any]:
        try:
            return portmaster.start_install_job(
                slug=req.slug,
                rom_root=req.rom_root,
                profile_id=req.profile_id,
            )
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Falha ao iniciar instalação: {exc}")

    @app.get("/api/portmaster/jobs")
    def list_portmaster_jobs() -> dict[str, Any]:
        return {"jobs": portmaster.list_install_jobs()}

    @app.get("/api/portmaster/env-status")
    def get_portmaster_env_status(
        rom_root: Optional[str] = Query(None),
        profile_id: Optional[str] = Query(None),
    ) -> dict[str, Any]:
        return portmaster.get_environment_status(rom_root, profile_id)

    @app.get("/api/portmaster/port/{slug}")
    def get_portmaster_port_status(
        slug: str,
        rom_root: Optional[str] = Query(None),
        profile_id: Optional[str] = Query(None),
    ) -> dict[str, Any]:
        try:
            return portmaster.get_port_status(slug, rom_root, profile_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.get("/api/portmaster/log")
    def get_portmaster_log(
        slug: str = Query(...),
        rom_root: str = Query(...),
        profile_id: Optional[str] = Query(None),
    ) -> dict[str, Any]:
        try:
            return portmaster.get_port_log(slug, rom_root, profile_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/portmaster/install-updater")
    def install_portmaster_offline_updater(req: PortUpdaterRequest) -> dict[str, Any]:
        try:
            return portmaster.start_portmaster_updater_job(req.rom_root, req.profile_id)
        except (FileNotFoundError, ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Falha ao iniciar atualização: {exc}")

    @app.post("/api/portmaster/download-runtime")
    def download_portmaster_runtime(req: PortRuntimeDownloadRequest) -> dict[str, Any]:
        try:
            return portmaster.start_runtime_download_job(
                req.runtime_name, req.rom_root, req.profile_id
            )
        except (FileNotFoundError, ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Falha ao baixar runtime: {exc}")

    # -------------------- Universal Modular Backup & Restore --------------------

    @app.get("/api/backup/scan")
    def scan_backup_sources(
        boot_root: Optional[str] = Query(None),
        rom_root: Optional[str] = Query(None),
        profile_id: Optional[str] = Query(None),
    ) -> dict[str, Any]:
        return backup_manager.scan_backup_sources(boot_root, rom_root, profile_id)

    @app.post("/api/backup/start")
    def start_backup(req: BackupStartRequest) -> dict[str, Any]:
        try:
            return backup_manager.start_backup_job(
                destination_dir=req.destination_dir,
                backup_name=req.backup_name,
                output_format=req.output_format,
                boot_root=req.boot_root,
                rom_root=req.rom_root,
                profile_id=req.profile_id,
                modules=req.modules,
                console_ids=req.console_ids,
                include_images=req.include_images,
                include_videos=req.include_videos,
                hardware_class=req.hardware_class,
                hardware_family=req.hardware_family,
                os_version=req.os_version,
            )
        except (FileNotFoundError, ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/backup/inspect")
    def inspect_backup(req: BackupInspectRequest) -> dict[str, Any]:
        try:
            return backup_manager.inspect_backup_source(req.source_path)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/backup/restore")
    def start_restore(req: BackupRestoreRequest) -> dict[str, Any]:
        mods_low = {m.lower() for m in (req.modules or [])}
        if req.rom_root:
            _assert_media_token(
                req.rom_root,
                req.expected_rom_media_token,
                required=True,
                label="ROMs",
            )
        if req.boot_root and any(m in mods_low for m in ("dtb", "boot")):
            _assert_media_token(
                req.boot_root,
                req.expected_boot_media_token,
                required=True,
                label="BOOT",
            )
        try:
            return backup_manager.start_restore_job(
                source_path=req.source_path,
                boot_root=req.boot_root,
                rom_root=req.rom_root,
                profile_id=req.profile_id,
                modules=req.modules,
                console_ids=req.console_ids,
                target_hardware_class=req.target_hardware_class,
                target_hardware_family=req.target_hardware_family,
                target_os_version=req.target_os_version,
                target_os_family=req.target_os_family,
                allow_hardware_mismatch=req.allow_hardware_mismatch,
                expected_rom_media_token=req.expected_rom_media_token,
                expected_boot_media_token=req.expected_boot_media_token,
                resume=req.resume,
            )
        except MediaMismatchError as exc:
            raise HTTPException(status_code=409, detail=str(exc))
        except (FileNotFoundError, ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/backup/jobs")
    def list_backup_jobs() -> dict[str, Any]:
        return {"jobs": backup_manager.list_jobs()}

    @app.post("/api/backup/jobs/{job_id}/cancel")
    def cancel_backup_job(job_id: str) -> dict[str, Any]:
        return {"cancelled": backup_manager.cancel_job(job_id)}

    @app.delete("/api/backup/jobs/{job_id}")
    def dismiss_backup_job(job_id: str) -> dict[str, Any]:
        return {"dismissed": backup_manager.dismiss_job(job_id)}

    @app.delete("/api/portmaster/jobs/{job_id}")
    def dismiss_portmaster_job(job_id: str) -> dict[str, Any]:
        return {"dismissed": portmaster.dismiss_install_job(job_id)}

    @app.post("/api/portmaster/upload-data")
    def upload_portmaster_data(
        slug: str = Form(...),
        rom_root: str = Form(...),
        profile_id: Optional[str] = Form(None),
        subpath_override: Optional[str] = Form(None),
        strip_root_dir: bool = Form(False),
        files: list[UploadFile] = File(...),
    ) -> dict[str, Any]:
        # Synchronous endpoint + UploadFile.file streams straight from disk spool without holding GBs in RAM
        streams = [(upload.filename or "file.bin", upload.file) for upload in files]
        try:
            return portmaster.upload_port_data_stream(
                slug=slug,
                rom_root=rom_root,
                files=streams,
                subpath_override=subpath_override,
                profile_id=profile_id,
                strip_root_dir=strip_root_dir,
            )
        except (FileNotFoundError, ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        finally:
            for upload in files:
                try:
                    upload.file.close()
                except Exception:
                    pass

    @app.delete("/api/portmaster/uninstall")
    def uninstall_portmaster_port(
        slug: str = Query(...),
        rom_root: str = Query(...),
        profile_id: Optional[str] = Query(None),
    ) -> dict[str, Any]:
        try:
            return portmaster.uninstall_port(
                slug=slug,
                rom_root=rom_root,
                profile_id=profile_id,
            )
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/os/removable-disks")
    def get_removable_disks() -> dict[str, Any]:
        return {"disks": list_removable_disks()}

    @app.post("/api/os/download-image")
    def start_os_image_download(req: OsDownloadImageRequest) -> dict[str, Any]:
        try:
            return os_flasher.start_download_image(url=req.url, filename=req.filename)
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/os/download-bundle")
    def start_os_bundle_download(req: OsDownloadBundleRequest) -> dict[str, Any]:
        try:
            return os_flasher.start_download_bundle(
                parts=[p.model_dump() for p in req.parts],
                bundle_name=req.bundle_name,
                auto_extract=req.auto_extract,
                delete_parts_after_extract=req.delete_parts_after_extract,
            )
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/os/flashers")
    def get_external_flashers() -> dict[str, Any]:
        return assisted_flasher.detect_external_flashers()

    @app.post("/api/os/flashers/download-rufus")
    def download_portable_rufus() -> dict[str, Any]:
        try:
            return assisted_flasher.download_portable_rufus()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/os/flashers/prepare")
    def prepare_assisted_flash(req: OsFlasherPrepareRequest) -> dict[str, Any]:
        try:
            return assisted_flasher.backup_boot_dtbs(req.boot_root)
        except (ValueError, FileNotFoundError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/os/flashers/launch")
    def launch_assisted_flasher(req: OsFlasherLaunchRequest) -> dict[str, Any]:
        try:
            return assisted_flasher.launch_external_flasher(
                tool=req.tool,
                image_path=req.image_path,
                reveal_image=req.reveal_image,
            )
        except (ValueError, FileNotFoundError, RuntimeError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/os/flashers/inject-dtb")
    def inject_assisted_dtb(req: OsFlasherInjectDtbRequest) -> dict[str, Any]:
        _assert_media_token(
            req.boot_root,
            req.expected_boot_media_token,
            required=True,
            label="BOOT",
        )
        try:
            res = assisted_flasher.inject_dtb_into_boot(
                dtb_backup_dir=req.dtb_backup_dir,
                boot_root=req.boot_root,
                allow_mismatch=req.allow_mismatch,
            )
            if res.get("injected"):
                invalidate_linux_cache()
            return res
        except (ValueError, FileNotFoundError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/os/snapshot")
    def start_os_snapshot(req: SystemSnapshotRequest) -> dict[str, Any]:
        try:
            return os_flasher.start_system_snapshot(
                disk_number=req.disk_number,
                destination_dir=req.destination_dir,
                snapshot_name=req.snapshot_name,
                expected_model=req.expected_model,
                expected_size_bytes=req.expected_size_bytes,
                expected_disk_fingerprint=req.expected_disk_fingerprint,
            )
        except (ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/os/jobs")
    def list_os_jobs() -> dict[str, Any]:
        return {"jobs": os_flasher.list_jobs()}

    @app.post("/api/os/jobs/{job_id}/cancel")
    def cancel_os_job(job_id: str) -> dict[str, Any]:
        ok = os_flasher.cancel_job(job_id)
        return {"cancelled": ok}

    @app.delete("/api/os/jobs/{job_id}")
    def dismiss_os_job(job_id: str) -> dict[str, Any]:
        ok = os_flasher.dismiss_job(job_id)
        return {"dismissed": ok}

    @app.get("/api/sd-doctor/disks")
    def list_sd_doctor_disks() -> dict[str, Any]:
        return {"disks": sd_doctor.list_disks()}

    @app.post("/api/sd-doctor/inspect")
    def inspect_sd_doctor_disk(req: SdDoctorInspectRequest) -> dict[str, Any]:
        try:
            return {"disk": sd_doctor.inspect_disk(disk_number=req.disk_number)}
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except (ValueError, RuntimeError, TimeoutError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/sd-doctor/unlock-partition")
    def unlock_sd_doctor_partition(req: SdDoctorUnlockRequest) -> dict[str, Any]:
        try:
            return sd_doctor.unlock_partition(
                disk_number=req.disk_number,
                partition_number=req.partition_number,
                expected_model=req.expected_model,
                expected_size_bytes=req.expected_size_bytes,
                expected_disk_fingerprint=req.expected_disk_fingerprint,
                expected_part_offset=req.expected_part_offset,
                expected_part_size=req.expected_part_size,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except (ValueError, RuntimeError, TimeoutError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/sd-doctor/clean-disk")
    def clean_sd_doctor_disk(req: SdDoctorCleanRequest) -> dict[str, Any]:
        try:
            res = sd_doctor.clean_disk(
                disk_number=req.disk_number,
                expected_model=req.expected_model,
                expected_size_bytes=req.expected_size_bytes,
                expected_disk_fingerprint=req.expected_disk_fingerprint,
                confirm_risky_disk=req.confirm_risky_disk,
                confirmation_phrase=req.confirmation_phrase,
            )
            rom_library.invalidate_cache()
            invalidate_linux_cache()
            return res
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except (ValueError, RuntimeError, TimeoutError) as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    # Serve the embedded Web UI
    web_dir = get_web_dir()
    if web_dir.exists():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")

    return app
