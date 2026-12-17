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
- **OS Manager & Snapshots:**
  - Downloads OS release images into `backups/os_images/`, creates compressed OS partition snapshots, and manages hardware-compatible firmware workflows.

## Roadmap

- **v0.1:** SD detection, Original vs Clone DTB diagnostics & backup, OS compatibility matrix, visual ROM library, ROM importer, and Libretro boxart scraper.
- **v0.2 (Current):** Read-only Linux `ext4` inspector, built-in **PortMaster** browser & installer, universal cross-OS backup/restore, and GitHub Releases OS manager.
- **v0.3 (Next):** Native integration with **Raspberry Pi Imager (`rpi-imager --cli`)** (plus optional Rufus launcher), post-first-boot **Windows SD Partition Diagnostics & Unlocker** (GPT/MBR Type ID/GUID inspection and drive-letter recovery), suspicious SD capacity detector, and full **dArkOS** catalog support.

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
- `--port 8765`: Choose a specific local API port.

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest -q
```

## Contributing

Contributions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) to learn how to submit new DTB hashes, add OS profiles, or propose new features.

## License

This project is licensed under the **GNU General Public License v3.0 or later (GPL-3.0-or-later)**. See `https://www.gnu.org/licenses/gpl-3.0.txt` for full license terms.
