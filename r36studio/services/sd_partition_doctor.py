"""SD Card Partition Doctor & Safe Pre-Flash Cleaner for R36S microSD cards.

Provides:
- Safe external USB/SD/MMC disk enumeration (does not rely solely on Windows 'Removable'
  flag, supporting USB card readers reported as Fixed while strictly blocking internal/system disks).
- Passive anomalous-capacity advisory (e.g. ~50 GiB cards) with guidance toward ValiDrive/H2testw.
- Strictly read-only filesystem signature inspection (boot-sector EXFAT/FAT/NTFS checked BEFORE
  ext4 superblock 0xEF53 to avoid false positives from stale formatting remnants) plus ghost
  GPT backup header detection on MBR disks.
- Cross-OS safe classification protecting legitimate Linux ext4 partitions (ArkOS root,
  ROCKNIX/AmberELEC STORAGE, EmuELEC STORAGE/ext4).
- On-demand UAC-elevated safe partition unlock (fixes MBR 0x11/0x17/0x83 or GPT Linux/Hidden
  attributes via diskpart without data loss, with resilient drive-letter assignment).
- On-demand UAC-elevated pre-flash cleanup (`diskpart clean`, never `clean all`) with full
  re-verification of BusType, IsSystem/IsBoot, drive letters, model, and exact byte size under UAC.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

if __name__ == "__main__":
    _proj_root = str(Path(__file__).resolve().parents[2])
    if _proj_root not in sys.path:
        sys.path.insert(0, _proj_root)

from r36studio.services.drive_detector import get_volume_identity

ALLOWED_BUS_TYPES = {"USB", "SD", "MMC"}
FORBIDDEN_BUS_TYPES = {"NVME", "SATA", "SAS", "RAID", "SCSI", "ATA", "FIBRE", "ISCSI"}
BOOT_HANDHELD_LABELS = {
    "BOOT",
    "EMUELEC",
    "ROCKNIX",
    "AMBERELEC",
    "JELOS",
    "PAN4ELEC",
    "UNOFFICIALOS",
    "DARKOS",
    "ARKOS",
}
ROM_HANDHELD_LABELS = {
    "EASYROMS",
    "EEROMS",
    "EE_ROMS",
}
CONSOLE_HINT_MBR_TYPES = {0x11, 0x17, 0x83}
MAX_BOOT_PART_BYTES = 4 * (1024 ** 3)  # Handheld BOOT partitions are <= 4 GiB

SIGNATURE_READ_BYTES = 69632  # 68 KiB (covers FAT/exFAT/NTFS, ext4 @1024, f2fs @1024, BTRFS @0x10040)
BTRFS_SUPER_OFFSET = 0x10000
BTRFS_MAGIC = b"_BHRfS_M"
F2FS_SUPER_MAGIC = 0xF2F52010
XFS_SUPER_MAGIC = b"XFSB"
LINUX_UNTOUCHABLE_FS = {"ext4", "btrfs", "f2fs", "xfs"}

GIB = 1024 ** 3
LARGE_DISK_WARN_BYTES = 256 * GIB

GPT_BASIC_DATA_GUID = "{ebd0a0a2-b9e5-4433-87c0-68b6b72699c7}"
GPT_LINUX_FS_GUID = "{0fc63daf-8483-4772-8e79-3d69d8477de4}"
GPT_BASIC_DATA_RAW = "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7"

MBR_WINDOWS_DATA_TYPES = {0x01, 0x04, 0x06, 0x07, 0x0B, 0x0C, 0x0E}
MBR_HIDDEN_OR_LINUX_TYPES = {0x11, 0x14, 0x16, 0x17, 0x1B, 0x1C, 0x1E, 0x83}

MBR_TYPE_NAMES = {
    0x07: "HPFS/NTFS/exFAT (0x07)",
    0x0B: "FAT32 CHS (0x0B)",
    0x0C: "FAT32 LBA (0x0C)",
    0x0E: "FAT16 LBA (0x0E)",
    0x11: "Hidden FAT12 (0x11)",
    0x14: "Hidden FAT16 (0x14)",
    0x16: "Hidden FAT16 (0x16)",
    0x17: "Hidden HPFS/NTFS/exFAT (0x17)",
    0x1B: "Hidden FAT32 (0x1B)",
    0x1C: "Hidden FAT32 LBA (0x1C)",
    0x83: "Linux (0x83)",
    0xEE: "GPT Protective (0xEE)",
}

# Expected GiB ranges for legitimate standard SD card capacities (decimal GB -> GiB)
STANDARD_SD_GIB_RANGES = [
    ("8 GB", 7.0, 7.8),
    ("16 GB", 14.0, 15.6),
    ("32 GB", 28.0, 30.8),
    ("64 GB", 57.2, 60.8),
    ("128 GB", 114.5, 121.5),
    ("256 GB", 229.0, 243.0),
    ("512 GB", 458.0, 486.0),
    ("1 TB", 916.0, 972.0),
    ("2 TB", 1832.0, 1944.0),
]

EXT4_SUPER_MAGIC = 0xEF53
VALID_FAT_SECTOR_SIZES = {512, 1024, 2048, 4096}
WINDOWS_MOUNTABLE_FS = {"exfat", "fat32", "fat", "ntfs"}


def validate_safe_external_disk(disk_info: dict[str, Any]) -> tuple[bool, str]:
    """Strict safety gate for external USB/SD/MMC disks.

    Does NOT rely on Windows 'Removable' media flag (since many USB SD card readers report
    as Fixed), but enforces BusType, non-system/non-boot status, and absence of C:.
    """
    if not disk_info:
        return False, "Informações do disco ausentes."
    if disk_info.get("is_system") or disk_info.get("is_boot"):
        return False, "Disco do sistema operacional ou de boot bloqueado por segurança."
    letters = {str(l).upper().rstrip(":\\") for l in (disk_info.get("drive_letters") or [])}
    if "C" in letters:
        return False, "Disco contendo a unidade C: bloqueado por segurança."
    bus = str(disk_info.get("bus_type") or "").strip().upper()
    if bus in FORBIDDEN_BUS_TYPES:
        return False, f"Barramento interno ({bus}) bloqueado por segurança."
    if bus not in ALLOWED_BUS_TYPES:
        return False, f"Barramento '{bus or 'desconhecido'}' não é USB/SD/MMC."
    size_bytes = int(disk_info.get("size_bytes") or 0)
    if size_bytes <= 0:
        return False, "Tamanho do disco inválido."
    return True, "OK"


def compute_disk_fingerprint(disk_info: dict[str, Any]) -> str:
    """Build a deterministic identity hash combining bus/controller IDs and on-card partition metadata.

    Because USB SD card readers often expose the reader's own UniqueId/SerialNumber (or leave them
    blank), this fingerprint also binds the card's MBR disk signature / GPT disk GUID, partition
    offsets/sizes/types, and mounted volume serials so swapping cards in the same reader is caught.
    """
    parts = disk_info.get("partitions") or []
    if isinstance(parts, dict):
        parts = [parts]
    part_rows = sorted(
        [
            (
                int(p.get("number") or 0),
                int(p.get("offset") or 0),
                int(p.get("size") or 0),
                str(p.get("mbr_type") if p.get("mbr_type") is not None else ""),
                str(p.get("gpt_type") or "").strip().lower(),
                str(p.get("volume_serial") or "").strip().upper(),
            )
            for p in parts
        ]
    )
    payload = {
        "friendly_name": str(disk_info.get("friendly_name") or "").strip(),
        "bus_type": str(disk_info.get("bus_type") or "").strip().upper(),
        "size_bytes": int(disk_info.get("size_bytes") or 0),
        "unique_id": str(disk_info.get("unique_id") or "").strip(),
        "serial_number": str(disk_info.get("serial_number") or "").strip(),
        "partition_style": str(disk_info.get("partition_style") or "").strip().upper(),
        "disk_signature": str(disk_info.get("disk_signature") or "").strip(),
        "disk_guid": str(disk_info.get("disk_guid") or "").strip().lower(),
        "partitions": part_rows,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def evaluate_disk_destructive_risk(disk_info: dict[str, Any]) -> dict[str, Any]:
    """Classify whether a USB/SD/MMC disk carries elevated risk of being a personal HDD/SSD/flash drive.

    Because Windows often reports USB enclosures and card readers as MediaType='Unspecified',
    this combines multiple signals (size > 256 GiB, MediaType=HDD, NTFS partition, or non-empty
    disk lacking any handheld/Linux partition markers) and enforces confirmation in the backend.
    """
    reasons: list[str] = []
    size_bytes = int(disk_info.get("size_bytes") or 0)
    media_type = str(disk_info.get("media_type") or "").strip().upper()
    parts = disk_info.get("partitions") or []
    if isinstance(parts, dict):
        parts = [parts]

    if size_bytes > LARGE_DISK_WARN_BYTES:
        reasons.append(f"Capacidade acima de 256 GiB ({size_bytes / GIB:.1f} GiB) — pode ser um HD/SSD externo.")

    if media_type == "HDD":
        reasons.append("Tipo de mídia reportado como disco rígido mecânico (HDD).")

    has_ntfs = False
    has_handheld_boot = False
    has_handheld_companion = False
    for p in parts:
        fs_win = str(p.get("file_system") or "").strip().upper()
        fs_eff = str(p.get("effective_fs") or "").strip().upper()
        sig_fs = str((p.get("signature") or {}).get("fs_type") or "").strip().upper()
        if "NTFS" in {fs_win, fs_eff, sig_fs}:
            has_ntfs = True

        lbl = str(p.get("effective_label") or p.get("label") or "").strip().upper()
        p_size = int(p.get("size") or 0)
        mbr_t = p.get("mbr_type")
        mbr_int = int(mbr_t) if mbr_t is not None and str(mbr_t) != "" else None
        gpt_t = str(p.get("gpt_type") or "").strip().lower()

        is_fat_like = any(x in {"FAT32", "FAT", "FAT16", "FAT12"} for x in (fs_win, fs_eff, sig_fs)) or (
            mbr_int in {0x0B, 0x0C, 0x0E}
        )
        if lbl in BOOT_HANDHELD_LABELS and (p_size <= MAX_BOOT_PART_BYTES) and (is_fat_like or lbl != "BOOT"):
            has_handheld_boot = True
        elif (
            lbl in ROM_HANDHELD_LABELS
            or (mbr_int is not None and mbr_int in CONSOLE_HINT_MBR_TYPES)
            or gpt_t == GPT_LINUX_FS_GUID
            or fs_eff in {"EXT4", "BTRFS", "F2FS", "XFS"}
            or sig_fs in {"EXT4", "BTRFS", "F2FS", "XFS"}
        ):
            has_handheld_companion = True

    if has_ntfs:
        reasons.append("Contém partição NTFS (cartões de console RK3326 não usam NTFS — provável HD/pendrive pessoal).")

    # Coherent handheld layout requires >= 2 partitions pairing a handheld BOOT (<=4 GiB) + ROMs/Linux companion.
    # Single-partition drives labeled GAMES/BOOT or lone 0x83 Linux drives NEVER bypass extra confirmation!
    is_coherent_handheld_layout = len(parts) >= 2 and has_handheld_boot and has_handheld_companion
    if len(parts) > 0 and not is_coherent_handheld_layout and not has_ntfs:
        reasons.append(
            "Layout de partições não corresponde a um cartão de console multi-partição (BOOT + Linux/EASYROMS) — "
            "pode ser um pendrive, disco Linux ou SSD externo com dados pessoais."
        )

    return {
        "requires_extra_confirmation": len(reasons) > 0,
        "risk_reasons": reasons,
    }


def check_anomalous_sd_capacity(size_bytes: int) -> Optional[dict[str, Any]]:
    """Return a passive advisory if an SD-sized disk reports an unusual capacity (e.g. 50.05 GiB).

    Explicitly clarifies that legitimate-looking capacities can still be counterfeit cards
    and recommends dedicated write-verification tools (ValiDrive / H2testw).
    """
    if size_bytes <= 0 or size_bytes > 2048 * GIB:
        return None
    gib = size_bytes / GIB
    for _label, low, high in STANDARD_SD_GIB_RANGES:
        if low <= gib <= high:
            return None
    # Disks > 256 GiB that are non-standard may be external USB HDDs/SSDs (e.g., 500GB = 465.7 GiB is covered above)
    return {
        "anomalous": True,
        "size_gib": round(gib, 2),
        "title": f"Capacidade anômala detectada ({gib:.2f} GiB)",
        "message": (
            f"Este cartão reporta {gib:.2f} GiB, valor fora das faixas padrão de cartões SD legítimos "
            "(ex.: 32 GB ≈ 29 GiB, 64 GB ≈ 59 GiB, 128 GB ≈ 119 GiB). Isso é comum em cartões genéricos "
            "de fábrica ou memórias degradadas."
        ),
        "disclaimer": (
            "Aviso: esta checagem é apenas passiva e não detecta cartões falsificados que mentem "
            "a capacidade no firmware (ex.: reportando 59,5 GiB). Para teste real de integridade, "
            "use ValiDrive ou H2testw."
        ),
    }


def detect_filesystem_signature(head_bytes: bytes) -> dict[str, Any]:
    """Identify the real filesystem inside a partition from its first 2048 bytes.

    CRITICAL PRIORITY: Always checks boot-sector filesystems (EXFAT / NTFS / FAT32 / FAT)
    at offset 0..511 BEFORE checking ext2/3/4 superblock magic (0xEF53 at +1024+0x38),
    preventing false positives from stale ext4 remnants left after reformatting to exFAT/FAT32.
    """
    if not head_bytes or len(head_bytes) < 512:
        return {"fs_type": "raw_or_unknown", "label": "", "details": "Cabeçalho insuficiente (< 512 bytes)."}

    boot_sector = head_bytes[:512]
    has_boot_sig = boot_sector[510:512] == b"\x55\xaa"

    # 1. EXFAT boot sector
    if has_boot_sig and boot_sector[3:11] == b"EXFAT   ":
        return {"fs_type": "exfat", "label": "", "details": "Assinatura real EXFAT válida no setor de boot."}

    # 2. NTFS boot sector
    if has_boot_sig and boot_sector[3:11] == b"NTFS    ":
        return {"fs_type": "ntfs", "label": "", "details": "Assinatura real NTFS válida no setor de boot."}

    # 3. FAT32 / FAT16 / FAT12 boot sector
    if has_boot_sig:
        bytes_per_sector = struct.unpack_from("<H", boot_sector, 11)[0]
        if bytes_per_sector in VALID_FAT_SECTOR_SIZES:
            if boot_sector[82:87] == b"FAT32":
                raw_lbl = boot_sector[71:82].decode("ascii", errors="ignore").strip()
                label = "" if raw_lbl.upper() == "NO NAME" else raw_lbl
                return {"fs_type": "fat32", "label": label, "details": "Assinatura real FAT32 válida no setor de boot."}
            if boot_sector[54:57] == b"FAT":
                raw_lbl = boot_sector[43:54].decode("ascii", errors="ignore").strip()
                label = "" if raw_lbl.upper() == "NO NAME" else raw_lbl
                return {"fs_type": "fat", "label": label, "details": "Assinatura real FAT válida no setor de boot."}

    # 4. Linux ext2/3/4 superblock (ONLY after ruling out valid Windows boot sectors)
    if len(head_bytes) >= 2048:
        sb = head_bytes[1024:2048]
        magic = struct.unpack_from("<H", sb, 0x38)[0]
        inodes_count = struct.unpack_from("<I", sb, 0x00)[0]
        blocks_count = struct.unpack_from("<I", sb, 0x04)[0]
        log_block_size = struct.unpack_from("<I", sb, 0x18)[0]
        if magic == EXT4_SUPER_MAGIC and inodes_count > 0 and blocks_count > 0 and log_block_size <= 6:
            vol_name = sb[0x78:0x88].split(b"\x00", 1)[0].decode("utf-8", errors="ignore").strip()
            return {
                "fs_type": "ext4",
                "label": vol_name,
                "details": "Superblock Linux ext2/3/4 válido (0xEF53).",
            }

        # 5. Linux F2FS superblock at offset 1024 (magic 0xF2F52010)
        f2fs_magic = struct.unpack_from("<I", sb, 0x00)[0]
        if f2fs_magic == F2FS_SUPER_MAGIC:
            return {
                "fs_type": "f2fs",
                "label": "",
                "details": "Superblock Linux F2FS válido (0xF2F52010).",
            }

    # 6. Linux BTRFS superblock at offset 0x10000 (magic "_BHRfS_M" at 0x10040)
    if len(head_bytes) >= BTRFS_SUPER_OFFSET + 0x12B + 256:
        bsb = head_bytes[BTRFS_SUPER_OFFSET : BTRFS_SUPER_OFFSET + 0x240]
        if bsb[0x40:0x48] == BTRFS_MAGIC:
            sectorsize = struct.unpack_from("<I", bsb, 0x90)[0]
            nodesize = struct.unpack_from("<I", bsb, 0x94)[0]
            if sectorsize > 0 and nodesize > 0:
                vol_label = bsb[0x12B : 0x12B + 256].split(b"\x00", 1)[0].decode("utf-8", errors="ignore").strip()
                return {
                    "fs_type": "btrfs",
                    "label": vol_label,
                    "details": "Superblock Linux BTRFS válido (_BHRfS_M @ 0x10040).",
                }

    # 7. Linux XFS superblock at offset 0 ("XFSB")
    if boot_sector[:4] == XFS_SUPER_MAGIC:
        blk_sz = struct.unpack_from(">I", boot_sector, 4)[0]
        if blk_sz in {512, 1024, 2048, 4096, 8192, 16384, 32768, 65536}:
            vol_label = boot_sector[108:120].split(b"\x00", 1)[0].decode("utf-8", errors="ignore").strip()
            return {
                "fs_type": "xfs",
                "label": vol_label,
                "details": "Superblock Linux XFS válido (XFSB).",
            }

    return {"fs_type": "raw_or_unknown", "label": "", "details": "Nenhum filesystem FAT/exFAT/NTFS/ext4/BTRFS/F2FS/XFS reconhecido."}


def _normalize_windows_fs(fs_name: str) -> str:
    low = (fs_name or "").strip().lower()
    if low == "exfat":
        return "exfat"
    if low == "fat32":
        return "fat32"
    if low in {"fat", "fat16", "fat12"}:
        return "fat"
    if low == "ntfs":
        return "ntfs"
    return ""


def classify_partition(
    part_info: dict[str, Any],
    partition_style: str,
    detected_sig: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Classify a single partition's Windows health and safe recovery eligibility."""
    style = (partition_style or "").strip().upper()
    part_num = int(part_info.get("number") or 0)
    drive_letter = str(part_info.get("drive_letter") or "").strip()
    win_fs = _normalize_windows_fs(str(part_info.get("file_system") or ""))
    mbr_type = part_info.get("mbr_type")
    mbr_type_int = int(mbr_type) if mbr_type is not None and str(mbr_type) != "" else None
    gpt_type = str(part_info.get("gpt_type") or "").strip().lower()
    is_hidden = bool(part_info.get("is_hidden"))
    no_default_letter = bool(part_info.get("no_default_drive_letter"))
    label = str(part_info.get("label") or "").strip()

    sig_fs = (detected_sig or {}).get("fs_type", "")
    if not label and detected_sig and detected_sig.get("label"):
        label = str(detected_sig["label"])

    effective_fs = sig_fs if sig_fs and sig_fs != "raw_or_unknown" else win_fs

    # 1. Legitimate Linux partitions (ext4, btrfs, f2fs, xfs — NEVER unlock or format)
    if effective_fs in LINUX_UNTOUCHABLE_FS:
        fs_upper = effective_fs.upper()
        status_name = "healthy_linux_ext4" if effective_fs == "ext4" else f"healthy_linux_{effective_fs}"
        return {
            "status": status_name,
            "effective_fs": effective_fs,
            "effective_label": label,
            "can_unlock": False,
            "severity": "info",
            "badge": f"Linux {effective_fs if effective_fs == 'ext4' else fs_upper} (Intocável)",
            "explanation": (
                f"Partição Linux {fs_upper} saudável (sistema ArkOS/dArkOS ou STORAGE do ROCKNIX/AmberELEC/EmuELEC). "
                f"O Windows não lê {fs_upper} nativamente — NÃO formate nem altere esta partição."
            ),
            "recommended_action": "none",
        }

    # 2. Check for type/attribute mismatch on a Windows-compatible filesystem
    wrong_mbr_type = style == "MBR" and mbr_type_int is not None and mbr_type_int in MBR_HIDDEN_OR_LINUX_TYPES
    wrong_gpt_type = style == "GPT" and bool(gpt_type) and gpt_type != GPT_BASIC_DATA_GUID

    if effective_fs in WINDOWS_MOUNTABLE_FS:
        if wrong_mbr_type or wrong_gpt_type or is_hidden or no_default_letter:
            if style == "MBR" and mbr_type_int == 0x11:
                reason = (
                    "Partição marcada como Hidden FAT12 (0x11) — bug conhecido do firstboot do dArkOS em discos MBR — "
                    f"mas contém um volume {effective_fs.upper()} válido."
                )
            elif wrong_mbr_type:
                tname = MBR_TYPE_NAMES.get(mbr_type_int or 0, f"0x{(mbr_type_int or 0):02X}")
                reason = f"Partição marcada como {tname}, bloqueando o Windows mesmo contendo {effective_fs.upper()} válido."
            elif wrong_gpt_type:
                reason = (
                    f"Partição GPT com Type GUID não-Windows ({gpt_type}), impedindo montagem mesmo contendo "
                    f"{effective_fs.upper()} válido."
                )
            else:
                reason = f"Volume {effective_fs.upper()} válido está com atributo Oculto/Sem Letra Padrão no Windows."
            return {
                "status": "fixable_hidden_or_wrong_type",
                "effective_fs": effective_fs,
                "effective_label": label,
                "can_unlock": True,
                "severity": "warning",
                "badge": "Bloqueada no Windows (Destravável)",
                "explanation": reason + " Pode ser destravada sem apagar dados.",
                "recommended_action": "unlock_type_and_letter",
            }

        if not drive_letter:
            return {
                "status": "fixable_missing_letter",
                "effective_fs": effective_fs,
                "effective_label": label,
                "can_unlock": True,
                "severity": "warning",
                "badge": "Sem Letra no Windows",
                "explanation": (
                    f"Partição {effective_fs.upper()} saudável, mas o Windows não atribuiu uma letra de unidade. "
                    "Pode ser montada em 1 clique sem perda de dados."
                ),
                "recommended_action": "assign_letter",
            }

        return {
            "status": "healthy_mounted",
            "effective_fs": effective_fs,
            "effective_label": label,
            "can_unlock": False,
            "severity": "ok",
            "badge": f"{effective_fs.upper()} Saudável ({drive_letter})",
            "explanation": f"Partição {effective_fs.upper()} montada normalmente em {drive_letter}.",
            "recommended_action": "none",
        }

    # 3. Deep inspection ran and found NO valid filesystem signature
    if detected_sig is not None and sig_fs == "raw_or_unknown":
        if part_num >= 3:
            return {
                "status": "corrupted_or_unformatted_roms",
                "effective_fs": "raw",
                "effective_label": label,
                "can_unlock": False,
                "severity": "danger",
                "badge": "RAW / Desalinhada",
                "explanation": (
                    "Nenhum filesystem FAT/exFAT/ext4 válido encontrado no setor inicial desta partição. "
                    "Isso ocorre quando a expansão no 1º boot (ex.: dArkOS) grava o exFAT desalinhado ou "
                    "o cartão sofreu falha. Use 'Limpar Disco (diskpart clean)' antes de regravar o sistema."
                ),
                "recommended_action": "clean_and_reflash",
            }
        return {
            "status": "unrecognized_partition",
            "effective_fs": "raw",
            "effective_label": label,
            "can_unlock": False,
            "severity": "warning",
            "badge": "Filesystem Não Reconhecido",
            "explanation": "Não foi encontrada assinatura padrão FAT/exFAT/NTFS/ext4 nesta partição.",
            "recommended_action": "none",
        }

    # 4. Pre-inspection (Windows metadata only, without UAC raw signature read yet)
    if style == "GPT" and gpt_type == GPT_LINUX_FS_GUID and not drive_letter:
        return {
            "status": "needs_deep_inspect",
            "effective_fs": "unknown",
            "effective_label": label,
            "can_unlock": False,
            "severity": "info",
            "badge": "Linux / Sem Letra (Inspecionar)",
            "explanation": (
                "Tipo GPT Linux detectado sem letra no Windows. Pode ser uma partição ext4 legítima "
                "(ArkOS/ROCKNIX/AmberELEC) ou um volume exFAT bloqueado — execute a Inspeção Profunda para confirmar."
            ),
            "recommended_action": "deep_inspect",
        }

    if wrong_mbr_type or not drive_letter:
        hint = (
            f" (MBR {MBR_TYPE_NAMES.get(mbr_type_int or 0, hex(mbr_type_int or 0))})"
            if wrong_mbr_type
            else ""
        )
        return {
            "status": "needs_deep_inspect",
            "effective_fs": "unknown",
            "effective_label": label,
            "can_unlock": False,
            "severity": "warning" if (style == "MBR" and mbr_type_int == 0x11) else "info",
            "badge": "Oculta / Sem Letra (Inspecionar)",
            "explanation": (
                f"Partição sem letra no Windows{hint}. Execute a Inspeção Profunda (somente leitura) "
                "para confirmar se há FAT32/exFAT destravável ou ext4 Linux intocável."
            ),
            "recommended_action": "deep_inspect",
        }

    return {
        "status": "unrecognized_partition",
        "effective_fs": win_fs or "unknown",
        "effective_label": label,
        "can_unlock": False,
        "severity": "info",
        "badge": "Não Classificada",
        "explanation": "Execute a Inspeção Profunda para ler a assinatura real desta partição.",
        "recommended_action": "deep_inspect",
    }


