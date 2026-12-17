"""Unit tests for SD Partition Doctor, cross-OS protection, resilient assign, and UAC safety gates."""

from __future__ import annotations

import struct
import pytest
from fastapi.testclient import TestClient

from r36studio.api.server import create_app
from r36studio.services import sd_partition_doctor as doc
from r36studio.services.os_manager import OsManagerService


def _make_ext4_superblock(volume_name: str = "STORAGE") -> bytes:
    sb = bytearray(1024)
    struct.pack_into("<I", sb, 0x00, 65536)  # inodes_count
    struct.pack_into("<I", sb, 0x04, 262144)  # blocks_count
    struct.pack_into("<I", sb, 0x18, 2)  # log_block_size (4096B)
    struct.pack_into("<H", sb, 0x38, doc.EXT4_SUPER_MAGIC)
    raw_name = volume_name.encode("utf-8")[:16]
    sb[0x78 : 0x78 + len(raw_name)] = raw_name
    return bytes(sb)


def _make_exfat_boot_sector() -> bytes:
    bs = bytearray(512)
    bs[3:11] = b"EXFAT   "
    bs[510:512] = b"\x55\xaa"
    return bytes(bs)


def _make_fat32_boot_sector(label: str = "BOOT       ") -> bytes:
    bs = bytearray(512)
    struct.pack_into("<H", bs, 11, 512)
    bs[71:82] = label.encode("ascii")[:11].ljust(11, b" ")
    bs[82:87] = b"FAT32"
    bs[510:512] = b"\x55\xaa"
    return bytes(bs)


def test_filesystem_signature_prioritizes_boot_sector_over_stale_ext4() -> None:
    stale_ext4 = _make_ext4_superblock("OLD_ROOT")

    # EXFAT boot sector at 0..511 + stale ext4 superblock at 1024..2047 -> MUST detect exfat
    buf_exfat = _make_exfat_boot_sector() + (b"\x00" * 512) + stale_ext4
    res_exfat = doc.detect_filesystem_signature(buf_exfat)
    assert res_exfat["fs_type"] == "exfat"

    # FAT32 boot sector at 0..511 + stale ext4 superblock at 1024..2047 -> MUST detect fat32
    buf_fat32 = _make_fat32_boot_sector("BOOT") + (b"\x00" * 512) + stale_ext4
    res_fat32 = doc.detect_filesystem_signature(buf_fat32)
    assert res_fat32["fs_type"] == "fat32"
    assert res_fat32["label"] == "BOOT"

    # Blank boot sector + valid ext4 superblock at 1024..2047 -> MUST detect ext4
    buf_ext4 = (b"\x00" * 1024) + _make_ext4_superblock("STORAGE")
    res_ext4 = doc.detect_filesystem_signature(buf_ext4)
    assert res_ext4["fs_type"] == "ext4"
    assert res_ext4["label"] == "STORAGE"

    # Completely blank -> raw_or_unknown
    res_raw = doc.detect_filesystem_signature(b"\x00" * 2048)
    assert res_raw["fs_type"] == "raw_or_unknown"


def test_classify_darkos_mbr_0x11_hidden_fat12_and_rocknix_ext4_protection() -> None:
    # dArkOS MBR bug: partition 3 marked as 0x11 (Hidden FAT12) containing valid exFAT
    darkos_part = {
        "number": 3,
        "drive_letter": "",
        "mbr_type": 0x11,
        "gpt_type": "",
        "is_hidden": True,
        "no_default_drive_letter": False,
        "file_system": "",
        "label": "",
    }
    res = doc.classify_partition(darkos_part, "MBR", detected_sig={"fs_type": "exfat", "label": "EASYROMS"})
    assert res["status"] == "fixable_hidden_or_wrong_type"
    assert res["can_unlock"] is True
    assert "0x11" in res["explanation"]

    # ROCKNIX / AmberELEC STORAGE partition in ext4 -> MUST be untouchable
    rocknix_part = {
        "number": 2,
        "drive_letter": "",
        "mbr_type": None,
        "gpt_type": doc.GPT_LINUX_FS_GUID,
        "is_hidden": False,
        "no_default_drive_letter": False,
        "file_system": "",
        "label": "",
    }
    res_ext4 = doc.classify_partition(rocknix_part, "GPT", detected_sig={"fs_type": "ext4", "label": "STORAGE"})
    assert res_ext4["status"] == "healthy_linux_ext4"
    assert res_ext4["can_unlock"] is False


