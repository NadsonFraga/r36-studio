"""Unit tests for PortMaster catalog filtering, safe ZIP install, PC data upload, and uninstall."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

from r36studio.services.portmaster import PortMasterService
from r36studio.services.profile_manager import ProfileManager
from r36studio.services.rom_library import RomLibraryService


def _make_sample_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _write_fake_catalog(cache_path: Path, sample_md5: str) -> None:
    catalog = {
        "ports": {
            "0rbe.zip": {
                "name": "0rbe.zip",
                "items": ["0RBE.sh", "0rbe"],
                "attr": {
                    "title": "0RBE",
                    "desc": "Freeware orbital arcade shooter.",
                    "inst": "Ready to run.",
                    "genres": ["arcade", "puzzle"],
                    "porter": ["mandresve"],
                    "rtr": True,
                    "arch": ["aarch64"],
                    "avail": ["r36s:ALL"],
                    "image": {"covers": ["cover.png"], "screenshot": "screenshot.png"},
                },
                "source": {
                    "repo": "main",
                    "url": "https://example.invalid/0rbe.zip",
                    "md5": sample_md5,
                    "size": 1024,
                    "date_added": "2026-12-06",
                    "date_updated": "2026-12-06",
                },
                "rating": {"average_rating": 4.8, "total_ratings": 10},
            },
            "stardewvalley.zip": {
                "name": "stardewvalley.zip",
                "items": ["StardewValley.sh", "stardewvalley/"],
                "attr": {
                    "title": "Stardew Valley Compatibility",
                    "desc": "Farming RPG.",
                    "inst": "Copy files into `stardewvalley/gamedata` folder.",
                    "genres": ["rpg", "simulation"],
                    "porter": ["Johnny on Flame"],
                    "rtr": False,
                    "runtime": ["mono-6.12.0.122-aarch64.squashfs"],
                    "arch": ["aarch64"],
                    "avail": ["r36s:ALL"],
                    "image": {"covers": ["cover.png"], "screenshot": "screenshot.jpg"},
                },
                "source": {
                    "repo": "main",
                    "url": "https://example.invalid/stardewvalley.zip",
                    "md5": "",
                    "size": 3900000,
                    "date_added": "2022-07-03",
                    "date_updated": "2026-06-22",
                },
                "rating": {"average_rating": 4.96, "total_ratings": 24},
            },
        }
    }
    cache_path.write_text(json.dumps(catalog), encoding="utf-8")


def test_portmaster_catalog_filters_and_subpath(tmp_path: Path) -> None:
    cache = tmp_path / "portmaster_cache.json"
    _write_fake_catalog(cache, "")
    pm = ProfileManager()
    lib = RomLibraryService(pm)
    svc = PortMasterService(pm, lib, cache_path=cache)

    all_res = svc.query_catalog(r36s_only=True)
    assert all_res["total_catalog"] == 2
    assert all_res["total_rtr"] == 1
    assert "rpg" in all_res["genres"]

    rtr_res = svc.query_catalog(rtr_only=True)
    assert rtr_res["total_filtered"] == 1
    assert rtr_res["items"][0]["slug"] == "0rbe"

    sv = svc.get_port("stardewvalley")
    assert sv.data_target_subpath == "stardewvalley/gamedata"
    assert sv.runtimes == ["mono-6.12.0.122-aarch64.squashfs"]

    # Smart scraper fallback: system_id="ports" resolves cover from PortMaster catalog
    from r36studio.services.scraper import LibretroScraper

    rom_root = tmp_path / "EASYROMS"
    (rom_root / "ports").mkdir(parents=True)
    (rom_root / "ports" / "StardewValley.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    scraper = LibretroScraper(lib, portmaster_service=svc)
    prev = scraper.preview_game_cover(str(rom_root), "ports", "StardewValley.sh", profile_id="arkos")
    assert prev.success is True
    assert prev.matched_name == "Stardew Valley Compatibility"
    assert prev.source_url and "stardewvalley" in prev.source_url


def test_portmaster_install_upload_and_uninstall(tmp_path: Path, monkeypatch) -> None:
    rom_root = tmp_path / "EASYROMS"
    rom_root.mkdir()

    zip_bytes = _make_sample_zip(
        {
            "0RBE.sh": b"#!/bin/bash\necho play\n",
            "0rbe/game.dat": b"DATA",
        }
    )
    zip_md5 = hashlib.md5(zip_bytes).hexdigest()

    cache = tmp_path / "portmaster_cache.json"
    _write_fake_catalog(cache, zip_md5)

    class DummyResponse:
        def __init__(self, status_code: int, content: bytes) -> None:
            self.status_code = status_code
            self.content = content

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError("HTTP error")

    class DummyClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            pass

        def get(self, url: str, timeout: float = 10.0) -> DummyResponse:
            if url.endswith(".zip"):
                return DummyResponse(200, zip_bytes)
            return DummyResponse(404, b"")

    monkeypatch.setattr("r36studio.services.portmaster.httpx.Client", DummyClient)

    pm = ProfileManager()
    lib = RomLibraryService(pm)
    svc = PortMasterService(pm, lib, cache_path=cache)

    inst = svc.install_port("0rbe", str(rom_root), profile_id="arkos")
    assert inst["extracted_count"] == 2
    assert (rom_root / "ports" / "0RBE.sh").is_file()
    assert (rom_root / "ports" / "0rbe" / "game.dat").is_file()
    assert (rom_root / "ports" / "gamelist.xml").is_file()

    # Check catalog marks it installed AND does NOT force installed port to top of popular Explore
    explore = svc.query_catalog(rom_root=str(rom_root), profile_id="arkos", sort="popular")
    assert explore["items"][0]["slug"] == "stardewvalley"
    assert explore["total_explore"] == 2

    hidden_inst = svc.query_catalog(rom_root=str(rom_root), profile_id="arkos", hide_installed=True)
    assert hidden_inst["total_filtered"] == 1
    assert hidden_inst["items"][0]["slug"] == "stardewvalley"

    desc_name = svc.query_catalog(rom_root=str(rom_root), profile_id="arkos", sort="title_desc")
    assert desc_name["items"][0]["slug"] == "stardewvalley"
    asc_name = svc.query_catalog(rom_root=str(rom_root), profile_id="arkos", sort="title_asc")
    assert asc_name["items"][0]["slug"] == "0rbe"

    desc_size = svc.query_catalog(rom_root=str(rom_root), profile_id="arkos", sort="size_desc")
    assert desc_size["items"][0]["slug"] == "stardewvalley"
    asc_size = svc.query_catalog(rom_root=str(rom_root), profile_id="arkos", sort="size_asc")
    assert asc_size["items"][0]["slug"] == "0rbe"

    needs_files = svc.query_catalog(rom_root=str(rom_root), profile_id="arkos", type_filter="needs_files")
    assert needs_files["total_filtered"] == 1
    assert needs_files["items"][0]["slug"] == "stardewvalley"

    cat = svc.query_catalog(rom_root=str(rom_root), profile_id="arkos", installed_only=True)
    assert cat["total_installed"] == 1
    assert cat["items"][0]["slug"] == "0rbe"

    # Upload retail PC data with folder wrapper (strip_root_dir=True must NOT duplicate root folder!)
    up_dir = svc.upload_port_data_files(
        slug="0rbe",
        rom_root=str(rom_root),
        files=[
            ("assets/extra.pak", b"PAKBYTES"),
            ("assets/sub/level1.bin", b"LVL1"),
        ],
        subpath_override="0rbe/assets",
        profile_id="arkos",
        strip_root_dir=True,
    )
    assert up_dir["saved_count"] == 2
    assert (rom_root / "ports" / "0rbe" / "assets" / "extra.pak").read_bytes() == b"PAKBYTES"
    assert (rom_root / "ports" / "0rbe" / "assets" / "sub" / "level1.bin").read_bytes() == b"LVL1"
    assert not (rom_root / "ports" / "0rbe" / "assets" / "assets").exists()

    # Smart _guess_data_subpath ignores Steam/PC source paths in instructions
    from r36studio.services.portmaster import _guess_data_subpath

    guessed = _guess_data_subpath(
        "stardewvalley",
        ["StardewValley.sh", "stardewvalley/"],
        "Copy from `Steam/steamapps/common/Stardew Valley` into `ports/stardewvalley/gamedata`.",
    )
    assert guessed == "stardewvalley/gamedata"

    # Plain-text ports/... path without backticks (Quake 2 style)
    guessed_q2 = _guess_data_subpath(
        "quake.2",
        ["Quake 2.sh", "quake2"],
        "You need to add your own full game pak files to the ports/quake2/baseq2 folder and for expansion packs - ports/quake2/rogue.",
    )
    assert guessed_q2 == "quake2/baseq2"

    # needs_data_files flips from True (empty target dir) to False after upload + log.txt diagnosis
    (rom_root / "ports" / "StardewValley.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    (rom_root / "ports" / "stardewvalley" / "gamedata").mkdir(parents=True, exist_ok=True)
    (rom_root / "ports" / "stardewvalley" / "log.txt").write_text(
        "/roms/ports/StardewValley.sh: line 38: pm_platform_helper: command not found\n",
        encoding="utf-8",
    )
    st_before = svc.get_port_status("stardewvalley", str(rom_root), profile_id="arkos")
    assert st_before["installed"] is True
    assert st_before["needs_data_files"] is True
    assert st_before["log_issue"] and "desatualizado" in st_before["log_issue"].lower()

    env = svc.get_environment_status(str(rom_root), profile_id="arkos")
    assert env["outdated_detected"] is True
    assert "stardewvalley" in env["affected_logs"]

    svc.upload_port_data_files(
        slug="stardewvalley",
        rom_root=str(rom_root),
        files=[("StardewValley.exe", b"GAMEBYTES")],
        profile_id="arkos",
    )
    st_after = svc.get_port_status("stardewvalley", str(rom_root), profile_id="arkos")
    assert st_after["needs_data_files"] is False

    # Safe eject rejects Windows system drive
    from r36studio.services.drive_detector import DriveDetector

    det = DriveDetector(pm)
    import pytest

    with pytest.raises(ValueError):
        det.eject_drive("C:\\")

    # Leftover detection when .sh is removed externally (orphan folder remains)
    (rom_root / "ports" / "0RBE.sh").unlink()
    after_del_sh = svc.query_catalog(rom_root=str(rom_root), profile_id="arkos")
    by_slug = {p["slug"]: p for p in after_del_sh["items"]}
    assert by_slug["0rbe"]["installed"] is False
    assert by_slug["0rbe"]["has_leftover_files"] is True

    # Uninstall cleans up leftover orphan folder cleanly
    uninst = svc.uninstall_port("0rbe", str(rom_root), profile_id="arkos")
    assert "0rbe/" in uninst["removed"]
    assert not (rom_root / "ports" / "0RBE.sh").exists()
    assert not (rom_root / "ports" / "0rbe").exists()

    # Free-space check blocks extraction cleanly when SD lacks space
    import shutil
    import pytest

    monkeypatch.setattr(shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(1000, 999, 1024))
    with pytest.raises(OSError, match="Espaço insuficiente"):
        svc._check_free_space(rom_root / "ports", 5 * 1024 * 1024)
