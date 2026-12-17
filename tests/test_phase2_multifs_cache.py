"""Unit and integration tests for Phase 2: BTRFS superblock reader, extended MBR partitions,
composite Linux & ROM cache invalidation, and BusType-gated DriveDetector for USB Fixed readers.
"""

from __future__ import annotations

import io
import json
import struct
from collections import namedtuple
from pathlib import Path

import pytest

from r36studio.services import drive_detector as dd_mod
from r36studio.services import linux_partition_reader as lpr
from r36studio.services import rom_library as rl_mod
from r36studio.services.drive_detector import DriveDetector
from r36studio.services.profile_manager import ProfileManager
from r36studio.services.rom_library import RomLibraryService


def _build_synthetic_btrfs_disk_bytes(label: str = "ROOTFS", total_bytes: int = 11 * 1024**3, used_bytes: int = 3 * 1024**3) -> bytes:
    """Build a minimal MBR disk image containing a BTRFS partition starting at LBA 2048."""
    part_lba = 2048
    part_off = part_lba * 512
    disk_len = part_off + lpr.BTRFS_SUPER_OFFSET + 4096
    buf = bytearray(disk_len)

    # MBR entry 1 (partition 2 style): type 0x83, start=2048, count=20480
    struct.pack_into("<B3sB3sII", buf, 446, 0x00, b"\x00\x00\x00", 0x83, b"\x00\x00\x00", part_lba, 20480)
    buf[510:512] = b"\x55\xaa"

    # BTRFS superblock at part_off + 0x10000
    sb = part_off + lpr.BTRFS_SUPER_OFFSET
    buf[sb + 0x20 : sb + 0x30] = bytes.fromhex("11223344556677889900aabbccddeeff")
    buf[sb + 0x40 : sb + 0x48] = lpr.BTRFS_MAGIC
    struct.pack_into("<Q", buf, sb + 0x48, 42)          # generation
    struct.pack_into("<Q", buf, sb + 0x70, total_bytes) # total_bytes
    struct.pack_into("<Q", buf, sb + 0x78, used_bytes)  # bytes_used
    struct.pack_into("<I", buf, sb + 0x90, 4096)        # sectorsize
    struct.pack_into("<I", buf, sb + 0x94, 16384)       # nodesize
    raw_lbl = label.encode("utf-8")[:255]
    buf[sb + 0x12B : sb + 0x12B + len(raw_lbl)] = raw_lbl
    return bytes(buf)


