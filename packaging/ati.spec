# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Anmac Trade Intelligence (ATI) - produces a single Windows .exe.

Must be run on Windows (PyInstaller does not reliably cross-compile from macOS/Linux).
See packaging/build_instructions.md for the exact commands and current status: this spec
is written and ready, but building the .exe itself is a follow-up step deferred until a
Windows machine is available (see project plan).

Build (from the project root, inside the activated venv, on Windows):
    pyinstaller packaging/ati.spec

Output: dist/ATI.exe
"""

from pathlib import Path

PROJECT_ROOT = Path(SPECPATH).resolve().parent.parent
ICON_PATH = PROJECT_ROOT / "resources" / "icons" / "app_icon.ico"

# Bundle the data files main.py loads at runtime relative to the project root
# (ati.core.db.default_schema_path() and ati.utils.geo_data._countries_path() both resolve
# paths relative to the source tree, which becomes the PyInstaller-extracted temp dir at
# runtime for a one-file build - these entries make sure that resolution still finds them).
datas = [
    (str(PROJECT_ROOT / "data" / "schema.sql"), "data"),
    (str(PROJECT_ROOT / "data" / "geo" / "countries.json"), "data/geo"),
    (str(PROJECT_ROOT / "ati" / "gui" / "theme" / "light.qss"), "ati/gui/theme"),
    (str(PROJECT_ROOT / "ati" / "gui" / "theme" / "dark.qss"), "ati/gui/theme"),
]

a = Analysis(
    [str(PROJECT_ROOT / "main.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "PySide6.QtSvg",
        "matplotlib.backends.backend_qtagg",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="ATI",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    # Falls back to PyInstaller's default icon if resources/icons/app_icon.ico hasn't
    # been added yet - see build_instructions.md for how to add Anmac's branding icon.
    icon=str(ICON_PATH) if ICON_PATH.exists() else None,
)
