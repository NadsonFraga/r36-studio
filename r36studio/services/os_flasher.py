"""OS Image Downloader and Read-Only System Snapshot service for R36S microSD cards.

Raw disk flashing has been intentionally delegated to mature external tools (Rufus /
Raspberry Pi Imager) via `assisted_flasher.py` + `sd_partition_doctor.py`. This module retains:
- Removable-only physical disk enumeration (strictly excludes system/boot/C:/NVMe/SATA drives).
- Streaming OS image download from GitHub Releases into portable backups/os_images/.
- Read-only System Snapshot (MBR + BOOT + Linux ext4 -> .img.gz, excluding the large ROMs partition)
  using an on-demand UAC-elevated helper process with JSON progress reporting.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes
import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import httpx

if __name__ == "__main__":
    _proj_root = str(Path(__file__).resolve().parents[2])
    if _proj_root not in sys.path:
        sys.path.insert(0, _proj_root)

from r36studio.paths import get_backups_dir

CHUNK_SIZE = 1 * 1024 * 1024  # 1 MiB sector-aligned chunks
SECTOR_SIZE = 512

GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

REMOVABLE_BUS_TYPES = {"USB", "SD", "MMC"}
FORBIDDEN_BUS_TYPES = {"NVME", "SATA", "SAS", "RAID", "SCSI", "ATA", "FIBRE", "ISCSI"}
EXTRACTION_MARGIN_BYTES = 1 * (1024 ** 3)  # Mandatory +1 GiB safety margin before 7z extraction
EXTRACTED_IMAGE_EXTS = (".img.xz", ".img.gz", ".img", ".xz", ".gz", ".zip")


def find_7zip_executable() -> Optional[Path]:
    """Locate 7z.exe on Windows (PATH or standard install directories)."""
    from_path = shutil.which("7z") or shutil.which("7z.exe")
    if from_path:
        return Path(from_path)
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "7-Zip" / "7z.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "7-Zip" / "7z.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "7-Zip" / "7z.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def parse_7z_slt_entries(slt_output: str) -> list[dict[str, Any]]:
    """Parse `7z l -slt` technical listing into file entries with exact uncompressed byte sizes."""
    entries: list[dict[str, Any]] = []
    # Technical listing starts after the '----------' separator
    parts = slt_output.split("----------", 1)
    body = parts[1] if len(parts) == 2 else slt_output

    current: dict[str, str] = {}
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            if current.get("Path"):
                is_folder = current.get("Folder", "-") == "+"
                size_str = current.get("Size", "0").strip()
                size_val = int(size_str) if size_str.isdigit() else 0
                entries.append({
                    "path": current["Path"],
                    "size_bytes": size_val,
                    "is_folder": is_folder,
                })
            current = {}
            continue
        if " = " in line:
            k, v = line.split(" = ", 1)
            current[k.strip()] = v.strip()

    if current.get("Path"):
        is_folder = current.get("Folder", "-") == "+"
        size_str = current.get("Size", "0").strip()
        size_val = int(size_str) if size_str.isdigit() else 0
        entries.append({
            "path": current["Path"],
            "size_bytes": size_val,
            "is_folder": is_folder,
        })
    return entries


def inspect_7z_archive(seven_zip: Path, archive_path: Path) -> tuple[int, list[dict[str, Any]]]:
    """Run `7z l -slt <archive_path>` and return (total_uncompressed_bytes, file_entries)."""
    proc = subprocess.run(
        [str(seven_zip), "l", "-slt", str(archive_path)],
        capture_output=True,
        text=True,
        timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"7-Zip não conseguiu inspecionar '{archive_path.name}' (código {proc.returncode}): "
            f"{(proc.stderr or proc.stdout or '').strip()[:200]}"
        )
    all_entries = parse_7z_slt_entries(proc.stdout or "")
    file_entries = [e for e in all_entries if not e["is_folder"]]
    total_size = sum(int(e["size_bytes"]) for e in file_entries)
    return total_size, file_entries


def check_extraction_disk_space(
    target_dir: Path,
    uncompressed_bytes: int,
    margin_bytes: int = EXTRACTION_MARGIN_BYTES,
) -> tuple[bool, int, int]:
    """Verify target_dir has at least (uncompressed_bytes + margin_bytes) free before extracting."""
    usage = shutil.disk_usage(target_dir)
    required = int(uncompressed_bytes) + int(margin_bytes)
    return usage.free >= required, int(usage.free), required


def extract_7z_archive_safe(
    seven_zip: Path,
    first_part: Path,
    out_dir: Path,
    part_paths: list[Path],
    delete_parts_after_extract: bool = False,
    margin_bytes: int = EXTRACTION_MARGIN_BYTES,
) -> dict[str, Any]:
    """Safely extract a .7z / .7z.001 archive with all 3 mandatory guards:

    1. Space check via `7z l -slt` vs `shutil.disk_usage()` requiring +1 GiB margin.
    2. Extracts into an isolated temp subfolder under out_dir and moves the exact image file
       to out_dir/<exact_name> (never guesses pre-existing files in out_dir).
    3. Only deletes source .001/.002 parts if `7z x` exit code is STRICTLY 0 AND the final
       extracted file exists with valid non-zero size matching expected size (when known).
    """
    uncompressed_bytes, entries = inspect_7z_archive(seven_zip, first_part)
    if not entries or uncompressed_bytes <= 0:
        raise RuntimeError(f"Nenhum arquivo extraível válido encontrado em '{first_part.name}'.")

    fits, free_bytes, required_bytes = check_extraction_disk_space(out_dir, uncompressed_bytes, margin_bytes)
    if not fits:
        return {
            "extracted": False,
            "skipped_low_space": True,
            "free_bytes": free_bytes,
            "required_bytes": required_bytes,
            "uncompressed_bytes": uncompressed_bytes,
            "output_path": str(first_part),
            "deleted_parts": [],
            "message": (
                f"Extração abortada por falta de espaço livre: necessário {required_bytes / 1024**3:.2f} GB "
                f"({uncompressed_bytes / 1024**3:.2f} GB descompactados + 1,00 GB de margem), "
                f"disponível apenas {free_bytes / 1024**3:.2f} GB. As partes baixadas foram preservadas."
            ),
        }

    # Determine expected primary image entry from 7z listing
    image_entries = [e for e in entries if e["path"].lower().endswith(EXTRACTED_IMAGE_EXTS)]
    expected_entry = max(image_entries or entries, key=lambda e: e["size_bytes"])
    expected_size = int(expected_entry["size_bytes"])

    extract_tmp = Path(tempfile.mkdtemp(prefix="_extract_", dir=str(out_dir)))
    try:
        proc = subprocess.run(
            [str(seven_zip), "x", "-y", f"-o{extract_tmp}", str(first_part)],
            capture_output=True,
            text=True,
            timeout=1800,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        # Guard #3: STRICTLY exit code 0 (never 1 or 2)
        if proc.returncode != 0:
            raise RuntimeError(
                f"7-Zip falhou na extração (código {proc.returncode}); as partes originais foram mantidas intactas. "
                f"{(proc.stderr or proc.stdout or '').strip()[:240]}"
            )

        extracted_files = [p for p in extract_tmp.rglob("*") if p.is_file()]
        if not extracted_files:
            raise RuntimeError("7-Zip retornou código 0, mas nenhum arquivo foi encontrado na pasta temporária.")

        img_files = [p for p in extracted_files if p.name.lower().endswith(EXTRACTED_IMAGE_EXTS)]
        chosen = max(img_files or extracted_files, key=lambda p: p.stat().st_size)
        chosen_size = chosen.stat().st_size
        if chosen_size <= 0 or (expected_size > 0 and chosen_size != expected_size):
            raise RuntimeError(
                f"Validação do arquivo extraído falhou ({chosen.name}: {chosen_size} B, esperado {expected_size} B). "
                "Partes originais preservadas."
            )

        final_dest = out_dir / chosen.name
        if final_dest.exists():
            final_dest.unlink()
        shutil.move(str(chosen), str(final_dest))

        if not final_dest.is_file() or final_dest.stat().st_size != chosen_size:
            raise RuntimeError("Falha ao mover imagem extraída para backups/os_images/. Partes originais preservadas.")

        deleted_parts: list[str] = []
        if delete_parts_after_extract and proc.returncode == 0 and final_dest.is_file() and final_dest.stat().st_size > 0:
            for part_p in part_paths:
                try:
                    if part_p.is_file() and part_p.resolve() != final_dest.resolve():
                        part_p.unlink()
                        deleted_parts.append(part_p.name)
                except OSError:
                    pass

        return {
            "extracted": True,
            "skipped_low_space": False,
            "output_path": str(final_dest),
            "extracted_name": final_dest.name,
            "extracted_bytes": final_dest.stat().st_size,
            "deleted_parts": deleted_parts,
            "message": f"Imagem extraída com sucesso: {final_dest.name}",
        }
    finally:
        shutil.rmtree(extract_tmp, ignore_errors=True)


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
    if len(ordered) <= 2:
        last = ordered[-1]
        return int(last["offset"]) + int(last["size"])
    os_end = 0
    for idx, p in enumerate(ordered):
        offset = int(p.get("offset") or 0)
        size = int(p.get("size") or 0)
        if idx >= 2:
            break
        os_end = max(os_end, offset + size)
    return os_end if os_end > 0 else max_fallback_bytes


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
    if critical:
        try:
            status_path.write_text(raw, encoding="utf-8")
        except OSError:
            pass


class Win32ReadOnlyDiskStream:
    """Strictly read-only 64-bit Win32 stream for \\\\.\\PhysicalDriveN (used by System Snapshot)."""

    def __init__(self, device_path: str) -> None:
        self.device_path = device_path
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
        k32.SetFilePointerEx.argtypes = [
            ctypes.wintypes.HANDLE,
            ctypes.c_longlong,
            ctypes.POINTER(ctypes.c_longlong),
            ctypes.wintypes.DWORD,
        ]
        k32.SetFilePointerEx.restype = ctypes.wintypes.BOOL
        k32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
        k32.CloseHandle.restype = ctypes.wintypes.BOOL
        self._kernel32 = k32
        self._pos = 0
        self._buf_size = CHUNK_SIZE
        self._buf = ctypes.create_string_buffer(self._buf_size)
        self._handle = INVALID_HANDLE_VALUE
        self._open_handle()

    def _open_handle(self) -> None:
        self._handle = self._kernel32.CreateFileW(
            self.device_path,
            GENERIC_READ,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if not self._handle or self._handle == INVALID_HANDLE_VALUE:
            err = ctypes.get_last_error()
            raise OSError(f"Falha ao abrir {self.device_path} para leitura (Win32 error {err}).")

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

    def close(self) -> None:
        if self._handle and self._handle != INVALID_HANDLE_VALUE:
            self._kernel32.CloseHandle(self._handle)
            self._handle = INVALID_HANDLE_VALUE

    def __enter__(self) -> "Win32ReadOnlyDiskStream":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


def _elevated_snapshot_main(
    disk_number: int,
    output_gz_path: Path,
    status_path: Path,
) -> None:
    """Elevated read-only worker: reads OS partitions (MBR + BOOT + Linux ext4) and compresses to .img.gz."""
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
        with Win32ReadOnlyDiskStream(phys_path) as raw_disk:
            with gzip.open(output_gz_path, "wb", compresslevel=1) as gz_out:
                while read_bytes < byte_limit:
                    to_read = min(CHUNK_SIZE, byte_limit - read_bytes)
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
    """Manages OS image downloads and read-only system snapshots."""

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

    def start_download_bundle(
        self,
        parts: list[dict[str, Any]],
        bundle_name: str = "",
        auto_extract: bool = True,
        delete_parts_after_extract: bool = True,
    ) -> dict[str, Any]:
        """Download all parts of a split OS image (.7z.001/.002) atomically and optionally extract via 7-Zip."""
        if not parts:
            raise ValueError("Nenhuma parte informada para download.")
        clean_parts: list[dict[str, Any]] = []
        for idx, p in enumerate(parts, 1):
            url = str(p.get("url") or p.get("download_url") or "").strip()
            if not url.startswith(("https://", "http://")):
                raise ValueError(f"URL inválida na parte {idx}.")
            fname = Path(str(p.get("filename") or p.get("name") or url.split("?")[0].rsplit("/", 1)[-1])).name
            if not fname:
                fname = f"r36s_bundle_{int(time.time())}.{idx:03d}"
            clean_parts.append({
                "url": url,
                "filename": fname,
                "size_bytes": int(p.get("size_bytes") or 0),
            })

        out_dir = get_backups_dir() / "os_images"
        out_dir.mkdir(parents=True, exist_ok=True)
        display_name = bundle_name.strip() or clean_parts[0]["filename"]
        est_total = sum(p["size_bytes"] for p in clean_parts)

        job_id = f"osdl_{uuid.uuid4().hex[:10]}"
        job = {
            "id": job_id,
            "kind": "os_download",
            "name": display_name,
            "status": "running",
            "stage": f"Preparando download ({len(clean_parts)} parte(s))...",
            "percent": 0,
            "bytes_done": 0,
            "total_bytes": est_total,
            "speed_bps": 0,
            "eta_seconds": None,
            "output_path": str(out_dir / clean_parts[0]["filename"]),
            "warning": None,
            "error": None,
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        with self._lock:
            self._jobs[job_id] = job

        def _worker() -> None:
            t0 = time.time()
            downloaded_paths: list[Path] = []
            completed_bytes_before_part = 0
            total_expected = est_total
            total_parts = len(clean_parts)

            try:
                with httpx.Client(follow_redirects=True, timeout=30.0) as client:
                    for idx, part in enumerate(clean_parts, 1):
                        dest_path = out_dir / part["filename"]
                        exp_size = part["size_bytes"]

                        # Reuse already-complete part file if exact size matches
                        if dest_path.is_file() and exp_size > 0 and dest_path.stat().st_size == exp_size:
                            downloaded_paths.append(dest_path)
                            completed_bytes_before_part += exp_size
                            pct = int((completed_bytes_before_part / max(total_expected, 1)) * 90) if total_expected else int((idx / total_parts) * 90)
                            self._update_job(
                                job_id,
                                stage=f"Parte {idx}/{total_parts} já existente ({part['filename']})...",
                                percent=min(90, pct),
                                bytes_done=completed_bytes_before_part,
                                total_bytes=total_expected,
                            )
                            continue

                        # Guard #2: atomic download to <filename>.part then os.replace on completion
                        tmp_path = out_dir / f"{part['filename']}.part"
                        self._update_job(
                            job_id,
                            stage=f"Baixando parte {idx}/{total_parts} ({part['filename']})...",
                        )
                        try:
                            with client.stream("GET", part["url"], headers={"User-Agent": "R36Studio/0.3.0"}) as resp:
                                resp.raise_for_status()
                                part_total = int(resp.headers.get("content-length") or exp_size or 0)
                                if exp_size == 0 and part_total > 0:
                                    total_expected += part_total
                                part_done = 0
                                last_t = 0.0
                                with tmp_path.open("wb") as f:
                                    for chunk in resp.iter_bytes(chunk_size=256 * 1024):
                                        if not chunk:
                                            continue
                                        f.write(chunk)
                                        part_done += len(chunk)
                                        now = time.time()
                                        if (now - last_t) >= 0.25:
                                            last_t = now
                                            overall_done = completed_bytes_before_part + part_done
                                            spd = int(overall_done / max(now - t0, 0.01))
                                            # Reserve 90..100% for optional extraction
                                            cap = 90 if auto_extract else 99
                                            pct = int((overall_done / total_expected) * cap) if total_expected > 0 else 0
                                            eta = int(max(total_expected - overall_done, 0) / spd) if (total_expected > 0 and spd > 0) else None
                                            self._update_job(
                                                job_id,
                                                stage=f"Baixando parte {idx}/{total_parts} ({part['filename']})...",
                                                percent=min(cap, pct),
                                                bytes_done=overall_done,
                                                total_bytes=total_expected,
                                                speed_bps=spd,
                                                eta_seconds=eta,
                                            )
                            if part_total > 0 and tmp_path.stat().st_size != part_total:
                                raise IOError(
                                    f"Download incompleto na parte {idx}/{total_parts} "
                                    f"({tmp_path.stat().st_size} B de {part_total} B)."
                                )
                            os.replace(tmp_path, dest_path)
                            completed_bytes_before_part += dest_path.stat().st_size
                            downloaded_paths.append(dest_path)
                        except Exception:
                            if tmp_path.exists():
                                try:
                                    tmp_path.unlink()
                                except OSError:
                                    pass
                            raise

                first_part = downloaded_paths[0]
                is_7z_archive = first_part.name.lower().endswith((".7z", ".7z.001"))

                if auto_extract and is_7z_archive:
                    seven_zip = find_7zip_executable()
                    if not seven_zip:
                        self._update_job(
                            job_id,
                            status="completed",
                            stage="Download concluído! Instale o 7-Zip (7-zip.org) para extrair a parte .001.",
                            percent=100,
                            bytes_done=completed_bytes_before_part,
                            total_bytes=completed_bytes_before_part,
                            output_path=str(first_part),
                            warning="7-Zip não encontrado no PC. Extraia a parte .001 manualmente para obter o .img/.img.xz.",
                            eta_seconds=0,
                        )
                        return

                    self._update_job(
                        job_id,
                        stage="Verificando espaço livre e extraindo imagem via 7-Zip...",
                        percent=92,
                        bytes_done=completed_bytes_before_part,
                        total_bytes=completed_bytes_before_part,
                        speed_bps=0,
                        eta_seconds=None,
                    )
                    ext_res = extract_7z_archive_safe(
                        seven_zip=seven_zip,
                        first_part=first_part,
                        out_dir=out_dir,
                        part_paths=downloaded_paths,
                        delete_parts_after_extract=delete_parts_after_extract,
                    )
                    if ext_res.get("skipped_low_space"):
                        self._update_job(
                            job_id,
                            status="completed",
                            stage="Download concluído (extração abortada por pouco espaço livre no disco).",
                            percent=100,
                            bytes_done=completed_bytes_before_part,
                            total_bytes=completed_bytes_before_part,
                            output_path=str(first_part),
                            warning=ext_res["message"],
                            eta_seconds=0,
                        )
                        return

                    final_out = Path(ext_res["output_path"])
                    deleted_note = (
                        f" ({len(ext_res['deleted_parts'])} partes .7z removidas)"
                        if ext_res.get("deleted_parts")
                        else ""
                    )
                    self._update_job(
                        job_id,
                        status="completed",
                        stage=f"Imagem pronta para gravar: {final_out.name}{deleted_note}",
                        percent=100,
                        bytes_done=final_out.stat().st_size,
                        total_bytes=final_out.stat().st_size,
                        output_path=str(final_out),
                        eta_seconds=0,
                    )
                    return

                self._update_job(
                    job_id,
                    status="completed",
                    stage="Download concluído e pronto para gravar!",
                    percent=100,
                    bytes_done=completed_bytes_before_part,
                    total_bytes=completed_bytes_before_part,
                    output_path=str(first_part),
                    eta_seconds=0,
                )
            except Exception as exc:
                self._update_job(job_id, status="failed", stage="Falha no download/extração", error=str(exc))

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
    parser = argparse.ArgumentParser(description="R36Studio elevated read-only system snapshot worker")
    parser.add_argument("--mode", choices=["snapshot"], required=True)
    parser.add_argument("--disk", type=int, required=True)
    parser.add_argument("--status", required=True)
    parser.add_argument("--output", default="")
    args = parser.parse_args()

    _elevated_snapshot_main(
        disk_number=args.disk,
        output_gz_path=Path(args.output),
        status_path=Path(args.status),
    )


if __name__ == "__main__":
    main()
