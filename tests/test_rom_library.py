"""Unit and API tests for ROM library scanning, validation, import, and gamelist.xml."""

from __future__ import annotations

from pathlib import Path
from fastapi.testclient import TestClient

from r36studio.api.server import create_app
from r36studio.services.profile_manager import ProfileManager
from r36studio.services.rom_library import RomLibraryService


def test_rom_scan_and_psx_cue_validation(tmp_path: Path) -> None:
    roms = tmp_path / "EASYROMS"
    (roms / "snes").mkdir(parents=True)
    (roms / "psx").mkdir(parents=True)

    (roms / "snes" / "Super Mario World (USA).sfc").write_bytes(b"ROMDATA")
    # PSX valid pair (.cue + .bin)
    (roms / "psx" / "Crash Bandicoot.bin").write_bytes(b"BINDATA")
    (roms / "psx" / "Crash Bandicoot.cue").write_text(
        'FILE "Crash Bandicoot.bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n',
        encoding="utf-8",
    )
    # PSX orphan .bin
    (roms / "psx" / "OrphanGame.bin").write_bytes(b"ORPHAN")

    pm = ProfileManager()
    lib = RomLibraryService(pm)

    summary = lib.list_systems(str(roms), profile_id="arkos")
    assert summary["total_games"] == 3
    assert summary["total_issues"] == 1

    psx_games = lib.list_games(str(roms), "psx", profile_id="arkos")
    by_file = {g.filename: g for g in psx_games}
    assert "Crash Bandicoot.cue" in by_file
    assert "Crash Bandicoot.bin" not in by_file  # hidden because referenced by .cue
    assert "OrphanGame.bin" in by_file
    assert len(by_file["OrphanGame.bin"].issues) == 1


def test_import_and_delete_rom_updates_gamelist(tmp_path: Path) -> None:
    roms = tmp_path / "EASYROMS"
    roms.mkdir()

    pm = ProfileManager()
    lib = RomLibraryService(pm)

    imported = lib.import_rom_bytes(
        rom_root=str(roms),
        system_id="gba",
        filename="Pokemon Emerald.gba",
        content=b"GBADATA",
        profile_id="arkos",
    )
    assert Path(imported["destination"]).exists()
    gamelist = roms / "gba" / "gamelist.xml"
    assert gamelist.exists()
    assert "Pokemon Emerald" in gamelist.read_text(encoding="utf-8")

    lib.delete_rom(str(roms), "gba", "Pokemon Emerald.gba", profile_id="arkos")
    assert not Path(imported["destination"]).exists()
    assert "Pokemon Emerald.gba" not in gamelist.read_text(encoding="utf-8")


def test_api_health_and_profiles() -> None:
    app = create_app()
    client = TestClient(app)

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    profiles = client.get("/api/profiles")
    assert profiles.status_code == 200
    ids = {p["id"] for p in profiles.json()}
    assert {"arkos", "emuelec_clone", "rocknix", "amberelec"}.issubset(ids)


def test_subfolders_multiple_media_dirs_and_global_search(tmp_path: Path) -> None:
    roms = tmp_path / "EASYROMS"
    (roms / "snes" / "# PT-BR #").mkdir(parents=True)
    (roms / "snes" / "downloaded_images").mkdir(parents=True)
    (roms / "snes" / "downloaded_videos").mkdir(parents=True)
    (roms / "gba").mkdir(parents=True)
    (roms / "gbc").mkdir(parents=True)
    (roms / "megadrive" / "media" / "images").mkdir(parents=True)

    # Subfolder ROM + downloaded_images cover + video file that must be ignored
    (roms / "snes" / "# PT-BR #" / "Chrono Trigger (BR).zip").write_bytes(b"SNES")
    (roms / "snes" / "downloaded_images" / "Chrono Trigger (BR).png").write_bytes(b"PNG")
    (roms / "snes" / "downloaded_videos" / "Chrono Trigger (BR).zip").write_bytes(b"IGNORED")

    # Cross-emulator Pokémon titles (with and without accent)
    (roms / "gba" / "Pokémon Emerald (USA).gba").write_bytes(b"GBA")
    (roms / "gbc" / "Pokemon Crystal (USA).gbc").write_bytes(b"GBC")

    # Mega Drive cover inside media/images/
    (roms / "megadrive" / "Sonic 2.md").write_bytes(b"MD")
    (roms / "megadrive" / "media" / "images" / "Sonic 2.png").write_bytes(b"PNG")

    pm = ProfileManager()
    lib = RomLibraryService(pm)

    summary = lib.list_systems(str(roms), profile_id="arkos")
    assert summary["total_games"] == 4
    assert summary["total_scraped"] == 2

    # Global search for "pokemon" must match both Pokémon (GBA) and Pokemon (GBC)
    res = lib.query_games(str(roms), system_id="all", profile_id="arkos", search="pokemon", page=1, page_size=10)
    assert res["total_filtered"] == 2
    sys_ids = {g["system_id"] for g in res["games"]}
    assert sys_ids == {"gba", "gbc"}

    # Subfolder search for "pt-br" must find the SNES game inside # PT-BR #
    res_br = lib.query_games(str(roms), system_id="all", profile_id="arkos", search="pt-br", page=1, page_size=10)
    assert res_br["total_filtered"] == 1
    assert res_br["games"][0]["subfolder"] == "# PT-BR #"
    assert res_br["games"][0]["has_cover"] is True


