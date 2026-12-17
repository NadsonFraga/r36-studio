"""Regression tests for Phase 1A: physical disk identity, UAC revalidation, risky-disk gates,
2-partition snapshot blocking, dual fail-safe (hardware + OS) on backup/restore, and HTTP 409 media guards.
"""

from __future__ import annotations

import json
import time
from collections import namedtuple
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from r36studio.api.server import create_app
from r36studio.services import backup_manager as bm_mod
from r36studio.services import os_flasher as flasher_mod
from r36studio.services import sd_partition_doctor as doc
from r36studio.services.backup_manager import BackupManagerService, detect_os_family
from r36studio.services.profile_manager import ProfileManager
from r36studio.services.rom_library import RomLibraryService


def _wait_backup_job(svc: BackupManagerService, job_id: str, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        j = next((x for x in svc.list_jobs() if x["id"] == job_id), None)
        if j and j["status"] != "running":
            return j
        time.sleep(0.05)
    raise TimeoutError("Backup/restore job timed out")


def _sample_usb_sd(
    *,
    disk_number: int = 1,
    size_bytes: int = 64 * doc.GIB,
    media_type: str = "Unspecified",
    disk_signature: str = "11223344",
    volume_serial: str = "AABB1122",
    label: str = "EASYROMS",
    file_system: str = "exFAT",
    mbr_type: int = 0x07,
) -> dict[str, Any]:
    d: dict[str, Any] = {
        "disk_number": disk_number,
        "friendly_name": "Generic USB SD Reader",
        "bus_type": "USB",
        "media_type": media_type,
        "unique_id": "READER_UID_FIXED_001",
        "serial_number": "121220160204",  # Reader serial, NOT card CID
        "partition_style": "MBR",
        "disk_signature": disk_signature,
        "disk_guid": "",
        "size_bytes": size_bytes,
        "is_system": False,
        "is_boot": False,
        "drive_letters": ["E:"],
        "partitions": [
            {
                "number": 1,
                "offset": 16 * 1024**2,
                "size": 100 * 1024**2,
                "drive_letter": "D:",
                "mbr_type": 0x0C,
                "gpt_type": "",
                "file_system": "FAT32",
                "label": "BOOT",
                "volume_serial": "10102020",
            },
            {
                "number": 3,
                "offset": 9 * doc.GIB,
                "size": 50 * doc.GIB,
                "drive_letter": "E:",
                "mbr_type": mbr_type,
                "gpt_type": "",
                "file_system": file_system,
                "label": label,
                "volume_serial": volume_serial,
            },
        ],
    }
    d["disk_fingerprint"] = doc.compute_disk_fingerprint(d)
    return d


def test_disk_fingerprint_detects_same_size_card_swap_in_same_usb_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    card_a = _sample_usb_sd(disk_signature="11223344", volume_serial="AAAA1111")
    card_b = _sample_usb_sd(disk_signature="99887766", volume_serial="BBBB2222")

    # Same USB reader (same model, size, unique_id, serial_number), different cards inside
    assert card_a["friendly_name"] == card_b["friendly_name"]
    assert card_a["size_bytes"] == card_b["size_bytes"]
    assert card_a["unique_id"] == card_b["unique_id"]
    assert card_a["serial_number"] == card_b["serial_number"]
    assert card_a["disk_fingerprint"] != card_b["disk_fingerprint"]

    # Clean invoked with Card A's fingerprint while Card B is now in the reader -> MUST abort under UAC
    monkeypatch.setattr(doc, "list_external_disks_detailed", lambda: [card_b])
    called = []
    monkeypatch.setattr(doc, "_run_diskpart_script", lambda s: (called.append(s), (0, "OK", ""))[1])

    with pytest.raises(RuntimeError, match="identidade/layout"):
        doc._clean_disk_direct(
            1,
            card_a["friendly_name"],
            card_a["size_bytes"],
            expected_disk_fingerprint=card_a["disk_fingerprint"],
        )
    assert called == []


def test_backend_risky_disk_guard_blocks_hdd_ntfs_large_and_personal_usb_even_when_unspecified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. External 500 GB SSD reporting MediaType=Unspecified
    ssd_500 = _sample_usb_sd(size_bytes=465 * doc.GIB, media_type="Unspecified")
    assert doc.evaluate_disk_destructive_risk(ssd_500)["requires_extra_confirmation"] is True

    # 2. Mechanical USB HDD (128 GB)
    hdd_128 = _sample_usb_sd(size_bytes=120 * doc.GIB, media_type="HDD")
    assert doc.evaluate_disk_destructive_risk(hdd_128)["requires_extra_confirmation"] is True

    # 3. 64 GB USB drive with NTFS partition (console SDs never use NTFS)
    ntfs_usb = _sample_usb_sd(size_bytes=59 * doc.GIB, media_type="Unspecified", file_system="NTFS", label="BACKUP_PC")
    assert doc.evaluate_disk_destructive_risk(ntfs_usb)["requires_extra_confirmation"] is True

    # 4. 32 GB personal FAT32 flash drive (MediaType=Unspecified, no console/Linux markers)
    personal_usb = {
        "disk_number": 1,
        "friendly_name": "SanDisk Ultra USB",
        "bus_type": "USB",
        "media_type": "Unspecified",
        "unique_id": "USB_FLASH_1",
        "serial_number": "S1",
        "partition_style": "MBR",
        "disk_signature": "44556677",
        "disk_guid": "",
        "size_bytes": 29 * doc.GIB,
        "is_system": False,
        "is_boot": False,
        "drive_letters": ["F:"],
        "partitions": [
            {
                "number": 1,
                "offset": 1024 * 1024,
                "size": 29 * doc.GIB - 1024 * 1024,
                "drive_letter": "F:",
                "mbr_type": 0x0C,
                "gpt_type": "",
                "file_system": "FAT32",
                "label": "DOCUMENTOS",
                "volume_serial": "DEAD1234",
            }
        ],
    }
    personal_usb["disk_fingerprint"] = doc.compute_disk_fingerprint(personal_usb)
    assert doc.evaluate_disk_destructive_risk(personal_usb)["requires_extra_confirmation"] is True

    # 5. Console SD card (64 GiB with BOOT/EASYROMS) and blank cleaned SD (0 partitions) -> NOT flagged risky
    console_sd = _sample_usb_sd(size_bytes=59 * doc.GIB)
    assert doc.evaluate_disk_destructive_risk(console_sd)["requires_extra_confirmation"] is False
    blank_sd = {**console_sd, "partitions": [], "drive_letters": [], "partition_style": "RAW"}
    assert doc.evaluate_disk_destructive_risk(blank_sd)["requires_extra_confirmation"] is False

    # Backend UAC worker MUST refuse risky disk without confirm_risky_disk + exact phrase
    monkeypatch.setattr(doc, "list_external_disks_detailed", lambda: [personal_usb])
    calls: list[str] = []
    monkeypatch.setattr(doc, "_run_diskpart_script", lambda s: (calls.append(s), (0, "OK", ""))[1])
    monkeypatch.setattr(doc, "_refresh_windows_disk", lambda _n: None)
    monkeypatch.setattr(doc.time, "sleep", lambda _s: None)

    with pytest.raises(RuntimeError, match="confirmação reforçada"):
        doc._clean_disk_direct(
            1,
            personal_usb["friendly_name"],
            personal_usb["size_bytes"],
            expected_disk_fingerprint=personal_usb["disk_fingerprint"],
            confirm_risky_disk=False,
            confirmation_phrase="",
        )
    assert calls == []

    # Wrong phrase -> still refused
    with pytest.raises(RuntimeError, match="confirmação reforçada"):
        doc._clean_disk_direct(
            1,
            personal_usb["friendly_name"],
            personal_usb["size_bytes"],
            expected_disk_fingerprint=personal_usb["disk_fingerprint"],
            confirm_risky_disk=True,
            confirmation_phrase="LIMPAR 99",
        )
    assert calls == []

    # Exact phrase + flag -> allowed
    res = doc._clean_disk_direct(
        1,
        personal_usb["friendly_name"],
        personal_usb["size_bytes"],
        expected_disk_fingerprint=personal_usb["disk_fingerprint"],
        confirm_risky_disk=True,
        confirmation_phrase="LIMPAR 1",
    )
    assert res["ok"] is True
    assert len(calls) == 1


def test_unlock_partition_uac_reverification_blocks_disk_or_partition_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    inspected_disk = _sample_usb_sd(mbr_type=0x11)
    inspected_disk["partitions"][1].update(
        {
            "status": "fixable_hidden_or_wrong_type",
            "effective_fs": "exfat",
            "can_unlock": True,
            "drive_letter": "",
        }
    )
    inspected_disk["disk_fingerprint"] = doc.compute_disk_fingerprint(inspected_disk)

    monkeypatch.setattr(doc, "_inspect_disk_signatures_direct", lambda _n: inspected_disk)
    calls: list[str] = []
    monkeypatch.setattr(doc, "_run_diskpart_script", lambda s: (calls.append(s), (0, "OK", ""))[1])

    # Model changed
    with pytest.raises(RuntimeError, match="modelo"):
        doc._unlock_partition_direct(1, 3, expected_model="Other Reader")

    # Size changed
    with pytest.raises(RuntimeError, match="capacidade"):
        doc._unlock_partition_direct(1, 3, expected_size_bytes=12345)

    # Fingerprint changed (same reader, swapped card)
    with pytest.raises(RuntimeError, match="identidade/layout"):
        doc._unlock_partition_direct(1, 3, expected_disk_fingerprint="0000000000000000")

    # Partition offset changed
    with pytest.raises(RuntimeError, match="offset"):
        doc._unlock_partition_direct(1, 3, expected_part_offset=999999)

    # Partition size changed
    with pytest.raises(RuntimeError, match="tamanho"):
        doc._unlock_partition_direct(1, 3, expected_part_size=777777)

    assert calls == []


def test_snapshot_blocks_2_partition_layouts_oversize_low_space_and_cleans_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. 2-partition ROCKNIX/AmberELEC layout -> MUST be blocked
    rocknix_disk = {
        "disk_number": 1,
        "friendly_name": "SD Reader",
        "bus_type": "USB",
        "size_bytes": 64 * doc.GIB,
        "is_system": False,
        "is_boot": False,
        "drive_letters": ["D:"],
        "partitions": [
            {"number": 1, "offset": 16 * 1024**2, "size": 2 * doc.GIB, "drive_letter": "D:"},
            {"number": 2, "offset": 2 * doc.GIB + 16 * 1024**2, "size": 60 * doc.GIB, "drive_letter": ""},
        ],
    }
    with pytest.raises(ValueError, match="2 ou menos partições"):
        flasher_mod.validate_snapshot_eligibility(rocknix_disk)

    # 2. 3-partition layout exceeding 16 GiB OS partitions -> MUST be blocked
    huge_os_disk = {
        **rocknix_disk,
        "partitions": [
            {"number": 1, "offset": 16 * 1024**2, "size": 1 * doc.GIB},
            {"number": 2, "offset": 1 * doc.GIB + 16 * 1024**2, "size": 18 * doc.GIB},
            {"number": 3, "offset": 19 * doc.GIB + 16 * 1024**2, "size": 40 * doc.GIB},
        ],
    }
    with pytest.raises(ValueError, match="limite seguro"):
        flasher_mod.validate_snapshot_eligibility(huge_os_disk)

    # 3. Valid 3-partition layout with insufficient free space on destination -> MUST raise OSError
    valid_disk = {
        **rocknix_disk,
        "partitions": [
            {"number": 1, "offset": 16 * 1024**2, "size": 100 * 1024**2},
            {"number": 2, "offset": 116 * 1024**2, "size": 4 * doc.GIB},
            {"number": 3, "offset": 116 * 1024**2 + 4 * doc.GIB, "size": 50 * doc.GIB},
        ],
    }
    Usage = namedtuple("usage", ["total", "used", "free"])
    monkeypatch.setattr(flasher_mod.shutil, "disk_usage", lambda _p: Usage(10 * doc.GIB, 9 * doc.GIB, 1 * doc.GIB))
    with pytest.raises(OSError, match="Espaço livre insuficiente"):
        flasher_mod.validate_snapshot_eligibility(valid_disk, destination_dir=tmp_path)

    # 4. Sufficient free space -> succeeds and returns exact byte limit
    monkeypatch.setattr(flasher_mod.shutil, "disk_usage", lambda _p: Usage(100 * doc.GIB, 10 * doc.GIB, 90 * doc.GIB))
    assert flasher_mod.validate_snapshot_eligibility(valid_disk, destination_dir=tmp_path) == 116 * 1024**2 + 4 * doc.GIB

    # 5. _elevated_snapshot_main rejects fingerprint mismatch and leaves no .img.gz or .part behind
    valid_disk["disk_fingerprint"] = doc.compute_disk_fingerprint(valid_disk)
    monkeypatch.setattr(flasher_mod, "list_removable_disks", lambda: [valid_disk])
    out_gz = tmp_path / "snap.img.gz"
    status_file = tmp_path / "status.json"
    with pytest.raises(SystemExit):
        flasher_mod._elevated_snapshot_main(
            disk_number=1,
            output_gz_path=out_gz,
            status_path=status_file,
            expected_disk_fingerprint="deadbeef00000000",
        )
    assert not out_gz.exists()
    assert not out_gz.with_suffix(".gz.part").exists()
    st = json.loads(status_file.read_text(encoding="utf-8"))
    assert st["status"] == "failed"
    assert "identidade/layout" in st["error"]


def test_backup_restore_dual_failsafe_hardware_os_and_legacy_unknown_inference(tmp_path: Path) -> None:
    pm = ProfileManager()
    lib = RomLibraryService(pm)
    svc = BackupManagerService(pm, lib)

    # A) Legacy backup with hardware_class="unknown" and NO recognizable DTB
    legacy_unknown = tmp_path / "LegacyUnknown"
    (legacy_unknown / "dtb").mkdir(parents=True)
    (legacy_unknown / "dtb" / "custom_unrecognized.dtb").write_bytes(b"NOT_A_KNOWN_DTB_PAYLOAD")
    (legacy_unknown / "bios").mkdir()
    (legacy_unknown / "bios" / "psx.bin").write_bytes(b"BIOS")
    (legacy_unknown / "r36studio_backup.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "source_profile_id": "arkos",
                "source_os_version": "ArkOS 2.0",
                "hardware_class": "unknown",
                "modules": ["dtb", "bios"],
                "consoles": [],
            }
        ),
        encoding="utf-8",
    )

    dst_boot = tmp_path / "DST_BOOT"
    dst_boot.mkdir()
    (dst_boot / "boot.ini").write_text("boot", encoding="utf-8")
    dst_roms = tmp_path / "DST_ROMS"
    dst_roms.mkdir()

    # Restoring DTB from legacy unknown backup MUST be blocked (fail-safe!)
    with pytest.raises(ValueError, match="fail-safe"):
        svc.start_restore_job(
            source_path=str(legacy_unknown),
            boot_root=str(dst_boot),
            rom_root=str(dst_roms),
            profile_id="arkos",
            modules=["dtb", "bios"],
            target_hardware_family="clone_k36",
            target_os_version="ArkOS 2.0",
        )

    # Restoring ONLY portable modules (bios) from legacy unknown backup MUST succeed!
    j_ok = svc.start_restore_job(
        source_path=str(legacy_unknown),
        boot_root=str(dst_boot),
        rom_root=str(dst_roms),
        profile_id="arkos",
        modules=["bios"],
        target_hardware_family="clone_k36",
    )
    done = _wait_backup_job(svc, j_ok["id"])
    assert done["status"] == "completed", done.get("error")
    assert (dst_roms / "bios" / "psx.bin").read_bytes() == b"BIOS"

    # B) Legacy backup with hardware_class="unknown" BUT containing rf3536k3ka.dtb -> retroactive inference!
    legacy_with_dtb = tmp_path / "LegacyWithK36Dtb"
    (legacy_with_dtb / "dtb").mkdir(parents=True)
    (legacy_with_dtb / "dtb" / "rf3536k3ka.dtb").write_bytes(b"rk3326-evb-lp3-v12 rf3536 dummy")
    (legacy_with_dtb / "r36studio_backup.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "source_profile_id": "arkos",
                "source_os_version": "ArkOS 2.0 (08232024)",
                "hardware_class": "unknown",
                "modules": ["dtb"],
                "consoles": [],
            }
        ),
        encoding="utf-8",
    )
    inspected = svc.inspect_backup_source(str(legacy_with_dtb))
    assert inspected["hardware_family"] == "clone_k36"
    assert inspected["inferred_from_dtb"] is True
    assert inspected["source_os_family"] == "arkos"

    # C) SAME hardware (clone_k36), DIFFERENT OS (ArkOS backup -> dArkOS4Clone target) -> MUST BLOCK boot/dtb!
    with pytest.raises(ValueError, match="sistemas diferentes"):
        svc.start_restore_job(
            source_path=str(legacy_with_dtb),
            boot_root=str(dst_boot),
            rom_root=str(dst_roms),
            profile_id="arkos",
            modules=["dtb"],
            target_hardware_family="clone_k36",
            target_os_version="dArkOS4Clone 20261126",
        )

    # D) SAME hardware (clone_k36), UNKNOWN target OS (bare boot.ini, empty target_os_version) -> MUST BLOCK!
    assert detect_os_family("", "arkos", str(dst_boot)) == "unknown"
    with pytest.raises(ValueError, match="sistema operacional"):
        svc.start_restore_job(
            source_path=str(legacy_with_dtb),
            boot_root=str(dst_boot),
            rom_root=str(dst_roms),
            profile_id="arkos",
            modules=["dtb"],
            target_hardware_family="clone_k36",
            target_os_version="",
        )

    # E) SAME hardware (clone_k36) AND SAME OS (arkos -> arkos) -> MUST ALLOW!
    j_same = svc.start_restore_job(
        source_path=str(legacy_with_dtb),
        boot_root=str(dst_boot),
        rom_root=str(dst_roms),
        profile_id="arkos",
        modules=["dtb"],
        target_hardware_family="clone_k36",
        target_os_version="ArkOS 2.0",
    )
    done_same = _wait_backup_job(svc, j_same["id"])
    assert done_same["status"] == "completed", done_same.get("error")
    assert (dst_boot / "rf3536k3ka.dtb").is_file()


