"""Unit tests for AssistedFlasherService (Rufus / Raspberry Pi Imager) and safe DTB injection."""

from __future__ import annotations

from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from r36studio.api.server import create_app
from r36studio.services import assisted_flasher as af


def test_select_portable_rufus_asset_filters_sig_installer_and_arm64() -> None:
    assets = [
        {"name": "rufus-4.11_arm64.exe", "size": 1500000, "browser_download_url": "https://example/arm64.exe"},
        {"name": "rufus-4.11p.exe.sig", "size": 512, "browser_download_url": "https://example/p.exe.sig"},
        {"name": "rufus-4.11.exe", "size": 1600000, "browser_download_url": "https://example/std.exe"},
        {"name": "rufus-4.11p.exe", "size": 1600000, "browser_download_url": "https://example/rufus-4.11p.exe"},
    ]
    picked = af.select_portable_rufus_asset(assets)
    assert picked is not None
    assert picked["name"] == "rufus-4.11p.exe"
    assert picked["download_url"].endswith("rufus-4.11p.exe")

    # Only non-portable / sig assets -> returns None
    assert af.select_portable_rufus_asset(assets[:3]) is None


def test_backup_boot_dtbs_saves_dtbs_boot_ini_and_extlinux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(af, "get_backups_dir", lambda: tmp_path / "backups")

    boot_dir = tmp_path / "BOOT"
    (boot_dir / "extlinux").mkdir(parents=True)
    (boot_dir / "rf3536k3ka.dtb").write_bytes(b"DTB_DATA_K36")
    (boot_dir / "boot.ini").write_text("load mmc 1:1 ${fdt_addr_r} rf3536k3ka.dtb\n", encoding="utf-8")
    (boot_dir / "extlinux" / "extlinux.conf").write_text("LABEL ArkOS\n  FDT /rf3536k3ka.dtb\n", encoding="utf-8")

    svc = af.AssistedFlasherService()
    res = svc.backup_boot_dtbs(str(boot_dir))
    assert res["ok"] is True
    assert res["source_family"] == "arkos_family"
    bdir = Path(res["backup_dir"])
    assert (bdir / "rf3536k3ka.dtb").is_file()
    assert (bdir / "boot.ini").is_file()
    assert (bdir / "extlinux" / "extlinux.conf").is_file()
    assert (bdir / "manifest.json").is_file()