def build_diskpart_fix_type_script(
    disk_number: int,
    partition_number: int,
    partition_style: str,
    target_fs: str,
) -> str:
    """Build a safe diskpart script to fix MBR type ID or GPT Type GUID & attributes without touching data."""
    style = (partition_style or "").strip().upper()
    fs = (target_fs or "").strip().lower()
    if fs not in WINDOWS_MOUNTABLE_FS:
        raise ValueError(f"Recusado: filesystem '{fs}' não é FAT/exFAT/NTFS montável no Windows.")

    lines = [
        f"select disk {int(disk_number)}",
        f"select partition {int(partition_number)}",
    ]
    if style == "MBR":
        mbr_id = "0c" if fs in {"fat32", "fat"} else "07"
        lines.append(f"set id={mbr_id} override")
    elif style == "GPT":
        lines.append(f"set id={GPT_BASIC_DATA_RAW} override")
        lines.append("gpt attributes=0x0000000000000000")
    else:
        raise ValueError(f"Estilo de partição não suportado para correção de tipo: {partition_style}")
    lines.append("exit")
    return "\r\n".join(lines) + "\r\n"


def build_diskpart_assign_script(disk_number: int, partition_number: int) -> str:
    """Build a diskpart script to assign an available drive letter to a partition."""
    return "\r\n".join([
        f"select disk {int(disk_number)}",
        f"select partition {int(partition_number)}",
        "assign",
        "exit",
    ]) + "\r\n"