def test_classify_gpt_wrong_guid_and_missing_letter() -> None:
    # GPT partition with Linux GUID hiding valid exFAT
    gpt_wrong = {
        "number": 3,
        "drive_letter": "",
        "gpt_type": doc.GPT_LINUX_FS_GUID,
        "is_hidden": False,
        "no_default_drive_letter": False,
        "file_system": "",
    }
    r1 = doc.classify_partition(gpt_wrong, "GPT", detected_sig={"fs_type": "exfat", "label": "EASYROMS"})
    assert r1["status"] == "fixable_hidden_or_wrong_type"
    assert r1["can_unlock"] is True

    # GPT Basic Data with valid exFAT but no drive letter
    gpt_no_letter = {
        "number": 3,
        "drive_letter": "",
        "gpt_type": doc.GPT_BASIC_DATA_GUID,
        "is_hidden": False,
        "no_default_drive_letter": False,
        "file_system": "exFAT",
    }
    r2 = doc.classify_partition(gpt_no_letter, "GPT", detected_sig={"fs_type": "exfat", "label": "EASYROMS"})
    assert r2["status"] == "fixable_missing_letter"
    assert r2["can_unlock"] is True


def test_safety_gate_and_anomalous_capacity_advisory() -> None:
    # Safe USB reader (even if Fixed) including 512 GB SD card (> 256 GiB NOT blocked)
    ok_512, _ = doc.validate_safe_external_disk({
        "bus_type": "USB",
        "is_system": False,
        "is_boot": False,
        "drive_letters": ["E:"],
        "size_bytes": 476 * doc.GIB,
    })
    assert ok_512 is True

    # Blocked internal / system / C: disks
    for bad in [
        {"bus_type": "NVMe", "is_system": False, "is_boot": False, "drive_letters": ["D:"], "size_bytes": 64 * doc.GIB},
        {"bus_type": "SATA", "is_system": False, "is_boot": False, "drive_letters": ["D:"], "size_bytes": 64 * doc.GIB},
        {"bus_type": "USB", "is_system": True, "is_boot": False, "drive_letters": ["E:"], "size_bytes": 64 * doc.GIB},
        {"bus_type": "USB", "is_system": False, "is_boot": True, "drive_letters": ["E:"], "size_bytes": 64 * doc.GIB},
        {"bus_type": "USB", "is_system": False, "is_boot": False, "drive_letters": ["C:"], "size_bytes": 64 * doc.GIB},
    ]:
        ok, _ = doc.validate_safe_external_disk(bad)
        assert ok is False

    # 50.05 GiB triggers passive advisory mentioning ValiDrive/H2testw; 59.4 GiB and 476 GiB do not
    adv_50 = doc.check_anomalous_sd_capacity(int(50.05 * doc.GIB))
    assert adv_50 is not None and adv_50["anomalous"] is True
    assert "ValiDrive" in adv_50["disclaimer"]
    assert doc.check_anomalous_sd_capacity(int(59.4 * doc.GIB)) is None
    assert doc.check_anomalous_sd_capacity(int(476.0 * doc.GIB)) is None


def test_diskpart_scripts_generation_and_ext4_refusal() -> None:
    s_mbr_exfat = doc.build_diskpart_fix_type_script(1, 3, "MBR", "exfat")
    assert "select disk 1" in s_mbr_exfat
    assert "set id=07 override" in s_mbr_exfat

    s_mbr_fat32 = doc.build_diskpart_fix_type_script(1, 1, "MBR", "fat32")
    assert "set id=0c override" in s_mbr_fat32

    s_gpt = doc.build_diskpart_fix_type_script(2, 3, "GPT", "exfat")
    assert f"set id={doc.GPT_BASIC_DATA_RAW} override" in s_gpt
    assert "gpt attributes=0x0000000000000000" in s_gpt

    s_clean = doc.build_diskpart_clean_script(1)
    assert "\r\nclean\r\n" in s_clean
    assert "clean all" not in s_clean.lower()

    with pytest.raises(ValueError):
        doc.build_diskpart_fix_type_script(1, 2, "MBR", "ext4")


