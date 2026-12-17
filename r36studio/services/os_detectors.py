"""Modular, read-only OS detector registry inspecting BOOT partition markers without UAC."""

from __future__ import annotations

from pathlib import Path
from typing import Any


SELF_SELECTOR_FILES = (
    "dtb_selector_win32.exe",
    "dtb_selector.exe",
    "SELECT MODEL.bat",
    "SELECT MODEL",
    "ScreenFiles",
)
SELF_SELECTOR_DIRS = ("consoles", "dtb/clone", "dtb/soysauce", "dtb/r36s")


def detect_builtin_selectors(boot_root: Path) -> list[str]:
    found: list[str] = []
    if not boot_root.is_dir():
        return found
    for fname in SELF_SELECTOR_FILES:
        if (boot_root / fname).exists():
            found.append(fname)
    for dname in SELF_SELECTOR_DIRS:
        if (boot_root / dname).is_dir():
            found.append(dname + "/")
    return found


def _read_boot_configs_lower(boot_root: Path) -> tuple[str, str]:
    """Return (extlinux_label, combined_lower_text) from extlinux.conf and boot.ini."""
    ext_label = ""
    chunks: list[str] = []

    ext_conf = boot_root / "extlinux" / "extlinux.conf"
    if ext_conf.is_file():
        try:
            txt = ext_conf.read_text(encoding="utf-8", errors="ignore")
            chunks.append(txt.lower())
            for line in txt.splitlines():
                st = line.strip()
                if st.upper().startswith("LABEL "):
                    ext_label = st[6:].strip()
                    break
        except OSError:
            pass

    for rel in ("boot.ini", "config.ini"):
        fp = boot_root / rel
        if fp.is_file():
            try:
                chunks.append(fp.read_text(encoding="utf-8", errors="ignore").lower())
            except OSError:
                pass

    return ext_label, "\n".join(chunks)


