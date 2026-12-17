"""Unit and integration tests for Phase 3: pure-Python FDT parser, modular hardware families,
ambiguous DTB handling, active bootloader DTB scoping, modular OS detectors, and OS catalog v2.
"""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

import pytest

from r36studio.services.backup_manager import BackupManagerService
from r36studio.services.dtb_analyzer import DtbAnalyzer
from r36studio.services.fdt_parser import (
    FDT_BEGIN_NODE,
    FDT_END,
    FDT_END_NODE,
    FDT_MAGIC,
    FDT_PROP,
    parse_fdt_bytes,
)
from r36studio.services.os_detectors import detect_boot_os
from r36studio.services.os_manager import OsManagerService
from r36studio.services.profile_manager import ProfileManager
from r36studio.services.rom_library import RomLibraryService


def _build_fdt_binary(
    *,
    root_compatible: list[str],
    root_model: str = "RK3326 Test Board",
    pmic_node: str = "rk817@20",
    panel_compatible: str = "sitronix,st7703",
    panel_init_bytes: bytes = b"\x39\x00\x04\xb9\xf1\x12\x83",
) -> bytes:
    """Compile a valid minimal Flattened Device Tree (.dtb) binary in pure Python."""
    strings = bytearray()
    str_offsets: dict[str, int] = {}

    def _intern(name: str) -> int:
        if name not in str_offsets:
            str_offsets[name] = len(strings)
            strings.extend(name.encode("ascii") + b"\x00")
        return str_offsets[name]

    def _pad4(b: bytearray) -> None:
        while len(b) % 4 != 0:
            b.append(0)

    def _prop(buf: bytearray, name: str, val: bytes) -> None:
        buf.extend(struct.pack(">III", FDT_PROP, len(val), _intern(name)))
        buf.extend(val)
        _pad4(buf)

    def _begin(buf: bytearray, name: str) -> None:
        buf.extend(struct.pack(">I", FDT_BEGIN_NODE))
        buf.extend(name.encode("ascii") + b"\x00")
        _pad4(buf)

    dt_struct = bytearray()
    _begin(dt_struct, "")
    _prop(dt_struct, "compatible", b"\x00".join(s.encode("ascii") for s in root_compatible) + b"\x00")
    _prop(dt_struct, "model", root_model.encode("ascii") + b"\x00")

    _begin(dt_struct, pmic_node)
    _prop(dt_struct, "compatible", f"rockchip,{pmic_node.split('@')[0]}\x00".encode("ascii"))
    dt_struct.extend(struct.pack(">I", FDT_END_NODE))

    _begin(dt_struct, "panel@0")
    _prop(dt_struct, "compatible", panel_compatible.encode("ascii") + b"\x00")
    if panel_init_bytes:
        _prop(dt_struct, "panel-init-sequence", panel_init_bytes)
    dt_struct.extend(struct.pack(">I", FDT_END_NODE))

    dt_struct.extend(struct.pack(">II", FDT_END_NODE, FDT_END))

    mem_rsv = b"\x00" * 16  # 1 empty reserve entry
    off_rsv = 40
    off_struct = off_rsv + len(mem_rsv)
    off_strings = off_struct + len(dt_struct)
    total_size = off_strings + len(strings)

    header = struct.pack(
        ">10I",
        FDT_MAGIC,
        total_size,
        off_struct,
        off_strings,
        off_rsv,
        17,  # version
        16,  # last_comp_version
        0,   # boot_cpuid_phys
        len(strings),
        len(dt_struct),
    )
    return header + mem_rsv + bytes(dt_struct) + bytes(strings)


def test_fdt_parser_extracts_compatible_model_pmic_and_panel_init_md5() -> None:
    init_seq = b"\x39\x00\x04\xb9\xf1\x12\x83\x15\x00\x02\x11\x00"
    raw = _build_fdt_binary(
        root_compatible=["rockchip,rk3326-r36s", "rockchip,rk3326"],
        root_model="Clone Type 2 RK809",
        pmic_node="rk809@20",
        panel_compatible="newvision,nv3051d",
        panel_init_bytes=init_seq,
    )
    parsed = parse_fdt_bytes(raw)
    assert parsed["valid_fdt"] is True
    assert "rockchip,rk3326-r36s" in parsed["root_compatible"]
    assert parsed["root_model"] == "Clone Type 2 RK809"
    assert "rk809" in parsed["pmics"]
    assert "newvision,nv3051d" in parsed["panel_compatibles"]
    assert parsed["panel_init_md5"] == hashlib.md5(init_seq).hexdigest().lower()
    assert parsed["panel_init_len"] == len(init_seq)

    # Corrupt/truncated input never raises
    assert parse_fdt_bytes(b"not-a-dtb")["valid_fdt"] is False