def test_http_409_media_session_guard_and_in_flight_swap_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bkp = tmp_path / "BkpSrc"
    (bkp / "bios").mkdir(parents=True)
    for i in range(5):
        (bkp / "bios" / f"f{i}.bin").write_bytes(b"X" * 1024)
    dst_roms = tmp_path / "DST_ROMS"
    dst_roms.mkdir()
    dst_boot = tmp_path / "DST_BOOT"
    dst_boot.mkdir()
    (dst_boot / "boot.ini").write_text("boot", encoding="utf-8")
    dtb_bkp = tmp_path / "dtb_bkp"
    dtb_bkp.mkdir()
    (dtb_bkp / "rf3536k3ka.dtb").write_bytes(b"DTB")

    client = TestClient(create_app())

    # 1. Restore with mismatched expected_rom_media_token -> HTTP 409 Conflict
    r_rst = client.post(
        "/api/backup/restore",
        json={
            "source_path": str(bkp),
            "rom_root": str(dst_roms),
            "modules": ["bios"],
            "expected_rom_media_token": "WRONG_SERIAL:12345:EASYROMS",
        },
    )
    assert r_rst.status_code == 409

    # 2. Apply-changes with mismatched expected_rom_media_token -> HTTP 409 Conflict
    r_app = client.post(
        "/api/library/apply-changes",
        json={
            "rom_root": str(dst_roms),
            "expected_rom_media_token": "WRONG_SERIAL:12345:EASYROMS",
            "changes": [],
        },
    )
    assert r_app.status_code == 409

    # 3. Inject-DTB with mismatched expected_boot_media_token -> HTTP 409 Conflict
    r_inj = client.post(
        "/api/os/flashers/inject-dtb",
        json={
            "dtb_backup_dir": str(dtb_bkp),
            "boot_root": str(dst_boot),
            "allow_mismatch": True,
            "expected_boot_media_token": "WRONG_SERIAL:99999:BOOT",
        },
    )
    assert r_inj.status_code == 409

    # 4. In-flight card swap during restore aborts job cleanly
    pm = ProfileManager()
    lib = RomLibraryService(pm)
    svc = BackupManagerService(pm, lib)

    tokens = iter([
        {"exists": True, "media_token": "CARD_A:50000:EASYROMS"},
        {"exists": True, "media_token": "CARD_B:50000:EASYROMS"},
        {"exists": True, "media_token": "CARD_B:50000:EASYROMS"},
    ])
    monkeypatch.setattr(bm_mod, "get_volume_identity", lambda _p: next(tokens, {"exists": True, "media_token": "CARD_B:50000:EASYROMS"}))
    # Force immediate in-flight check on every file by jumping monotonic clock
    clock_vals = iter([100.0, 102.0, 104.0, 106.0, 108.0, 110.0, 112.0, 114.0])
    monkeypatch.setattr(bm_mod.time, "monotonic", lambda: next(clock_vals, 200.0))

    job = svc.start_restore_job(
        source_path=str(bkp),
        rom_root=str(dst_roms),
        modules=["bios"],
        expected_rom_media_token="CARD_A:50000:EASYROMS",
    )
    res = _wait_backup_job(svc, job["id"])
    assert res["status"] == "failed"
    assert "trocado" in (res.get("error") or "").lower()


