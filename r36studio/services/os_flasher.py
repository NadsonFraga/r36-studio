"""Native Windows OS Image Flasher and System Snapshot service for R36S microSD cards.

Provides:
- Removable-only physical disk enumeration (strictly excludes system/boot/C:/NVMe/SATA drives).
- Streaming OS image download from GitHub Releases into portable backups/os_images/.
- System Snapshot (MBR + BOOT + Linux ext4 -> .img.gz, excluding the large ROMs partition).
- Native raw disk flashing (.img, .img.gz, .img.xz, .zip) via Win32 DeviceIoControl
  (FSCTL_LOCK_VOLUME + FSCTL_DISMOUNT_VOLUME + sector-aligned writes to \\\\.\\PhysicalDriveN)
  using an on-demand UAC-elevated helper process with JSON progress reporting.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes
import gzip
import json
import lzma
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, Iterator, Optional

import httpx

if __name__ == "__main__":
    _proj_root = str(Path(__file__).resolve().parents[2])
    if _proj_root not in sys.path:
        sys.path.insert(0, _proj_root)

from r36studio.paths import get_backups_dir

CHUNK_SIZE = 1 * 1024 * 1024  # 1 MiB sector-aligned chunks (safe for all USB SD readers)
SECTOR_SIZE = 512

# Win32 IOCTL constants
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
FILE_FLAG_WRITE_THROUGH = 0x80000000

FSCTL_LOCK_VOLUME = 0x00090018
FSCTL_UNLOCK_VOLUME = 0x0009001C
FSCTL_DISMOUNT_VOLUME = 0x00090020
IOCTL_DISK_UPDATE_PROPERTIES = 0x00070140

REMOVABLE_BUS_TYPES = {"USB", "SD", "MMC"}
FORBIDDEN_BUS_TYPES = {"NVMe", "SATA", "SAS", "RAID", "SCSI", "ATA", "FIBRE", "ISCSI"}


def is_disk_safe_removable(disk_info: dict[str, Any]) -> bool:
    """Strict safety gate: only allow external USB/SD/MMC non-system disks without C:."""
    if not disk_info:
        return False
    if disk_info.get("is_system") or disk_info.get("is_boot"):
        return False
    letters = {str(l).upper().rstrip(":\\") for l in (disk_info.get("drive_letters") or [])}
    if "C" in letters:
        return False
    bus = str(disk_info.get("bus_type") or "").upper()
    if bus in FORBIDDEN_BUS_TYPES:
        return False
    if bus not in REMOVABLE_BUS_TYPES:
        return False
    size_bytes = int(disk_info.get("size_bytes") or 0)
    if size_bytes <= 0:
        return False
    return True


def list_removable_disks() -> list[dict[str, Any]]:
    """Enumerate removable USB/SD/MMC physical disks on Windows via PowerShell CIM."""
    if os.name != "nt":
        return []
    ps_script = r"""
