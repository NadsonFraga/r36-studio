# R36Studio

Open-source, portable desktop manager for **R36S** retro handheld consoles (supporting both genuine R36S boards and K36 / EmuELEC clones).

## Why R36Studio?

Managing an R36S microSD card on Windows usually requires juggling multiple tools for disk inspection, DTB identification, ROM folder organization, cover art scraping, PortMaster installs, and OS flashing. **R36Studio** brings these workflows into a single portable desktop application with external JSON configuration files so the community can easily contribute new hardware profiles and OS definitions.

## Features (v0.2)

- **Portable Architecture:** Keeps `config.json`, `profiles/`, `database/`, and `backups/` directly next to the app so everything lives cleanly inside a single portable folder.
- **Automatic SD Card Detection & Safe Eject:** Scans removable drives and identifies `BOOT` / `EMUELEC` / `ROCKNIX` / `AMBERELEC` and `EASYROMS` / `EE_ROMS` / `GAMES` / `STORAGE` partitions, supporting both 1-card and 2-card (TF1 + TF2) setups, manual folder selection, and Windows safe eject.
- **Hardware & Clone Diagnostics (DTB Analyzer + Read-Only Linux ext4 Inspector):**
  - Calculates MD5 and SHA-256 hashes of `.dtb` files found on the boot partition (or uploaded offline).
  - Parses embedded Device Tree strings (`rk3326-evb-lp3-v12`, `rf3536`, `gameconsole,r36s`, display panel drivers) to detect **Original vs Clone (K36)** even for unknown factory batches.
  - Inspects the Linux `ext4` root partition in strictly read-only mode to detect exact OS version, configured `es_systems.cfg`, RetroArch cores, and PortMaster environment.
  - Displays an **OS Compatibility Matrix** warning against incompatible firmwares (e.g., preventing black screens on clones) and fetches live GitHub Releases.
  - One-click **DTB & Boot Backup** into `backups/` and copy-paste JSON signature snippet for GitHub PR/Issue submissions.
- **Visual ROM Library & Importer:**
  - Maps systems via external JSON profiles (`profiles/arkos.json`, `profiles/emuelec_clone.json`, `profiles/rocknix.json`, `profiles/amberelec.json`).
  - Validates common issues (such as PlayStation `.bin` files missing matching `.cue` sheets), supports bulk rename preview, and updates EmulationStation `gamelist.xml`.
- **Zero-Config Boxart Scraper:**
  - Automatically downloads game boxart from the public **Libretro Thumbnails** repository without requiring API keys or accounts.
  - Resizes covers cleanly and links them inside `gamelist.xml`.
- **PortMaster Browser & Installer:**
  - Browses the official PortMaster catalog, installs ports directly to the SD card, downloads runtimes, and helps upload required commercial data files.
- **Universal Backup & Restore:**
  - Backs up ROMs, BIOS, saves, themes, ports, and DTB files with cross-OS folder mapping so backups can be restored cleanly across ArkOS, ArkOS4Clone, EmuELEC, ROCKNIX, and AmberELEC.
- **OS Manager, Assisted Flasher & SD Partition Doctor:**
  - Downloads OS release images (including ArkOS, ArkOS4Clone, dArkOS, ROCKNIX, AmberELEC) into `backups/os_images/` and creates read-only compressed OS snapshots (`.img.gz`).
  - Delegates physical disk flashing safely to **Rufus** (with 1-click portable download) or **Raspberry Pi Imager**, automating pre-flash DTB/`boot.ini`/`extlinux.conf` backup, safe `diskpart clean` (with UAC re-verification), and compatibility-checked post-flash DTB injection.
  - Built-in **SD Partition Doctor** inspects real filesystem signatures (`exFAT`/`FAT32`/`NTFS` prioritized before `ext4`), protects Linux `ext4` partitions (ArkOS/ROCKNIX/AmberELEC), unlocks Windows-blocked partitions (`0x11 Hidden FAT12` / wrong GPT GUID / missing drive letter) without data loss, and warns on anomalous SD capacities.

## Roadmap

- **v0.1:** SD detection, Original vs Clone DTB diagnostics & backup, OS compatibility matrix, visual ROM library, ROM importer, and Libretro boxart scraper.
- **v0.2:** Read-only Linux `ext4` inspector, built-in **PortMaster** browser & installer, universal cross-OS backup/restore, and GitHub Releases OS manager.
- **v0.3 (Current):** Assisted OS flashing via **Rufus** / **Raspberry Pi Imager** (replacing custom raw writing), **SD Partition Doctor** (signature-first inspection, non-destructive Windows partition unlocker, safe `diskpart clean`), and full **dArkOS** catalog support.

## Portable Directory Layout

```text
R36Studio/
├── R36Studio.exe          # Portable desktop app (after building)
├── config.json            # User settings & community links
├── profiles/              # Editable OS folder/system profiles (JSON)
├── database/              # DTB signatures & OS compatibility catalog (JSON)
└── backups/               # Automatic timestamped DTB/boot backups
```

## Development Setup

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe r36studio.py
```

Optional CLI flags:
- `--browser`: Opens R36Studio in your default web browser instead of the native desktop WebView window.
- `--restart`: Closes any running R36Studio instance before launching a fresh window.
- `--port 8765`: Choose a specific local API port.

To create a standardized Windows Desktop shortcut (windowless `pythonw.exe` + `--restart` + app icon):

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\create_desktop_shortcut.ps1
```

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest -q
```

## Contributing

Contributions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) to learn how to submit new DTB hashes, add OS profiles, or propose new features.

## License

This project is licensed under the **GNU General Public License v3.0 or later (GPL-3.0-or-later)**. See `https://www.gnu.org/licenses/gpl-3.0.txt` for full license terms.
