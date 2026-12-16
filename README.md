# R36Studio

Open-source, portable desktop manager for **R36S** retro handheld consoles (supporting both genuine R36S boards and K36 / EmuELEC clones).

## Why R36Studio?

Managing an R36S microSD card on Windows usually requires juggling multiple tools for disk inspection, DTB identification, ROM folder organization, cover art scraping, PortMaster installs, and OS flashing. **R36Studio** brings these workflows into a single portable desktop application with external JSON configuration files so the community can easily contribute new hardware profiles and OS definitions.

## Features (v0.1 MVP)

- **Portable Architecture:** Keeps `config.json`, `profiles/`, `database/`, and `backups/` directly next to the executable so everything lives cleanly inside a single `.zip` folder.
- **Automatic SD Card Detection:** Scans removable drives and identifies `BOOT` / `EMUELEC` / `ROCKNIX` / `AMBERELEC` and `EASYROMS` / `EE_ROMS` / `GAMES` / `STORAGE` partitions, supporting both 1-card and 2-card (TF1 + TF2) setups, plus manual folder selection.
- **Hardware & Clone Diagnostics (DTB Analyzer):**
  - Calculates MD5 and SHA-256 hashes of `.dtb` files found on the boot partition.
  - Parses embedded Device Tree strings (`rk3326-evb-lp3-v12`, `rf3536`, `gameconsole,r36s`, display panel drivers) to detect **Original vs Clone (K36)** even for unknown factory batches.
  - Displays an **OS Compatibility Matrix** warning against incompatible firmwares (e.g., preventing black screens on clones).
  - One-click **DTB & Boot Backup** into `backups/`.
  - Generates a copy-paste JSON signature snippet so users can submit unknown DTBs via GitHub PR/Issue.
- **Visual ROM Library & Importer:**
  - Maps systems via external JSON profiles (`profiles/arkos.json`, `profiles/emuelec_clone.json`, `profiles/rocknix.json`, `profiles/amberelec.json`).
  - Validates common issues (such as PlayStation `.bin` files missing matching `.cue` sheets).
  - Imports ROMs directly to the correct system folder and updates EmulationStation `gamelist.xml`.
- **Zero-Config Boxart Scraper:**
  - Automatically downloads game boxart from the public **Libretro Thumbnails** repository without requiring API keys or accounts.
  - Resizes covers cleanly and links them inside `gamelist.xml`.

## Roadmap

- **v0.1 (Current):** SD detection, Original vs Clone DTB diagnostics & backup, OS compatibility matrix, visual ROM library, ROM importer, and Libretro boxart scraper.
- **v0.2:** Built-in **PortMaster** browser & one-click installer (reading the official PortMaster catalog JSON and guiding PC data file drops).
- **v0.3:** Integrated **OS Flasher** (`.img` / `.img.xz` writer with UAC elevation, automatic post-flash DTB injection, and Windows drive-letter assignment for `EASYROMS`).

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

## Building the Portable ZIP Release

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller
.\.venv\Scripts\python.exe build\build_portable.py
```

The portable folder and `.zip` archive will be generated under `build/output/`.

## Contributing

Contributions are welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) to learn how to submit new DTB hashes, add OS profiles, or propose new features.

## License

This project is licensed under the **GNU General Public License v3.0 or later (GPL-3.0-or-later)**. See `https://www.gnu.org/licenses/gpl-3.0.txt` for full license terms.