$disks = Get-Disk | Where-Object { $_.BusType -in @('USB','SD','MMC') -and -not $_.IsSystem -and -not $_.IsBoot }
$out = @()
foreach ($d in $disks) {
    $parts = Get-Partition -DiskNumber $d.Number -ErrorAction SilentlyContinue
    $letters = @()
    $pinfo = @()
    foreach ($p in $parts) {
        if ($p.DriveLetter) { $letters += ($p.DriveLetter + ':') }
        $pinfo += [PSCustomObject]@{
            number = [int]$p.PartitionNumber
            offset = [int64]$p.Offset
            size = [int64]$p.Size
            drive_letter = if ($p.DriveLetter) { $p.DriveLetter + ':' } else { '' }
            type = [string]$p.Type
        }
    }
    if ($letters -contains 'C:') { continue }
    $out += [PSCustomObject]@{
        disk_number = [int]$d.Number
        device_path = "\\.\PhysicalDrive$($d.Number)"
        friendly_name = [string]$d.FriendlyName
        bus_type = [string]$d.BusType
        size_bytes = [int64]$d.Size
        is_system = [bool]$d.IsSystem
        is_boot = [bool]$d.IsBoot
        drive_letters = $letters
        partitions = $pinfo
    }
}
$out | ConvertTo-Json -Depth 4 -Compress
"""
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=12,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        raw = (proc.stdout or "").strip()
        if not raw:
            return []
        parsed = json.loads(raw)
        items = parsed if isinstance(parsed, list) else [parsed]
        return [d for d in items if is_disk_safe_removable(d)]
    except Exception:
        return []


def compute_snapshot_byte_limit(partitions: list[dict[str, Any]], max_fallback_bytes: int = 10 * 1024**3) -> int:
    """Calculate the byte offset up to the end of the OS partitions (BOOT + Linux ext4),
    stopping right before the large data/ROMs partition (typically partition 3+).
    """
    if not partitions:
        return max_fallback_bytes
    ordered = sorted(partitions, key=lambda p: int(p.get("offset") or 0))
    # Heuristic: OS partitions are the first 1-2 partitions (BOOT FAT32 + Linux ext4 rootfs).
    # Partition 3+ with > 10 GiB or exFAT/FAT32 after Linux is EASYROMS/EE_ROMS.
    if len(ordered) <= 2:
        last = ordered[-1]
        return int(last["offset"]) + int(last["size"])
    # Include all partitions before the last/largest ROMs partition (typically partition #3)
    os_end = 0
    for idx, p in enumerate(ordered):
        offset = int(p.get("offset") or 0)
        size = int(p.get("size") or 0)
        # Stop before partition 3+ (index >= 2) if it's large or has a drive letter (EASYROMS)
        if idx >= 2:
            break
        os_end = max(os_end, offset + size)
    return os_end if os_end > 0 else max_fallback_bytes


def iter_decompressed_image_chunks(
    image_path: Path,
    chunk_size: int = CHUNK_SIZE,
    progress_state: Optional[dict[str, int]] = None,
) -> tuple[Iterator[bytes], Optional[int], str]:
    """Open .img, .img.gz, .img.xz, or .zip and return (chunk_iterator, estimated_uncompressed_bytes, format_label)."""
    low = image_path.name.lower()

    if low.endswith(".xz"):
        compressed_size = image_path.stat().st_size
        if progress_state is not None:
            progress_state["src_total"] = compressed_size
            progress_state["src_read"] = 0

        def _xz_gen() -> Iterator[bytes]:
            with image_path.open("rb") as raw_f:
                with lzma.open(raw_f, "rb") as f:
                    while True:
                        buf = f.read(chunk_size)
                        if not buf:
                            break
                        if progress_state is not None:
                            progress_state["src_read"] = raw_f.tell()
                        yield buf
        return _xz_gen(), None, "xz"

    if low.endswith(".gz"):
        compressed_size = image_path.stat().st_size
        if progress_state is not None:
            progress_state["src_total"] = compressed_size
            progress_state["src_read"] = 0

        def _gz_gen() -> Iterator[bytes]:
            with image_path.open("rb") as raw_f:
                with gzip.open(raw_f, "rb") as f:
                    while True:
                        buf = f.read(chunk_size)
                        if not buf:
                            break
                        if progress_state is not None:
                            progress_state["src_read"] = raw_f.tell()
                        yield buf
        return _gz_gen(), None, "gz"

    if low.endswith(".zip"):
        zf_probe = zipfile.ZipFile(image_path, "r")
        img_members = [
            m for m in zf_probe.infolist()
            if not m.is_dir() and m.filename.lower().endswith(".img")
        ]
        if not img_members:
            zf_probe.close()
            raise ValueError("Nenhum arquivo .img encontrado dentro do ZIP selecionado.")
        target_member = max(img_members, key=lambda m: m.file_size)
        member_name = target_member.filename
        total_uncompressed = target_member.file_size
        zf_probe.close()

        def _zip_gen() -> Iterator[bytes]:
            with zipfile.ZipFile(image_path, "r") as zf:
                with zf.open(member_name, "r") as f:
                    while True:
                        buf = f.read(chunk_size)
                        if not buf:
                            break
                        yield buf
        return _zip_gen(), total_uncompressed, "zip"

    if low.endswith(".img"):
        total_size = image_path.stat().st_size

        def _raw_gen() -> Iterator[bytes]:
            with image_path.open("rb") as f:
                while True:
                    buf = f.read(chunk_size)
                    if not buf:
                        break
                    yield buf
        return _raw_gen(), total_size, "img"

    raise ValueError("Formato de imagem não suportado. Use .img, .img.gz, .img.xz ou .zip (contendo .img).")


def write_stream_sector_aligned(
    chunks: Iterator[bytes],
    out_stream: BinaryIO,
    on_progress: Optional[Any] = None,
) -> int:
    """Write arbitrary byte chunks to a raw disk stream with 512-byte sector alignment."""
    total_written = 0
    carry = b""
    for chunk in chunks:
        if not chunk:
            continue
        data = carry + chunk
        aligned_len = (len(data) // SECTOR_SIZE) * SECTOR_SIZE
        if aligned_len > 0:
            out_stream.write(data[:aligned_len])
            total_written += aligned_len
            if on_progress:
                on_progress(total_written)
        carry = data[aligned_len:]
    if carry:
        pad = SECTOR_SIZE - len(carry)
        out_stream.write(carry + (b"\x00" * pad))
        total_written += len(carry) + pad
        if on_progress:
            on_progress(total_written)
    out_stream.flush()
    return total_written


def _write_status_file(status_path: Path, payload: dict[str, Any], critical: bool = False) -> None:
    """Write status JSON safely on Windows despite concurrent polling reads."""
    payload = {**payload, "ts": time.time()}
    raw = json.dumps(payload, ensure_ascii=False)
    tmp = status_path.with_suffix(".tmp")
    attempts = 12 if critical else 4
    for i in range(attempts):
        try:
            tmp.write_text(raw, encoding="utf-8")
            os.replace(tmp, status_path)
            return
        except OSError:
            time.sleep(0.03 * (i + 1))
    # Fallback direct write for critical final states (completed/failed)
    if critical:
        try:
            status_path.write_text(raw, encoding="utf-8")
        except OSError:
            pass


class Win32RawDiskStream:
    """Native 64-bit Win32 CreateFileW + SetFilePointerEx + ReadFile/WriteFile stream for \\\\.\\PhysicalDriveN.

    Declares explicit 64-bit ctypes argtypes/restype to prevent handle truncation or access violations.
    """

    def __init__(self, device_path: str, writable: bool = False) -> None:
        self.device_path = device_path
        self.writable = writable
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.argtypes = [
            ctypes.wintypes.LPCWSTR,
            ctypes.wintypes.DWORD,
            ctypes.wintypes.DWORD,
            ctypes.c_void_p,
            ctypes.wintypes.DWORD,
            ctypes.wintypes.DWORD,
            ctypes.wintypes.HANDLE,
        ]
        k32.CreateFileW.restype = ctypes.wintypes.HANDLE
        k32.ReadFile.argtypes = [
            ctypes.wintypes.HANDLE,
            ctypes.c_void_p,
            ctypes.wintypes.DWORD,
            ctypes.POINTER(ctypes.wintypes.DWORD),
            ctypes.c_void_p,
        ]
        k32.ReadFile.restype = ctypes.wintypes.BOOL
        k32.WriteFile.argtypes = [
            ctypes.wintypes.HANDLE,
            ctypes.c_void_p,
            ctypes.wintypes.DWORD,
            ctypes.POINTER(ctypes.wintypes.DWORD),
            ctypes.c_void_p,
        ]
        k32.WriteFile.restype = ctypes.wintypes.BOOL
        k32.SetFilePointerEx.argtypes = [
            ctypes.wintypes.HANDLE,
            ctypes.c_longlong,
            ctypes.POINTER(ctypes.c_longlong),
            ctypes.wintypes.DWORD,
        ]
        k32.SetFilePointerEx.restype = ctypes.wintypes.BOOL
        k32.FlushFileBuffers.argtypes = [ctypes.wintypes.HANDLE]
        k32.FlushFileBuffers.restype = ctypes.wintypes.BOOL
        k32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
        k32.CloseHandle.restype = ctypes.wintypes.BOOL
        self._kernel32 = k32
        self._pos = 0
        self._buf_size = CHUNK_SIZE
        self._buf = ctypes.create_string_buffer(self._buf_size)
        self._open_handle()

    def _open_handle(self) -> None:
        access = (GENERIC_READ | GENERIC_WRITE) if self.writable else GENERIC_READ
        flags = FILE_FLAG_WRITE_THROUGH if self.writable else 0
        self._handle = self._kernel32.CreateFileW(
            self.device_path,
            access,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            flags,
            None,
        )
        if not self._handle or self._handle == INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            raise OSError(f"Falha ao abrir {self.device_path} (Win32 error {err}).")

    def seek(self, offset: int) -> None:
        new_pos = ctypes.c_longlong(0)
        ok = self._kernel32.SetFilePointerEx(self._handle, offset, ctypes.byref(new_pos), 0)
        if not ok:
            err = ctypes.get_last_error()
            raise OSError(f"Falha em SetFilePointerEx({offset}) (Win32 error {err}).")
        self._pos = int(new_pos.value)

    def read(self, size: int) -> bytes:
        if size > self._buf_size:
            self._buf_size = size
            self._buf = ctypes.create_string_buffer(self._buf_size)
        for attempt in range(3):
            read_len = ctypes.wintypes.DWORD(0)
            ok = self._kernel32.ReadFile(self._handle, self._buf, size, ctypes.byref(read_len), None)
            if ok:
                self._pos += read_len.value
                return self._buf.raw[: read_len.value]
            err = ctypes.get_last_error()
            if attempt < 2:
                time.sleep(0.5)
                try:
                    self.close()
                    self._open_handle()
                    self.seek(self._pos)
                except OSError:
                    pass
                continue
            raise OSError(f"Erro de leitura em {self.device_path} no offset {self._pos} (Win32 error {err}).")
        return b""

    def write(self, data: bytes) -> int:
        written = ctypes.wintypes.DWORD(0)
        ok = self._kernel32.WriteFile(self._handle, data, len(data), ctypes.byref(written), None)
        if not ok:
            err = ctypes.get_last_error()
            raise OSError(f"Erro de escrita em {self.device_path} no offset {self._pos} (Win32 error {err}).")
        self._pos += int(written.value)
        return int(written.value)

    def flush(self) -> None:
        self._kernel32.FlushFileBuffers(self._handle)

    def close(self) -> None:
        if self._handle and self._handle != INVALID_HANDLE_VALUE:
            self._kernel32.CloseHandle(self._handle)
            self._handle = INVALID_HANDLE_VALUE

    def __enter__(self) -> "Win32RawDiskStream":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


def _win32_lock_and_dismount_volumes(drive_letters: list[str]) -> list[int]:
    """Lock and dismount all mounted volumes on the target disk so raw write succeeds."""
    kernel32 = ctypes.windll.kernel32
    handles: list[int] = []
    bytes_ret = ctypes.wintypes.DWORD(0)
    for letter in drive_letters:
        clean = str(letter).strip().rstrip("\\:")
        if not clean or clean.upper() == "C":
            continue
        vol_path = f"\\\\.\\{clean}:"
        h = kernel32.CreateFileW(
            vol_path,
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if h and h != INVALID_HANDLE_VALUE:
            kernel32.DeviceIoControl(h, FSCTL_LOCK_VOLUME, None, 0, None, 0, ctypes.byref(bytes_ret), None)
            kernel32.DeviceIoControl(h, FSCTL_DISMOUNT_VOLUME, None, 0, None, 0, ctypes.byref(bytes_ret), None)
            handles.append(h)
    return handles


def _win32_close_handles(handles: list[int]) -> None:
    kernel32 = ctypes.windll.kernel32
    for h in handles:
        try:
            kernel32.CloseHandle(h)
        except Exception:
            pass


def _elevated_flash_main(
    image_path: Path,
    disk_number: int,
    status_path: Path,
    dtb_backup_dir: Optional[Path] = None,
) -> None:
    """Elevated worker: flashes image_path to \\\\.\\PhysicalDrive{disk_number}."""
    t0 = time.time()
    vol_handles: list[int] = []
    try:
        _write_status_file(status_path, {
            "status": "running",
            "stage": "Verificando unidade removível...",
            "percent": 1,
            "bytes_done": 0,
            "total_bytes": 0,
            "speed_bps": 0,
            "eta_seconds": None,
        })

        disks = list_removable_disks()
        target = next((d for d in disks if int(d["disk_number"]) == int(disk_number)), None)
        if not target or not is_disk_safe_removable(target):
            raise RuntimeError(
                f"Trava de segurança: o disco físico {disk_number} não é um cartão SD/USB removível válido."
            )

        stream_progress: dict[str, int] = {}
        chunks, est_total, fmt = iter_decompressed_image_chunks(image_path, progress_state=stream_progress)
        disk_size = int(target["size_bytes"])
        if est_total and est_total > disk_size:
            raise RuntimeError(
                f"Imagem ({est_total / 1024**3:.2f} GB) maior que o cartão SD ({disk_size / 1024**3:.2f} GB)."
            )

        _write_status_file(status_path, {
            "status": "running",
            "stage": "Desmontando partições do cartão SD...",
            "percent": 3,
            "bytes_done": 0,
            "total_bytes": est_total or 0,
            "speed_bps": 0,
            "eta_seconds": None,
        })
        vol_handles = _win32_lock_and_dismount_volumes(target.get("drive_letters") or [])

        phys_path = f"\\\\.\\PhysicalDrive{disk_number}"
        last_report = 0.0

        def _progress(written: int) -> None:
            nonlocal last_report
            now = time.time()
            if (now - last_report) < 0.35:
                return
            last_report = now
            elapsed = max(now - t0, 0.01)
            spd = int(written / elapsed)
            src_total = stream_progress.get("src_total", 0)
            src_read = stream_progress.get("src_read", 0)
            if est_total and est_total > 0:
                pct = min(96, max(4, int((written / est_total) * 92) + 4))
                eta = int(max(est_total - written, 0) / spd) if spd > 0 else None
            elif src_total > 0 and src_read > 0:
                pct = min(96, max(4, int((src_read / src_total) * 92) + 4))
                src_spd = src_read / elapsed
                eta = int(max(src_total - src_read, 0) / src_spd) if src_spd > 0 else None
            else:
                pct = min(92, max(5, int((written / max(disk_size, 1)) * 90) + 4))
                eta = None
            _write_status_file(status_path, {
                "status": "running",
                "stage": f"Gravando imagem ({fmt.upper()}) no cartão SD...",
                "percent": pct,
                "bytes_done": written,
                "total_bytes": est_total or 0,
                "speed_bps": spd,
                "eta_seconds": eta,
            })

        with Win32RawDiskStream(phys_path, writable=True) as raw_disk:
            total_written = write_stream_sector_aligned(chunks, raw_disk, on_progress=_progress)

        _win32_close_handles(vol_handles)
        vol_handles = []

        # Notify Windows to rescan partition table
        kernel32 = ctypes.windll.kernel32
        h_disk = kernel32.CreateFileW(
            phys_path, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None
        )
        if h_disk and h_disk != INVALID_HANDLE_VALUE:
            br = ctypes.wintypes.DWORD(0)
            kernel32.DeviceIoControl(h_disk, IOCTL_DISK_UPDATE_PROPERTIES, None, 0, None, 0, ctypes.byref(br), None)
            kernel32.CloseHandle(h_disk)

        # Ensure Windows brings partitions online and mounts FAT32/exFAT/IFS partitions (BOOT / EASYROMS)
        ps_mount = (
            f"Update-Disk -Number {int(disk_number)} -ErrorAction SilentlyContinue; "
            f"Get-Partition -DiskNumber {int(disk_number)} -ErrorAction SilentlyContinue | "
            f"Where-Object {{ $_.Type -in @('FAT32','IFS','Basic') }} | "
            f"ForEach-Object {{ "
            f"if ($_.IsOffline) {{ $_ | Set-Partition -IsOffline $false -ErrorAction SilentlyContinue }}; "
            f"if (-not $_.DriveLetter) {{ $_ | Add-PartitionAccessPath -AssignDriveLetter -ErrorAction SilentlyContinue }} "
            f"}}"
        )
        try:
            subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_mount],
                capture_output=True,
                timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            pass

        injected_dtbs: list[str] = []
        if dtb_backup_dir and dtb_backup_dir.is_dir():
            _write_status_file(status_path, {
                "status": "running",
                "stage": "Aguardando partição BOOT para injetar DTB...",
                "percent": 97,
                "bytes_done": total_written,
                "total_bytes": est_total or total_written,
                "speed_bps": 0,
                "eta_seconds": 3,
            })
            time.sleep(3.0)
            refreshed = list_removable_disks()
            new_target = next((d for d in refreshed if int(d["disk_number"]) == int(disk_number)), None)
            if new_target:
                for letter in new_target.get("drive_letters") or []:
                    cand = Path(f"{letter}\\")
                    if cand.is_dir():
                        has_boot_markers = any(
                            (cand / marker).exists()
                            for marker in ("boot.ini", "Image", "extlinux", "config.ini")
                        ) or any(cand.glob("*.dtb"))
                        if has_boot_markers:
                            for dtb_file in dtb_backup_dir.glob("*.dtb"):
                                shutil.copy2(dtb_file, cand / dtb_file.name)
                                injected_dtbs.append(dtb_file.name)
                            break

        _write_status_file(status_path, {
            "status": "completed",
            "stage": "Sistema gravado com sucesso!",
            "percent": 100,
            "bytes_done": total_written,
            "total_bytes": total_written,
            "speed_bps": int(total_written / max(time.time() - t0, 0.01)),
            "eta_seconds": 0,
            "injected_dtbs": injected_dtbs,
        }, critical=True)
    except Exception as exc:
        _win32_close_handles(vol_handles)
        _write_status_file(status_path, {
            "status": "failed",
            "stage": "Falha na gravação",
            "percent": 0,
            "error": str(exc),
        }, critical=True)
        sys.exit(1)


def _elevated_snapshot_main(
    disk_number: int,
    output_gz_path: Path,
    status_path: Path,
) -> None:
    """Elevated worker: reads OS partitions (MBR + BOOT + Linux ext4) and compresses to .img.gz."""
    t0 = time.time()
    try:
        _write_status_file(status_path, {
            "status": "running",
            "stage": "Lendo tabela de partições do cartão SD...",
            "percent": 1,
            "bytes_done": 0,
            "total_bytes": 0,
            "speed_bps": 0,
            "eta_seconds": None,
        })

        disks = list_removable_disks()
        target = next((d for d in disks if int(d["disk_number"]) == int(disk_number)), None)
        if not target or not is_disk_safe_removable(target):
            raise RuntimeError(
                f"Trava de segurança: disco físico {disk_number} não é um cartão SD/USB removível válido."
            )

        byte_limit = compute_snapshot_byte_limit(target.get("partitions") or [])
        phys_path = f"\\\\.\\PhysicalDrive{disk_number}"
        output_gz_path.parent.mkdir(parents=True, exist_ok=True)

        read_bytes = 0
        last_report = 0.0
        with Win32RawDiskStream(phys_path, writable=False) as raw_disk:
            with gzip.open(output_gz_path, "wb", compresslevel=1) as gz_out:
                while read_bytes < byte_limit:
                    to_read = min(CHUNK_SIZE, byte_limit - read_bytes)
                    # Keep sector alignment
                    to_read = ((to_read + SECTOR_SIZE - 1) // SECTOR_SIZE) * SECTOR_SIZE
                    buf = raw_disk.read(to_read)
                    if not buf:
                        break
                    gz_out.write(buf)
                    read_bytes += len(buf)
                    now = time.time()
                    if (now - last_report) >= 0.35:
                        last_report = now
                        elapsed = max(now - t0, 0.01)
                        spd = int(read_bytes / elapsed)
                        pct = min(98, max(2, int((read_bytes / max(byte_limit, 1)) * 96) + 2))
                        eta = int(max(byte_limit - read_bytes, 0) / spd) if spd > 0 else None
                        _write_status_file(status_path, {
                            "status": "running",
                            "stage": "Criando cópia compactada do Sistema (BOOT + Linux)...",
                            "percent": pct,
                            "bytes_done": read_bytes,
                            "total_bytes": byte_limit,
                            "speed_bps": spd,
                            "eta_seconds": eta,
                        })

        meta_path = output_gz_path.with_suffix(".snapshot.json")
        meta_path.write_text(
            json.dumps(
                {
                    "type": "r36studio_system_snapshot",
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                    "disk_name": target.get("friendly_name", ""),
                    "raw_bytes": read_bytes,
                    "compressed_bytes": output_gz_path.stat().st_size,
                    "image_file": output_gz_path.name,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        _write_status_file(status_path, {
            "status": "completed",
            "stage": "Cópia do Sistema concluída!",
            "percent": 100,
            "bytes_done": read_bytes,
            "total_bytes": read_bytes,
            "compressed_bytes": output_gz_path.stat().st_size,
            "output_path": str(output_gz_path),
            "speed_bps": int(read_bytes / max(time.time() - t0, 0.01)),
            "eta_seconds": 0,
        }, critical=True)
    except Exception as exc:
        _write_status_file(status_path, {
            "status": "failed",
            "stage": "Falha ao salvar cópia do Sistema",
            "percent": 0,
            "error": str(exc),
        }, critical=True)
        sys.exit(1)


class OsFlasherService:
    """Manages OS image downloads, system snapshots, and native UAC raw flashing."""

    def __init__(self) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def _update_job(self, job_id: str, **updates: Any) -> None:
        with self._lock:
            j = self._jobs.get(job_id)
            if j:
                j.update(updates)
                j["updated_at"] = time.time()

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            jobs = [dict(j) for j in self._jobs.values()]
        jobs.sort(key=lambda x: x.get("created_at", 0), reverse=True)
        return jobs[:10]

    def dismiss_job(self, job_id: str) -> bool:
        with self._lock:
            j = self._jobs.get(job_id)
            if not j or j.get("status") == "running":
                return False
            del self._jobs[job_id]
            return True

    def start_download_image(self, url: str, filename: str = "") -> dict[str, Any]:
        """Download an OS image asset into portable backups/os_images/."""
        if not url.startswith(("https://", "http://")):
            raise ValueError("URL de download inválida.")
        out_dir = get_backups_dir() / "os_images"
        out_dir.mkdir(parents=True, exist_ok=True)
        clean_name = Path(filename or url.split("?")[0].rsplit("/", 1)[-1]).name
        if not clean_name:
            clean_name = f"r36s_os_{int(time.time())}.img.xz"
        dest_path = out_dir / clean_name

        job_id = f"osdl_{uuid.uuid4().hex[:10]}"
        job = {
            "id": job_id,
            "kind": "os_download",
            "name": clean_name,
            "status": "running",
            "stage": "Baixando imagem do sistema...",
            "percent": 0,
            "bytes_done": 0,
            "total_bytes": 0,
            "speed_bps": 0,
            "eta_seconds": None,
            "output_path": str(dest_path),
            "error": None,
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        with self._lock:
            self._jobs[job_id] = job

        def _worker() -> None:
            t0 = time.time()
            tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
            try:
                with httpx.Client(follow_redirects=True, timeout=30.0) as client:
                    with client.stream("GET", url, headers={"User-Agent": "R36Studio/0.3.0"}) as resp:
                        resp.raise_for_status()
                        total = int(resp.headers.get("content-length") or 0)
                        done = 0
                        last_t = 0.0
                        with tmp_path.open("wb") as f:
                            for chunk in resp.iter_bytes(chunk_size=256 * 1024):
                                if not chunk:
                                    continue
                                f.write(chunk)
                                done += len(chunk)
                                now = time.time()
                                if (now - last_t) >= 0.25:
                                    last_t = now
                                    spd = int(done / max(now - t0, 0.01))
                                    pct = int((done / total) * 100) if total > 0 else 0
                                    eta = int(max(total - done, 0) / spd) if (total > 0 and spd > 0) else None
                                    self._update_job(
                                        job_id,
                                        percent=min(99, pct),
                                        bytes_done=done,
                                        total_bytes=total,
                                        speed_bps=spd,
                                        eta_seconds=eta,
                                    )
                os.replace(tmp_path, dest_path)
                self._update_job(
                    job_id,
                    status="completed",
                    stage="Imagem baixada e pronta para gravar!",
                    percent=100,
                    bytes_done=dest_path.stat().st_size,
                    total_bytes=dest_path.stat().st_size,
                    eta_seconds=0,
                )
            except Exception as exc:
                try:
                    if tmp_path.exists():
                        tmp_path.unlink()
                except OSError:
                    pass
                self._update_job(job_id, status="failed", stage="Falha no download", error=str(exc))

        threading.Thread(target=_worker, daemon=True).start()
        return dict(job)

    def _launch_elevated_helper(self, job_id: str, cli_args: list[str], status_path: Path) -> None:
        """Spawn python -m r36studio.services.os_flasher elevated via ShellExecuteW('runas') and monitor status JSON."""
        py_exe = sys.executable
        arg_str = subprocess.list2cmdline(["-m", "r36studio.services.os_flasher", *cli_args])
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", py_exe, arg_str, None, 0)
        if rc <= 32:
            self._update_job(
                job_id,
                status="failed",
                stage="Permissão de Administrador cancelada",
                error="A solicitação de permissão de Administrador (UAC) foi recusada ou bloqueada.",
            )
            return

        def _monitor() -> None:
            deadline_start = time.time() + 25.0
            started = False
            last_hb = time.time()
            while True:
                time.sleep(0.5)
                if status_path.is_file():
                    started = True
                    try:
                        data = json.loads(status_path.read_text(encoding="utf-8"))
                        hb = float(data.get("ts") or 0)
                        if hb > last_hb:
                            last_hb = hb
                        self._update_job(job_id, **data)
                        if data.get("status") in {"completed", "failed"}:
                            try:
                                status_path.unlink()
                            except OSError:
                                pass
                            return
                        # Watchdog: if no heartbeat update for 45s while running, report stall instead of hanging forever
                        if hb > 0 and (time.time() - hb) > 45.0:
                            self._update_job(
                                job_id,
                                status="failed",
                                stage="Operação interrompida",
                                error="O processo parou de responder (tempo limite excedido). Verifique a conexão do cartão SD.",
                            )
                            return
                    except Exception:
                        pass
                elif not started and time.time() > deadline_start:
                    self._update_job(
                        job_id,
                        status="failed",
                        stage="Tempo esgotado aguardando processo elevado",
                        error="O assistente elevado não respondeu. Verifique se o UAC foi confirmado.",
                    )
                    return

        threading.Thread(target=_monitor, daemon=True).start()

    def start_flash_job(
        self,
        image_path: str,
        disk_number: int,
        boot_root: Optional[str] = None,
        auto_backup_dtb: bool = True,
        auto_inject_dtb: bool = True,
    ) -> dict[str, Any]:
        img = Path(image_path)
        if not img.is_file():
            raise ValueError("Arquivo de imagem não encontrado.")
        # Validate format before asking for UAC
        _, _, fmt = iter_decompressed_image_chunks(img)

        disks = list_removable_disks()
        target = next((d for d in disks if int(d["disk_number"]) == int(disk_number)), None)
        if not target or not is_disk_safe_removable(target):
            raise ValueError(
                f"Unidade física {disk_number} não encontrada ou bloqueada pela trava de segurança."
            )

        # Auto backup DTB from current BOOT partition before wiping disk
        dtb_dir: Optional[Path] = None
        if auto_backup_dtb and boot_root and Path(boot_root).is_dir():
            bdir = Path(boot_root)
            dtbs = list(bdir.glob("*.dtb"))
            if dtbs:
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                dtb_dir = get_backups_dir() / f"dtb_pre_flash_{stamp}"
                dtb_dir.mkdir(parents=True, exist_ok=True)
                for f in dtbs:
                    shutil.copy2(f, dtb_dir / f.name)

        job_id = f"flash_{uuid.uuid4().hex[:10]}"
        status_path = Path(tempfile.gettempdir()) / f"r36studio_{job_id}.json"
        job = {
            "id": job_id,
            "kind": "os_flash",
            "name": f"{img.name} → Disco {disk_number} ({target.get('friendly_name', 'SD')})",
            "status": "running",
            "stage": "Aguardando confirmação de Administrador (UAC)...",
            "percent": 0,
            "bytes_done": 0,
            "total_bytes": 0,
            "speed_bps": 0,
            "eta_seconds": None,
            "dtb_backup_dir": str(dtb_dir) if dtb_dir else None,
            "format": fmt,
            "error": None,
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        with self._lock:
            self._jobs[job_id] = job

        cli_args = [
            "--mode", "flash",
            "--image", str(img.resolve()),
            "--disk", str(int(disk_number)),
            "--status", str(status_path),
        ]
        if auto_inject_dtb and dtb_dir:
            cli_args.extend(["--dtb-dir", str(dtb_dir.resolve())])

        self._launch_elevated_helper(job_id, cli_args, status_path)
        return dict(job)

    def start_system_snapshot(
        self,
        disk_number: int,
        destination_dir: Optional[str] = None,
        snapshot_name: str = "",
    ) -> dict[str, Any]:
        disks = list_removable_disks()
        target = next((d for d in disks if int(d["disk_number"]) == int(disk_number)), None)
        if not target or not is_disk_safe_removable(target):
            raise ValueError(
                f"Unidade física {disk_number} não encontrada ou bloqueada pela trava de segurança."
            )

        out_dir = Path(destination_dir or str(get_backups_dir())).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        clean = "".join(c for c in (snapshot_name or f"R36S_Sistema_{stamp}") if c not in '<>:"/\\|?*').strip()
        if not clean.lower().endswith(".img.gz"):
            clean = clean.removesuffix(".img").removesuffix(".gz") + ".img.gz"
        out_path = out_dir / clean

        job_id = f"snap_{uuid.uuid4().hex[:10]}"
        status_path = Path(tempfile.gettempdir()) / f"r36studio_{job_id}.json"
        job = {
            "id": job_id,
            "kind": "system_snapshot",
            "name": clean,
            "status": "running",
            "stage": "Aguardando confirmação de Administrador (UAC)...",
            "percent": 0,
            "bytes_done": 0,
            "total_bytes": compute_snapshot_byte_limit(target.get("partitions") or []),
            "speed_bps": 0,
            "eta_seconds": None,
            "output_path": str(out_path),
            "error": None,
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        with self._lock:
            self._jobs[job_id] = job

        cli_args = [
            "--mode", "snapshot",
            "--disk", str(int(disk_number)),
            "--output", str(out_path),
            "--status", str(status_path),
        ]
        self._launch_elevated_helper(job_id, cli_args, status_path)
        return dict(job)


def main() -> None:
    parser = argparse.ArgumentParser(description="R36Studio elevated OS flasher & snapshot worker")
    parser.add_argument("--mode", choices=["flash", "snapshot"], required=True)
    parser.add_argument("--disk", type=int, required=True)
    parser.add_argument("--status", required=True)
    parser.add_argument("--image", default="")
    parser.add_argument("--dtb-dir", default="")
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    status_path = Path(args.status)
    if args.mode == "flash":
        _elevated_flash_main(
            image_path=Path(args.image),
            disk_number=args.disk,
            status_path=status_path,
            dtb_backup_dir=Path(args.dtb_dir) if args.dtb_dir else None,
        )
    elif args.mode == "snapshot":
        _elevated_snapshot_main(
            disk_number=args.disk,
            output_gz_path=Path(args.output),
            status_path=status_path,
        )


if __name__ == "__main__":
    main()