def test_apply_changes_batch_endpoint(tmp_path: Path) -> None:
    roms = tmp_path / "EASYROMS"
    (roms / "gba").mkdir(parents=True)
    rom_file = roms / "gba" / "Test Game.gba"
    rom_file.write_bytes(b"GBADATA")

    app = create_app()
    client = TestClient(app)

    # Verify batch delete via /api/library/apply-changes
    resp = client.post(
        "/api/library/apply-changes",
        json={
            "rom_root": str(roms),
            "profile_id": "arkos",
            "changes": [
                {
                    "id": "chg-1",
                    "action": "delete_rom",
                    "system_id": "gba",
                    "filename": "Test Game.gba",
                }
            ],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["applied"] == 1
    assert body["failed"] == 0
    assert not rom_file.exists()


def test_edit_metadata_and_bulk_rename_preview(tmp_path: Path) -> None:
    roms = tmp_path / "EASYROMS"
    (roms / "gbc").mkdir(parents=True)
    (roms / "gbc" / "001 Pokemon-Gold Version.gbc").write_bytes(b"GBC")

    app = create_app()
    client = TestClient(app)

    # Preview bulk rename (read-only)
    prev = client.post(
        "/api/library/bulk-rename-preview",
        json={"rom_root": str(roms), "system_id": "gbc", "profile_id": "arkos"},
    )
    assert prev.status_code == 200
    sugs = prev.json()["suggestions"]
    assert len(sugs) == 1
    assert sugs[0]["new_title"] == "Pokemon - Gold Version"

    # Commit metadata edit via /api/library/apply-changes
    apply_res = client.post(
        "/api/library/apply-changes",
        json={
            "rom_root": str(roms),
            "profile_id": "arkos",
            "changes": [
                {
                    "id": "meta-1",
                    "action": "edit_metadata",
                    "system_id": "gbc",
                    "filename": "001 Pokemon-Gold Version.gbc",
                    "title": "Pokemon Gold Version",
                    "genre": "RPG",
                    "favorite": True,
                    "hidden": False,
                }
            ],
        },
    )
    assert apply_res.status_code == 200
    assert apply_res.json()["applied"] == 1

    # Query back with favorite filter
    games = client.get(
        "/api/library/games",
        params={"rom_root": str(roms), "system_id": "all", "only_favorites": "true"},
    ).json()
    assert games["total_filtered"] == 1
    assert games["games"][0]["title"] == "Pokemon Gold Version"
    assert games["games"][0]["favorite"] is True
    assert games["games"][0]["genre"] == "RPG"


def test_unified_catalog_three_layer_detection_and_create_console(tmp_path: Path) -> None:
    roms = tmp_path / "EASYROMS"
    roms.mkdir()
    # Layer 1 alias: tg16 -> pcengine
    (roms / "tg16").mkdir()
    (roms / "tg16" / "Bonk.pce").write_bytes(b"pce")
    # Layer 2 extension fingerprint: custom folder with .gba files
    (roms / "meus_gba").mkdir()
    (roms / "meus_gba" / "Metroid.gba").write_bytes(b"gba")
    # Layer 3 unidentified folder (even EMPTY, like "Teste")
    (roms / "Teste").mkdir()
    # Ignored non-console system folders
    (roms / "bios").mkdir()
    (roms / "bios" / "scph1001.bin").write_bytes(b"bios")
    (roms / "themes").mkdir()
    (roms / "themes" / "theme.zip").write_bytes(b"theme")
    (roms / "BGM").mkdir()
    (roms / "ports_scripts").mkdir()

    pm = ProfileManager()
    svc = RomLibraryService(pm)

    # Even emuelec_clone now exposes the complete unified catalog (~60+ consoles)
    res = svc.list_systems(str(roms), profile_id="emuelec_clone")
    by_id = {s["id"]: s for s in res["systems"]}
    assert len(res["systems"]) >= 60
    assert by_id["pcengine"]["exists"] is True
    assert by_id["pcengine"]["folder"] == "tg16"
    assert by_id["pcengine"]["detected_by"] == "alias"
    assert by_id["pcengine"]["game_count"] == 1
    assert by_id["pcengine"]["release_year"] == 1987

    # Real BIOS verification against /bios and system folder
    (roms / "neogeo").mkdir()
    (roms / "neogeo" / "neogeo.zip").write_bytes(b"bios")
    (roms / "scummvm").mkdir()
    (roms / "scummvm" / "Scan_for_new_games.scummvm").write_text("#!/bin/bash\n", encoding="utf-8")
    svc.invalidate_cache()
    res = svc.list_systems(str(roms), profile_id="emuelec_clone")
    by_id = {s["id"]: s for s in res["systems"]}

    assert by_id["psx"]["bios_status"] == "ok"
    assert by_id["neogeo"]["bios_status"] == "ok"
    assert by_id["dreamcast"]["bios_status"] == "not_required"
    assert by_id["segacd"]["bios_status"] == "missing"
    assert by_id["nes"]["bios_status"] == "not_required"
    assert by_id["scummvm"]["game_count"] == 0  # Scan_for_new_games helper ignored!

    # Test es_systems.cfg parser
    from r36studio.services.linux_partition_reader import parse_es_systems_cfg

    sample_cfg = """<systemList>
      <!-- ArkOS sample with unescaped && inside command + non-console menus + nested pico-8 path -->
      <system><name>atari2600</name><fullname>Atari 2600</fullname><path>/roms/atari2600</path><extension>.a26 .bin .zip</extension><command>sudo perfmax && retroarch -L core.so %ROM%</command><platform>atari2600</platform></system>
      <system><name>gba</name><fullname>Game Boy Advance</fullname><path>/roms/gba</path><extension>.gba .zip .7z</extension><command>echo 1 > /dev/null && run</command><platform>gba</platform></system>
      <system><name>pico-8</name><fullname>PICO-8</fullname><path>/roms/pico-8/carts</path><extension>.p8 .png</extension><command>pico8.sh %ROM%</command><platform>pico8</platform></system>
      <system><name>movies</name><fullname>Movies</fullname><path>/roms/movies</path><extension>.mp4 .mkv</extension><command>ffplay %ROM%</command><platform>movies</platform></system>
      <system><name>system</name><fullname>Options</fullname><path>/opt/system</path><extension>.sh</extension><command>%ROM%</command><platform>options</platform></system>
      <system><name>cmds</name><fullname>RetroArch</fullname><path>/opt/cmds</path><extension>.sh</extension><command>%ROM%</command><platform>retroarch</platform></system>
    </systemList>"""
    parsed_es = parse_es_systems_cfg(sample_cfg)
    assert len(parsed_es) == 3
    assert [s["folder"] for s in parsed_es] == ["atari2600", "gba", "pico-8"]
    assert ".a26" in parsed_es[0]["extensions"]

    assert "custom_meus_gba" in by_id
    assert by_id["custom_meus_gba"]["detected_by"] == "extension"
    assert by_id["custom_meus_gba"]["icon_id"] == "gba"
    assert by_id["custom_meus_gba"]["unidentified"] is False

    assert "custom_teste" in by_id
    assert by_id["custom_teste"]["unidentified"] is True
    assert by_id["custom_teste"]["exists"] is True
    assert by_id["custom_teste"]["game_count"] == 0
    assert "custom_bios" not in by_id
    assert "custom_themes" not in by_id
    assert "custom_bgm" not in by_id
    assert "custom_ports_scripts" not in by_id

    # Create console folder API
    created = svc.create_console_folder(str(roms), system_id="saturn", profile_id="arkos")
    assert created["folder"] == "saturn"
    assert (roms / "saturn").is_dir()
