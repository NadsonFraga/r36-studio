"""Unit & API tests for enriched, fast, backwards-compatible GET /api/backups/summary (Stage D2)."""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from r36studio.api.server import create_app
from r36studio.services import dtb_analyzer as dtb_mod
from r36studio.services.dtb_analyzer import DtbAnalyzer


def test_backups_summary_empty_dir(tmp_path: Path, monkeypatch) -> None:
    bdir = tmp_path / "backups"
    bdir.mkdir()
    monkeypatch.setattr(dtb_mod, "get_backups_dir", lambda: bdir)

    res = DtbAnalyzer.get_backups_summary()
    assert res["backup_count"] == 0
    assert res["last_backup"] is None
    assert res["backups"] == []
    assert res["backups_dir"] == str(bdir)


def test_backups_summary_detects_boot_modular_and_zip_and_sorts_by_timestamp(
    tmp_path: Path, monkeypatch
) -> None:
    bdir = tmp_path / "backups"
    bdir.mkdir()
    monkeypatch.setattr(dtb_mod, "get_backups_dir", lambda: bdir)

    # 1. Boot DTB backup (oldest)
    boot_dir = bdir / "boot_backup_20261201_100000"
    boot_dir.mkdir()
    (boot_dir / "rk3326-r35s-linux.dtb").write_bytes(b"DTB" * 100)
    (boot_dir / "boot.ini").write_text("boot", encoding="utf-8")
    os.utime(boot_dir, (1700000000, 1700000000))

    # 2. Modular folder backup with backup_manifest.json (middle — total_bytes read directly from manifest!)
    mod_dir = bdir / "R36S_Backup_20261215"
    mod_dir.mkdir()
    manifest = {
        "complete": True,
        "created_at": "2026-12-15T14:30:00",
        "modules": ["roms", "saves", "dtb"],
        "consoles": [{"id": "snes"}],
        "total_files": 420,
        "total_bytes": 12_345_678_900,
    }
    (mod_dir / "backup_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    # 3. ZIP backup with r36studio_backup.json (most recent)
    zip_path = bdir / "R36S_Backup_20261220.zip"
    zip_manifest = {
        "complete": True,
        "created_at": "2026-12-20T09:15:00",
        "modules": ["saves", "bios"],
        "consoles": [],
        "total_files": 35,
        "total_bytes": 999_999,
    }
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("r36studio_backup.json", json.dumps(zip_manifest))
        zf.writestr("saves/mario.srm", b"12345")

    res = DtbAnalyzer.get_backups_summary()
    assert res["backup_count"] == 3
    assert len(res["backups"]) == 3

    # Ordered newest -> oldest: zip -> modular folder -> boot_backup
    assert res["last_backup"]["name"] == "R36S_Backup_20261220.zip"
    assert res["last_backup"]["source_type"] == "modular"
    assert res["last_backup"]["incomplete_backup"] is False
    assert res["last_backup"]["size_bytes"] == zip_path.stat().st_size
    assert "Saves" in res["last_backup"]["origin_label"]

    second = res["backups"][1]
    assert second["name"] == "R36S_Backup_20261215"
    assert second["source_type"] == "modular"
    # Proves size_bytes comes from manifest without recursively scanning real GBs
    assert second["size_bytes"] == 12_345_678_900
    assert second["file_count"] == 420
    assert second["incomplete_backup"] is False
    assert second["modules_summary"] == "Jogos, Saves e Boot/DTB"

    third = res["backups"][2]
    assert third["name"] == "boot_backup_20261201_100000"
    assert third["source_type"] == "boot_dtb"
    assert third["origin_label"] == "Backup de Boot e DTB"
    assert third["file_count"] == 2
    assert third["size_bytes"] == 304
    assert third["incomplete_backup"] is False


def test_backups_summary_corrupted_manifest_and_in_progress_degrade_safely_without_500(
    tmp_path: Path, monkeypatch
) -> None:
    bdir = tmp_path / "backups"
    bdir.mkdir()
    monkeypatch.setattr(dtb_mod, "get_backups_dir", lambda: bdir)

    # Corrupted JSON manifest
    bad_dir = bdir / "R36S_Backup_Corrupted"
    bad_dir.mkdir()
    (bad_dir / "backup_manifest.json").write_text("{broken json", encoding="utf-8")

    # Valid manifest with .backup_in_progress marker
    wip_dir = bdir / "R36S_Backup_InProgress"
    wip_dir.mkdir()
    (wip_dir / ".backup_in_progress").write_text("1", encoding="utf-8")
    (wip_dir / "backup_manifest.json").write_text(
        json.dumps({"complete": True, "modules": ["saves"], "total_files": 5, "total_bytes": 2048}),
        encoding="utf-8",
    )

    # Corrupted ZIP
    bad_zip = bdir / "R36S_Backup_Bad.zip"
    bad_zip.write_bytes(b"not a real zip")

    app = create_app()
    client = TestClient(app)
    resp = client.get("/api/backups/summary")
    assert resp.status_code == 200
    data = resp.json()

    assert data["backup_count"] == 3
    by_name = {item["name"]: item for item in data["backups"]}

    assert by_name["R36S_Backup_Corrupted"]["incomplete_backup"] is True
    assert by_name["R36S_Backup_Corrupted"]["size_bytes"] == 0
    assert by_name["R36S_Backup_Corrupted"]["origin_label"] == "Backup modular (incompleto)"

    assert by_name["R36S_Backup_InProgress"]["incomplete_backup"] is True
    assert by_name["R36S_Backup_Bad.zip"]["incomplete_backup"] is True
