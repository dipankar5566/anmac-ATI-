# Building ATI

This project was developed and tested on macOS (PySide6 runs the same on Windows, macOS,
and Linux). Producing the final Windows `.exe` requires an actual Windows machine or a
Windows CI runner - PyInstaller does not reliably cross-compile from macOS. That build step
is intentionally **not** part of this phase's deliverable; it's a documented follow-up for
whenever a Windows PC is available. Everything below is ready to run as-is once you're on
Windows.

## Option A: Run from source (no build step, works today on Windows)

1. Install Python 3.11 or later from [python.org](https://www.python.org/downloads/) -
   during install, check "Add python.exe to PATH".
2. Open a Command Prompt in the project folder (the one containing `main.py`).
3. Create and activate a virtual environment:
   ```
   python -m venv .venv
   .venv\Scripts\activate
   ```
4. Install dependencies:
   ```
   pip install -r requirements.txt
   ```
5. Run the app:
   ```
   python main.py
   ```

The first launch creates `%APPDATA%\ATI\` (database, logs, and - only if your Windows
account has no usable credential store - an encrypted secrets file). You'll be prompted to
enter API keys under Settings before your first search; see the main `README.md` for how to
get them.

## Option B: Build a standalone `ATI.exe`

Do this once you're set up per Option A (same venv, same installed dependencies), on Windows:

1. Install the packaging dependency:
   ```
   pip install -r requirements-dev.txt
   ```
   (this includes `pyinstaller`; `requirements.txt` alone doesn't).
2. From the project root:
   ```
   pyinstaller packaging\ati.spec
   ```
3. The finished executable is at `dist\ATI.exe`. It can be copied anywhere and run without
   Python installed - it's fully self-contained.

### Notes

- The build must be run on Windows to produce a Windows executable.
- First cold start of the built `.exe` is a few seconds slower than `python main.py`, since
  a one-file PyInstaller build unpacks itself to a temp directory on every launch. This is
  a deliberate trade-off for "one single .exe to double-click" over a faster-starting
  one-folder build.
- To add Anmac's branding icon: drop a `.ico` file at `resources/icons/app_icon.ico` before
  running `pyinstaller` - `packaging/ati.spec` picks it up automatically if present, and
  falls back to PyInstaller's default icon otherwise.
- If Windows Defender or another antivirus flags the freshly-built `.exe` on first run,
  that's a common (if annoying) false positive for PyInstaller-built executables that
  haven't built up reputation yet - it is not a sign anything is wrong with the build.
  Adding an exclusion for `dist\ATI.exe` resolves it.
- Re-run `pyinstaller packaging\ati.spec` any time after changing code to rebuild.
