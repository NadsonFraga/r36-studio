"""Assisted OS Flashing service (Rufus / Raspberry Pi Imager) and safe DTB backup/injection.

Replaces custom raw disk writing with mature external flashers while automating:
- Detection of installed Rufus / Raspberry Pi Imager (plus 1-click official portable Rufus download).
- UAC-safe launching via Win32 ShellExecuteW (avoids WinError 740 on requireAdministrator binaries).
- Pre-flash backup of .dtb files, boot.ini, and extlinux/extlinux.conf as reference.
- Compatibility-checked post-flash DTB injection (warns on filename mismatches, mainline kernels
  like ROCKNIX/AmberELEC, or images that ship their own DTB selector such as ArkOS4Clone/dArkOSRE).
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import httpx

from r36studio.paths import get_backups_dir, get_tools_dir

RUFUS_RELEASES_API = "https://api.github.com/repos/pbatard/rufus/releases/latest"
RUFUS_HOMEPAGE = "https://rufus.ie/"
RPI_IMAGER_HOMEPAGE = "https://www.raspberrypi.com/software/"

# Strictly matches portable x86/x64 Rufus executable (e.g. rufus-4.11p.exe), rejecting .sig & arm64
RUFUS_PORTABLE_ASSET_RE = re.compile(r"^rufus-\d+\.\d+(?:\.\d+)?p\.exe$", re.IGNORECASE)
DTB_REF_RE = re.compile(r"([A-Za-z0-9_.-]+\.dtb)", re.IGNORECASE)

BOOT_MARKER_FILES = ("boot.ini", "Image", "KERNEL", "SYSTEM", "config.ini", "uInitrd")
SELF_SELECTOR_MARKERS = ("SELECT MODEL.bat", "SELECT MODEL", "ScreenFiles", "dtb_selector.exe")


def select_portable_rufus_asset(assets: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Select the official portable x86/x64 Rufus .exe asset, ignoring .sig and arm64 builds."""
    for asset in assets or []:
        name = str(asset.get("name") or "").strip()
        if RUFUS_PORTABLE_ASSET_RE.match(name):
            url = str(asset.get("browser_download_url") or "")
            if url.startswith(("https://", "http://")):
                return {
                    "name": name,
                    "size_bytes": int(asset.get("size") or 0),
                    "download_url": url,
                }
    return None


