"""Applies the light/dark QSS stylesheet to the whole app. Also exposes the current
palette's key colors so the matplotlib dashboard charts can be re-themed to match instead
of clashing with a dark (or light) window.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from ati.config.constants import THEME_DARK, THEME_LIGHT

_THEME_DIR = Path(__file__).resolve().parent

CHART_PALETTES: dict[str, dict[str, str]] = {
    THEME_LIGHT: {
        "figure_bg": "#f5f6f8", "axes_bg": "#ffffff", "text": "#1c1e21",
        "grid": "#e1e4e8", "accent": "#2f6feb",
    },
    THEME_DARK: {
        "figure_bg": "#1e2126", "axes_bg": "#22252b", "text": "#e6e6e6",
        "grid": "#33383f", "accent": "#3574f0",
    },
}


def stylesheet_for(theme: str) -> str:
    filename = "dark.qss" if theme == THEME_DARK else "light.qss"
    return (_THEME_DIR / filename).read_text(encoding="utf-8")


def apply_theme(app: QApplication, theme: str) -> None:
    app.setStyleSheet(stylesheet_for(theme))


def chart_palette(theme: str) -> dict[str, str]:
    return CHART_PALETTES.get(theme, CHART_PALETTES[THEME_LIGHT])