def build_diskpart_clean_script(disk_number: int) -> str:
    """Build a diskpart script to run `clean` (NOT `clean all`) clearing MBR/GPT primary & backup headers."""
    return "\r\n".join([
        f"select disk {int(disk_number)}",
        "clean",
        "exit",
    ]) + "\r\n"


def list_external_disks_detailed() -> list[dict[str, Any]]:
    """Enumerate external USB/SD/MMC disks on Windows with full partition & volume metadata."""
    if os.name != "nt":
        return []

    ps_script = r"""
$pdMap = @{}
try {
    foreach ($pd in (Get-PhysicalDisk -ErrorAction SilentlyContinue)) {
        if ($null -ne $pd.DeviceId) {
            $pdMap[[string]$pd.DeviceId] = [string]$pd.MediaType
        }
    }
} catch {}
$disks = Get-Disk | Where-Object { $_.BusType -in @('USB','SD','MMC') -and -not $_.IsSystem -and -not $_.IsBoot }
$out = @()
foreach ($d in $disks) {
    $parts = Get-Partition -DiskNumber $d.Number -ErrorAction SilentlyContinue | Sort-Object PartitionNumber
    $letters = @()
    $pinfo = @()
    foreach ($p in $parts) {
        $dl = if ($p.DriveLetter -and ([string]$p.DriveLetter).Trim() -ne '') { (([string]$p.DriveLetter).Trim() + ':') } else { '' }
        if ($dl) { $letters += $dl }
        $vol = $null
        try { $vol = $p | Get-Volume -ErrorAction SilentlyContinue } catch {}
        $pinfo += [PSCustomObject]@{
            number = [int]$p.PartitionNumber
            offset = [int64]$p.Offset
            size = [int64]$p.Size
            drive_letter = $dl
            type = [string]$p.Type
            mbr_type = if ($null -ne $p.MbrType) { [int]$p.MbrType } else { $null }
            gpt_type = if ($p.GptType) { [string]$p.GptType } else { '' }
            is_hidden = [bool]$p.IsHidden
            no_default_drive_letter = [bool]$p.NoDefaultDriveLetter
            file_system = if ($vol -and $vol.FileSystem) { [string]$vol.FileSystem } else { '' }
            label = if ($vol -and $vol.FileSystemLabel) { [string]$vol.FileSystemLabel } else { '' }
            health = if ($vol -and $vol.HealthStatus) { [string]$vol.HealthStatus } else { '' }
        }
    }
    if ($letters -contains 'C:') { continue }
    $mtype = if ($pdMap.ContainsKey([string]$d.Number) -and $pdMap[[string]$d.Number]) { $pdMap[[string]$d.Number] } else { 'Unspecified' }
    $out += [PSCustomObject]@{
        disk_number = [int]$d.Number
        device_path = "\\.\PhysicalDrive$($d.Number)"
        friendly_name = [string]$d.FriendlyName
        bus_type = [string]$d.BusType
        media_type = [string]$mtype
        unique_id = if ($d.UniqueId) { [string]$d.UniqueId } else { '' }
        serial_number = if ($d.SerialNumber) { ([string]$d.SerialNumber).Trim() } else { '' }
        disk_signature = if ($null -ne $d.Signature) { [string]$d.Signature } else { '' }
        disk_guid = if ($d.Guid) { [string]$d.Guid } else { '' }
        partition_style = [string]$d.PartitionStyle
        operational_status = [string]$d.OperationalStatus
        size_bytes = [int64]$d.Size
        is_system = [bool]$d.IsSystem
        is_boot = [bool]$d.IsBoot
        drive_letters = $letters
        partitions = $pinfo
    }
}
$out | ConvertTo-Json -Depth 5 -Compress
"""
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        raw = (proc.stdout or "").strip()
        if not raw:
            return []
        parsed = json.loads(raw)
        items = parsed if isinstance(parsed, list) else [parsed]
    except Exception:
        return []

    safe_disks: list[dict[str, Any]] = []
    for d in items:
        ok, _ = validate_safe_external_disk(d)
        if not ok:
            continue
        size_bytes = int(d.get("size_bytes") or 0)
        style = str(d.get("partition_style") or "")
        parts = d.get("partitions") or []
        if isinstance(parts, dict):
            parts = [parts]
        enriched_parts = []
        for p in parts:
            dl = str(p.get("drive_letter") or "").strip()
            vol_serial = get_volume_identity(dl).get("volume_serial", "") if dl else ""
            p_with_serial = {**p, "volume_serial": vol_serial}
            diag = classify_partition(p_with_serial, style, detected_sig=None)
            enriched_parts.append({**p_with_serial, **diag})

        d["partitions"] = enriched_parts
        d["disk_fingerprint"] = compute_disk_fingerprint(d)
        risk = evaluate_disk_destructive_risk(d)
        d["requires_extra_confirmation"] = risk["requires_extra_confirmation"]
        d["risk_reasons"] = risk["risk_reasons"]
        d["is_large_external_disk"] = size_bytes > LARGE_DISK_WARN_BYTES
        d["capacity_advisory"] = check_anomalous_sd_capacity(size_bytes)
        d["ghost_gpt_backup_detected"] = False
        d["deep_inspected"] = False
        safe_disks.append(d)

    return safe_disks