def test_drives_watch_changes_signature_when_same_letter_gets_different_volume_serial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psutil
    from r36studio.api import server as srv_mod

    Part = namedtuple("sdiskpart", ["device", "mountpoint", "fstype", "opts"])
    monkeypatch.setattr(psutil, "disk_partitions", lambda all=False: [Part("E:\\", "E:\\", "exFAT", "rw,removable")])

    current_serial = {"val": "AAAA1111"}
    monkeypatch.setattr(
        srv_mod,
        "get_volume_identity",
        lambda m: {
            "exists": bool(m),
            "mount": m,
            "volume_serial": current_serial["val"],
            "label": "EASYROMS",
            "fstype": "exFAT",
            "total_bytes": 53700000000,
            "media_token": f"{current_serial['val']}:53700000000:EASYROMS",
        },
    )
    monkeypatch.setattr(srv_mod, "compute_boot_dir_digest", lambda _p: "")

    client = TestClient(create_app())
    w1 = client.get("/api/drives/watch", params={"rom_root": "E:\\"}).json()

    # Swap to Card B on the EXACT same drive letter E:\
    current_serial["val"] = "BBBB2222"
    w2 = client.get("/api/drives/watch", params={"rom_root": "E:\\"}).json()

    assert w1["mounts"] == w2["mounts"] == ["E:\\"]
    assert w1["signature"] != w2["signature"]
    assert w1["rom_media_token"] != w2["rom_media_token"]