def test_btrfs_superblock_reader_and_inspect_direct(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw_disk = _build_synthetic_btrfs_disk_bytes("ROOTFS", total_bytes=11 * 1024**3, used_bytes=4 * 1024**3)
    stream = io.BytesIO(raw_disk)

    parts = lpr._discover_partitions(stream)
    assert len(parts) == 1
    btrfs = lpr.BtrfsSuperblockReader(stream, parts[0][0])
    assert btrfs.volume_name == "ROOTFS"
    assert btrfs.total_bytes == 11 * 1024**3
    assert btrfs.bytes_used == 4 * 1024**3
    assert btrfs.free_bytes == 7 * 1024**3
    assert btrfs.generation == 42
    assert btrfs.uuid == "11223344-5566-7788-9900-aabbccddeeff"

    # End-to-end inspect_linux_partition_direct on synthetic BTRFS disk (zero FileNotFoundError!)
    fake_img = tmp_path / "fake_darkos.img"
    fake_img.write_bytes(raw_disk)
    monkeypatch.setattr(lpr, "_get_physical_drive_number_windows", lambda _d: 99)

    real_open = open

    def _patched_open(path, *args, **kwargs):
        if str(path) == "\\\\.\\PhysicalDrive99":
            return real_open(fake_img, *args, **kwargs)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", _patched_open)
    report = lpr.inspect_linux_partition_direct("E:\\")
    assert report["fs_type"] == "btrfs"
    assert report["linux_total_bytes"] == 11 * 1024**3
    assert report["linux_free_bytes"] == 7 * 1024**3
    assert report["btrfs_generation"] == 42
    assert "dArkOS" in report["os_version"]


def test_discover_partitions_supports_extended_mbr_ebr_chain() -> None:
    buf = bytearray(200 * 512)
    # Primary partition 1 at LBA 20, count 30; Extended container (0x05) at LBA 60, count 100
    struct.pack_into("<B3sB3sII", buf, 446, 0x00, b"\x00\x00\x00", 0x0C, b"\x00\x00\x00", 20, 30)
    struct.pack_into("<B3sB3sII", buf, 462, 0x00, b"\x00\x00\x00", 0x05, b"\x00\x00\x00", 60, 100)
    buf[510:512] = b"\x55\xaa"

    # EBR #1 at LBA 60: logical partition at +2 (LBA 62), count 20; next EBR at +40 (LBA 100)
    ebr1 = 60 * 512
    struct.pack_into("<B3sB3sII", buf, ebr1 + 446, 0x00, b"\x00\x00\x00", 0x83, b"\x00\x00\x00", 2, 20)
    struct.pack_into("<B3sB3sII", buf, ebr1 + 462, 0x00, b"\x00\x00\x00", 0x05, b"\x00\x00\x00", 40, 50)
    buf[ebr1 + 510 : ebr1 + 512] = b"\x55\xaa"

    # EBR #2 at LBA 100: logical partition at +2 (LBA 102), count 30
    ebr2 = 100 * 512
    struct.pack_into("<B3sB3sII", buf, ebr2 + 446, 0x00, b"\x00\x00\x00", 0x07, b"\x00\x00\x00", 2, 30)
    buf[ebr2 + 510 : ebr2 + 512] = b"\x55\xaa"

    parts = lpr._discover_partitions(io.BytesIO(bytes(buf)))
    assert parts == [
        (20 * 512, 30 * 512),
        (62 * 512, 20 * 512),
        (102 * 512, 30 * 512),
    ]


def test_composite_linux_cache_invalidates_on_serial_or_boot_change_and_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lpr, "get_database_dir", lambda: tmp_path / "db")

    state = {"token": "AAA11111:50000:EASYROMS", "valid": True}
    monkeypatch.setattr(
        lpr,
        "get_volume_identity",
        lambda _p: {
            "exists": True,
            "identity_valid": state["valid"],
            "media_token": state["token"] if state["valid"] else "",
        },
    )

    boot_dir = tmp_path / "BOOT"
    boot_dir.mkdir()
    (boot_dir / "boot.ini").write_text("arkos v1", encoding="utf-8")

    cfile = lpr._cache_file_for_drive("E:\\", boot_path=str(boot_dir))
    assert cfile is not None
    cfile.write_text(json.dumps({"os_version": "ArkOS Old", "systems": []}), encoding="utf-8")

    # Same card + same BOOT -> cache hit
    hit = lpr.load_cached_linux_report("E:\\", boot_path=str(boot_dir))
    assert hit is not None and hit["os_version"] == "ArkOS Old"

    # Change BOOT file (e.g., reflashed / replaced DTB) -> automatic cache miss
    (boot_dir / "rf3536k3ka.dtb").write_bytes(b"NEW_DTB")
    assert lpr.load_cached_linux_report("E:\\", boot_path=str(boot_dir)) is None

    # Restore BOOT and swap card serial on same drive letter E:\ -> automatic cache miss
    (boot_dir / "rf3536k3ka.dtb").unlink()
    state["token"] = "BBB22222:50000:EASYROMS"
    assert lpr.load_cached_linux_report("E:\\", boot_path=str(boot_dir)) is None

    # Invalid/unreadable volume identity -> fail-closed (returns None)
    state["valid"] = False
    assert lpr.load_cached_linux_report("E:\\", boot_path=str(boot_dir)) is None