def _read_sector_aligned(stream: Any, offset: int, size: int) -> bytes:
    aligned_off = (offset // 512) * 512
    lead = offset - aligned_off
    aligned_size = ((lead + size + 511) // 512) * 512
    stream.seek(aligned_off)
    raw = stream.read(aligned_size)
    return raw[lead : lead + size]


def _inspect_disk_signatures_direct(disk_number: int) -> dict[str, Any]:
    """Read-only raw inspection of each partition's real filesystem signature (requires Admin)."""
    disks = list_external_disks_detailed()
    target = next((d for d in disks if int(d["disk_number"]) == int(disk_number)), None)
    if not target:
        raise ValueError(f"Disco externo {disk_number} não encontrado ou bloqueado pela trava de segurança.")
    ok, reason = validate_safe_external_disk(target)
    if not ok:
        raise RuntimeError(f"Trava de segurança: {reason}")

    phys_path = f"\\\\.\\PhysicalDrive{int(disk_number)}"
    style = str(target.get("partition_style") or "")
    size_bytes = int(target.get("size_bytes") or 0)

    ghost_gpt_backup = False
    enriched_parts: list[dict[str, Any]] = []

    with open(phys_path, "rb", buffering=0) as stream:
        for p in target.get("partitions") or []:
            offset = int(p.get("offset") or 0)
            part_size = int(p.get("size") or 0)
            sig: dict[str, Any] = {"fs_type": "raw_or_unknown", "label": "", "details": "Offset inválido."}
            read_len = min(SIGNATURE_READ_BYTES, max(0, size_bytes - offset), part_size if part_size > 0 else SIGNATURE_READ_BYTES)
            if offset >= 0 and read_len >= 512:
                try:
                    head = _read_sector_aligned(stream, offset, read_len)
                    sig = detect_filesystem_signature(head)
                except OSError as exc:
                    sig = {"fs_type": "raw_or_unknown", "label": "", "details": f"Erro de leitura: {exc}"}
            diag = classify_partition(p, style, detected_sig=sig)
            enriched_parts.append({**p, "signature": sig, **diag})

        # On MBR disks, check last LBA (512 bytes) for a lingering ghost GPT backup header
        if style.upper() == "MBR" and size_bytes >= 1024:
            try:
                last_lba = _read_sector_aligned(stream, size_bytes - 512, 512)
                if last_lba[:8] == b"EFI PART":
                    ghost_gpt_backup = True
            except OSError:
                pass

    target["partitions"] = enriched_parts
    target["disk_fingerprint"] = compute_disk_fingerprint(target)
    risk = evaluate_disk_destructive_risk(target)
    target["requires_extra_confirmation"] = risk["requires_extra_confirmation"]
    target["risk_reasons"] = risk["risk_reasons"]
    target["ghost_gpt_backup_detected"] = ghost_gpt_backup
    target["deep_inspected"] = True
    return target


def _run_diskpart_script(script_text: str) -> tuple[int, str, str]:
    tmp_path = Path(tempfile.gettempdir()) / f"r36studio_dp_{os.getpid()}_{int(time.time() * 1000)}.txt"
    try:
        tmp_path.write_text(script_text, encoding="ascii")
        proc = subprocess.run(
            ["diskpart", "/s", str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=45,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    finally:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass


def _refresh_windows_disk(disk_number: int) -> None:
    try:
        subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                f"Update-Disk -Number {int(disk_number)} -ErrorAction SilentlyContinue",
            ],
            capture_output=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        pass


def _get_partition_drive_letter(disk_number: int, partition_number: int) -> str:
    disks = list_external_disks_detailed()
    target = next((d for d in disks if int(d["disk_number"]) == int(disk_number)), None)
    if not target:
        return ""
    part = next((p for p in (target.get("partitions") or []) if int(p["number"]) == int(partition_number)), None)
    return str(part.get("drive_letter") or "").strip() if part else ""


def _unlock_partition_direct(
    disk_number: int,
    partition_number: int,
    expected_model: str = "",
    expected_size_bytes: int = 0,
    expected_disk_fingerprint: str = "",
    expected_part_offset: int = -1,
    expected_part_size: int = -1,
) -> dict[str, Any]:
    """Elevated worker: re-verify disk/partition identity under UAC and safely unlock without data loss."""
    inspected = _inspect_disk_signatures_direct(disk_number)

    actual_model = str(inspected.get("friendly_name") or "").strip()
    actual_size = int(inspected.get("size_bytes") or 0)
    actual_fp = str(inspected.get("disk_fingerprint") or "") or compute_disk_fingerprint(inspected)
    if expected_model.strip() and actual_model != expected_model.strip():
        raise RuntimeError(
            f"Trava de segurança (UAC): modelo do Disco {disk_number} mudou "
            f"(esperado '{expected_model}', encontrado '{actual_model}'). Operação cancelada."
        )
    if expected_size_bytes > 0 and actual_size != int(expected_size_bytes):
        raise RuntimeError(
            f"Trava de segurança (UAC): capacidade do Disco {disk_number} mudou "
            f"(esperado {expected_size_bytes} B, encontrado {actual_size} B). Operação cancelada."
        )
    if expected_disk_fingerprint.strip() and actual_fp != expected_disk_fingerprint.strip():
        raise RuntimeError(
            f"Trava de segurança (UAC): a identidade/layout do Disco {disk_number} mudou "
            "(possível troca de cartão SD no leitor). Reescaneie antes de destravar."
        )

    part = next(
        (p for p in (inspected.get("partitions") or []) if int(p["number"]) == int(partition_number)),
        None,
    )
    if not part:
        raise ValueError(f"Partição {partition_number} não encontrada no Disco {disk_number}.")

    actual_part_offset = int(part.get("offset") or 0)
    actual_part_size = int(part.get("size") or 0)
    if expected_part_offset >= 0 and actual_part_offset != int(expected_part_offset):
        raise RuntimeError(
            f"Trava de segurança (UAC): offset da Partição {partition_number} mudou "
            f"(esperado {expected_part_offset}, encontrado {actual_part_offset}). Operação cancelada."
        )
    if expected_part_size > 0 and actual_part_size != int(expected_part_size):
        raise RuntimeError(
            f"Trava de segurança (UAC): tamanho da Partição {partition_number} mudou "
            f"(esperado {expected_part_size} B, encontrado {actual_part_size} B). Operação cancelada."
        )

    effective_fs = str(part.get("effective_fs") or "").strip().lower()
    status = str(part.get("status") or "")
    if effective_fs in LINUX_UNTOUCHABLE_FS or status.startswith("healthy_linux_"):
        raise RuntimeError(
            f"Operação bloqueada: esta partição contém Linux {effective_fs.upper() or 'LINUX'} saudável "
            "(ArkOS/dArkOS/ROCKNIX/AmberELEC). Não pode ser alterada nem montada com letra no Windows."
        )
    if effective_fs not in WINDOWS_MOUNTABLE_FS or not part.get("can_unlock"):
        raise RuntimeError(
            f"Operação bloqueada (fail-closed): Partição {partition_number} não possui filesystem Windows "
            f"verificado e elegível para destravamento (status={status}, fs={effective_fs or 'desconhecido'})."
        )

    steps_done: list[str] = []
    style = str(inspected.get("partition_style") or "")

    # Step 1: Fix MBR Type ID or GPT Type GUID & attributes if needed
    if status == "fixable_hidden_or_wrong_type":
        fix_script = build_diskpart_fix_type_script(disk_number, partition_number, style, effective_fs)
        rc, out, err = _run_diskpart_script(fix_script)
        if rc != 0:
            raise RuntimeError(f"Falha ao corrigir tipo da partição via diskpart (rc={rc}): {err or out}")
        steps_done.append("Tipo/atributos da partição corrigidos sem perda de dados.")
        _refresh_windows_disk(disk_number)
        time.sleep(1.2)

    # Step 2: Resilient assign — check if Windows already auto-assigned a drive letter
    assigned_letter = _get_partition_drive_letter(disk_number, partition_number)
    if assigned_letter:
        steps_done.append(f"Windows montou automaticamente a unidade {assigned_letter}.")
    else:
        assign_script = build_diskpart_assign_script(disk_number, partition_number)
        rc, out, err = _run_diskpart_script(assign_script)
        _refresh_windows_disk(disk_number)
        time.sleep(1.0)
        assigned_letter = _get_partition_drive_letter(disk_number, partition_number)
        if assigned_letter:
            # Succeeds even if diskpart raced with Mount Manager ("already has a drive letter")
            steps_done.append(f"Letra {assigned_letter} atribuída com sucesso.")
        elif rc != 0:
            raise RuntimeError(f"Não foi possível atribuir letra via diskpart (rc={rc}): {err or out}")
        else:
            steps_done.append("Comando assign concluído; reescaneie as unidades se a letra não aparecer imediatamente.")

    refreshed = _inspect_disk_signatures_direct(disk_number)
    return {
        "ok": True,
        "disk_number": int(disk_number),
        "partition_number": int(partition_number),
        "drive_letter": assigned_letter,
        "steps": steps_done,
        "disk": refreshed,
    }


def _clean_disk_direct(
    disk_number: int,
    expected_model: str,
    expected_size_bytes: int,
    expected_disk_fingerprint: str = "",
    confirm_risky_disk: bool = False,
    confirmation_phrase: str = "",
) -> dict[str, Any]:
    """Elevated worker: re-verify all safety gates & disk risk under UAC and run `diskpart clean`."""
    disks = list_external_disks_detailed()
    target = next((d for d in disks if int(d["disk_number"]) == int(disk_number)), None)
    if not target:
        raise RuntimeError(f"Trava de segurança (UAC): Disco {disk_number} não encontrado como disco externo seguro.")

    ok, reason = validate_safe_external_disk(target)
    if not ok:
        raise RuntimeError(f"Trava de segurança (UAC): {reason}")

    actual_model = str(target.get("friendly_name") or "").strip()
    actual_size = int(target.get("size_bytes") or 0)
    actual_fp = str(target.get("disk_fingerprint") or "") or compute_disk_fingerprint(target)
    if expected_model.strip() and actual_model != expected_model.strip():
        raise RuntimeError(
            f"Trava de segurança (UAC): modelo do Disco {disk_number} mudou "
            f"(esperado '{expected_model}', encontrado '{actual_model}'). Operação cancelada."
        )
    if expected_size_bytes > 0 and actual_size != int(expected_size_bytes):
        raise RuntimeError(
            f"Trava de segurança (UAC): capacidade do Disco {disk_number} mudou "
            f"(esperado {expected_size_bytes} B, encontrado {actual_size} B). Operação cancelada."
        )
    if expected_disk_fingerprint.strip() and actual_fp != expected_disk_fingerprint.strip():
        raise RuntimeError(
            f"Trava de segurança (UAC): a identidade/layout do Disco {disk_number} mudou "
            "(possível troca de cartão no leitor). Reescaneie antes de limpar."
        )

    risk = evaluate_disk_destructive_risk(target)
    if risk["requires_extra_confirmation"]:
        expected_phrase = f"LIMPAR {int(disk_number)}"
        if not confirm_risky_disk or confirmation_phrase.strip().upper() != expected_phrase:
            joined = " ".join(risk["risk_reasons"])
            raise RuntimeError(
                f"Trava de segurança (UAC): Disco {disk_number} exige confirmação reforçada "
                f"('{expected_phrase}'). Motivos: {joined}"
            )

    clean_script = build_diskpart_clean_script(disk_number)
    rc, out, err = _run_diskpart_script(clean_script)
    if rc != 0:
        raise RuntimeError(f"Falha no diskpart clean (rc={rc}): {err or out}")

    _refresh_windows_disk(disk_number)
    time.sleep(0.8)
    return {
        "ok": True,
        "disk_number": int(disk_number),
        "friendly_name": actual_model,
        "size_bytes": actual_size,
        "message": (
            f"Disco {disk_number} ({actual_model}) limpo com sucesso via diskpart clean "
            "(MBR, GPT primário e GPT Backup Header removidos). Pronto para gravar no Rufus ou Raspberry Pi Imager."
        ),
    }


def _run_elevated_action(cli_args: list[str], timeout_sec: float = 45.0) -> dict[str, Any]:
    """Invoke this module elevated via UAC ShellExecuteW('runas') and return parsed JSON output."""
    if sys.platform != "win32":
        raise RuntimeError("Ações de disco via UAC disponíveis apenas no Windows.")

    tmp_dir = Path(tempfile.gettempdir())
    stamp = f"{os.getpid()}_{int(time.time() * 1000)}"
    out_file = tmp_dir / f"r36studio_sddoc_{stamp}.json"
    err_file = tmp_dir / f"r36studio_sddoc_{stamp}.err"

    project_root = Path(__file__).resolve().parents[2]
    full_args = [*cli_args, "--out", str(out_file), "--err", str(err_file)]

    is_admin = False
    try:
        is_admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        is_admin = False

    if is_admin:
        _dispatch_cli(full_args)
    else:
        script_path = Path(__file__).resolve()
        params = subprocess.list2cmdline([str(script_path), *full_args])
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, str(project_root), 0)
        if rc <= 32:
            raise PermissionError("Permissão de Administrador (UAC) cancelada pelo usuário.")

        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            if out_file.is_file() and out_file.stat().st_size > 0:
                break
            if err_file.is_file() and err_file.stat().st_size > 0:
                break
            time.sleep(0.2)

    try:
        if err_file.is_file() and err_file.stat().st_size > 0:
            msg = err_file.read_text(encoding="utf-8", errors="ignore").strip()
            raise RuntimeError(msg or "Falha na operação de disco.")
        if not out_file.is_file():
            raise TimeoutError("Tempo esgotado aguardando o assistente elevado de disco.")
        return json.loads(out_file.read_text(encoding="utf-8"))
    finally:
        for p in (out_file, err_file):
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass


class SdPartitionDoctorService:
    """High-level service exposed to the FastAPI backend for SD diagnostics, unlocking, and clean."""

    def list_disks(self) -> list[dict[str, Any]]:
        return list_external_disks_detailed()

    def inspect_disk(self, disk_number: int) -> dict[str, Any]:
        disks = list_external_disks_detailed()
        target = next((d for d in disks if int(d["disk_number"]) == int(disk_number)), None)
        if not target:
            raise ValueError(f"Disco externo {disk_number} não encontrado ou bloqueado pela trava de segurança.")
        return _run_elevated_action(["--mode", "inspect", "--disk", str(int(disk_number))], timeout_sec=30.0)

    def unlock_partition(
        self,
        disk_number: int,
        partition_number: int,
        expected_model: str = "",
        expected_size_bytes: int = 0,
        expected_disk_fingerprint: str = "",
        expected_part_offset: int = -1,
        expected_part_size: int = -1,
    ) -> dict[str, Any]:
        # Fail-closed: API callers MUST explicitly pass disk & partition identity (no silent auto-fill)
        if (
            not expected_model.strip()
            or int(expected_size_bytes or 0) <= 0
            or not expected_disk_fingerprint.strip()
            or int(expected_part_offset) < 0
            or int(expected_part_size or 0) <= 0
        ):
            raise ValueError(
                "Trava de segurança (fail-closed): modelo, tamanho, fingerprint do disco e offset/tamanho "
                "da partição são obrigatórios para destravar uma partição."
            )

        disks = list_external_disks_detailed()
        target = next((d for d in disks if int(d["disk_number"]) == int(disk_number)), None)
        if not target:
            raise ValueError(f"Disco externo {disk_number} não encontrado ou bloqueado pela trava de segurança.")
        ok, reason = validate_safe_external_disk(target)
        if not ok:
            raise ValueError(f"Trava de segurança: {reason}")

        actual_fp = str(target.get("disk_fingerprint") or "").strip() or compute_disk_fingerprint(target)
        if not actual_fp or actual_fp != expected_disk_fingerprint.strip():
            raise ValueError(
                f"A identidade/layout do Disco {disk_number} mudou desde a última leitura. Reescaneie antes de destravar."
            )

        part = next(
            (p for p in (target.get("partitions") or []) if int(p["number"]) == int(partition_number)),
            None,
        )
        if not part:
            raise ValueError(f"Partição {partition_number} não encontrada no Disco {disk_number}.")
        if int(part.get("offset") or -1) != int(expected_part_offset) or int(part.get("size") or 0) != int(expected_part_size):
            raise ValueError(
                f"Offset ou tamanho da Partição {partition_number} divergem da última inspeção. Reescaneie antes de destravar."
            )

        cli = [
            "--mode", "unlock",
            "--disk", str(int(disk_number)),
            "--partition", str(int(partition_number)),
            "--expected-model", expected_model.strip(),
            "--expected-size", str(int(expected_size_bytes)),
            "--expected-fingerprint", expected_disk_fingerprint.strip(),
            "--expected-part-offset", str(int(expected_part_offset)),
            "--expected-part-size", str(int(expected_part_size)),
        ]
        return _run_elevated_action(cli, timeout_sec=45.0)

    def clean_disk(
        self,
        disk_number: int,
        expected_model: str,
        expected_size_bytes: int,
        expected_disk_fingerprint: str = "",
        confirm_risky_disk: bool = False,
        confirmation_phrase: str = "",
    ) -> dict[str, Any]:
        # Fail-closed: require full explicit disk identity before running any destructive diskpart clean
        if (
            not expected_model.strip()
            or int(expected_size_bytes or 0) <= 0
            or not expected_disk_fingerprint.strip()
        ):
            raise ValueError(
                "Trava de segurança (fail-closed): modelo, tamanho exato e fingerprint do disco são obrigatórios "
                "para executar diskpart clean."
            )
        disks = list_external_disks_detailed()
        target = next((d for d in disks if int(d["disk_number"]) == int(disk_number)), None)
        if not target:
            raise ValueError(f"Disco externo {disk_number} não encontrado ou bloqueado pela trava de segurança.")
        ok, reason = validate_safe_external_disk(target)
        if not ok:
            raise ValueError(f"Trava de segurança: {reason}")
        actual_model = str(target.get("friendly_name") or "").strip()
        actual_size = int(target.get("size_bytes") or 0)
        actual_fp = str(target.get("disk_fingerprint") or "").strip() or compute_disk_fingerprint(target)
        if not actual_model or actual_model != expected_model.strip():
            raise ValueError(f"Modelo do Disco {disk_number} não confere ou está indisponível. Reescaneie.")
        if actual_size <= 0 or actual_size != int(expected_size_bytes):
            raise ValueError(f"Tamanho do Disco {disk_number} não confere. Reescaneie.")
        if not actual_fp or actual_fp != expected_disk_fingerprint.strip():
            raise ValueError(
                f"A identidade/layout do Disco {disk_number} mudou desde a última leitura. Reescaneie antes de limpar."
            )
        risk = evaluate_disk_destructive_risk(target)
        if risk["requires_extra_confirmation"]:
            expected_phrase = f"LIMPAR {int(disk_number)}"
            if not confirm_risky_disk or confirmation_phrase.strip().upper() != expected_phrase:
                joined = " ".join(risk["risk_reasons"])
                raise ValueError(
                    f"Disco {disk_number} exige confirmação reforçada ('{expected_phrase}'). {joined}"
                )
        cli = [
            "--mode", "clean",
            "--disk", str(int(disk_number)),
            "--expected-model", expected_model.strip(),
            "--expected-size", str(int(expected_size_bytes)),
            "--expected-fingerprint", expected_disk_fingerprint.strip(),
        ]
        if confirm_risky_disk:
            cli.append("--confirm-risky")
        if confirmation_phrase.strip():
            cli.extend(["--confirmation-phrase", confirmation_phrase.strip()])
        return _run_elevated_action(cli, timeout_sec=45.0)


def _dispatch_cli(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="R36Studio elevated SD Partition Doctor helper")
    parser.add_argument("--mode", choices=["inspect", "unlock", "clean"], required=True)
    parser.add_argument("--disk", type=int, required=True)
    parser.add_argument("--partition", type=int, default=0)
    parser.add_argument("--expected-model", default="")
    parser.add_argument("--expected-size", type=int, default=0)
    parser.add_argument("--expected-fingerprint", default="")
    parser.add_argument("--expected-part-offset", type=int, default=-1)
    parser.add_argument("--expected-part-size", type=int, default=-1)
    parser.add_argument("--confirm-risky", action="store_true")
    parser.add_argument("--confirmation-phrase", default="")
    parser.add_argument("--out", required=True)
    parser.add_argument("--err", default="")
    args = parser.parse_args(argv)

    try:
        if args.mode == "inspect":
            result = _inspect_disk_signatures_direct(args.disk)
        elif args.mode == "unlock":
            result = _unlock_partition_direct(
                args.disk,
                args.partition,
                expected_model=args.expected_model,
                expected_size_bytes=args.expected_size,
                expected_disk_fingerprint=args.expected_fingerprint,
                expected_part_offset=args.expected_part_offset,
                expected_part_size=args.expected_part_size,
            )
        elif args.mode == "clean":
            result = _clean_disk_direct(
                args.disk,
                args.expected_model,
                args.expected_size,
                expected_disk_fingerprint=args.expected_fingerprint,
                confirm_risky_disk=args.confirm_risky,
                confirmation_phrase=args.confirmation_phrase,
            )
        else:
            raise ValueError(f"Modo desconhecido: {args.mode}")
        Path(args.out).write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    except BaseException as exc:
        if args.err:
            Path(args.err).write_text(f"{type(exc).__name__}: {exc}", encoding="utf-8")
        if argv is None:
            sys.exit(1)
        raise


if __name__ == "__main__":
    _dispatch_cli()
