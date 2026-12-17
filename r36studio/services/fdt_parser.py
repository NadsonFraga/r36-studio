"""Pure-Python Flattened Device Tree (.dtb) binary parser (zero external dependencies).

Extracts structural hardware evidence directly from compiled FDT binaries (magic 0xD00DFEED):
- root `compatible` and `model` strings (distinguishes RK3326 vs Allwinner/GB350/S905)
- `panel-init-sequence` raw byte MD5 (identifies exact LCD panel even across renamed/recompiled DTBs)
- PMIC identifiers (rk817 vs rk809 vs rk808 vs axp)
- display panel driver compatible tokens
"""

from __future__ import annotations

import hashlib
import struct
from typing import Any

FDT_MAGIC = 0xD00DFEED
FDT_BEGIN_NODE = 0x00000001
FDT_END_NODE = 0x00000002
FDT_PROP = 0x00000003
FDT_NOP = 0x00000004
FDT_END = 0x00000009

KNOWN_PMIC_TOKENS = ("rk817", "rk809", "rk808", "axp228", "axp803")


def _align4(pos: int) -> int:
    return (pos + 3) & ~3


def _read_cstr(blob: bytes, offset: int) -> str:
    if offset < 0 or offset >= len(blob):
        return ""
    end = blob.find(b"\x00", offset)
    if end == -1:
        end = len(blob)
    return blob[offset:end].decode("ascii", errors="ignore")


def _split_cstr_list(raw: bytes) -> list[str]:
    return [p.decode("ascii", errors="ignore").strip() for p in raw.split(b"\x00") if p.strip()]


def parse_fdt_bytes(raw: bytes) -> dict[str, Any]:
    """Parse structural properties from a compiled FDT (.dtb) binary safely.

    Never raises on truncated, synthetic, or non-FDT inputs — returns valid_fdt=False gracefully.
    """
    empty: dict[str, Any] = {
        "valid_fdt": False,
        "root_compatible": [],
        "root_model": "",
        "panel_init_md5": "",
        "panel_init_len": 0,
        "pmics": [],
        "panel_compatibles": [],
    }
    if not raw or len(raw) < 40:
        return empty

    magic, totalsize, off_struct, off_strings, _off_rsv, _ver, _last_comp, _boot_cpu, size_strings, size_struct = (
        struct.unpack_from(">10I", raw, 0)
    )
    if magic != FDT_MAGIC:
        return empty
    if off_struct < 40 or off_struct >= len(raw) or off_strings < 40 or off_strings >= len(raw):
        return empty

    struct_end = min(len(raw), off_struct + (size_struct or (totalsize - off_struct)))
    strings_end = min(len(raw), off_strings + (size_strings or (len(raw) - off_strings)))
    strings_blob = raw[off_strings:strings_end]

    pos = off_struct
    node_stack: list[str] = []
    root_compatible: list[str] = []
    root_model = ""
    panel_init_md5 = ""
    panel_init_len = 0
    pmics: list[str] = []
    panel_compatibles: list[str] = []

    steps = 0
    max_steps = 200_000
    while pos + 4 <= struct_end and steps < max_steps:
        steps += 1
        token = struct.unpack_from(">I", raw, pos)[0]
        pos += 4

        if token == FDT_BEGIN_NODE:
            end_name = raw.find(b"\x00", pos, struct_end)
            if end_name == -1:
                break
            node_name = raw[pos:end_name].decode("ascii", errors="ignore")
            pos = _align4(end_name + 1)
            node_stack.append(node_name)
            low_node = node_name.lower()
            for pm in KNOWN_PMIC_TOKENS:
                if pm in low_node and pm not in pmics:
                    pmics.append(pm)

        elif token == FDT_END_NODE:
            if node_stack:
                node_stack.pop()

        elif token == FDT_PROP:
            if pos + 8 > struct_end:
                break
            prop_len, nameoff = struct.unpack_from(">II", raw, pos)
            pos += 8
            if pos + prop_len > struct_end:
                break
            prop_val = raw[pos : pos + prop_len]
            pos = _align4(pos + prop_len)

            prop_name = _read_cstr(strings_blob, nameoff)
            depth = len(node_stack)
            cur_node = node_stack[-1].lower() if node_stack else ""

            if depth == 1:  # Root "/" node
                if prop_name == "compatible":
                    root_compatible = _split_cstr_list(prop_val)
                elif prop_name == "model":
                    items = _split_cstr_list(prop_val)
                    root_model = items[0] if items else ""
            else:
                if prop_name == "panel-init-sequence" and prop_len > 0 and not panel_init_md5:
                    panel_init_md5 = hashlib.md5(prop_val).hexdigest().lower()
                    panel_init_len = prop_len
                elif prop_name == "compatible":
                    vals = _split_cstr_list(prop_val)
                    for v in vals:
                        lv = v.lower()
                        for pm in KNOWN_PMIC_TOKENS:
                            if pm in lv and pm not in pmics:
                                pmics.append(pm)
                        if "panel" in cur_node or "dsi" in cur_node or "lcd" in cur_node:
                            if v not in panel_compatibles:
                                panel_compatibles.append(v)

        elif token == FDT_NOP:
            continue
        elif token == FDT_END:
            break
        else:
            break

    return {
        "valid_fdt": True,
        "root_compatible": root_compatible,
        "root_model": root_model,
        "panel_init_md5": panel_init_md5,
        "panel_init_len": panel_init_len,
        "pmics": pmics,
        "panel_compatibles": panel_compatibles,
    }