def test_resilient_unlock_skips_assign_if_windows_auto_mounted(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    fake_disk = {
        "disk_number": 1,
        "partition_style": "MBR",
        "partitions": [
            {
                "number": 3,
                "status": "fixable_hidden_or_wrong_type",
                "effective_fs": "exfat",
                "can_unlock": True,
                "drive_letter": "",
            }
        ],
    }

    monkeypatch.setattr(doc, "_inspect_disk_signatures_direct", lambda _n: fake_disk)
    monkeypatch.setattr(doc, "_run_diskpart_script", lambda script: (calls.append(script), (0, "OK", ""))[1])
    monkeypatch.setattr(doc, "_refresh_windows_disk", lambda _n: None)
    monkeypatch.setattr(doc.time, "sleep", lambda _s: None)
    # Windows auto-assigned F: immediately after set id=07
    monkeypatch.setattr(doc, "_get_partition_drive_letter", lambda _d, _p: "F:")

    res = doc._unlock_partition_direct(1, 3)
    assert res["ok"] is True
    assert res["drive_letter"] == "F:"
    assert len(calls) == 1  # Only fix_type ran; assign was skipped!
    assert "set id=07 override" in calls[0]


def test_resilient_unlock_tolerates_assign_race_and_blocks_ext4(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_disk_missing_letter = {
        "disk_number": 1,
        "partition_style": "GPT",
        "partitions": [
            {
                "number": 3,
                "status": "fixable_missing_letter",
                "effective_fs": "exfat",
                "can_unlock": True,
                "drive_letter": "",
            },
            {
                "number": 2,
                "status": "healthy_linux_ext4",
                "effective_fs": "ext4",
                "can_unlock": False,
                "drive_letter": "",
            },
        ],
    }
    letters = iter(["", "G:"])
    monkeypatch.setattr(doc, "_inspect_disk_signatures_direct", lambda _n: fake_disk_missing_letter)
    monkeypatch.setattr(doc, "_run_diskpart_script", lambda _s: (1, "", "Already has a drive letter"))
    monkeypatch.setattr(doc, "_refresh_windows_disk", lambda _n: None)
    monkeypatch.setattr(doc.time, "sleep", lambda _s: None)
    monkeypatch.setattr(doc, "_get_partition_drive_letter", lambda _d, _p: next(letters))

    # Even though diskpart assign returned rc=1 due to Mount Manager race, G: is mounted -> success
    res = doc._unlock_partition_direct(1, 3)
    assert res["ok"] is True
    assert res["drive_letter"] == "G:"

    # Attempting to unlock ext4 partition MUST raise RuntimeError
    with pytest.raises(RuntimeError):
        doc._unlock_partition_direct(1, 2)


def test_clean_disk_uac_reverification_blocks_model_or_size_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_usb = {
        "disk_number": 1,
        "friendly_name": "Mass Storage Device",
        "bus_type": "USB",
        "size_bytes": 53740000000,
        "is_system": False,
        "is_boot": False,
        "drive_letters": ["D:", "E:"],
    }
    monkeypatch.setattr(doc, "list_external_disks_detailed", lambda: [fake_usb])

    with pytest.raises(RuntimeError, match="modelo"):
        doc._clean_disk_direct(1, "Different USB SSD", 53740000000)

    with pytest.raises(RuntimeError, match="capacidade"):
        doc._clean_disk_direct(1, "Mass Storage Device", 999999999)


def test_os_catalog_has_darkos_and_api_sd_doctor_endpoint() -> None:
    mgr = OsManagerService()
    cat_clone = mgr.get_catalog("clone_k36")
    clone_ids = {x["id"] for x in cat_clone["compatible"]}
    assert "arkos4clone" in clone_ids
    assert "darkos_re_r36" in clone_ids
    assert "darkos_en_r36s" in clone_ids
    incompat_ids = {x["id"] for x in cat_clone["incompatible"]}
    assert "darkos_official" in incompat_ids

    client = TestClient(create_app())
    r = client.get("/api/sd-doctor/disks")
    assert r.status_code == 200
    assert "disks" in r.json()
