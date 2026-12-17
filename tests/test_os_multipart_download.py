"""Unit tests for multi-part OS release grouping, fallback release selection, and 7-Zip extraction guards."""

from __future__ import annotations

from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace
import pytest

from r36studio.services.os_manager import (
    group_release_assets,
    is_image_asset_name,
    select_best_release_with_images,
)
from r36studio.services import os_flasher as fl

DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])

SAMPLE_7Z_SLT = """
7-Zip 24.08 (x64) : Copyright (c) 1999-2024 Igor Pavlov

Listing archive: dArkOS4Clone-20261126.img.xz.7z.001

--
Path = dArkOS4Clone-20261126.img.xz.7z.001
Type = Split

----------
Path = dArkOS4Clone-20261126.img.xz
Size = 3221225472
Packed Size = 3190000000
Folder = -

Path = README.txt
Size = 1024
Packed Size = 512
Folder = -
"""


def test_multipart_asset_detection_and_grouping() -> None:
    assert is_image_asset_name("dArkOS4Clone-20261126.img.xz.7z.001") is True
    assert is_image_asset_name("dArkOS4Clone-20261126.img.xz.7z.002") is True
    assert is_image_asset_name("dArkOSen_cleanup.sh") is False

    assets = [
        {"name": "dArkOS4Clone-20261126.img.xz.7z.002", "size_bytes": 1100, "download_url": "https://x/d2", "is_image": True},
        {"name": "ArkOS4Clone-20261126.img.xz.7z.001", "size_bytes": 1900, "download_url": "https://x/a1", "is_image": True},
        {"name": "dArkOS4Clone-20261126.img.xz.7z.001", "size_bytes": 1900, "download_url": "https://x/d1", "is_image": True},
        {"name": "ArkOS4Clone-20261126.img.xz.7z.002", "size_bytes": 700, "download_url": "https://x/a2", "is_image": True},
    ]
    groups = group_release_assets(assets)
    assert len(groups) == 2

    ark = next(g for g in groups if g["base_name"].startswith("ArkOS4Clone"))
    dark = next(g for g in groups if g["base_name"].startswith("dArkOS4Clone"))
    assert ark["is_multipart"] is True and ark["part_count"] == 2 and ark["total_size_bytes"] == 2600
    assert [p["part_number"] for p in ark["parts"]] == [1, 2]
    assert dark["is_multipart"] is True and dark["part_count"] == 2 and dark["total_size_bytes"] == 3000
    assert [p["part_number"] for p in dark["parts"]] == [1, 2]


def test_select_best_release_falls_back_when_latest_has_no_image() -> None:
    latest_debloat = {
        "tag_name": "debloat",
        "draft": False,
        "assets": [{"name": "dArkOSen_cleanup.sh"}],
    }
    older_image_rel = {
        "tag_name": "11112026",
        "draft": False,
        "assets": [
            {"name": "dArkOSen_R36_11112026.7z.001"},
            {"name": "dArkOSen_R36_11112026.7z.002"},
        ],
    }
    picked = select_best_release_with_images(latest_debloat, [latest_debloat, older_image_rel])
    assert picked is not None
    assert picked["tag_name"] == "11112026"


def test_parse_7z_slt_and_guard1_aborts_on_low_disk_space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    entries = fl.parse_7z_slt_entries(SAMPLE_7Z_SLT)
    assert len(entries) == 2
    assert entries[0]["path"] == "dArkOS4Clone-20261126.img.xz"
    assert entries[0]["size_bytes"] == 3221225472

    part1 = tmp_path / "dArkOS4Clone.img.xz.7z.001"
    part2 = tmp_path / "dArkOS4Clone.img.xz.7z.002"
    part1.write_bytes(b"P1")
    part2.write_bytes(b"P2")

    monkeypatch.setattr(fl, "inspect_7z_archive", lambda _sz, _p: (10 * 1024**3, [{"path": "big.img", "size_bytes": 10 * 1024**3, "is_folder": False}]))
    # Free space = 10.5 GiB < (10 GiB + 1 GiB mandatory margin) -> MUST abort extraction & keep parts
    monkeypatch.setattr(fl.shutil, "disk_usage", lambda _p: DiskUsage(100 * 1024**3, 89 * 1024**3, int(10.5 * 1024**3)))

    res = fl.extract_7z_archive_safe(
        seven_zip=Path("7z.exe"),
        first_part=part1,
        out_dir=tmp_path,
        part_paths=[part1, part2],
        delete_parts_after_extract=True,
    )
    assert res["extracted"] is False
    assert res["skipped_low_space"] is True
    assert part1.is_file() and part2.is_file()


