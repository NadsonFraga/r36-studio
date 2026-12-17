"""Unit and integration tests for Phase 4: Resilience to failures, atomic I/O, batch checkpoint & work-stealing."""

from __future__ import annotations

from collections import namedtuple
import errno
import hashlib
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest

from r36studio.api.server import create_app
from r36studio.services import backup_manager as bm_mod
from r36studio.services import io_resilience as ior
from r36studio.services import os_flasher as fl
from r36studio.services.backup_manager import (
    CHECKPOINT_FILENAME,
    MANIFEST_FILENAME,
    BackupManagerService,
    detect_os_family,
)
from r36studio.services.os_detectors import detect_boot_os
from r36studio.services.profile_manager import ProfileManager
from r36studio.services.rom_library import RomLibraryService

DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])


def _wait_job(svc: BackupManagerService, job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = next((j for j in svc.list_jobs() if j["id"] == job_id), None)
        if job and job["status"] != "running":
            return job
        time.sleep(0.03)
    raise AssertionError(f"Job {job_id} did not finish within {timeout}s")


# ---------------------------------------------------------------------------
# 1. Point 1: Shared ArkOS4Clone / dArkOS4Clone BOOT must fail closed
# ---------------------------------------------------------------------------

def test_shared_arkos4clone_darkos4clone_boot_fails_closed_and_blocks_arkos_boot_restore(tmp_path: Path) -> None:
    # Reproduce exact real D:\ layout from dArkOS4Clone (no 'darkos' or 'arkos' word in boot.ini)
    boot_dir = tmp_path / "BOOT"
    boot_dir.mkdir()
    (boot_dir / "boot.ini").write_text(
        'odroidgoa-uboot-config\nsetenv bootargs "root=/dev/mmcblk0p2 rootwait rw"\n'
        "load mmc 1:1 ${dtb_loadaddr} rk3326-r36s-type1-panel1-linux.dtb\n",
        encoding="utf-8",
    )
    (boot_dir / "dtb_selector_win32.exe").write_bytes(b"MZ")
    (boot_dir / "consoles").mkdir()
    (boot_dir / "firstboot.sh").write_text('#!/bin/sh\ngrep -q "dArkOS" /usr/share/plymouth/themes/text.plymouth\n', encoding="utf-8")

    det = detect_boot_os(boot_dir, volume_label="BOOT", hardware_family="clone_k36")
    assert det["os_family"] == "unknown"
    assert "ArkOS4Clone" in det["display_name"] and "dArkOS4Clone" in det["display_name"]
    assert det["expected_linux_fs"] == "ext4_or_btrfs"

    # detect_os_family must ALSO fail closed on ambiguous display string AND on shared BOOT
    assert detect_os_family(os_version=det["display_name"], profile_id="arkos", boot_root=str(boot_dir)) == "unknown"
    assert detect_os_family(os_version="", profile_id="arkos", boot_root=str(boot_dir)) == "unknown"

    # Integration: ArkOS backup with matching clone_k36 hardware MUST STILL BE BLOCKED from restoring dtb/boot
    bkp_dir = tmp_path / "arkos_backup"
    (bkp_dir / "dtb").mkdir(parents=True)
    (bkp_dir / "dtb" / "rf3536k3ka.dtb").write_bytes(b"FAKE_DTB")
    (bkp_dir / "roms" / "gb").mkdir(parents=True)
    (bkp_dir / "roms" / "gb" / "tetris.gb").write_bytes(b"ROMDATA")
    (bkp_dir / MANIFEST_FILENAME).write_text(
        json.dumps(
            {
                "schema_version": 2,
                "complete": True,
                "source_profile_id": "arkos",
                "source_os_version": "ArkOS 2.0 (08232024)",
                "source_os_family": "arkos",
                "hardware_class": "clone_k36",
                "hardware_family": "clone_k36",
                "modules": ["dtb"],
                "consoles": [{"id": "gb", "name": "Game Boy"}],
            }
        ),
        encoding="utf-8",
    )

    rom_dir = tmp_path / "EASYROMS"
    rom_dir.mkdir()
    pm = ProfileManager()
    lib = RomLibraryService(pm)
    bm = BackupManagerService(pm, lib)

    with pytest.raises(ValueError, match="sistema operacional"):
        bm.start_restore_job(
            source_path=str(bkp_dir),
            boot_root=str(boot_dir),
            rom_root=str(rom_dir),
            profile_id="arkos",
            modules=["dtb"],
            target_hardware_family="clone_k36",
            target_os_version=det["display_name"],
            target_os_family=det["os_family"],
        )

    # Portable ROMs restore remains allowed
    job = bm.start_restore_job(
        source_path=str(bkp_dir),
        boot_root=str(boot_dir),
        rom_root=str(rom_dir),
        profile_id="arkos",
        console_ids=["gb"],
        target_hardware_family="clone_k36",
        target_os_version=det["display_name"],
        target_os_family=det["os_family"],
    )
    done = _wait_job(bm, job["id"])
    assert done["status"] == "completed"
    assert (rom_dir / "gb" / "tetris.gb").read_bytes() == b"ROMDATA"


# ---------------------------------------------------------------------------
# 2. Point 3: Transient Defender WinError 5 retry & WinError 183 isolation
# ---------------------------------------------------------------------------

def test_atomic_replace_retries_transient_defender_winerror_5(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tmp_f = tmp_path / "game.gb.r36tmp"
    dest_f = tmp_path / "game.gb"
    tmp_f.write_bytes(b"NEW_PAYLOAD")
    dest_f.write_bytes(b"OLD_PAYLOAD")

    real_replace = ior.os.replace
    attempts = {"n": 0}

    def _flaky_replace(src, dst):
        attempts["n"] += 1
        if attempts["n"] <= 2:
            err = PermissionError("Access denied by Defender")
            err.winerror = 5
            raise err
        return real_replace(src, dst)

    monkeypatch.setattr(ior.os, "replace", _flaky_replace)
    ior.atomic_replace_with_retry(tmp_f, dest_f, retries=5, delays=(0.001, 0.001))
    assert attempts["n"] == 3
    assert dest_f.read_bytes() == b"NEW_PAYLOAD"
    assert not tmp_f.exists()


def test_restore_isolates_winerror_183_file_dir_conflicts_without_aborting(tmp_path: Path) -> None:
    # Reproduce the exact real-world bug:
    # Case A: backup has themes/themes/es-theme-nes-box/tvc/system.png/child.png (dir),
    #         while SD already has themes/es-theme-nes-box/tvc/system.png as a FILE.
    # Case B: backup has themes/themes/es-theme-nes-box/logo.png (file),
    #         while SD already has themes/es-theme-nes-box/logo.png as a DIRECTORY.
    bkp = tmp_path / "bkp"
    (bkp / "themes" / "themes" / "es-theme-nes-box" / "tvc" / "system.png").mkdir(parents=True)
    (bkp / "themes" / "themes" / "es-theme-nes-box" / "tvc" / "system.png" / "child.png").write_bytes(b"CHILD")
    (bkp / "themes" / "themes" / "es-theme-nes-box" / "logo.png").write_bytes(b"LOGO")
    (bkp / "themes" / "themes" / "es-theme-nes-box" / "ok_bg.png").write_bytes(b"GOOD_BG")
    (bkp / "roms" / "gb").mkdir(parents=True)
    (bkp / "roms" / "gb" / "mario.gb").write_bytes(b"MARIO_OK")

    sd = tmp_path / "EASYROMS"
    (sd / "themes" / "es-theme-nes-box" / "tvc").mkdir(parents=True)
    (sd / "themes" / "es-theme-nes-box" / "tvc" / "system.png").write_bytes(b"EXISTING_FILE")
    (sd / "themes" / "es-theme-nes-box" / "logo.png").mkdir(parents=True)

    pm = ProfileManager()
    bm = BackupManagerService(pm, RomLibraryService(pm))
    job = bm.start_restore_job(
        source_path=str(bkp),
        rom_root=str(sd),
        profile_id="arkos",
        modules=["themes"],
        console_ids=["gb"],
    )
    done = _wait_job(bm, job["id"])

    assert done["status"] == "completed"
    assert done["failed_count"] == 2
    assert len(done["failed_files"]) == 2
    assert "conflito" in done["warning"].lower()
    # Non-conflicting files were fully restored despite the 2 conflicts!
    assert (sd / "themes" / "es-theme-nes-box" / "ok_bg.png").read_bytes() == b"GOOD_BG"
    assert (sd / "gb" / "mario.gb").read_bytes() == b"MARIO_OK"
    # Existing conflicting file/folder on SD was not corrupted
    assert (sd / "themes" / "es-theme-nes-box" / "tvc" / "system.png").read_bytes() == b"EXISTING_FILE"
    assert (sd / "themes" / "es-theme-nes-box" / "logo.png").is_dir()


# ---------------------------------------------------------------------------
# 3. Point 2: Batch fsync checkpoint & safe resume (never skips unflushed batch)
# ---------------------------------------------------------------------------

def test_batch_fsync_checkpoint_and_safe_resume(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bkp = tmp_path / "bkp"
    gb_src = bkp / "roms" / "gb"
    gb_src.mkdir(parents=True)
    for i in range(70):
        (gb_src / f"rom_{i:03d}.gb").write_bytes(f"DATA_{i:03d}".encode("utf-8"))

    sd = tmp_path / "EASYROMS"
    sd.mkdir()
    pm = ProfileManager()
    bm = BackupManagerService(pm, RomLibraryService(pm))

    # Track exact fsync order vs checkpoint writes and force crash after batch 1 (64 files) + 2 uncommitted files
    fsynced_paths: list[str] = []
    real_fsync = bm_mod.fsync_file_with_retry
    real_replace = bm_mod.atomic_replace_with_retry
    written_in_run1: list[str] = []

    def _spy_fsync(p: Path, *args, **kwargs) -> bool:
        fsynced_paths.append(p.name)
        return real_fsync(p, *args, **kwargs)

    def _crash_on_67(tmp_p: Path, dst_p: Path, *args, **kwargs) -> None:
        written_in_run1.append(dst_p.name)
        if len(written_in_run1) == 67:
            # Simulate sudden power loss / disk full on 67th file (files 65 & 66 were NOT fsynced to checkpoint!)
            err = OSError(errno.ENOSPC, "No space left on device")
            raise err
        return real_replace(tmp_p, dst_p, *args, **kwargs)

    monkeypatch.setattr(bm_mod, "fsync_file_with_retry", _spy_fsync)
    monkeypatch.setattr(bm_mod, "atomic_replace_with_retry", _crash_on_67)

    job1 = bm.start_restore_job(source_path=str(bkp), rom_root=str(sd), profile_id="arkos", console_ids=["gb"])
    res1 = _wait_job(bm, job1["id"])
    assert res1["status"] == "failed"  # ENOSPC aborts immediately!
    assert len(fsynced_paths) == 64  # Exactly batch 1 was fsynced!

    cp_file = sd / CHECKPOINT_FILENAME
    assert cp_file.is_file()
    cp_data = json.loads(cp_file.read_text(encoding="utf-8"))
    assert len(cp_data["done"]) == 64  # Uncommitted files #65 and #66 are NOT in checkpoint!

    # Also plant an orphan .r36tmp file to verify cleanup on resume
    orphan_tmp = sd / "gb" / "orphan.gb.r36tmp"
    orphan_tmp.write_bytes(b"PARTIAL")

    # Run 2 (resume=True): restore real_replace and verify ONLY remaining 6 files (#65..#70) are copied!
    monkeypatch.setattr(bm_mod, "atomic_replace_with_retry", real_replace)
    copied_in_run2: list[str] = []

    def _spy_replace_run2(tmp_p: Path, dst_p: Path, *args, **kwargs) -> None:
        copied_in_run2.append(dst_p.name)
        return real_replace(tmp_p, dst_p, *args, **kwargs)

    monkeypatch.setattr(bm_mod, "atomic_replace_with_retry", _spy_replace_run2)

    job2 = bm.start_restore_job(source_path=str(bkp), rom_root=str(sd), profile_id="arkos", console_ids=["gb"], resume=True)
    res2 = _wait_job(bm, job2["id"])

    assert res2["status"] == "completed"
    assert res2["skipped_resumed_count"] == 64
    assert len(copied_in_run2) == 6  # Files #65..#70 cleanly rewritten
    assert not orphan_tmp.exists()
    assert not cp_file.exists()  # Checkpoint cleaned up on 100% completion
    assert len(list((sd / "gb").glob("rom_*.gb"))) == 70


def test_checkpoint_fail_closed_when_fsync_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bkp = tmp_path / "bkp"
    (bkp / "roms" / "gb").mkdir(parents=True)
    (bkp / "roms" / "gb" / "a.gb").write_bytes(b"AAA")
    (bkp / "roms" / "gb" / "b.gb").write_bytes(b"BBB")
    sd = tmp_path / "EASYROMS"
    sd.mkdir()

    pm = ProfileManager()
    bm = BackupManagerService(pm, RomLibraryService(pm))

    # Simulate fsync failing on a.gb and aborting on b.gb -> checkpoint must NOT mark a.gb as committed
    monkeypatch.setattr(bm_mod, "fsync_file_with_retry", lambda _p, *a, **kw: False)
    real_replace = bm_mod.atomic_replace_with_retry
    cnt = {"n": 0}

    def _fail_second(tmp_p: Path, dst_p: Path, *a, **kw):
        cnt["n"] += 1
        if cnt["n"] == 2:
            raise OSError(errno.ENOSPC, "Full")
        return real_replace(tmp_p, dst_p, *a, **kw)

    monkeypatch.setattr(bm_mod, "atomic_replace_with_retry", _fail_second)
    job = bm.start_restore_job(source_path=str(bkp), rom_root=str(sd), profile_id="arkos", console_ids=["gb"])
    res = _wait_job(bm, job["id"])
    assert res["status"] == "failed"
    assert not (sd / CHECKPOINT_FILENAME).exists()


# ---------------------------------------------------------------------------
# 4. Pre-check free space, backup manifest LAST, incomplete detection & API cancel
# ---------------------------------------------------------------------------

def test_restore_aborts_before_writing_when_disk_space_insufficient(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bkp = tmp_path / "bkp"
    (bkp / "roms" / "gb").mkdir(parents=True)
    (bkp / "roms" / "gb" / "big.gb").write_bytes(b"X" * 1024 * 1024)
    sd = tmp_path / "EASYROMS"
    sd.mkdir()

    monkeypatch.setattr(ior.shutil, "disk_usage", lambda _p: DiskUsage(10**9, 999_000_000, 10 * 1024 * 1024))
    pm = ProfileManager()
    bm = BackupManagerService(pm, RomLibraryService(pm))
    job = bm.start_restore_job(source_path=str(bkp), rom_root=str(sd), profile_id="arkos", console_ids=["gb"])
    res = _wait_job(bm, job["id"])
    assert res["status"] == "failed"
    assert "Espaço insuficiente" in res["error"]
    assert not (sd / "gb" / "big.gb").exists()


def test_folder_backup_writes_manifest_last_and_detects_incomplete(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sd = tmp_path / "EASYROMS"
    (sd / "gb").mkdir(parents=True)
    (sd / "gb" / "one.gb").write_bytes(b"1111")
    (sd / "gb" / "two.gb").write_bytes(b"2222")
    dst_root = tmp_path / "backups"

    pm = ProfileManager()
    bm = BackupManagerService(pm, RomLibraryService(pm))

    # Interrupt backup after first file -> manifest MUST NOT exist -> inspect flags incomplete_backup=True
    real_replace = bm_mod.atomic_replace_with_retry
    count = {"n": 0}

    def _fail_second(tmp_p: Path, dst_p: Path, *a, **kw):
        count["n"] += 1
        if count["n"] == 2:
            raise OSError("Simulated USB disconnect")
        return real_replace(tmp_p, dst_p, *a, **kw)

    monkeypatch.setattr(bm_mod, "atomic_replace_with_retry", _fail_second)
    job = bm.start_backup_job(
        destination_dir=str(dst_root),
        backup_name="InterruptedBkp",
        output_format="folder",
        rom_root=str(sd),
        profile_id="arkos",
        console_ids=["gb"],
    )
    res = _wait_job(bm, job["id"])
    assert res["status"] == "failed"
    bkp_folder = dst_root / "InterruptedBkp"
    assert not (bkp_folder / MANIFEST_FILENAME).exists()
    insp = bm.inspect_backup_source(str(bkp_folder))
    assert insp["has_manifest"] is False
    assert insp["incomplete_backup"] is True

    # Completed backup DOES have manifest with complete=True -> incomplete_backup=False
    monkeypatch.setattr(bm_mod, "atomic_replace_with_retry", real_replace)
    job_ok = bm.start_backup_job(
        destination_dir=str(dst_root),
        backup_name="CompleteBkp",
        output_format="folder",
        rom_root=str(sd),
        profile_id="arkos",
        console_ids=["gb"],
    )
    res_ok = _wait_job(bm, job_ok["id"])
    assert res_ok["status"] == "completed"
    mdata = json.loads((dst_root / "CompleteBkp" / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    assert mdata["complete"] is True
    insp_ok = bm.inspect_backup_source(str(dst_root / "CompleteBkp"))
    assert insp_ok["incomplete_backup"] is False


def test_api_cancel_backup_job_endpoint(tmp_path: Path) -> None:
    app = create_app()
    client = TestClient(app)
    resp = client.post("/api/backup/jobs/nonexistent/cancel")
    assert resp.status_code == 200
    assert resp.json() == {"cancelled": False}


# ---------------------------------------------------------------------------
# 5. Atomic ROM import + gamelist.xml + space check
# ---------------------------------------------------------------------------

def test_rom_library_atomic_import_and_low_space_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sd = tmp_path / "EASYROMS"
    (sd / "gb").mkdir(parents=True)
    pm = ProfileManager()
    lib = RomLibraryService(pm)

    # Low free space (< size + 16 MiB) -> refused before creating file
    monkeypatch.setattr(ior.shutil, "disk_usage", lambda _p: DiskUsage(10**9, 995_000_000, 5 * 1024 * 1024))
    with pytest.raises(OSError, match="Espaço insuficiente"):
        lib.import_rom_bytes(str(sd), "gb", "zelda.gb", b"ZELDA_ROM", profile_id="arkos")
    assert not (sd / "gb" / "zelda.gb").exists()

    # Normal space -> atomic write + atomic gamelist.xml with zero leftover .r36tmp
    monkeypatch.setattr(ior.shutil, "disk_usage", lambda _p: DiskUsage(10**10, 10**9, 9 * 10**9))
    res = lib.import_rom_bytes(str(sd), "gb", "zelda.gb", b"ZELDA_ROM", profile_id="arkos")
    assert res["filename"] == "zelda.gb"
    assert (sd / "gb" / "zelda.gb").read_bytes() == b"ZELDA_ROM"
    assert (sd / "gb" / "gamelist.xml").is_file()
    assert not list((sd / "gb").glob("*.r36tmp"))


# ---------------------------------------------------------------------------
# 6. Work-stealing downloader, 7z cancel & orphan temp artifact cleanup
# ---------------------------------------------------------------------------

def test_work_stealing_downloader_assembles_exact_payload_and_space_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunks = fl.split_work_chunks(100, 30)
    assert chunks == [(0, 29), (30, 59), (60, 89), (90, 99)]

    payload = bytes((i * 37) % 256 for i in range(64 * 1024))  # 64 KiB synthetic image
    monkeypatch.setattr(fl, "_probe_download_target", lambda _u: ("https://cdn.example/img.xz", len(payload), True))

    # Space pre-check failure
    monkeypatch.setattr(ior.shutil, "disk_usage", lambda _p: DiskUsage(10**9, 999_000_000, 1024))
    with pytest.raises(OSError, match="Espaço livre insuficiente"):
        fl._download_file_accelerated(
            url="https://cdn.example/img.xz",
            tmp_path=tmp_path / "img.part",
            expected_size=len(payload),
            cancel_event=threading.Event(),
            on_progress_delta=lambda _n, _t: None,
            space_margin_bytes=1024 * 1024,
        )

    # Work-stealing assembly with 4 workers and 8 KiB chunks (8 blocks total; worker 0 slowed down)
    monkeypatch.setattr(ior.shutil, "disk_usage", lambda _p: DiskUsage(10**10, 10**9, 9 * 10**9))
    served_ranges: list[tuple[int, int]] = []
    served_lock = threading.Lock()

    class _FakeResp:
        def __init__(self, start: int, end: int) -> None:
            self.status_code = 206
            self._data = payload[start : end + 1]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def raise_for_status(self):
            pass

        def iter_bytes(self, chunk_size: int = 4096):
            yield self._data[: len(self._data) // 2]
            yield self._data[len(self._data) // 2 :]

    class _FakeClient:
        def __init__(self, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def stream(self, _method: str, _url: str, headers: dict):
            rng = headers["Range"].split("=")[1]
            s_str, e_str = rng.split("-")
            s, e = int(s_str), int(e_str)
            with served_lock:
                served_ranges.append((s, e))
            if s == 0:
                time.sleep(0.05)  # Simulate slow first worker so fast workers steal remaining chunks
            return _FakeResp(s, e)

    monkeypatch.setattr(fl.httpx, "Client", _FakeClient)

    part_file = tmp_path / "assembled.img.part"
    total_reported = {"n": 0}
    got = fl._download_file_accelerated(
        url="https://cdn.example/img.xz",
        tmp_path=part_file,
        expected_size=len(payload),
        cancel_event=threading.Event(),
        on_progress_delta=lambda n, _t: total_reported.__setitem__("n", total_reported["n"] + n),
        num_workers=4,
        work_chunk_bytes=8 * 1024,
        min_parallel_bytes=16 * 1024,
        space_margin_bytes=1024,
    )
    assert got == len(payload)
    assert hashlib.sha256(part_file.read_bytes()).hexdigest() == hashlib.sha256(payload).hexdigest()
    assert len(served_ranges) == 8  # 64 KiB / 8 KiB = 8 work-stealing blocks


def test_7z_extraction_cancel_kills_process_and_cleans_temp_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_dir = tmp_path / "os_images"
    out_dir.mkdir()
    part1 = out_dir / "img.7z.001"
    part1.write_bytes(b"7ZDATA")

    monkeypatch.setattr(
        fl,
        "inspect_7z_archive",
        lambda _sz, _p: (1024, [{"path": "img.img", "size_bytes": 1024, "is_folder": False}]),
    )
    monkeypatch.setattr(fl.shutil, "disk_usage", lambda _p: DiskUsage(10**11, 10**10, 9 * 10**10))

    fake_proc = MagicMock()
    fake_proc.poll.return_value = None  # Still running when cancel hits
    fake_proc.wait.return_value = -15
    monkeypatch.setattr(fl.subprocess, "Popen", lambda *a, **kw: fake_proc)

    ev = threading.Event()
    threading.Timer(0.05, ev.set).start()

    with pytest.raises(fl.DownloadCancelledError):
        fl.extract_7z_archive_safe(
            seven_zip=Path("7z.exe"),
            first_part=part1,
            out_dir=out_dir,
            part_paths=[part1],
            delete_parts_after_extract=True,
            cancel_event=ev,
        )

    assert fake_proc.terminate.called
    assert part1.is_file()  # Original .001 preserved
    assert not list(out_dir.glob("_extract_*"))  # Temp folder cleaned up


def test_cleanup_orphaned_temp_artifacts(tmp_path: Path) -> None:
    os_dir = tmp_path / "os_images"
    os_dir.mkdir()
    (os_dir / "keep_me.img.xz").write_bytes(b"VALID")
    (os_dir / "aborted.img.xz.part").write_bytes(b"STALE")
    (os_dir / "half.r36tmp").write_bytes(b"STALE2")
    stale_ext = os_dir / "_extract_abc123"
    stale_ext.mkdir()
    (stale_ext / "junk.img").write_bytes(b"JUNK")

    res = fl.cleanup_orphaned_temp_artifacts(os_dir)
    assert res["removed_files"] == 2
    assert res["removed_dirs"] == 1
    assert (os_dir / "keep_me.img.xz").is_file()
    assert not (os_dir / "aborted.img.xz.part").exists()
    assert not (os_dir / "half.r36tmp").exists()
    assert not stale_ext.exists()
