"""Windows/cross-platform removable drive & R36S partition detector."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

import psutil

from r36studio.models import DriveInfo
from r36studio.services.profile_manager import ProfileManager

DRIVE_REMOVABLE = 2
BOOT_LABEL_HINTS = {
    "BOOT",
    "EMUELEC",
    "ROCKNIX",
    "AMBERELEC",
    "JELOS",
    "PAN4ELEC",
    "UNOFFICIALOS",
    "DARKOS",
    "ARKOS",
    "BATOCERA",
}
ROM_LABEL_HINTS = {"EASYROMS", "EE_ROMS", "EEROMS", "GAMES", "STORAGE", "ROMS"}
EXT4_ONE_CARD_BOOT_LABELS = {"ROCKNIX", "AMBERELEC", "JELOS", "PAN4ELEC", "UNOFFICIALOS"}


def _get_windows_external_bus_letters() -> set[str]:
    """Return drive letters (e.g. {'D:', 'E:'}) backed strictly by external USB/SD/MMC non-system disks.

    Safely supports USB SD card readers that Windows reports as DRIVE_FIXED without EVER exposing
    internal SATA/NVMe/RAID disks.
    """
    if sys.platform != "win32":
        return set()
    ps_cmd = (
        "$letters = @(); "
        "$disks = Get-Disk -ErrorAction SilentlyContinue | "
        "Where-Object { $_.BusType -in @('USB','SD','MMC') -and -not $_.IsSystem -and -not $_.IsBoot }; "
        "foreach ($d in $disks) { "
        "  foreach ($p in (Get-Partition -DiskNumber $d.Number -ErrorAction SilentlyContinue)) { "
        "    if ($p.DriveLetter) { $letters += (([string]$p.DriveLetter).Trim().ToUpper() + ':') } "
        "  } "
        "}; "
        "$letters -join ','"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        raw = (proc.stdout or "").strip()
        if not raw:
            return set()
        return {tok.strip().upper() for tok in raw.split(",") if len(tok.strip()) == 2 and tok.strip().endswith(":")}
    except Exception:
        return set()


def _get_windows_volume_info(mountpoint: str) -> tuple[str, str, str]:
    """Return (volume_label, volume_serial_hex, fs_name) via Win32 GetVolumeInformationW."""
    if sys.platform != "win32":
        return "", "", ""
    try:
        root = mountpoint
        if len(root) == 2 and root[1] == ":":
            root = f"{root}\\"
        vol_buf = ctypes.create_unicode_buffer(1024)
        fs_buf = ctypes.create_unicode_buffer(1024)
        serial_num = ctypes.wintypes.DWORD(0)
        res = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(root),
            vol_buf,
            ctypes.sizeof(vol_buf),
            ctypes.byref(serial_num),
            None,
            None,
            fs_buf,
            ctypes.sizeof(fs_buf),
        )
        if not res:
            return "", "", ""
        serial_hex = f"{int(serial_num.value) & 0xFFFFFFFF:08X}"
        return vol_buf.value.strip(), serial_hex, fs_buf.value.strip()
    except Exception:
        return "", "", ""


def _get_windows_volume_label(mountpoint: str) -> str:
    label, _serial, _fs = _get_windows_volume_info(mountpoint)
    return label


def get_volume_identity(path_str: str) -> dict[str, Any]:
    """Return lightweight media identity for a drive or path (serial + total_bytes + label).

    Used by /api/drives/watch and write-endpoint guards (HTTP 409 Conflict) to detect
    silent SD card swaps even when Windows assigns the same drive letter.
    """
    raw = (path_str or "").strip()
    if not raw:
        return {
            "exists": False,
            "identity_valid": False,
            "mount": "",
            "volume_serial": "",
            "label": "",
            "fstype": "",
            "total_bytes": 0,
            "media_token": "",
        }
    p = Path(raw)
    if not p.exists():
        return {
            "exists": False,
            "identity_valid": False,
            "mount": "",
            "volume_serial": "",
            "label": "",
            "fstype": "",
            "total_bytes": 0,
            "media_token": "",
        }
    drive = p.drive
    mount = f"{drive.upper()}\\" if drive else str(p.anchor or p.resolve())
    label, serial_hex, fstype = _get_windows_volume_info(mount)
    total_bytes = 0
    try:
        total_bytes = int(shutil.disk_usage(mount if drive else p).total)
    except OSError:
        total_bytes = 0
    norm_label = label.upper().replace(":", "_")
    identity_valid = bool(total_bytes > 0 and (serial_hex or sys.platform != "win32"))
    token = f"{serial_hex}:{total_bytes}:{norm_label}" if identity_valid else ""
    return {
        "exists": True,
        "identity_valid": identity_valid,
        "mount": mount,
        "volume_serial": serial_hex,
        "label": label,
        "fstype": fstype,
        "total_bytes": total_bytes,
        "media_token": token,
    }


def compute_boot_dir_digest(boot_path: str) -> str:
    """Fast non-recursive digest of key BOOT files (*.dtb, boot.ini, extlinux.conf) for swap detection."""
    p = Path(boot_path)
    if not p.is_dir():
        return ""
    sig_parts: list[str] = []
    try:
        for entry in sorted(os.scandir(p), key=lambda e: e.name.lower()):
            low = entry.name.lower()
            if entry.is_file(follow_symlinks=False) and (
                low.endswith(".dtb") or low in {"boot.ini", "config.ini", "kernel", "system"}
            ):
                try:
                    st = entry.stat(follow_symlinks=False)
                    sig_parts.append(f"{low}:{st.st_size}:{st.st_mtime_ns}")
                except OSError:
                    pass
        ext_cfg = p / "extlinux" / "extlinux.conf"
        if ext_cfg.is_file():
            try:
                st = ext_cfg.stat()
                sig_parts.append(f"extlinux.conf:{st.st_size}:{st.st_mtime_ns}")
            except OSError:
                pass
    except OSError:
        return ""
    if not sig_parts:
        return ""
    return hashlib.sha256("|".join(sig_parts).encode("utf-8")).hexdigest()[:12]


def _is_windows_removable(mountpoint: str) -> bool:
    if sys.platform != "win32":
        return False
    try:
        drive_type = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(mountpoint))
        return drive_type == DRIVE_REMOVABLE
    except Exception:
        return False


def _count_dtb_files(root: Path) -> int:
    try:
        direct = list(root.glob("*.dtb"))
        if direct:
            return len(direct)
        # Some firmwares keep panel DTBs in a shallow subfolder
        nested = 0
        for child in root.iterdir():
            if child.is_dir() and child.name.lower() in {"dtb", "dtbs", "panel", "panels", "boot"}:
                nested += len(list(child.glob("*.dtb")))
        return nested
    except Exception:
        return 0


class DriveDetector:
    def __init__(self, profile_manager: ProfileManager) -> None:
        self.profile_manager = profile_manager

    def scan_drives(self, include_fixed: bool = False) -> list[DriveInfo]:
        results: list[DriveInfo] = []
        system_drive = os.environ.get("SystemDrive", "C:").upper()
        external_bus_letters = set() if include_fixed else _get_windows_external_bus_letters()

        for part in psutil.disk_partitions(all=False):
            mount = part.mountpoint
            if not mount:
                continue

            is_removable = _is_windows_removable(mount) or ("removable" in part.opts.lower())
            mount_letter = Path(mount).drive.upper()
            is_external_bus = mount_letter in external_bus_letters
            label = _get_windows_volume_label(mount)
            upper_label = label.upper()

            # Skip Windows OS drive and internal fixed drives (NVMe/SATA) unless explicitly requested
            if not include_fixed and not is_removable:
                if mount.upper().startswith(system_drive):
                    continue
                if not is_external_bus and upper_label not in BOOT_LABEL_HINTS and upper_label not in ROM_LABEL_HINTS:
                    continue

            root = Path(mount)
            if not root.exists():
                continue

            total_bytes = 0
            free_bytes = 0
            try:
                usage = psutil.disk_usage(mount)
                total_bytes = usage.total
                free_bytes = usage.free
            except Exception:
                pass

            dtb_count = _count_dtb_files(root)
            profile_id, folder_matches = self.profile_manager.infer_profile_for_rom_root(root, label)
            boot_profile_id = self.profile_manager.infer_profile_for_boot_label(label)

            role = "unknown"
            notes: list[str] = []

            has_boot_markers = (
                dtb_count > 0
                or upper_label in BOOT_LABEL_HINTS
                or (root / "boot.ini").exists()
                or (root / "extlinux" / "extlinux.conf").exists()
            )
            has_rom_markers = folder_matches >= 3 or upper_label in ROM_LABEL_HINTS

            if has_boot_markers and has_rom_markers:
                role = "combined"
                notes.append("Contém arquivos de boot e pastas de ROMs")
            elif has_boot_markers:
                role = "boot"
                notes.append(f"{dtb_count} arquivo(s) DTB detectado(s)" if dtb_count else "Rótulo/configuração de boot detectado")
            elif has_rom_markers:
                role = "roms"
                notes.append(f"{folder_matches} pasta(s) de emulador identificada(s)")
            else:
                notes.append("Unidade removível (sem marcadores do R36S detectados)")

            detected_profile: Optional[str] = None
            if role == "boot":
                detected_profile = boot_profile_id or ("emuelec_clone" if upper_label == "EMUELEC" else "arkos")
            elif role in {"roms", "combined"}:
                detected_profile = profile_id

            results.append(
                DriveInfo(
                    mountpoint=mount,
                    device=part.device,
                    label=label,
                    fstype=part.fstype,
                    is_removable=is_removable,
                    total_bytes=total_bytes,
                    free_bytes=free_bytes,
                    role=role,
                    detected_profile_id=detected_profile,
                    dtb_count=dtb_count,
                    rom_folders_matched=folder_matches,
                    notes=notes,
                )
            )

        # Flag 1-SD Linux ext4 setups (ROCKNIX/AmberELEC/Pan4ELEC) when only BOOT is visible in Windows
        has_roms_drive = any(d.role in {"roms", "combined"} for d in results)
        if not has_roms_drive:
            for d in results:
                if d.role == "boot" and (
                    d.label.upper() in EXT4_ONE_CARD_BOOT_LABELS
                    or (d.detected_profile_id in {"rocknix", "amberelec"})
                ):
                    d.notes.append(
                        "Setup 1-SD Linux (ROCKNIX/AmberELEC/Pan4ELEC): a partição STORAGE é ext4 (invisível no Windows — NÃO formate)."
                    )

        # Sort so recognized R36S partitions appear first
        role_priority = {"boot": 0, "roms": 1, "combined": 2, "unknown": 3}
        results.sort(key=lambda d: (role_priority.get(d.role, 9), d.mountpoint))
        return results

    def eject_drive(self, drive_path: str) -> dict[str, Any]:
        """Safely eject a removable SD card / USB reader on Windows without requiring Admin."""
        if sys.platform != "win32":
            raise RuntimeError("Ejeção segura de cartão SD disponível apenas no Windows.")
        raw = (drive_path or "").strip()
        letter = Path(raw).drive.rstrip("\\/").upper()
        if not letter or len(letter) != 2 or not letter[0].isalpha() or letter[1] != ":":
            raise ValueError(f"Unidade inválida para ejeção: '{drive_path}'")

        system_drive = os.environ.get("SystemDrive", "C:").upper()
        if letter == system_drive:
            raise ValueError("Não é permitido ejetar a unidade do sistema operacional.")

        mount = f"{letter}\\"
        if not Path(mount).exists():
            return {
                "ejected": True,
                "drive": letter,
                "message": f"Unidade {letter} já está desconectada.",
            }

        # Invoke native Windows Shell "Eject" verb on the removable drive
        ps_cmd = (
            "$sh = New-Object -ComObject Shell.Application; "
            f"$item = $sh.Namespace(17).ParseName('{letter}'); "
            "if (-not $item) { exit 2 }; "
            "$item.InvokeVerb('Eject'); "
            "Start-Sleep -Milliseconds 600"
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=12,
            creationflags=creationflags,
        )
        if res.returncode == 2:
            raise FileNotFoundError(f"Unidade {letter} não encontrada pelo Windows.")

        # Wait briefly for Windows to unmount the volume
        deadline = time.time() + 3.5
        while time.time() < deadline:
            if not Path(mount).exists():
                return {
                    "ejected": True,
                    "drive": letter,
                    "message": f"Cartão SD ({letter}) ejetado com segurança. Você já pode removê-lo.",
                }
            time.sleep(0.25)

        return {
            "ejected": False,
            "drive": letter,
            "message": (
                f"O Windows não pôde ejetar {letter} agora. "
                "Verifique se há alguma janela do Explorer ou arquivo aberto neste cartão."
            ),
        }