def _make_btrfs_head(label: str = "ROOTFS") -> bytes:
    buf = bytearray(doc.SIGNATURE_READ_BYTES)
    off = doc.BTRFS_SUPER_OFFSET
    buf[off + 0x40 : off + 0x48] = doc.BTRFS_MAGIC
    import struct
    struct.pack_into("<I", buf, off + 0x90, 4096)   # sectorsize
    struct.pack_into("<I", buf, off + 0x94, 16384)  # nodesize
    raw_lbl = label.encode("utf-8")[:255]
    buf[off + 0x12B : off + 0x12B + len(raw_lbl)] = raw_lbl
    return bytes(buf)


def test_btrfs_f2fs_xfs_and_unknown_filesystems_are_blocked_from_unlock(monkeypatch: pytest.MonkeyPatch) -> None:
    import struct

    # 1. dArkOS BTRFS ROOTFS (magic at 0x10040) -> detected and strictly untouchable
    btrfs_sig = doc.detect_filesystem_signature(_make_btrfs_head("ROOTFS"))
    assert btrfs_sig["fs_type"] == "btrfs"
    assert btrfs_sig["label"] == "ROOTFS"
    cls_btrfs = doc.classify_partition(
        {"number": 2, "drive_letter": "", "mbr_type": 0x83, "gpt_type": "", "file_system": ""},
        "MBR",
        detected_sig=btrfs_sig,
    )
    assert cls_btrfs["status"] == "healthy_linux_btrfs"
    assert cls_btrfs["can_unlock"] is False

    # 2. EXFAT boot sector + stale BTRFS at 0x10040 -> still prioritizes EXFAT
    stale_btrfs_with_exfat = bytearray(_make_btrfs_head("OLD_BTRFS"))
    stale_btrfs_with_exfat[3:11] = b"EXFAT   "
    stale_btrfs_with_exfat[510:512] = b"\x55\xaa"
    assert doc.detect_filesystem_signature(bytes(stale_btrfs_with_exfat))["fs_type"] == "exfat"

    # 3. F2FS & XFS detected and blocked
    f2fs_buf = bytearray(2048)
    struct.pack_into("<I", f2fs_buf, 1024, doc.F2FS_SUPER_MAGIC)
    assert doc.detect_filesystem_signature(bytes(f2fs_buf))["fs_type"] == "f2fs"

    xfs_buf = bytearray(512)
    xfs_buf[0:4] = b"XFSB"
    struct.pack_into(">I", xfs_buf, 4, 4096)
    assert doc.detect_filesystem_signature(bytes(xfs_buf))["fs_type"] == "xfs"

    # 4. _unlock_partition_direct MUST refuse BTRFS AND raw_or_unknown before calling diskpart
    fake_disk = _sample_usb_sd()
    fake_disk["partitions"] = [
        {
            "number": 2,
            "offset": 100 * 1024**2,
            "size": 10 * doc.GIB,
            "status": "healthy_linux_btrfs",
            "effective_fs": "btrfs",
            "can_unlock": False,
        },
        {
            "number": 3,
            "offset": 11 * doc.GIB,
            "size": 30 * doc.GIB,
            "status": "corrupted_or_unformatted_roms",
            "effective_fs": "raw",
            "can_unlock": False,
        },
    ]
    monkeypatch.setattr(doc, "_inspect_disk_signatures_direct", lambda _n: fake_disk)
    calls: list[str] = []
    monkeypatch.setattr(doc, "_run_diskpart_script", lambda s: (calls.append(s), (0, "OK", ""))[1])

    with pytest.raises(RuntimeError, match="BTRFS"):
        doc._unlock_partition_direct(1, 2)
    with pytest.raises(RuntimeError, match="fail-closed"):
        doc._unlock_partition_direct(1, 3)
    assert calls == []