def _find_rufus_executable() -> Optional[Path]:
    tools_rufus = get_tools_dir() / "rufus"
    if tools_rufus.is_dir():
        cands = sorted(
            [p for p in tools_rufus.glob("rufus*.exe") if p.is_file()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if cands:
            return cands[0]

    from_path = shutil.which("rufus") or shutil.which("rufus.exe")
    if from_path:
        return Path(from_path)

    search_dirs = [
        Path.home() / "Downloads",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Rufus",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Rufus",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Rufus",
    ]
    for folder in search_dirs:
        if folder.is_dir():
            cands = sorted(
                [p for p in folder.glob("rufus*.exe") if p.is_file() and not p.name.lower().endswith(".sig")],
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if cands:
                return cands[0]
    return None


def _find_rpi_imager_executable() -> Optional[Path]:
    from_path = shutil.which("rpi-imager") or shutil.which("rpi-imager.exe")
    if from_path:
        return Path(from_path)

    candidates = [
        get_tools_dir() / "rpi-imager" / "rpi-imager.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Raspberry Pi" / "Raspberry Pi Imager" / "rpi-imager.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Raspberry Pi" / "Raspberry Pi Imager" / "rpi-imager.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Raspberry Pi Imager" / "rpi-imager.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _extract_referenced_dtbs(boot_root: Path) -> list[str]:
    """Read boot.ini and extlinux/extlinux.conf to find which .dtb filename(s) the bootloader loads."""
    refs: list[str] = []
    seen: set[str] = set()
    for rel in ("boot.ini", "extlinux/extlinux.conf", "config.ini"):
        cfg = boot_root / rel
        if not cfg.is_file():
            continue
        try:
            text = cfg.read_text(encoding="utf-8", errors="ignore")
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                for m in DTB_REF_RE.findall(stripped):
                    low = m.lower()
                    if low not in seen:
                        seen.add(low)
                        refs.append(m)
        except OSError:
            pass
    return refs


def _detect_boot_os_family(boot_root: Path) -> str:
    """Infer firmware family from files present on a BOOT partition."""
    if (boot_root / "KERNEL").is_file() and (boot_root / "SYSTEM").is_file():
        # ROCKNIX, AmberELEC, or EmuELEC (squashfs SYSTEM + KERNEL)
        if (boot_root / "ee_version").exists() or any(boot_root.glob("*emuelec*")):
            return "emuelec"
        if any("rocknix" in p.name.lower() for p in boot_root.iterdir() if p.is_file()):
            return "rocknix"
        if any("amberelec" in p.name.lower() for p in boot_root.iterdir() if p.is_file()):
            return "amberelec"
        return "mainline_squashfs"
    if (boot_root / "extlinux" / "extlinux.conf").is_file():
        try:
            txt = (boot_root / "extlinux" / "extlinux.conf").read_text(encoding="utf-8", errors="ignore").lower()
            if "rocknix" in txt:
                return "rocknix"
            if "amberelec" in txt:
                return "amberelec"
            if "arkos" in txt or "darkos" in txt:
                return "arkos_family"
        except OSError:
            pass
    if (boot_root / "boot.ini").is_file() or (boot_root / "Image").is_file():
        return "arkos_family"
    return "unknown"


def _has_boot_markers(boot_root: Path) -> bool:
    if not boot_root.is_dir():
        return False
    if any((boot_root / m).exists() for m in BOOT_MARKER_FILES):
        return True
    if (boot_root / "extlinux" / "extlinux.conf").is_file():
        return True
    return any(boot_root.glob("*.dtb"))


def _detect_builtin_dtb_selector(boot_root: Path) -> list[str]:
    found: list[str] = []
    for name in SELF_SELECTOR_MARKERS:
        if (boot_root / name).exists():
            found.append(name)
    for sub in ("dtb/clone", "dtb/r36s", "consoles"):
        if (boot_root / sub).is_dir():
            found.append(sub + "/")
    return found


def analyze_dtb_injection_compatibility(dtb_backup_dir: Path, boot_root: Path) -> dict[str, Any]:
    """Compare backed-up DTBs against the target BOOT partition before copying anything.

    Prevents blind cross-family overwrites (e.g. kernel 4.4 DTB into ROCKNIX mainline,
    filename mismatch between rf3536k3ka.dtb and rk3326-r35s-linux.dtb, or overwriting
    an image that already ships its own interactive DTB selector).
    """
    if not dtb_backup_dir.is_dir():
        raise FileNotFoundError(f"Pasta de backup de DTB não encontrada: {dtb_backup_dir}")
    if not boot_root.is_dir() or not _has_boot_markers(boot_root):
        raise ValueError(
            f"A pasta '{boot_root}' não parece ser uma partição BOOT válida do R36S "
            "(sem boot.ini, extlinux.conf, Image ou arquivos .dtb)."
        )

    backup_dtbs = sorted([p.name for p in dtb_backup_dir.glob("*.dtb") if p.is_file()])
    if not backup_dtbs:
        raise ValueError("Nenhum arquivo .dtb encontrado na pasta de backup selecionada.")

    backup_manifest: dict[str, Any] = {}
    manifest_file = dtb_backup_dir / "manifest.json"
    if manifest_file.is_file():
        try:
            backup_manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        except Exception:
            backup_manifest = {}

    source_family = str(backup_manifest.get("source_family") or "unknown")
    target_family = _detect_boot_os_family(boot_root)
    target_root_dtbs = sorted([p.name for p in boot_root.glob("*.dtb") if p.is_file()])
    target_cfg_dtbs = _extract_referenced_dtbs(boot_root)
    expected_target_names = sorted({n.lower() for n in (target_root_dtbs + target_cfg_dtbs)})
    backup_lower = {n.lower() for n in backup_dtbs}

    selectors = _detect_builtin_dtb_selector(boot_root)
    warnings: list[str] = []
    severity = "ok"
    requires_confirmation = False

    # 1. Mainline kernel / squashfs incompatibility check
    if target_family in {"rocknix", "amberelec", "mainline_squashfs"}:
        severity = "danger"
        requires_confirmation = True
        warnings.append(
            f"A nova partição BOOT pertence a um sistema de kernel mainline/squashfs ({target_family}). "
            "Injetar DTBs de ArkOS/EmuELEC (kernel 4.4) aqui causa tela preta ou falha de boot."
        )
    elif source_family != "unknown" and target_family != "unknown" and source_family != target_family:
        severity = "danger"
        requires_confirmation = True
        warnings.append(
            f"Família de sistema diferente detectada (backup: '{source_family}' → nova BOOT: '{target_family}'). "
            "DTBs entre famílias distintas costumam ser incompatíveis."
        )

    # 2. Built-in DTB selector present on new image
    if selectors:
        if severity == "ok":
            severity = "warning"
        requires_confirmation = True
        warnings.append(
            f"A nova imagem já possui seletor próprio de DTB/telas ({', '.join(selectors)}). "
            "Recomenda-se usar o seletor da própria imagem em vez de sobrescrever manualmente."
        )

    # 3. Filename mismatch between backed-up DTBs and what the new BOOT expects
    matched = sorted(backup_lower.intersection(expected_target_names))
    if expected_target_names and not matched:
        severity = "danger"
        requires_confirmation = True
        warnings.append(
            f"Os nomes de .dtb NÃO coincidem! Backup tem [{', '.join(backup_dtbs)}], mas a nova BOOT "
            f"espera [{', '.join(target_cfg_dtbs or target_root_dtbs)}]. Copiar sem correspondência pode "
            "não ser carregado pelo bootloader ou causar tela preta."
        )

    return {
        "compatible": not requires_confirmation,
        "requires_confirmation": requires_confirmation,
        "severity": severity,
        "source_family": source_family,
        "target_family": target_family,
        "backup_dtbs": backup_dtbs,
        "target_root_dtbs": target_root_dtbs,
        "target_referenced_dtbs": target_cfg_dtbs,
        "matched_dtbs": matched,
        "builtin_selectors": selectors,
        "warnings": warnings,
    }


def _shell_execute_open(exe_path: Path, args: str = "") -> None:
    """Launch a Windows executable via ShellExecuteW('open') so requireAdministrator manifests trigger UAC cleanly."""
    if sys.platform != "win32":
        raise RuntimeError("Lançamento de gravador externo disponível apenas no Windows.")
    rc = ctypes.windll.shell32.ShellExecuteW(
        None,
        "open",
        str(exe_path),
        args or None,
        str(exe_path.parent),
        1,  # SW_SHOWNORMAL
    )
    if rc <= 32:
        raise OSError(f"Falha ao abrir '{exe_path.name}' via ShellExecuteW (código {rc}).")


def _reveal_image_in_explorer(image_path: Path) -> bool:
    """Open Windows Explorer highlighting the OS image file so the user can pick/drag it easily."""
    if sys.platform != "win32" or not image_path.is_file():
        return False
    try:
        subprocess.Popen(
            ["explorer.exe", f'/select,"{image_path.resolve()}"'],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return True
    except Exception:
        return False


class AssistedFlasherService:
    """Orchestrates safe external flashing (Rufus / Raspberry Pi Imager) + pre/post DTB protection."""

    def detect_external_flashers(self) -> dict[str, Any]:
        rufus_path = _find_rufus_executable()
        rpi_path = _find_rpi_imager_executable()
        return {
            "rufus": {
                "installed": rufus_path is not None,
                "path": str(rufus_path) if rufus_path else "",
                "name": rufus_path.name if rufus_path else "",
                "download_url": RUFUS_HOMEPAGE,
                "can_auto_download": True,
            },
            "rpi_imager": {
                "installed": rpi_path is not None,
                "path": str(rpi_path) if rpi_path else "",
                "name": rpi_path.name if rpi_path else "",
                "download_url": RPI_IMAGER_HOMEPAGE,
                "can_auto_download": False,
            },
            "dtb_backups": self.list_dtb_backups(),
        }

    def list_dtb_backups(self) -> list[dict[str, Any]]:
        bdir = get_backups_dir()
        folders = sorted(
            [
                p for p in bdir.iterdir()
                if p.is_dir() and (p.name.startswith("dtb_pre_flash_") or p.name.startswith("boot_backup_"))
            ],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        items: list[dict[str, Any]] = []
        for f in folders[:12]:
            dtbs = sorted([x.name for x in f.glob("*.dtb") if x.is_file()])
            if not dtbs:
                continue
            dt = datetime.fromtimestamp(f.stat().st_mtime)
            items.append({
                "name": f.name,
                "path": str(f),
                "created_display": dt.strftime("%d/%m/%Y %H:%M"),
                "dtb_files": dtbs,
                "has_boot_ini": (f / "boot.ini").is_file(),
                "has_extlinux": (f / "extlinux" / "extlinux.conf").is_file(),
            })
        return items

    def download_portable_rufus(self) -> dict[str, Any]:
        """Download the latest official portable x86/x64 Rufus binary from pbatard/rufus into tools/rufus/."""
        headers = {
            "User-Agent": "R36Studio/0.3.0",
            "Accept": "application/vnd.github+json",
        }
        try:
            with httpx.Client(follow_redirects=True, headers=headers, timeout=25.0) as client:
                rel_resp = client.get(RUFUS_RELEASES_API)
                if rel_resp.status_code in {403, 429}:
                    raise RuntimeError(
                        "Limite de requisições da API do GitHub atingido temporariamente. "
                        f"Baixe o Rufus portátil manualmente em {RUFUS_HOMEPAGE} e salve na pasta Downloads ou tools/rufus/."
                    )
                rel_resp.raise_for_status()
                rel_data = rel_resp.json()
                asset = select_portable_rufus_asset(rel_data.get("assets") or [])
                if not asset:
                    raise RuntimeError(
                        f"Não foi encontrado o executável portátil x86/x64 na última release do Rufus. Baixe manualmente em {RUFUS_HOMEPAGE}."
                    )

                out_dir = get_tools_dir() / "rufus"
                out_dir.mkdir(parents=True, exist_ok=True)
                dest = out_dir / asset["name"]
                tmp = dest.with_suffix(".exe.part")
                try:
                    with client.stream("GET", asset["download_url"]) as dl:
                        dl.raise_for_status()
                        with tmp.open("wb") as fh:
                            for chunk in dl.iter_bytes(chunk_size=128 * 1024):
                                if chunk:
                                    fh.write(chunk)
                    os.replace(tmp, dest)
                except Exception:
                    if tmp.exists():
                        try:
                            tmp.unlink()
                        except OSError:
                            pass
                    raise
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"Falha ao baixar o Rufus portátil ({exc}). Você pode baixá-lo manualmente em {RUFUS_HOMEPAGE}."
            ) from exc

        return {
            "ok": True,
            "name": dest.name,
            "path": str(dest),
            "size_bytes": dest.stat().st_size,
            "tag_name": str(rel_data.get("tag_name") or ""),
        }

    def backup_boot_dtbs(self, boot_root: str) -> dict[str, Any]:
        """Back up .dtb files plus boot.ini and extlinux/extlinux.conf as pre-flash reference."""
        root = Path(boot_root)
        if not root.is_dir() or not _has_boot_markers(root):
            raise ValueError(f"Partição BOOT inválida ou não encontrada: '{boot_root}'.")

        dtbs = sorted([p for p in root.glob("*.dtb") if p.is_file()])
        if not dtbs:
            raise ValueError(f"Nenhum arquivo .dtb encontrado na raiz de '{boot_root}'.")

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest_dir = get_backups_dir() / f"dtb_pre_flash_{stamp}"
        dest_dir.mkdir(parents=True, exist_ok=True)

        copied: list[str] = []
        for f in dtbs:
            shutil.copy2(f, dest_dir / f.name)
            copied.append(f.name)

        for ref_name in ("boot.ini", "config.ini"):
            ref_file = root / ref_name
            if ref_file.is_file():
                shutil.copy2(ref_file, dest_dir / ref_name)
                copied.append(ref_name)

        extlinux_conf = root / "extlinux" / "extlinux.conf"
        if extlinux_conf.is_file():
            (dest_dir / "extlinux").mkdir(parents=True, exist_ok=True)
            shutil.copy2(extlinux_conf, dest_dir / "extlinux" / "extlinux.conf")
            copied.append("extlinux/extlinux.conf")

        source_family = _detect_boot_os_family(root)
        referenced_dtbs = _extract_referenced_dtbs(root)
        manifest = {
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "source_boot_root": str(root),
            "source_family": source_family,
            "dtb_files": [f.name for f in dtbs],
            "referenced_dtbs": referenced_dtbs,
            "files_backed_up": copied,
        }
        (dest_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

        return {
            "ok": True,
            "backup_dir": str(dest_dir),
            "source_family": source_family,
            "dtb_files": [f.name for f in dtbs],
            "files_backed_up": copied,
        }

    def launch_external_flasher(
        self,
        tool: str,
        image_path: str = "",
        reveal_image: bool = True,
    ) -> dict[str, Any]:
        """Launch Rufus or Raspberry Pi Imager via ShellExecuteW (UAC-safe, no WinError 740)."""
        clean_tool = (tool or "").strip().lower()
        img = Path(image_path).resolve() if image_path.strip() else None
        if img and not img.is_file():
            raise FileNotFoundError(f"Arquivo de imagem não encontrado: {image_path}")

        if clean_tool == "rufus":
            exe = _find_rufus_executable()
            if not exe:
                raise FileNotFoundError(
                    "Rufus não encontrado no PC. Use 'Baixar Rufus Portátil' ou baixe manualmente em https://rufus.ie/."
                )
            # Rufus intentionally ignores CLI image flags; open Rufus clean and highlight image in Explorer
            _shell_execute_open(exe, args="")
            revealed = _reveal_image_in_explorer(img) if (img and reveal_image) else False
            return {
                "ok": True,
                "tool": "rufus",
                "executable": str(exe),
                "image_path": str(img) if img else "",
                "explorer_revealed": revealed,
                "message": (
                    "Rufus aberto! Selecione o cartão SD correto e a imagem destacada no Explorer. "
                    "Se o Windows exibir aviso pedindo para formatar partições Linux após gravar, clique em CANCELAR."
                ),
            }

        if clean_tool == "rpi_imager":
            exe = _find_rpi_imager_executable()
            if not exe:
                raise FileNotFoundError(
                    "Raspberry Pi Imager não encontrado no PC. Baixe em https://www.raspberrypi.com/software/."
                )
            args = f'"{img}"' if img else ""
            _shell_execute_open(exe, args=args)
            return {
                "ok": True,
                "tool": "rpi_imager",
                "executable": str(exe),
                "image_path": str(img) if img else "",
                "explorer_revealed": False,
                "message": (
                    "Raspberry Pi Imager aberto! Escolha a imagem e o cartão SD de destino. "
                    "Se o Windows pedir para formatar partições Linux após gravar, clique em CANCELAR."
                ),
            }

        raise ValueError("Ferramenta inválida. Use 'rufus' ou 'rpi_imager'.")

    def inject_dtb_into_boot(
        self,
        dtb_backup_dir: str,
        boot_root: str,
        allow_mismatch: bool = False,
    ) -> dict[str, Any]:
        """Inject backed-up .dtb files into a newly flashed BOOT partition with strict safety checks."""
        bdir = Path(dtb_backup_dir)
        broot = Path(boot_root)
        compat = analyze_dtb_injection_compatibility(bdir, broot)

        if compat["requires_confirmation"] and not allow_mismatch:
            return {
                "injected": False,
                "needs_confirmation": True,
                "compatibility": compat,
                "injected_files": [],
                "replaced_backup_dir": None,
            }

        # Back up existing .dtb files on the new BOOT partition before overwriting
        existing_dtbs = [p for p in broot.glob("*.dtb") if p.is_file()]
        replaced_dir: Optional[Path] = None
        if existing_dtbs:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            replaced_dir = get_backups_dir() / f"dtb_replaced_{stamp}"
            replaced_dir.mkdir(parents=True, exist_ok=True)
            for ex in existing_dtbs:
                shutil.copy2(ex, replaced_dir / ex.name)

        injected_files: list[str] = []
        for dtb_file in sorted(bdir.glob("*.dtb")):
            if dtb_file.is_file():
                shutil.copy2(dtb_file, broot / dtb_file.name)
                injected_files.append(dtb_file.name)

        return {
            "injected": True,
            "needs_confirmation": False,
            "compatibility": compat,
            "injected_files": injected_files,
            "replaced_backup_dir": str(replaced_dir) if replaced_dir else None,
        }
