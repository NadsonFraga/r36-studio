"""Unit and integration tests for Phase 1B: full emulator saves, multi-profile backup inspection,
universal PortMaster ARG_MAX guard, and gitignored runtime user_state.json separation.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from r36studio import __version__
from r36studio import config as cfg_mod
from r36studio.services.backup_manager import BackupManagerService, is_save_file
from r36studio.services.portmaster import PORTMASTER_UPDATER_SCRIPT
from r36studio.services.profile_manager import ProfileManager
from r36studio.services.rom_library import RomLibraryService


def _wait_job(svc: BackupManagerService, job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        j = next((x for x in svc.list_jobs() if x["id"] == job_id), None)
        if j and j["status"] != "running":
            return j
        time.sleep(0.05)
    raise TimeoutError("Job timed out")


def test_modern_emulator_saves_backup_and_restore_roundtrip(tmp_path: Path) -> None:
    src = tmp_path / "SRC_ROMS"
    # DraStic NDS (.dsv, .dss, backup/ subfolder)
    (src / "nds" / "backup").mkdir(parents=True)
    (src / "nds" / "Pokemon Platinum.nds").write_bytes(b"NDS_ROM_BIG")
    (src / "nds" / "backup" / "Pokemon Platinum.dsv").write_bytes(b"DRASTIC_DSV")
    (src / "nds" / "savestates").mkdir()
    (src / "nds" / "savestates" / "Pokemon Platinum_0.dss").write_bytes(b"DRASTIC_DSS")
    # PPSSPP (PSP/SAVEDATA + PPSSPP_STATE + .ppst)
    (src / "psp" / "ppsspp" / "PSP" / "SAVEDATA" / "ULUS10001").mkdir(parents=True)
    (src / "psp" / "ppsspp" / "PSP" / "SAVEDATA" / "ULUS10001" / "DATA.BIN").write_bytes(b"PSP_SAVE")
    (src / "psp" / "ppsspp" / "PSP" / "PPSSPP_STATE").mkdir(parents=True)
    (src / "psp" / "ppsspp" / "PSP" / "PPSSPP_STATE" / "slot0.ppst").write_bytes(b"PSP_STATE")
    (src / "psp" / "GodOfWar.iso").write_bytes(b"PSP_ISO")
    # Dreamcast VMU, N64 .mpk, MAME .nv/.hi
    (src / "dreamcast").mkdir(parents=True)
    (src / "dreamcast" / "vmu_save_A1.bin").write_bytes(b"DC_VMU")
    (src / "dreamcast" / "Sonic.A1.bin").write_bytes(b"DC_A1")
    (src / "n64").mkdir(parents=True)
    (src / "n64" / "Mario64.mpk").write_bytes(b"N64_MPK")
    (src / "mame" / "nvram").mkdir(parents=True)
    (src / "mame" / "nvram" / "sf2.nv").write_bytes(b"MAME_NV")
    (src / "mame" / "hi").mkdir(parents=True)
    (src / "mame" / "hi" / "sf2.hi").write_bytes(b"MAME_HI")

    assert is_save_file("backup/Pokemon Platinum.dsv", "Pokemon Platinum.dsv", "nds") is True
    assert is_save_file("ppsspp/PSP/SAVEDATA/ULUS10001/DATA.BIN", "DATA.BIN", "psp") is True
    assert is_save_file("Pokemon Platinum.nds", "Pokemon Platinum.nds", "nds") is False

    pm = ProfileManager()
    lib = RomLibraryService(pm)
    svc = BackupManagerService(pm, lib)

    # Back up ONLY the "saves" module (no full ROMs)
    bkp_out = tmp_path / "Backups"
    job = svc.start_backup_job(
        destination_dir=str(bkp_out),
        backup_name="SavesOnly",
        output_format="folder",
        rom_root=str(src),
        profile_id="arkos",
        modules=["saves"],
        console_ids=[],
        hardware_family="clone_k36",
        os_version="dArkOS4Clone 20261126",
    )
    done = _wait_job(svc, job["id"])
    assert done["status"] == "completed", done.get("error")

    # Restore saves to a fresh SD root
    dst = tmp_path / "DST_ROMS"
    dst.mkdir()
    rjob = svc.start_restore_job(
        source_path=done["output_path"],
        rom_root=str(dst),
        profile_id="arkos",
        modules=["saves"],
        console_ids=[],
    )
    rdone = _wait_job(svc, rjob["id"])
    assert rdone["status"] == "completed", rdone.get("error")

    assert (dst / "nds" / "backup" / "Pokemon Platinum.dsv").read_bytes() == b"DRASTIC_DSV"
    assert (dst / "nds" / "savestates" / "Pokemon Platinum_0.dss").read_bytes() == b"DRASTIC_DSS"
    assert (dst / "psp" / "ppsspp" / "PSP" / "SAVEDATA" / "ULUS10001" / "DATA.BIN").read_bytes() == b"PSP_SAVE"
    assert (dst / "psp" / "ppsspp" / "PSP" / "PPSSPP_STATE" / "slot0.ppst").read_bytes() == b"PSP_STATE"
    assert (dst / "dreamcast" / "Sonic.A1.bin").read_bytes() == b"DC_A1"
    assert (dst / "n64" / "Mario64.mpk").read_bytes() == b"N64_MPK"
    assert (dst / "mame" / "nvram" / "sf2.nv").read_bytes() == b"MAME_NV"
    assert (dst / "mame" / "hi" / "sf2.hi").read_bytes() == b"MAME_HI"
    # Heavy ROMs must NOT have been pulled into the saves-only backup
    assert not (dst / "nds" / "Pokemon Platinum.nds").exists()
    assert not (dst / "psp" / "GodOfWar.iso").exists()


def test_inspect_plain_backup_folder_unites_all_os_profiles(tmp_path: Path) -> None:
    plain = tmp_path / "ManualBackup"
    # Folders from distinct profiles: famicom (ArkOS), genesis (ROCKNIX), sfc (ArkOS/EmuELEC)
    for folder in ("famicom", "genesis", "sfc"):
        (plain / folder).mkdir(parents=True)
        (plain / folder / "game.zip").write_bytes(b"ROM")

    pm = ProfileManager()
    svc = BackupManagerService(pm, RomLibraryService(pm))
    info = svc.inspect_backup_source(str(plain))
    found_ids = {c["id"] for c in info["consoles"]}
    assert {"famicom", "genesis", "sfc"}.issubset(found_ids)


def test_portmaster_updater_argmax_guard_is_universal_for_original_and_clones() -> None:
    assert "R36STUDIO_ARGMAX_GUARD_V2" in PORTMASTER_UPDATER_SCRIPT
    assert "/sys/class/input/js*/device/name" in PORTMASTER_UPDATER_SCRIPT
    # Must NOT have the old clone-only single-grep filter
    assert "grep -i 'play_joystick'" not in PORTMASTER_UPDATER_SCRIPT
    # Must include universal RK3326 fallback covering Original R36S and Clones
    for token in ("OpenSimHardware", "GO-Super", "retrogame_joypad", "play_joystick"):
        assert token in PORTMASTER_UPDATER_SCRIPT


def test_runtime_user_state_does_not_dirty_config_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_file = tmp_path / "config.json"
    state_file = tmp_path / "database" / "user_state.json"
    initial = {
        "app_name": "R36Studio",
        "version": __version__,
        "theme": "dark",
        "auto_backup_dtb": True,
        "custom_os_repos": [],
    }
    cfg_file.write_text(json.dumps(initial, indent=2), encoding="utf-8")
    before_bytes = cfg_file.read_bytes()

    monkeypatch.setattr(cfg_mod, "get_config_path", lambda: cfg_file)
    monkeypatch.setattr(cfg_mod, "get_user_state_path", lambda: state_file)

    # Updating runtime paths MUST write only to user_state.json, never modifying config.json
    merged = cfg_mod.update_config(
        {"last_selected_rom_root": "E:\\", "last_selected_boot_root": "D:\\"}
    )
    assert cfg_file.read_bytes() == before_bytes
    assert state_file.is_file()
    assert merged["last_selected_rom_root"] == "E:\\"
    assert merged["last_selected_boot_root"] == "D:\\"
    assert merged["version"] == "0.3.0"
    assert "NadsonFraga/r36-studio" in merged["community"]["repository_url"]

    # Updating a preference writes to config.json WITHOUT leaking runtime keys into config.json
    cfg_mod.update_config({"auto_scrape_on_import": False})
    saved_cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert saved_cfg["auto_scrape_on_import"] is False
    assert "last_selected_rom_root" not in saved_cfg
    assert "last_selected_boot_root" not in saved_cfg
