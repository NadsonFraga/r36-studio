"""Unit tests for DTB hardware identification, compatibility matrix, and backups."""

from __future__ import annotations

from pathlib import Path

from r36studio.services.dtb_analyzer import DtbAnalyzer


def test_clone_dtb_heuristic_and_compatibility(tmp_path: Path) -> None:
    boot_dir = tmp_path / "EMUELEC"
    boot_dir.mkdir()
    dtb = boot_dir / "rf3536k3ka.dtb"
    dtb.write_bytes(
        b"\xd0\x0d\xfe\xed\x00\x00rockchip,rk3326-evb-lp3-v12-linux\x00sitronix,st7703\x00"
    )
    (boot_dir / "boot.ini").write_text("setenv bootargs ...", encoding="utf-8")

    analyzer = DtbAnalyzer()
    report = analyzer.analyze_boot_directory(str(boot_dir), volume_label="EMUELEC")

    assert report.hardware_family == "clone_k36"
    assert len(report.dtb_files) == 1
    assert "sitronix,st7703" in report.dtb_files[0].panel_drivers
    assert len(report.warnings) >= 1

    matrix = {item.id: item.status for item in report.compatibility_matrix}
    assert matrix["arkos4clone"] == "recommended"
    assert matrix["arkos_aeolusux"] == "incompatible"


def test_original_r36s_dtb_heuristic(tmp_path: Path) -> None:
    boot_dir = tmp_path / "BOOT"
    boot_dir.mkdir()
    dtb = boot_dir / "rk3326-r35s-linux.dtb"
    dtb.write_bytes(b"\xd0\x0d\xfe\xed\x00\x00gameconsole,r36s\x00newvision,nv3051d\x00")

    analyzer = DtbAnalyzer()
    report = analyzer.analyze_boot_directory(str(boot_dir), volume_label="BOOT")

    assert report.hardware_family == "original_r36s"
    matrix = {item.id: item.status for item in report.compatibility_matrix}
    assert matrix["arkos_aeolusux"] == "recommended"
    assert matrix["emuelec_clone"] == "incompatible"


def test_backup_boot_assets(tmp_path: Path, monkeypatch) -> None:
    boot_dir = tmp_path / "BOOT"
    boot_dir.mkdir()
    (boot_dir / "rf3536k3ka.dtb").write_bytes(b"fake-dtb-payload")
    (boot_dir / "boot.ini").write_text("bootconfig", encoding="utf-8")

    fake_backups = tmp_path / "backups"
    monkeypatch.setattr("r36studio.services.dtb_analyzer.get_backups_dir", lambda: fake_backups)

    analyzer = DtbAnalyzer()
    result = analyzer.backup_boot_assets(str(boot_dir))

    backup_dir = Path(result["backup_path"])
    assert backup_dir.is_dir()
    assert (backup_dir / "rf3536k3ka.dtb").exists()
    assert (backup_dir / "boot.ini").exists()
    assert (backup_dir / "diagnostic_manifest.json").exists()

    summary = analyzer.get_backups_summary()
    assert summary["backup_count"] == 1
    assert summary["last_backup"]["name"] == backup_dir.name


def test_os_manager_catalog_and_repo_parser() -> None:
    from r36studio.services.os_manager import OsManagerService, parse_github_repo

    assert parse_github_repo("https://github.com/lcdyk0517/arkos4clone") == "lcdyk0517/arkos4clone"
    assert parse_github_repo("AeolusUX/ArkOS-R3XS") == "AeolusUX/ArkOS-R3XS"
    assert parse_github_repo("not a valid url") is None

    mgr = OsManagerService()
    clone_cat = mgr.get_catalog("clone_k36")
    compat_ids = {x["id"] for x in clone_cat["compatible"]}
    incompat_ids = {x["id"] for x in clone_cat["incompatible"]}
    assert "arkos4clone" in compat_ids
    assert "arkos_aeolusux" in incompat_ids


def test_offline_dtb_bytes_analyzer() -> None:
    analyzer = DtbAnalyzer()

    clone_res = analyzer.analyze_dtb_bytes(
        "rf3536k3ka.dtb",
        b"\xd0\x0d\xfe\xed\x00rk3326-evb-lp3-v12\x00sitronix,st7703\x00",
    )
    assert clone_res["hardware_family"] == "clone_k36"
    assert clone_res["dtb"]["filename"] == "rf3536k3ka.dtb"
    assert any(c["id"] == "arkos4clone" and c["status"] == "recommended" for c in clone_res["compatibility_matrix"])

    fake_res = analyzer.analyze_dtb_bytes(
        "gb350.dtb",
        b"\xd0\x0d\xfe\xed\x00allwinner,sun8i-a33\x00",
    )
    assert fake_res["hardware_family"] == "incompatible_fake"
