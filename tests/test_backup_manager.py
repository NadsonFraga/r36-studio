"""Unit tests for universal modular Backup & Restore (folder, ZIP64, cross-OS, hardware guard)."""

from __future__ import annotations

import time
from pathlib import Path
import pytest

from r36studio.services.backup_manager import BackupManagerService
from r36studio.services.profile_manager import ProfileManager
from r36studio.services.rom_library import RomLibraryService


def _wait_job(svc: BackupManagerService, job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        j = next((x for x in svc.list_jobs() if x["id"] == job_id), None)
        if j and j["status"] != "running":
            return j
        time.sleep(0.05)
    raise TimeoutError("Backup/restore job timed out")


def test_modular_backup_zip_and_cross_os_restore(tmp_path: Path) -> None:
    boot = tmp_path / "BOOT"
    boot.mkdir()
    (boot / "rf3536k3ka.dtb").write_bytes(b"DTB_BYTES")
    (boot / "boot.ini").write_text("boot", encoding="utf-8")

    src_roms = tmp_path / "EASYROMS"
    (src_roms / "bios").mkdir(parents=True)
    (src_roms / "bios" / "gba_bios.bin").write_bytes(b"BIOS")
    (src_roms / "gba").mkdir(parents=True)
    (src_roms / "gba" / "Metroid.gba").write_bytes(b"GBA_ROM")
    (src_roms / "gba" / "Metroid.srm").write_bytes(b"SAVE_DATA")
    (src_roms / "gba" / "images").mkdir()
    (src_roms / "gba" / "images" / "Metroid-image.png").write_bytes(b"PNG")
    (src_roms / "gba" / "videos").mkdir()
    (src_roms / "gba" / "videos" / "Metroid.mp4").write_bytes(b"MP4_VIDEO")
    (src_roms / "megadrive").mkdir(parents=True)
    (src_roms / "megadrive" / "Sonic.md").write_bytes(b"MD_ROM")

    pm = ProfileManager()
    lib = RomLibraryService(pm)
    svc = BackupManagerService(pm, lib)

    scan = svc.scan_backup_sources(str(boot), str(src_roms), profile_id="arkos")
    mods_by_id = {m["id"]: m for m in scan["modules"]}
    assert mods_by_id["dtb"]["available"] is True
    assert mods_by_id["bios"]["available"] is True
    assert mods_by_id["saves"]["available"] is True
    assert {c["id"] for c in scan["consoles"]} == {"gba", "megadrive"}

    # 1. Create modular ZIP64 backup (exclude videos, include images)
    bkp_dir = tmp_path / "OutBackups"
    job = svc.start_backup_job(
        destination_dir=str(bkp_dir),
        backup_name="TestBackup",
        output_format="zip",
        boot_root=str(boot),
        rom_root=str(src_roms),
        profile_id="arkos",
        modules=["dtb", "bios", "saves"],
        console_ids=["gba", "megadrive"],
        include_images=True,
        include_videos=False,
        hardware_class="clone_k36",
        os_version="ArkOS 2.0",
    )
    done = _wait_job(svc, job["id"])
    assert done["status"] == "completed", done.get("error")
    zip_path = Path(done["output_path"])
    assert zip_path.is_file()

    # 2. Inspect ZIP backup
    info = svc.inspect_backup_source(str(zip_path))
    assert info["format"] == "zip"
    assert info["has_manifest"] is True
    assert info["hardware_class"] == "clone_k36"
    assert {m["id"] for m in info["modules"]} == {"dtb", "bios", "saves"}
    assert {c["id"] for c in info["consoles"]} == {"gba", "megadrive"}

    # 3. Hardware safety guard blocks restoring clone_k36 DTB onto original_r36s
    dst_boot = tmp_path / "DST_BOOT"
    dst_boot.mkdir()
    dst_roms = tmp_path / "STORAGE"
    (dst_roms / "roms").mkdir(parents=True)

    with pytest.raises(ValueError, match="Trava de segurança"):
        svc.start_restore_job(
            source_path=str(zip_path),
            boot_root=str(dst_boot),
            rom_root=str(dst_roms),
            profile_id="rocknix",
            modules=["dtb", "bios"],
            console_ids=["gba", "megadrive"],
            target_hardware_class="original_r36s",
        )

    # 4. Cross-OS restore (ArkOS -> ROCKNIX STORAGE/roms/..., megadrive -> genesis) without DTB succeeds!
    rjob = svc.start_restore_job(
        source_path=str(zip_path),
        boot_root=str(dst_boot),
        rom_root=str(dst_roms),
        profile_id="rocknix",
        modules=["bios", "saves"],
        console_ids=["gba", "megadrive"],
        target_hardware_class="original_r36s",
    )
    rdone = _wait_job(svc, rjob["id"])
    assert rdone["status"] == "completed", rdone.get("error")
    assert (dst_roms / "roms" / "bios" / "gba_bios.bin").read_bytes() == b"BIOS"
    assert (dst_roms / "roms" / "gba" / "Metroid.gba").read_bytes() == b"GBA_ROM"
    assert (dst_roms / "roms" / "gba" / "Metroid.srm").read_bytes() == b"SAVE_DATA"
    assert (dst_roms / "roms" / "gba" / "images" / "Metroid-image.png").read_bytes() == b"PNG"
    assert not (dst_roms / "roms" / "gba" / "videos" / "Metroid.mp4").exists()
    assert (dst_roms / "roms" / "genesis" / "Sonic.md").read_bytes() == b"MD_ROM"