def detect_boot_os(boot_root: Path, volume_label: str = "", hardware_family: str = "unknown") -> dict[str, Any]:
    """Inspect BOOT partition markers and return modular OS identification without requiring UAC."""
    upper_label = (volume_label or "").strip().upper()
    selectors = detect_builtin_selectors(boot_root)
    ext_label, cfg_text = _read_boot_configs_lower(boot_root)

    # 1. Squashfs-based mainline / EmuELEC systems (KERNEL + SYSTEM)
    has_kernel_system = (boot_root / "KERNEL").is_file() and (boot_root / "SYSTEM").is_file()
    root_names_lower = {p.name.lower() for p in boot_root.iterdir()} if boot_root.is_dir() else set()

    if upper_label == "EMUELEC" or (has_kernel_system and ("ee_version" in root_names_lower or any("emuelec" in n for n in root_names_lower))):
        return {
            "os_id": "emuelec_clone",
            "os_family": "emuelec",
            "display_name": "EmuELEC",
            "expected_linux_fs": "ext4",
            "builtin_selectors": selectors,
        }

    if upper_label == "ROCKNIX" or "rocknix" in cfg_text or any("rocknix" in n for n in root_names_lower):
        return {
            "os_id": "rocknix_official",
            "os_family": "rocknix",
            "display_name": "ROCKNIX",
            "expected_linux_fs": "ext4",
            "builtin_selectors": selectors,
        }

    if upper_label == "PAN4ELEC" or "pan4elec" in cfg_text or "p4elec" in cfg_text or any("pan4elec" in n or "p4elec" in n for n in root_names_lower):
        return {
            "os_id": "pan4elec",
            "os_family": "pan4elec",
            "display_name": "Pan4ELEC",
            "expected_linux_fs": "ext4",
            "builtin_selectors": selectors,
        }

    if upper_label == "AMBERELEC" or "amberelec" in cfg_text or any("amberelec" in n for n in root_names_lower):
        return {
            "os_id": "amberelec",
            "os_family": "amberelec",
            "display_name": "AmberELEC",
            "expected_linux_fs": "ext4",
            "builtin_selectors": selectors,
        }

    # 2. dArkOS family (BTRFS rootfs — check explicit markers before generic ArkOS)
    has_dtb_selector_exe = (boot_root / "dtb_selector_win32.exe").exists() or (boot_root / "dtb_selector.exe").exists()
    is_darkos_marker = (
        upper_label == "DARKOS"
        or "darkos" in cfg_text
        or "btrfs" in cfg_text
        or any("darkos" in n for n in root_names_lower)
    )
    if is_darkos_marker:
        if has_dtb_selector_exe or (boot_root / "consoles").is_dir():
            return {
                "os_id": "arkos4clone",
                "os_family": "darkos",
                "display_name": "dArkOS4Clone",
                "expected_linux_fs": "btrfs",
                "builtin_selectors": selectors,
            }
        if (boot_root / "dtb" / "soysauce").is_dir() or (boot_root / "SELECT MODEL.bat").exists():
            return {
                "os_id": "darkos_re_r36",
                "os_family": "darkos",
                "display_name": "dArkOSRE-R36",
                "expected_linux_fs": "btrfs",
                "builtin_selectors": selectors,
            }
        return {
            "os_id": "darkos_official",
            "os_family": "darkos",
            "display_name": "dArkOS",
            "expected_linux_fs": "btrfs",
            "builtin_selectors": selectors,
        }

    # 3. ArkOS4Clone / dArkOS4Clone shared BOOT (fail-closed!)
    # Verified on real hardware: lcdyk0517/arkos4clone ships the EXACT SAME BOOT partition files
    # (boot.ini, firstboot.sh, dtb_selector_win32.exe, consoles/) for BOTH ArkOS4Clone (ext4) and
    # dArkOS4Clone (BTRFS) — its own firstboot.sh checks /usr/share/plymouth/themes/text.plymouth
    # on Partition 2 to distinguish them. Without reading Partition 2, os_family MUST stay "unknown"
    # so the Phase 1A dual fail-safe never permits restoring ArkOS boot/dtb onto dArkOS4Clone.
    if has_dtb_selector_exe or (boot_root / "consoles").is_dir():
        return {
            "os_id": "arkos4clone",
            "os_family": "unknown",
            "display_name": "ArkOS4Clone / dArkOS4Clone",
            "expected_linux_fs": "ext4_or_btrfs",
            "builtin_selectors": selectors,
        }

    if ext_label:
        low_ext = ext_label.lower()
        fam = "darkos" if "darkos" in low_ext else ("arkos" if "arkos" in low_ext else "unknown")
        disp = f"{ext_label} (Clone)" if (hardware_family == "clone_k36" and "clone" not in low_ext) else ext_label
        return {
            "os_id": "arkos4clone" if hardware_family == "clone_k36" else "arkos_aeolusux",
            "os_family": fam,
            "display_name": disp,
            "expected_linux_fs": "btrfs" if fam == "darkos" else "ext4",
            "builtin_selectors": selectors,
        }

    if (boot_root / "boot.ini").is_file():
        # Note: bare boot.ini without explicit OS string keeps os_family='arkos' only if 'arkos' appears,
        # otherwise display_name='ArkOS / dArkOS' while os_family='unknown' (fail-safe for restore!).
        has_arkos_word = "arkos" in cfg_text
        return {
            "os_id": "arkos4clone" if hardware_family == "clone_k36" else "arkos_aeolusux",
            "os_family": "arkos" if has_arkos_word else "unknown",
            "display_name": "ArkOS (Clone)" if hardware_family == "clone_k36" else "ArkOS",
            "expected_linux_fs": "ext4",
            "builtin_selectors": selectors,
        }

    return {
        "os_id": "",
        "os_family": "unknown",
        "display_name": "",
        "expected_linux_fs": "unknown",
        "builtin_selectors": selectors,
    }
