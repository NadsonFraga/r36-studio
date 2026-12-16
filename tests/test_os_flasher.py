"""Unit tests for OsFlasherService safety gates, streaming decompression, and snapshot range."""

from __future__ import annotations

import gzip
import io
import lzma
import zipfile
from pathlib import Path

import pytest

from r36studio.services.os_flasher import (
    compute_snapshot_byte_limit,
    is_disk_safe_removable,
    iter_decompressed_image_chunks,
    write_stream_sector_aligned,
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


def test_streaming_decompression_and_sector_alignment(tmp_path: Path) -> None:
    payload = b"R36S_OS_IMAGE_DATA" * 100  # 1800 bytes (not 512-aligned -> pads to 2048)

    # 1. Raw .img
    raw_img = tmp_path / "os.img"
    raw_img.write_bytes(payload)
    chunks, total, fmt = iter_decompressed_image_chunks(raw_img, chunk_size=300)
    assert fmt == "img" and total == len(payload)
    buf = io.BytesIO()
    written = write_stream_sector_aligned(chunks, buf)
    assert written == 2048
    assert buf.getvalue()[: len(payload)] == payload

    # 2. .img.gz
    gz_img = tmp_path / "os.img.gz"
    with gzip.open(gz_img, "wb") as f:
        f.write(payload)
    chunks, _, fmt = iter_decompressed_image_chunks(gz_img, chunk_size=250)
    assert fmt == "gz"
    buf = io.BytesIO()
    written = write_stream_sector_aligned(chunks, buf)
    assert written == 2048
    assert buf.getvalue()[: len(payload)] == payload

    # 3. .img.xz
    xz_img = tmp_path / "os.img.xz"
    with lzma.open(xz_img, "wb") as f:
        f.write(payload)
    chunks, _, fmt = iter_decompressed_image_chunks(xz_img, chunk_size=250)
    assert fmt == "xz"
    buf = io.BytesIO()
    written = write_stream_sector_aligned(chunks, buf)
    assert written == 2048
    assert buf.getvalue()[: len(payload)] == payload

    # 4. .zip containing .img
    zip_img = tmp_path / "os.zip"
    with zipfile.ZipFile(zip_img, "w") as zf:
        zf.writestr("README.txt", "hello")
        zf.writestr("arkos4clone.img", payload)
    chunks, total, fmt = iter_decompressed_image_chunks(zip_img, chunk_size=250)
    assert fmt == "zip" and total == len(payload)
    buf = io.BytesIO()
    written = write_stream_sector_aligned(chunks, buf)
    assert written == 2048
    assert buf.getvalue()[: len(payload)] == payload

    # 5. Unsupported format raises
    bad = tmp_path / "notes.txt"
    bad.write_text("nope", encoding="utf-8")
    with pytest.raises(ValueError, match="Formato de imagem"):
        iter_decompressed_image_chunks(bad)