def test_dtb_injection_safety_checks_mismatch_mainline_and_builtin_selector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(af, "get_backups_dir", lambda: tmp_path / "backups")
    svc = af.AssistedFlasherService()

    # Prepare K36 backup with rf3536k3ka.dtb
    bkp = tmp_path / "dtb_bkp"
    bkp.mkdir()
    (bkp / "rf3536k3ka.dtb").write_bytes(b"BACKUP_K36_DTB")

    # Case 1: Target BOOT expects rk3326-r35s-linux.dtb -> MUST pause and require confirmation
    target_mismatch = tmp_path / "boot_mismatch"
    target_mismatch.mkdir()
    (target_mismatch / "boot.ini").write_text("load mmc 1:1 ${fdt_addr_r} rk3326-r35s-linux.dtb\n", encoding="utf-8")
    (target_mismatch / "rk3326-r35s-linux.dtb").write_bytes(b"NEW_R35S_DTB")

    r_mis = svc.inject_dtb_into_boot(str(bkp), str(target_mismatch), allow_mismatch=False)
    assert r_mis["injected"] is False
    assert r_mis["needs_confirmation"] is True
    assert r_mis["compatibility"]["severity"] == "danger"
    assert not (target_mismatch / "rf3536k3ka.dtb").exists()

    # Case 2: Target BOOT is ROCKNIX mainline (KERNEL + SYSTEM) -> MUST pause with danger warning
    target_rocknix = tmp_path / "boot_rocknix"
    target_rocknix.mkdir()
    (target_rocknix / "KERNEL").write_bytes(b"MAINLINE")
    (target_rocknix / "SYSTEM").write_bytes(b"SQUASHFS")
    (target_rocknix / "rocknix-version").write_text("ROCKNIX", encoding="utf-8")

    r_rk = svc.inject_dtb_into_boot(str(bkp), str(target_rocknix), allow_mismatch=False)
    assert r_rk["injected"] is False
    assert r_rk["needs_confirmation"] is True
    assert r_rk["compatibility"]["severity"] == "danger"

    # Case 3: Target BOOT ships its own selector (SELECT MODEL.bat) -> warns and pauses
    target_sel = tmp_path / "boot_selector"
    target_sel.mkdir()
    (target_sel / "Image").write_bytes(b"IMG")
    (target_sel / "rf3536k3ka.dtb").write_bytes(b"IMG_DTB")
    (target_sel / "SELECT MODEL.bat").write_text("@echo off\n", encoding="utf-8")

    r_sel = svc.inject_dtb_into_boot(str(bkp), str(target_sel), allow_mismatch=False)
    assert r_sel["injected"] is False
    assert r_sel["needs_confirmation"] is True
    assert "SELECT MODEL.bat" in r_sel["compatibility"]["builtin_selectors"]

    # Case 4: Matching ArkOS BOOT without selector -> injects cleanly & backs up replaced DTB
    target_ok = tmp_path / "boot_ok"
    (target_ok / "extlinux").mkdir(parents=True)
    (target_ok / "Image").write_bytes(b"IMG")
    (target_ok / "rf3536k3ka.dtb").write_bytes(b"OLD_IMG_DTB")
    (target_ok / "extlinux" / "extlinux.conf").write_text("LABEL ArkOS\n  FDT /rf3536k3ka.dtb\n", encoding="utf-8")

    r_ok = svc.inject_dtb_into_boot(str(bkp), str(target_ok), allow_mismatch=False)
    assert r_ok["injected"] is True
    assert r_ok["injected_files"] == ["rf3536k3ka.dtb"]
    assert (target_ok / "rf3536k3ka.dtb").read_bytes() == b"BACKUP_K36_DTB"
    assert r_ok["replaced_backup_dir"] is not None
    assert (Path(r_ok["replaced_backup_dir"]) / "rf3536k3ka.dtb").read_bytes() == b"OLD_IMG_DTB"


def test_launch_uses_shell_execute_without_rufus_dash_i(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_rufus = tmp_path / "rufus-4.11p.exe"
    fake_rufus.write_bytes(b"MZ")
    fake_rpi = tmp_path / "rpi-imager.exe"
    fake_rpi.write_bytes(b"MZ")
    fake_img = tmp_path / "dArkOS.img.xz"
    fake_img.write_bytes(b"IMG")

    launched: list[tuple[Path, str]] = []
    revealed: list[Path] = []
    monkeypatch.setattr(af, "_find_rufus_executable", lambda: fake_rufus)
    monkeypatch.setattr(af, "_find_rpi_imager_executable", lambda: fake_rpi)
    monkeypatch.setattr(af, "_shell_execute_open", lambda exe, args="": launched.append((exe, args)))
    monkeypatch.setattr(af, "_reveal_image_in_explorer", lambda p: (revealed.append(p), True)[1])

    svc = af.AssistedFlasherService()

    res_r = svc.launch_external_flasher("rufus", str(fake_img), reveal_image=True)
    assert res_r["ok"] is True
    assert res_r["explorer_revealed"] is True
    assert launched[-1] == (fake_rufus, "")  # MUST NOT pass -i to Rufus
    assert revealed[-1] == fake_img.resolve()

    res_p = svc.launch_external_flasher("rpi_imager", str(fake_img))
    assert res_p["ok"] is True
    assert launched[-1] == (fake_rpi, f'"{fake_img.resolve()}"')


def test_api_flashers_endpoints_and_raw_flash_removed() -> None:
    app = create_app()
    assert "/api/os/flash" not in {getattr(rt, "path", "") for rt in app.routes}
    client = TestClient(app)
    r = client.get("/api/os/flashers")
    assert r.status_code == 200
    body = r.json()
    assert "rufus" in body and "rpi_imager" in body and "dtb_backups" in body

    # Raw flasher endpoint must no longer exist (StaticFiles mount on "/" returns 405 for unknown POST)
    r_old = client.post("/api/os/flash", json={"image_path": "x.img", "disk_number": 1})
    assert r_old.status_code in {404, 405}
