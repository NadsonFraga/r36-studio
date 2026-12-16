# Contributing to R36Studio

Thank you for helping improve **R36Studio** for the R36S handheld community!

## Easy Ways to Contribute (No Python Required)

### 1. Submit an Unknown DTB Signature (Original or Clone Panel)
If R36Studio detects your `.dtb` file as an unknown MD5 hash:
1. Open the **Hardware & Diagnostics** tab in R36Studio.
2. Click **Copy PR Snippet** on the detected `.dtb` card.
3. Add the JSON entry to `database/dtb_signatures.json` under `known_hashes` and open a Pull Request (or paste it into a GitHub Issue).

### 2. Add or Improve an OS Profile
All emulator folder mappings live in `profiles/*.json`:
- `profiles/arkos.json`
- `profiles/emuelec_clone.json`
- `profiles/rocknix.json`
- `profiles/amberelec.json`

To add a new system or firmware profile, copy an existing JSON file, update `boot_labels`, `rom_labels`, `folder`, `extensions`, and `libretro_system`, and open a Pull Request.

## Code Contributions

1. Fork the repository and create a feature branch (`git checkout -b feat/your-feature`).
2. Keep all source code, identifiers, filenames, logs, and documentation in English.
3. Run the test suite before submitting:
   ```powershell
   .\.venv\Scripts\python.exe -m pytest
   ```
4. Open a Pull Request describing your changes and how you tested them.