def test_guard2_and_guard3_exact_output_and_strict_exit_code_zero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out_dir = tmp_path / "os_images"
    out_dir.mkdir()
    # Pre-existing unrelated image in os_images (Guard #2: must NOT guess this file!)
    (out_dir / "ArkOS_K36_old.img.xz").write_bytes(b"X" * 5000)

    part1 = out_dir / "dArkOS.img.xz.7z.001"
    part2 = out_dir / "dArkOS.img.xz.7z.002"
    part1.write_bytes(b"P1")
    part2.write_bytes(b"P2")

    payload = b"REAL_EXTRACTED_DARKOS_IMAGE" * 10
    monkeypatch.setattr(
        fl,
        "inspect_7z_archive",
        lambda _sz, _p: (len(payload), [{"path": "dArkOS4Clone-20261126.img.xz", "size_bytes": len(payload), "is_folder": False}]),
    )
    monkeypatch.setattr(fl.shutil, "disk_usage", lambda _p: DiskUsage(100 * 1024**3, 10 * 1024**3, 90 * 1024**3))

    # Case A: 7z returns exit code 1 (warning) -> MUST raise and MUST NOT delete parts!
    def _fake_7z_warn(cmd, **_kwargs):
        out_flag = next(a for a in cmd if a.startswith("-o"))
        dest = Path(out_flag[2:])
        (dest / "dArkOS4Clone-20261126.img.xz").write_bytes(payload)
        return SimpleNamespace(returncode=1, stdout="Warning", stderr="")

    monkeypatch.setattr(fl.subprocess, "run", _fake_7z_warn)
    with pytest.raises(RuntimeError, match="código 1"):
        fl.extract_7z_archive_safe(Path("7z.exe"), part1, out_dir, [part1, part2], delete_parts_after_extract=True)
    assert part1.is_file() and part2.is_file()

    # Case B: 7z returns exit code 0 -> moves exact file from temp subfolder & deletes .001/.002 safely
    def _fake_7z_ok(cmd, **_kwargs):
        out_flag = next(a for a in cmd if a.startswith("-o"))
        dest = Path(out_flag[2:])
        (dest / "dArkOS4Clone-20261126.img.xz").write_bytes(payload)
        return SimpleNamespace(returncode=0, stdout="Everything is Ok", stderr="")

    monkeypatch.setattr(fl.subprocess, "run", _fake_7z_ok)
    res = fl.extract_7z_archive_safe(Path("7z.exe"), part1, out_dir, [part1, part2], delete_parts_after_extract=True)
    assert res["extracted"] is True
    assert Path(res["output_path"]).name == "dArkOS4Clone-20261126.img.xz"
    assert Path(res["output_path"]).read_bytes() == payload
    assert set(res["deleted_parts"]) == {part1.name, part2.name}
    assert not part1.exists() and not part2.exists()
    # Unrelated pre-existing image remains untouched
    assert (out_dir / "ArkOS_K36_old.img.xz").is_file()


def test_split_byte_ranges_moving_average_and_cancel_job() -> None:
    ranges = fl.split_byte_ranges(100, 8)
    assert len(ranges) == 8
    assert ranges[0][0] == 0
    assert ranges[-1][1] == 99
    for idx in range(1, len(ranges)):
        assert ranges[idx][0] == ranges[idx - 1][1] + 1
    assert sum((e - s + 1) for s, e in ranges) == 100

    meter = fl.MovingAverageSpeed(window_seconds=3.0)
    assert meter.record(0, now=10.0) == 0
    assert meter.record(10_000_000, now=12.0) == 5_000_000
    # After window slides past 10.0, speed reflects recent interval only
    assert meter.record(20_000_000, now=14.0) == 5_000_000

    svc = fl.OsFlasherService()
    import threading
    ev = threading.Event()
    svc._jobs["job_x"] = {"id": "job_x", "status": "running", "stage": "Baixando..."}
    svc._cancel_events["job_x"] = ev
    assert svc.cancel_job("job_x") is True
    assert ev.is_set() is True
    assert svc.cancel_job("missing_job") is False
