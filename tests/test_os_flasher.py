"""Unit tests for OsFlasherService safety gates and read-only system snapshot range."""

from __future__ import annotations

from r36studio.services.os_flasher import (
    compute_snapshot_byte_limit,
    is_disk_safe_removable,
)


def test_removable_disk_safety_gate() -> None:
    # Safe USB SD card reader
    assert is_disk_safe_removable({
        "disk_number": 2,
        "bus_type": "USB",
        "is_system": False,
        "is_boot": False,
        "drive_letters": ["D:", "E:"],
        "size_bytes": 64 * 1024**3,
    }) is True

    # Must NEVER allow NVMe / SATA / System / Boot / C:
    assert is_disk_safe_removable({
        "disk_number": 0,
        "bus_type": "NVMe",
        "is_system": True,
        "is_boot": True,
        "drive_letters": ["C:"],
        "size_bytes": 512 * 1024**3,
    }) is False

    assert is_disk_safe_removable({
        "disk_number": 1,
        "bus_type": "USB",
        "is_system": False,
        "is_boot": False,
        "drive_letters": ["C:"],
        "size_bytes": 64 * 1024**3,
    }) is False


def test_snapshot_byte_limit_stops_before_roms_partition() -> None:
    partitions = [
        {"number": 1, "offset": 16 * 1024**2, "size": 100 * 1024**2, "drive_letter": "D:"},
        {"number": 2, "offset": 116 * 1024**2, "size": 8 * 1024**3, "drive_letter": ""},
        {"number": 3, "offset": 116 * 1024**2 + 8 * 1024**3, "size": 50 * 1024**3, "drive_letter": "E:"},
    ]
    limit = compute_snapshot_byte_limit(partitions)
    assert limit == 116 * 1024**2 + 8 * 1024**3
