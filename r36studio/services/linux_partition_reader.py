"""Read-only Linux ext4 partition inspector for R36S microSD cards (on-demand UAC helper).

Strictly opens raw disk devices in read-only mode ('rb') to extract:
- /etc/emulationstation/es_systems.cfg (exact configured emulators, folders, and extensions)
- /etc/os-release and /usr/share/plymouth/themes/text.plymouth (exact OS build version)
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes
import hashlib
import json
import os
import re
import struct
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, Optional

if __name__ == "__main__":
    _proj_root = str(Path(__file__).resolve().parents[2])
    if _proj_root not in sys.path:
        sys.path.insert(0, _proj_root)

from r36studio.paths import get_database_dir
from r36studio.services.drive_detector import compute_boot_dir_digest, get_volume_identity

EXT4_SUPER_MAGIC = 0xEF53
EXT4_EXTENTS_FL = 0x80000
EXT4_EXTENT_HEADER_MAGIC = 0xF30A
EXT4_INCOMPAT_64BIT = 0x80
S_IFMT = 0xF000
S_IFDIR = 0x4000
S_IFREG = 0x8000
S_IFLNK = 0xA000

BTRFS_SUPER_OFFSET = 0x10000
BTRFS_MAGIC = b"_BHRfS_M"


class BtrfsSuperblockReader:
    """Strictly read-only BTRFS superblock inspector (used by dArkOS / dArkOS4Clone ROOTFS)."""

    def __init__(self, stream: BinaryIO, part_offset: int) -> None:
        self.stream = stream
        self.part_offset = part_offset

        sb = self._read_raw(BTRFS_SUPER_OFFSET, 1024)
        if len(sb) < 0x240 or sb[0x40:0x48] != BTRFS_MAGIC:
            raise ValueError("Not a valid BTRFS superblock.")

        self.sectorsize = struct.unpack_from("<I", sb, 0x90)[0]
        self.nodesize = struct.unpack_from("<I", sb, 0x94)[0]
        if self.sectorsize <= 0 or self.nodesize <= 0:
            raise ValueError("Invalid BTRFS geometry.")

        self.generation = struct.unpack_from("<Q", sb, 0x48)[0]
        self.total_bytes = struct.unpack_from("<Q", sb, 0x70)[0]
        self.bytes_used = struct.unpack_from("<Q", sb, 0x78)[0]
        self.free_bytes = max(0, self.total_bytes - self.bytes_used)
        raw_fsid = sb[0x20:0x30]
        self.uuid = (
            f"{raw_fsid[0:4].hex()}-{raw_fsid[4:6].hex()}-{raw_fsid[6:8].hex()}-"
            f"{raw_fsid[8:10].hex()}-{raw_fsid[10:16].hex()}"
        )
        self.volume_name = sb[0x12B : 0x12B + 256].split(b"\x00", 1)[0].decode("utf-8", errors="ignore").strip()

    def _read_raw(self, offset: int, size: int) -> bytes:
        abs_off = self.part_offset + offset
        aligned_off = (abs_off // 512) * 512
        lead = abs_off - aligned_off
        aligned_size = ((lead + size + 511) // 512) * 512
        self.stream.seek(aligned_off)
        raw = self.stream.read(aligned_size)
        return raw[lead : lead + size]


class Ext4ReadOnlyReader:
    """Minimal, strictly read-only ext2/ext3/ext4 reader supporting extents and indirect blocks."""

    def __init__(self, stream: BinaryIO, part_offset: int) -> None:
        self.stream = stream
        self.part_offset = part_offset

        sb = self._read_raw(1024, 1024)
        magic = struct.unpack_from("<H", sb, 0x38)[0]
        if magic != EXT4_SUPER_MAGIC:
            raise ValueError("Not a valid ext2/3/4 filesystem.")

        self.inodes_count = struct.unpack_from("<I", sb, 0x00)[0]
        self.blocks_count = struct.unpack_from("<I", sb, 0x04)[0]
        self.free_blocks_count = struct.unpack_from("<I", sb, 0x0C)[0]
        self.first_data_block = struct.unpack_from("<I", sb, 0x14)[0]
        log_block_size = struct.unpack_from("<I", sb, 0x18)[0]
        self.block_size = 1024 << log_block_size
        self.ext4_total_bytes = self.blocks_count * self.block_size
        self.ext4_free_bytes = self.free_blocks_count * self.block_size
        self.blocks_per_group = struct.unpack_from("<I", sb, 0x20)[0]
        self.inodes_per_group = struct.unpack_from("<I", sb, 0x28)[0]
        self.rev_level = struct.unpack_from("<I", sb, 0x4C)[0]
        self.write_time = struct.unpack_from("<I", sb, 0x30)[0]
        self.inode_size = struct.unpack_from("<H", sb, 0x58)[0] if self.rev_level >= 1 else 128
        self.feature_incompat = struct.unpack_from("<I", sb, 0x60)[0]
        desc_size = struct.unpack_from("<H", sb, 0xFE)[0]
        self.is_64bit = bool(self.feature_incompat & EXT4_INCOMPAT_64BIT)
        self.desc_size = desc_size if (self.is_64bit and desc_size >= 64) else 32
        self.volume_name = sb[0x78:0x88].split(b"\x00", 1)[0].decode("utf-8", errors="ignore").strip()

        # Group Descriptor Table starts right after the superblock's block
        self.gdt_offset = self.block_size if self.block_size > 1024 else 2048

    def _read_raw(self, offset: int, size: int) -> bytes:
        # Windows raw disk handles require sector-aligned (512B) seeks & reads
        abs_off = self.part_offset + offset
        aligned_off = (abs_off // 512) * 512
        lead = abs_off - aligned_off
        aligned_size = ((lead + size + 511) // 512) * 512
        self.stream.seek(aligned_off)
        raw = self.stream.read(aligned_size)
        return raw[lead : lead + size]

    def _read_block(self, block_num: int) -> bytes:
        if block_num == 0:
            return b"\x00" * self.block_size
        return self._read_raw(block_num * self.block_size, self.block_size)

    def _get_inode_table_block(self, group_idx: int) -> int:
        gd = self._read_raw(self.gdt_offset + group_idx * self.desc_size, self.desc_size)
        lo = struct.unpack_from("<I", gd, 8)[0]
        hi = struct.unpack_from("<I", gd, 40)[0] if (self.is_64bit and self.desc_size >= 64) else 0
        return lo | (hi << 32)

    def _read_inode(self, inode_num: int) -> dict[str, Any]:
        if inode_num < 1 or inode_num > self.inodes_count:
            raise FileNotFoundError(f"Invalid inode {inode_num}")
        group = (inode_num - 1) // self.inodes_per_group
        index = (inode_num - 1) % self.inodes_per_group
        table_block = self._get_inode_table_block(group)
        raw = self._read_raw(table_block * self.block_size + index * self.inode_size, self.inode_size)
        mode = struct.unpack_from("<H", raw, 0x00)[0]
        size_lo = struct.unpack_from("<I", raw, 0x04)[0]
        flags = struct.unpack_from("<I", raw, 0x20)[0]
        i_block = raw[0x28:0x64]
        size_hi = struct.unpack_from("<I", raw, 0x6C)[0] if (mode & S_IFMT) == S_IFREG else 0
        return {
            "mode": mode,
            "type": mode & S_IFMT,
            "size": size_lo | (size_hi << 32),
            "flags": flags,
            "i_block": i_block,
        }

    def _iter_extent_blocks(self, node_bytes: bytes) -> list[tuple[int, int, int]]:
        """Return list of (logical_block, phys_start, length) from an ext4 extent node."""
        magic, entries, _max, depth = struct.unpack_from("<HHHH", node_bytes, 0)
        if magic != EXT4_EXTENT_HEADER_MAGIC:
            return []
        result: list[tuple[int, int, int]] = []
        if depth == 0:
            for i in range(entries):
                off = 12 + i * 12
                ee_block, ee_len, ee_start_hi, ee_start_lo = struct.unpack_from("<IHHI", node_bytes, off)
                # Unwritten extents have high bit set on ee_len
                if ee_len > 32768:
                    ee_len -= 32768
                phys = ee_start_lo | (ee_start_hi << 32)
                result.append((ee_block, phys, ee_len))
        else:
            for i in range(entries):
                off = 12 + i * 12
                _ei_block, ei_leaf_lo, ei_leaf_hi = struct.unpack_from("<IIH", node_bytes, off)
                child_block = ei_leaf_lo | (ei_leaf_hi << 32)
                child_bytes = self._read_block(child_block)
                result.extend(self._iter_extent_blocks(child_bytes))
        return result

    def _read_inode_data(self, inode: dict[str, Any], max_bytes: int = 4 * 1024 * 1024) -> bytes:
        size = min(inode["size"], max_bytes)
        if size <= 0:
            return b""

        # Fast symlink stored inline inside i_block
        if inode["type"] == S_IFLNK and size <= 60:
            return inode["i_block"][:size]

        out = bytearray()
        if inode["flags"] & EXT4_EXTENTS_FL:
            extents = self._iter_extent_blocks(inode["i_block"])
            extents.sort(key=lambda e: e[0])
            expected_logical = 0
            for logical_blk, phys_blk, length in extents:
                if len(out) >= size:
                    break
                if logical_blk > expected_logical:
                    gap = (logical_blk - expected_logical) * self.block_size
                    out.extend(b"\x00" * min(gap, size - len(out)))
                for b_idx in range(length):
                    if len(out) >= size:
                        break
                    out.extend(self._read_block(phys_blk + b_idx))
                expected_logical = logical_blk + length
            return bytes(out[:size])

        # Classic ext2/3 direct + single/double indirect pointers
        ptrs = struct.unpack_from("<15I", inode["i_block"], 0)
        blocks: list[int] = list(ptrs[:12])
        if ptrs[12]:
            ind = self._read_block(ptrs[12])
            blocks.extend(struct.unpack(f"<{self.block_size // 4}I", ind))
        if ptrs[13] and len(blocks) * self.block_size < size:
            dind = self._read_block(ptrs[13])
            for blk in struct.unpack(f"<{self.block_size // 4}I", dind):
                if not blk:
                    break
                ind = self._read_block(blk)
                blocks.extend(struct.unpack(f"<{self.block_size // 4}I", ind))
                if len(blocks) * self.block_size >= size:
                    break

        for blk in blocks:
            if len(out) >= size:
                break
            out.extend(self._read_block(blk))
        return bytes(out[:size])

    def _list_dir_entries(self, inode_num: int) -> dict[str, int]:
        inode = self._read_inode(inode_num)
        if inode["type"] != S_IFDIR:
            return {}
        raw = self._read_inode_data(inode, max_bytes=2 * 1024 * 1024)
        entries: dict[str, int] = {}
        pos = 0
        n = len(raw)
        while pos + 8 <= n:
            child_ino, rec_len, name_len, _ft = struct.unpack_from("<IHBB", raw, pos)
            if rec_len < 8:
                break
            if child_ino != 0 and name_len > 0 and pos + 8 + name_len <= n:
                name = raw[pos + 8 : pos + 8 + name_len].decode("utf-8", errors="ignore")
                entries[name] = child_ino
            pos += rec_len
        return entries

    def read_file_bytes(self, unix_path: str, max_bytes: int = 4 * 1024 * 1024, _depth: int = 0) -> Optional[bytes]:
        if _depth > 8:
            return None
        parts = [p for p in unix_path.strip().split("/") if p and p != "."]
        cur_ino = 2  # root inode
        resolved_prefix: list[str] = []
        for idx, part in enumerate(parts):
            entries = self._list_dir_entries(cur_ino)
            if part not in entries:
                return None
            cur_ino = entries[part]
            inode = self._read_inode(cur_ino)
            if inode["type"] == S_IFLNK:
                target = self._read_inode_data(inode, max_bytes=1024).decode("utf-8", errors="ignore").strip()
                rest = parts[idx + 1 :]
                if target.startswith("/"):
                    next_path = "/".join([target.lstrip("/"), *rest])
                else:
                    next_path = "/".join([*resolved_prefix, target, *rest])
                return self.read_file_bytes("/" + next_path, max_bytes=max_bytes, _depth=_depth + 1)
            resolved_prefix.append(part)

        inode = self._read_inode(cur_ino)
        if inode["type"] != S_IFREG:
            return None
        return self._read_inode_data(inode, max_bytes=max_bytes)


def _get_physical_drive_number_windows(drive_path: str) -> int:
    """Resolve a Windows drive letter (e.g. 'E:\\') to its PhysicalDrive number."""
    letter = Path(drive_path).drive.rstrip("\\")
    if not letter or len(letter) < 2:
        raise ValueError(f"Unidade inválida: {drive_path}")

    kernel32 = ctypes.windll.kernel32
    GENERIC_READ = 0x80000000
    FILE_SHARE_READ = 0x00000001
    FILE_SHARE_WRITE = 0x00000002
    OPEN_EXISTING = 3
    IOCTL_STORAGE_GET_DEVICE_NUMBER = 0x002D1080
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    handle = kernel32.CreateFileW(
        f"\\\\.\\{letter}",
        0,  # Zero access allows querying storage device number even without Admin
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        None,
        OPEN_EXISTING,
        0,
        None,
    )
    if handle == INVALID_HANDLE_VALUE:
        handle = kernel32.CreateFileW(
            f"\\\\.\\{letter}",
            GENERIC_READ,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
    if handle == INVALID_HANDLE_VALUE:
        raise PermissionError(f"Não foi possível consultar a unidade física de {letter}.")

    try:
        out_buf = ctypes.create_string_buffer(12)
        bytes_returned = ctypes.wintypes.DWORD(0)
        ok = kernel32.DeviceIoControl(
            handle,
            IOCTL_STORAGE_GET_DEVICE_NUMBER,
            None,
            0,
            out_buf,
            12,
            ctypes.byref(bytes_returned),
            None,
        )
        if not ok:
            raise OSError(f"Falha ao obter número do disco físico para {letter}.")
        _dev_type, dev_num, _part_num = struct.unpack("<III", out_buf.raw)
        return int(dev_num)
    finally:
        kernel32.CloseHandle(handle)


def _discover_partitions(stream: BinaryIO) -> list[tuple[int, int]]:
    """Return list of (start_byte_offset, size_bytes) from MBR (primary + extended EBR) and/or GPT."""
    stream.seek(0)
    mbr = stream.read(512)
    if len(mbr) < 512:
        return []

    parts: list[tuple[int, int]] = []
    extended_bases: list[int] = []
    has_gpt_protective = False
    for i in range(4):
        off = 446 + i * 16
        ptype = mbr[off + 4]
        lba_start, lba_count = struct.unpack_from("<II", mbr, off + 8)
        if ptype == 0xEE:
            has_gpt_protective = True
        elif ptype in {0x05, 0x0F} and lba_start > 0:
            extended_bases.append(lba_start)
        elif ptype != 0 and lba_start > 0 and lba_count > 0:
            parts.append((lba_start * 512, lba_count * 512))

    # Walk extended EBR logical partition chain (guard against cyclic chains)
    for ext_base in extended_bases:
        cur_ebr_lba = ext_base
        visited: set[int] = set()
        for _ in range(32):
            if cur_ebr_lba in visited or cur_ebr_lba <= 0:
                break
            visited.add(cur_ebr_lba)
            stream.seek(cur_ebr_lba * 512)
            ebr = stream.read(512)
            if len(ebr) < 512 or ebr[510:512] != b"\x55\xaa":
                break
            p1_type = ebr[446 + 4]
            p1_rel, p1_cnt = struct.unpack_from("<II", ebr, 446 + 8)
            if p1_type != 0 and p1_rel > 0 and p1_cnt > 0:
                parts.append(((cur_ebr_lba + p1_rel) * 512, p1_cnt * 512))
            p2_type = ebr[462 + 4]
            p2_rel, _p2_cnt = struct.unpack_from("<II", ebr, 462 + 8)
            if p2_type in {0x05, 0x0F} and p2_rel > 0:
                cur_ebr_lba = ext_base + p2_rel
            else:
                break

    # Parse GPT header at LBA 1
    stream.seek(512)
    gpt = stream.read(512)
    if len(gpt) >= 92 and gpt[:8] == b"EFI PART":
        entry_lba = struct.unpack_from("<Q", gpt, 72)[0]
        num_entries = struct.unpack_from("<I", gpt, 80)[0]
        entry_size = struct.unpack_from("<I", gpt, 84)[0]
        read_len = ((num_entries * entry_size + 511) // 512) * 512
        stream.seek(entry_lba * 512)
        table = stream.read(min(read_len, 65536))
        gpt_parts: list[tuple[int, int]] = []
        for i in range(min(num_entries, len(table) // entry_size)):
            ent = table[i * entry_size : (i + 1) * entry_size]
            if ent[:16] == b"\x00" * 16:
                continue
            first_lba, last_lba = struct.unpack_from("<QQ", ent, 32)
            if first_lba > 0 and last_lba >= first_lba:
                gpt_parts.append((first_lba * 512, (last_lba - first_lba + 1) * 512))
        if gpt_parts or has_gpt_protective:
            return gpt_parts
    return parts


NON_CONSOLE_ES_NAMES = {
    "movies",
    "system",
    "options",
    "cmds",
    "retroarch",
    "retropie",
    "setup",
    "tools",
}


def parse_es_systems_cfg(xml_text: str) -> list[dict[str, Any]]:
    """Parse EmulationStation es_systems.cfg tolerating unescaped shell operators in <command>."""
    # Strip XML comments first
    cleaned = re.sub(r"<!--.*?-->", "", xml_text, flags=re.DOTALL)

    def _extract_from_fields(name: str, fullname: str, raw_path: str, raw_ext: str, platform: str) -> Optional[dict[str, Any]]:
        name = name.strip()
        fullname = (fullname or name).strip()
        raw_path = raw_path.strip().replace("\\", "/").rstrip("/")
        if not name or not raw_path:
            return None
        folder = raw_path.split("/")[-1].strip()
        if not folder:
            return None
        # Exclude OS utility menu entries (Movies, Options, RetroArch cmds)
        if name.lower() in NON_CONSOLE_ES_NAMES or folder.lower() in NON_CONSOLE_ES_NAMES:
            return None
        # Preserve nested relative folder under /roms/ (e.g. /roms/pico-8/carts -> pico-8)
        if "/roms/" in raw_path.lower():
            after_roms = raw_path.split("/roms/", 1)[-1].strip("/")
            if after_roms:
                folder = after_roms.split("/")[0]
        exts = sorted({e.lower() for e in raw_ext.split() if e.startswith(".")})
        return {
            "name": name,
            "fullname": fullname,
            "folder": folder,
            "path": raw_path,
            "extensions": exts,
            "platform": platform.strip(),
        }

    systems: list[dict[str, Any]] = []
    seen: set[str] = set()

    # 1. Try sanitized XML parser first (fixes bare '&' commonly found in ArkOS <command> tags)
    sanitized = re.sub(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)", "&amp;", cleaned)
    try:
        root = ET.fromstring(sanitized)
        for sys_el in root.findall("system"):
            item = _extract_from_fields(
                sys_el.findtext("name") or "",
                sys_el.findtext("fullname") or "",
                sys_el.findtext("path") or "",
                sys_el.findtext("extension") or "",
                sys_el.findtext("platform") or "",
            )
            if item and item["folder"].lower() not in seen:
                seen.add(item["folder"].lower())
                systems.append(item)
        if systems:
            return systems
    except ET.ParseError:
        pass

    # 2. Resilient regex fallback per <system> block (handles arbitrary shell syntax in <command>)
    for block in re.findall(r"<system\b[^>]*>(.*?)</system>", cleaned, flags=re.DOTALL | re.IGNORECASE):
        def _tag(t: str) -> str:
            m = re.search(rf"<{t}\b[^>]*>(.*?)</{t}>", block, flags=re.DOTALL | re.IGNORECASE)
            return m.group(1).strip() if m else ""

        item = _extract_from_fields(
            _tag("name"),
            _tag("fullname"),
            _tag("path"),
            _tag("extension"),
            _tag("platform"),
        )
        if item and item["folder"].lower() not in seen:
            seen.add(item["folder"].lower())
            systems.append(item)
    return systems


def inspect_linux_partition_direct(drive_path: str) -> dict[str, Any]:
    """Read Linux ext4 partition directly (requires Administrator privileges on Windows)."""
    dev_num = _get_physical_drive_number_windows(drive_path)
    phys_path = f"\\\\.\\PhysicalDrive{dev_num}"

    # Windows raw PhysicalDrive handles MUST be opened unbuffered (buffering=0) with 512B-aligned I/O
    with open(phys_path, "rb", buffering=0) as stream:
        partitions = _discover_partitions(stream)
        found_reports: list[dict[str, Any]] = []

        for start_off, size_bytes in partitions:
            # 1. Try ext2/3/4
            reader: Optional[Ext4ReadOnlyReader] = None
            try:
                reader = Ext4ReadOnlyReader(stream, start_off)
            except Exception:
                reader = None

            if reader is None:
                # 2. Try BTRFS superblock (dArkOS / dArkOS4Clone ROOTFS)
                try:
                    btrfs = BtrfsSuperblockReader(stream, start_off)
                    found_reports.append(
                        {
                            "fs_type": "btrfs",
                            "volume_name": btrfs.volume_name or "ROOTFS",
                            "partition_size_bytes": size_bytes,
                            "linux_total_bytes": btrfs.total_bytes,
                            "linux_free_bytes": btrfs.free_bytes,
                            "ext4_total_bytes": btrfs.total_bytes,
                            "ext4_free_bytes": btrfs.free_bytes,
                            "btrfs_generation": btrfs.generation,
                            "btrfs_uuid": btrfs.uuid,
                            "os_version": "dArkOS (Linux BTRFS)" if (btrfs.volume_name or "").upper() in {"", "ROOTFS", "DARKOS"} else f"Linux BTRFS ({btrfs.volume_name})",
                            "es_systems_path": "",
                            "system_count": 0,
                            "cores_count": 0,
                            "portmaster_modern": None,
                            "systems": [],
                            "notes": "Partição Linux BTRFS lida com sucesso via superbloco (somente leitura).",
                        }
                    )
                except Exception:
                    pass
                continue

            os_release = ""
            plymouth_title = ""
            es_cfg_text = ""
            es_cfg_path = ""

            raw_os = reader.read_file_bytes("/etc/os-release", max_bytes=65536)
            if raw_os:
                os_release = raw_os.decode("utf-8", errors="ignore")

            for ply_path in (
                "/usr/share/plymouth/themes/text.plymouth",
                "/etc/motd",
            ):
                raw_ply = reader.read_file_bytes(ply_path, max_bytes=32768)
                if raw_ply:
                    txt = raw_ply.decode("utf-8", errors="ignore")
                    for line in txt.splitlines():
                        if line.strip().lower().startswith("title="):
                            plymouth_title = line.split("=", 1)[1].strip()
                            break
                    if plymouth_title:
                        break

            for cfg_path in (
                "/etc/emulationstation/es_systems.cfg",
                "/usr/config/emulationstation/es_systems.cfg",
                "/home/ark/.emulationstation/es_systems.cfg",
                "/storage/.config/emulationstation/es_systems.cfg",
            ):
                raw_cfg = reader.read_file_bytes(cfg_path, max_bytes=2 * 1024 * 1024)
                if raw_cfg and b"<systemList" in raw_cfg:
                    es_cfg_text = raw_cfg.decode("utf-8", errors="ignore")
                    es_cfg_path = cfg_path
                    break

            systems = parse_es_systems_cfg(es_cfg_text) if es_cfg_text else []

            # Count installed RetroArch cores if directory exists on ext4
            cores_count = 0
            for cores_path in (
                "/home/ark/.config/retroarch/cores",
                "/home/ark/.config/retroarch32/cores",
                "/usr/lib/libretro",
            ):
                try:
                    parts_c = [p for p in cores_path.strip("/").split("/") if p]
                    ino = 2
                    for p_seg in parts_c:
                        ents = reader._list_dir_entries(ino)
                        if p_seg not in ents:
                            ino = 0
                            break
                        ino = ents[p_seg]
                    if ino:
                        core_ents = reader._list_dir_entries(ino)
                        cores_count += sum(1 for k in core_ents if k.endswith(".so"))
                except Exception:
                    pass

            pretty_name = plymouth_title
            if not pretty_name and os_release:
                for line in os_release.splitlines():
                    if line.startswith("PRETTY_NAME="):
                        pretty_name = line.split("=", 1)[1].strip().strip('"')
                        break

            # Check PortMaster control.txt version/capabilities on Linux partition
            pm_modern: Optional[bool] = None
            for pm_ctrl_path in (
                "/opt/system/Tools/PortMaster/control.txt",
                "/opt/tools/PortMaster/control.txt",
            ):
                raw_ctrl = reader.read_file_bytes(pm_ctrl_path, max_bytes=65536)
                if raw_ctrl:
                    ctrl_txt = raw_ctrl.decode("utf-8", errors="ignore")
                    pm_modern = ("pm_platform_helper" in ctrl_txt) and ("DEVICE_ARCH" in ctrl_txt)
                    break

            found_reports.append(
                {
                    "fs_type": "ext4",
                    "volume_name": reader.volume_name,
                    "partition_size_bytes": size_bytes,
                    "linux_total_bytes": reader.ext4_total_bytes,
                    "linux_free_bytes": reader.ext4_free_bytes,
                    "ext4_total_bytes": reader.ext4_total_bytes,
                    "ext4_free_bytes": reader.ext4_free_bytes,
                    "ext4_write_time": reader.write_time,
                    "os_version": pretty_name,
                    "es_systems_path": es_cfg_path,
                    "system_count": len(systems),
                    "cores_count": cores_count,
                    "portmaster_modern": pm_modern,
                    "systems": systems,
                }
            )

    if not found_reports:
        raise FileNotFoundError(
            "Nenhuma partição Linux (ext4 ou BTRFS) encontrada neste cartão SD."
        )

    # Prefer the ext4 partition that actually contains es_systems.cfg
    best = sorted(found_reports, key=lambda r: (r["system_count"], r["partition_size_bytes"]), reverse=True)[0]
    best["physical_drive"] = dev_num
    best["drive_path"] = drive_path
    best["scanned_at"] = datetime.now().strftime("%d/%m/%Y %H:%M")
    return best


def compute_linux_cache_fingerprint(drive_path: str, boot_path: str = "") -> Optional[str]:
    """Build a media-bound cache key (volume serial + capacity + label + optional BOOT digest).

    Returns None when volume identity cannot be verified (fail-closed: never serve stale cache).
    """
    vid = get_volume_identity(drive_path)
    if not vid.get("exists") or not vid.get("identity_valid") or not vid.get("media_token"):
        return None
    boot_sig = compute_boot_dir_digest(boot_path) if boot_path else ""
    composite = f"{vid['media_token']}|boot={boot_sig}"
    return hashlib.sha256(composite.encode("utf-8")).hexdigest()[:16]


def _cache_file_for_drive(drive_path: str, boot_path: str = "") -> Optional[Path]:
    fp = compute_linux_cache_fingerprint(drive_path, boot_path=boot_path)
    if not fp:
        return None
    cache_dir = get_database_dir() / "linux_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir / f"linux_{fp}.json"


def invalidate_linux_cache(drive_path: str = "", boot_path: str = "") -> int:
    """Delete cached Linux partition report(s) on eject, clean, or DTB injection."""
    cache_dir = get_database_dir() / "linux_cache"
    if not cache_dir.is_dir():
        return 0
    removed = 0
    if drive_path:
        cfile = _cache_file_for_drive(drive_path, boot_path=boot_path)
        if cfile and cfile.is_file():
            try:
                cfile.unlink()
                removed += 1
            except OSError:
                pass
        return removed
    for p in cache_dir.glob("linux_*.json"):
        try:
            p.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def load_cached_linux_report(drive_path: str, boot_path: str = "") -> Optional[dict[str, Any]]:
    if not drive_path:
        return None
    cfile = _cache_file_for_drive(drive_path, boot_path=boot_path)
    if not cfile or not cfile.is_file():
        return None
    try:
        report = json.loads(cfile.read_text(encoding="utf-8"))
        raw_sys = report.get("systems") or []
        filtered = []
        seen: set[str] = set()
        for s in raw_sys:
            nm = str(s.get("name", "")).lower()
            fl = str(s.get("folder", "")).lower()
            if nm in NON_CONSOLE_ES_NAMES or fl in NON_CONSOLE_ES_NAMES:
                continue
            rp = str(s.get("path", "")).replace("\\", "/")
            if "/roms/" in rp.lower():
                after_roms = rp.split("/roms/", 1)[-1].strip("/")
                if after_roms:
                    s = dict(s, folder=after_roms.split("/")[0])
                    fl = s["folder"].lower()
            if fl and fl not in seen:
                seen.add(fl)
                filtered.append(s)
        report["systems"] = filtered
        report["system_count"] = len(filtered)
        return report
    except Exception:
        return None


def inspect_linux_partition_with_uac(drive_path: str) -> dict[str, Any]:
    """Run read-only ext4 inspection, elevating once via Windows UAC if not already Admin."""
    if sys.platform != "win32":
        raise RuntimeError("Leitura direta de partição ext4 com UAC disponível apenas no Windows.")

    # Normalize to bare drive letter like "E:" (NEVER trailing backslash before closing quote on Windows!)
    clean_drive = Path(drive_path).drive.rstrip("\\/") or drive_path.strip().rstrip("\\/")
    if not clean_drive:
        raise ValueError(f"Unidade inválida: {drive_path}")

    is_admin = False
    try:
        is_admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        is_admin = False

    if is_admin:
        report = inspect_linux_partition_direct(clean_drive)
        cfile = _cache_file_for_drive(clean_drive)
        if cfile:
            cfile.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        return report

    # Spawn a short-lived elevated read-only helper writing result to a temp JSON file
    tmp_dir = Path(tempfile.gettempdir())
    out_file = tmp_dir / f"r36studio_ext4_{os.getpid()}_{int(time.time() * 1000)}.json"
    err_file = tmp_dir / f"r36studio_ext4_{os.getpid()}_{int(time.time() * 1000)}.err"

    # Build safe arguments for both python.exe and frozen PyInstaller .exe
    project_root = Path(__file__).resolve().parents[2]
    if getattr(sys, "frozen", False):
        exe = sys.executable
        params = f'--read-linux-ext4 "{clean_drive}" --out "{out_file}" --err "{err_file}"'
    else:
        exe = sys.executable
        script_path = Path(__file__).resolve()
        params = (
            f'"{script_path}" '
            f'--drive "{clean_drive}" --out "{out_file}" --err "{err_file}"'
        )

    rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, str(project_root), 0)
    if rc <= 32:
        raise PermissionError("Permissão de administrador cancelada pelo usuário.")

    # Wait up to 20s for the elevated read-only helper to finish
    deadline = time.time() + 20.0
    while time.time() < deadline:
        if out_file.is_file() and out_file.stat().st_size > 0:
            break
        if err_file.is_file() and err_file.stat().st_size > 0:
            break
        time.sleep(0.2)

    try:
        if err_file.is_file() and err_file.stat().st_size > 0:
            msg = err_file.read_text(encoding="utf-8", errors="ignore").strip()
            raise RuntimeError(msg or "Falha ao ler partição Linux ext4.")
        if not out_file.is_file():
            raise TimeoutError("Tempo esgotado aguardando a leitura da partição Linux.")
        report = json.loads(out_file.read_text(encoding="utf-8"))
        cfile = _cache_file_for_drive(clean_drive)
        if cfile:
            cfile.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        return report
    finally:
        for p in (out_file, err_file):
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass


def _cli_main() -> None:
    # Ensure project root is importable when launched directly by script path under UAC
    proj_root = str(Path(__file__).resolve().parents[2])
    if proj_root not in sys.path:
        sys.path.insert(0, proj_root)

    parser = argparse.ArgumentParser(description="R36Studio read-only ext4 inspector helper")
    parser.add_argument("--drive", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--err", default="")
    args = parser.parse_args()
    try:
        report = inspect_linux_partition_direct(args.drive)
        Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    except BaseException as exc:
        if args.err:
            Path(args.err).write_text(f"{type(exc).__name__}: {exc}", encoding="utf-8")
        sys.exit(1)


if __name__ == "__main__":
    _cli_main()