def test_glob_heuristics_distinct_families_and_ambiguous_rf3536k4ka(tmp_path: Path) -> None:
    analyzer = DtbAnalyzer()

    # 1. dArkOS4Clone modern naming: rk3326-r36s-type1-panel1-linux.dtb -> clone_k36
    r_t1 = analyzer.analyze_dtb_bytes("rk3326-r36s-type1-panel1-linux.dtb", _build_fdt_binary(root_compatible=["rockchip,rk3326"]))
    assert r_t1["hardware_family"] == "clone_k36"

    # 2. SoySauce Y3506 -> distinct family soysauce_y3506 (NOT clone_k36!)
    r_soy = analyzer.analyze_dtb_bytes("rk3326-r36s-sauce-panel3.dtb", _build_fdt_binary(root_compatible=["rockchip,rk3326"]))
    assert r_soy["hardware_family"] == "soysauce_y3506"

    # 3. R36H -> distinct family r36_variants
    r_h = analyzer.analyze_dtb_bytes("rk3326-r36h-linux.dtb", _build_fdt_binary(root_compatible=["rockchip,rk3326"]))
    assert r_h["hardware_family"] == "r36_variants"

    # 4. Ambiguous rf3536k4ka.dtb with generic rk3326 compatible -> MUST return ambiguous (clone_k36 vs clone_g80c)
    r_amb = analyzer.analyze_dtb_bytes("rf3536k4ka.dtb", _build_fdt_binary(root_compatible=["rockchip,rk3326"]))
    assert r_amb["hardware_family"] == "ambiguous"
    assert r_amb["dtb"]["match_type"] == "ambiguous"
    assert set(r_amb["candidate_families"]) == {"clone_g80c", "clone_k36"}
    # Under ambiguous hardware, NO single OS may be tagged "recommended"
    assert all(c["status"] == "caution" for c in r_amb["compatibility_matrix"])

    # 5. Ambiguous rf3536k4ka.dtb WITH explicit G80CA FDT string -> disambiguates to clone_g80c
    r_g80 = analyzer.analyze_dtb_bytes(
        "rf3536k4ka.dtb",
        _build_fdt_binary(root_compatible=["rockchip,rk3326-g80ca", "rockchip,rk3326"]),
    )
    assert r_g80["hardware_family"] == "clone_g80c"

    # 6. Fake Allwinner even if renamed to rk3326-r35s-linux.dtb -> ALWAYS incompatible_fake!
    r_fake = analyzer.analyze_dtb_bytes(
        "rk3326-r35s-linux.dtb",
        _build_fdt_binary(root_compatible=["allwinner,sun8i-a33"]),
    )
    assert r_fake["hardware_family"] == "incompatible_fake"
    assert all(c["status"] == "incompatible" for c in r_fake["compatibility_matrix"])


def test_boot_directory_uses_active_bootloader_dtb_and_ignores_selector_subfolders(tmp_path: Path) -> None:
    boot = tmp_path / "BOOT"
    (boot / "dtb" / "clone").mkdir(parents=True)
    # Active root DTB is R36S Original referenced by boot.ini
    (boot / "boot.ini").write_text("load mmc 1:1 ${fdt_addr_r} rk3326-r35s-linux.dtb\n", encoding="utf-8")
    (boot / "rk3326-r35s-linux.dtb").write_bytes(
        _build_fdt_binary(root_compatible=["gameconsole,r36s", "rockchip,rk3326"])
    )
    # Selector subfolder contains clone DTB — MUST NOT hijack detection!
    (boot / "dtb" / "clone" / "rf3536k3ka.dtb").write_bytes(
        _build_fdt_binary(root_compatible=["rockchip,rk3326-evb-lp3-v12"])
    )

    report = DtbAnalyzer().analyze_boot_directory(str(boot), volume_label="BOOT")
    assert report.hardware_family == "original_r36s"
    assert report.evidence_source == "active_bootloader_dtb"
    assert len(report.dtb_files) == 1
    assert report.dtb_files[0].filename == "rk3326-r35s-linux.dtb"