def test_direct_api_calls_fail_closed_when_identity_missing_empty_or_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from r36studio.api import server as srv_mod

    fake_sd = _sample_usb_sd()
    monkeypatch.setattr(doc, "list_external_disks_detailed", lambda: [fake_sd])
    monkeypatch.setattr(flasher_mod, "list_removable_disks", lambda: [fake_sd])
    uac_called: list[Any] = []
    monkeypatch.setattr(doc, "_run_elevated_action", lambda *a, **k: (uac_called.append(a), {"ok": True})[1])

    client = TestClient(create_app())

    # 1. Direct API clean-disk without expected_disk_fingerprint -> 400 (fail-closed)
    r_clean = client.post(
        "/api/sd-doctor/clean-disk",
        json={
            "disk_number": 1,
            "expected_model": fake_sd["friendly_name"],
            "expected_size_bytes": fake_sd["size_bytes"],
            "expected_disk_fingerprint": "",
        },
    )
    assert r_clean.status_code == 400

    # 2. Direct API unlock-partition without explicit identity/offset/size -> 400 (fail-closed)
    r_unlock = client.post(
        "/api/sd-doctor/unlock-partition",
        json={"disk_number": 1, "partition_number": 3},
    )
    assert r_unlock.status_code == 400

    # 3. Direct API snapshot without fingerprint -> 400 (fail-closed)
    r_snap = client.post("/api/os/snapshot", json={"disk_number": 1})
    assert r_snap.status_code == 400
    assert uac_called == []

    # 4. Direct API backup/restore, inject-dtb, and external apply-changes without media_token -> 409 (fail-closed)
    bkp = tmp_path / "Bkp"
    (bkp / "bios").mkdir(parents=True)
    (bkp / "bios" / "a.bin").write_bytes(b"A")
    dst_roms = tmp_path / "ROMS"
    dst_roms.mkdir()
    dst_boot = tmp_path / "BOOT"
    dst_boot.mkdir()
    (dst_boot / "boot.ini").write_text("boot", encoding="utf-8")
    dtb_bkp = tmp_path / "dtb_bkp"
    dtb_bkp.mkdir()
    (dtb_bkp / "rf3536k3ka.dtb").write_bytes(b"DTB")

    assert client.post(
        "/api/backup/restore",
        json={"source_path": str(bkp), "rom_root": str(dst_roms), "modules": ["bios"]},
    ).status_code == 409

    assert client.post(
        "/api/os/flashers/inject-dtb",
        json={"dtb_backup_dir": str(dtb_bkp), "boot_root": str(dst_boot), "allow_mismatch": True},
    ).status_code == 409

    assert client.post(
        "/api/library/apply-changes",
        json={"rom_root": "Z:\\EASYROMS", "changes": []},
    ).status_code == 409

    # 5. Unreadable volume serial (identity_valid=False) -> MUST fail closed with 409
    monkeypatch.setattr(
        srv_mod,
        "get_volume_identity",
        lambda _p: {
            "exists": True,
            "identity_valid": False,
            "mount": "E:\\",
            "volume_serial": "",
            "label": "EASYROMS",
            "fstype": "exFAT",
            "total_bytes": 50 * doc.GIB,
            "media_token": "",
        },
    )
    assert client.post(
        "/api/backup/restore",
        json={
            "source_path": str(bkp),
            "rom_root": str(dst_roms),
            "modules": ["bios"],
            "expected_rom_media_token": "NOSERIAL:0:EASYROMS",
        },
    ).status_code == 409