def test_rom_library_cache_separates_cards_on_same_drive_letter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    roms = tmp_path / "EASYROMS"
    (roms / "gba").mkdir(parents=True)
    (roms / "gba" / "GameA.gba").write_bytes(b"A")

    tok = {"val": "SERIAL_A:50000:EASYROMS"}
    monkeypatch.setattr(rl_mod, "get_volume_identity", lambda _p: {"media_token": tok["val"]})

    lib = RomLibraryService(ProfileManager())
    r1 = lib.list_systems(str(roms), profile_id="arkos")
    assert r1["total_games"] == 1

    # Simulate swapping SD card on the exact same path/letter with a 2nd game
    (roms / "gba" / "GameB.gba").write_bytes(b"B")
    tok["val"] = "SERIAL_B:50000:EASYROMS"

    # WITHOUT calling invalidate_cache(), new media_token forces fresh scan!
    r2 = lib.list_systems(str(roms), profile_id="arkos")
    assert r2["total_games"] == 2


def test_drive_detector_allows_usb_fixed_reader_blocks_internal_fixed_and_flags_rocknix_1sd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usb_boot = tmp_path / "USB_BOOT"
    usb_boot.mkdir()
    (usb_boot / "KERNEL").write_bytes(b"K")
    (usb_boot / "SYSTEM").write_bytes(b"S")
    (usb_boot / "rocknix.dtb").write_bytes(b"DTB")

    internal_data = tmp_path / "INTERNAL_DATA"
    internal_data.mkdir()

    Part = namedtuple("sdiskpart", ["device", "mountpoint", "fstype", "opts"])
    Usage = namedtuple("sdiskusage", ["total", "used", "free", "percent"])

    # Avoid tmp_path (on C:) matching SystemDrive during unit test
    monkeypatch.setenv("SystemDrive", "Z:")
    monkeypatch.setattr(
        dd_mod.psutil,
        "disk_partitions",
        lambda all=False: [
            Part("D:\\", str(internal_data), "NTFS", "rw,fixed"),
            Part("F:\\", str(usb_boot), "FAT32", "rw,fixed"),
        ],
    )
    monkeypatch.setattr(dd_mod.psutil, "disk_usage", lambda _m: Usage(2 * 1024**3, 1024**3, 1024**3, 50.0))
    monkeypatch.setattr(dd_mod, "_is_windows_removable", lambda _m: False)
    monkeypatch.setattr(dd_mod, "_get_windows_external_bus_letters", lambda: set())
    monkeypatch.setattr(
        dd_mod,
        "_get_windows_volume_label",
        lambda m: "ROCKNIX" if m == str(usb_boot) else "DADOS",
    )

    detector = DriveDetector(ProfileManager())
    found = detector.scan_drives(include_fixed=False)

    # Internal fixed drive ("DADOS") MUST NOT appear; ROCKNIX boot MUST appear with 1-SD ext4 note
    assert len(found) == 1
    assert found[0].mountpoint == str(usb_boot)
    assert found[0].role == "boot"
    assert any("ext4" in note.lower() for note in found[0].notes)

    # Also verify USB Fixed reader with blank label IS included when backed by USB/SD/MMC bus,
    # while internal Fixed drive with blank label is NOT included
    monkeypatch.setattr(dd_mod, "_get_windows_volume_label", lambda _m: "")
    monkeypatch.setattr(dd_mod, "_get_windows_external_bus_letters", lambda: {Path(usb_boot).drive.upper()})
    monkeypatch.setattr(
        dd_mod.psutil,
        "disk_partitions",
        lambda all=False: [
            Part("F:\\", str(usb_boot), "FAT32", "rw,fixed"),
        ],
    )
    found_usb_fixed = detector.scan_drives(include_fixed=False)
    assert len(found_usb_fixed) == 1
    assert found_usb_fixed[0].mountpoint == str(usb_boot)