def test_unconfigured_multi_board_selector_and_emuelec_label_block_destructive_actions(tmp_path: Path) -> None:
    # A) Unconfigured image with dtb_selector_win32.exe + consoles/ and no root .dtb
    b1 = tmp_path / "BOOT_UNCONF"
    (b1 / "consoles").mkdir(parents=True)
    (b1 / "dtb_selector_win32.exe").write_bytes(b"MZ")
    (b1 / "boot.ini").write_text("dArkOS rootfstype=btrfs\n", encoding="utf-8")

    rep1 = DtbAnalyzer().analyze_boot_directory(str(b1), volume_label="BOOT")
    assert rep1.hardware_family == "unknown"
    assert rep1.evidence_source == "multi_board_unconfigured"
    assert rep1.destructive_actions_allowed is False
    assert rep1.detected_os_family == "darkos"
    assert rep1.installed_os == "dArkOS4Clone"

    # B) Bare EMUELEC label without DTB -> ambiguous across clone families, destructive blocked
    b2 = tmp_path / "EMUELEC_NO_DTB"
    b2.mkdir()
    rep2 = DtbAnalyzer().analyze_boot_directory(str(b2), volume_label="EMUELEC")
    assert rep2.hardware_family == "ambiguous"
    assert rep2.destructive_actions_allowed is False
    assert set(rep2.candidate_families) == {"clone_g80c", "clone_k36", "soysauce_y3506"}


def test_modular_os_detectors_and_catalog_v2_all_families(tmp_path: Path) -> None:
    # Pan4ELEC detection
    b_p4 = tmp_path / "PAN4"
    b_p4.mkdir()
    (b_p4 / "KERNEL").write_bytes(b"K")
    (b_p4 / "SYSTEM").write_bytes(b"S")
    assert detect_boot_os(b_p4, volume_label="PAN4ELEC")["os_family"] == "pan4elec"

    # Bare boot.ini without OS string -> os_family stays 'unknown' (fail-safe)
    b_bare = tmp_path / "BARE"
    b_bare.mkdir()
    (b_bare / "boot.ini").write_text("setenv bootargs root=/dev/mmcblk0p2\n", encoding="utf-8")
    assert detect_boot_os(b_bare, volume_label="BOOT")["os_family"] == "unknown"

    # OS catalog v2 across all 6 hardware families + incompatible_fake
    mgr = OsManagerService()
    assert mgr.get_catalog("incompatible_fake")["compatible"] == []
    assert len(mgr.get_catalog("incompatible_fake")["incompatible"]) >= 9

    soy_compat = {x["id"] for x in mgr.get_catalog("soysauce_y3506")["compatible"]}
    assert {"arkos4clone", "darkos_re_r36"}.issubset(soy_compat)

    g80_compat = {x["id"] for x in mgr.get_catalog("clone_g80c")["compatible"]}
    assert {"arkos4clone", "darkos_re_r36"}.issubset(g80_compat)

    orig_compat = {x["id"] for x in mgr.get_catalog("original_r36s")["compatible"]}
    assert {"arkos_aeolusux", "pan4elec", "rocknix_official"}.issubset(orig_compat)

    # ArkOS-K36 marked archived
    k36_entry = next(x for x in mgr.get_catalog("clone_k36")["compatible"] if x["id"] == "arkos_k36")
    assert k36_entry["maintenance_status"] == "archived"


def test_integration_ambiguous_dtb_report_blocks_boot_restore_in_backup_manager(tmp_path: Path) -> None:
    boot = tmp_path / "BOOT_AMB"
    boot.mkdir()
    (boot / "rf3536k4ka.dtb").write_bytes(_build_fdt_binary(root_compatible=["rockchip,rk3326"]))
    (boot / "boot.ini").write_text("dArkOS rootfstype=btrfs\n", encoding="utf-8")

    diag = DtbAnalyzer().analyze_boot_directory(str(boot), volume_label="BOOT")
    assert diag.hardware_family == "ambiguous"
    assert diag.destructive_actions_allowed is False

    # Prepare a valid backup with DTB + BIOS
    bkp = tmp_path / "Bkp"
    (bkp / "dtb").mkdir(parents=True)
    (bkp / "dtb" / "rf3536k3ka.dtb").write_bytes(b"rk3326-evb-lp3-v12")
    (bkp / "bios").mkdir()
    (bkp / "bios" / "gba.bin").write_bytes(b"BIOS")

    pm = ProfileManager()
    svc = BackupManagerService(pm, RomLibraryService(pm))
    dst_roms = tmp_path / "ROMS"
    dst_roms.mkdir()

    # Feeding ambiguous target hardware from DtbAnalyzer MUST block restoring DTB/BOOT
    with pytest.raises(ValueError, match="fail-safe"):
        svc.start_restore_job(
            source_path=str(bkp),
            boot_root=str(boot),
            rom_root=str(dst_roms),
            modules=["dtb", "bios"],
            target_hardware_family=diag.hardware_family,
            target_os_family=diag.detected_os_family,
        )