def test_risky_disk_no_false_negatives_for_games_boot_or_lone_0x83_linux_drives() -> None:
    def _single_part_usb(label: str, mbr_type: int = 0x0C, fs: str = "FAT32", size_gib: int = 64) -> dict[str, Any]:
        return {
            "disk_number": 2,
            "friendly_name": "USB Drive",
            "bus_type": "USB",
            "media_type": "Unspecified",
            "size_bytes": size_gib * doc.GIB,
            "is_system": False,
            "is_boot": False,
            "drive_letters": ["F:"] if fs else [],
            "partitions": [
                {
                    "number": 1,
                    "offset": 1024 * 1024,
                    "size": size_gib * doc.GIB - 1024 * 1024,
                    "drive_letter": "F:" if fs else "",
                    "mbr_type": mbr_type,
                    "gpt_type": "",
                    "file_system": fs,
                    "label": label,
                }
            ],
        }

    # Pendrive labeled GAMES -> MUST require extra confirmation
    assert doc.evaluate_disk_destructive_risk(_single_part_usb("GAMES"))["requires_extra_confirmation"] is True
    # Pendrive labeled BOOT -> MUST require extra confirmation
    assert doc.evaluate_disk_destructive_risk(_single_part_usb("BOOT"))["requires_extra_confirmation"] is True
    # Linux USB drive with single 0x83 partition -> MUST require extra confirmation
    assert doc.evaluate_disk_destructive_risk(_single_part_usb("", mbr_type=0x83, fs="", size_gib=120))["requires_extra_confirmation"] is True
    # 2-partition USB where "BOOT" is 50 GiB (not a handheld boot partition) -> MUST require extra confirmation
    oversized_boot = {
        "disk_number": 2,
        "friendly_name": "USB SSD",
        "bus_type": "USB",
        "media_type": "Unspecified",
        "size_bytes": 120 * doc.GIB,
        "is_system": False,
        "is_boot": False,
        "drive_letters": ["F:"],
        "partitions": [
            {"number": 1, "offset": 1024 * 1024, "size": 50 * doc.GIB, "mbr_type": 0x0C, "file_system": "FAT32", "label": "BOOT"},
            {"number": 2, "offset": 51 * doc.GIB, "size": 60 * doc.GIB, "mbr_type": 0x83, "file_system": "", "label": ""},
        ],
    }
    assert doc.evaluate_disk_destructive_risk(oversized_boot)["requires_extra_confirmation"] is True

    # Genuine multi-partition handheld SD (BOOT FAT32 100MB + EASYROMS, <=256 GiB) -> low risk
    assert doc.evaluate_disk_destructive_risk(_sample_usb_sd(size_bytes=59 * doc.GIB))["requires_extra_confirmation"] is False

