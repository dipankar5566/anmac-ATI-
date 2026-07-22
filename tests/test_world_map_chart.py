"""ati.gui.widgets.world_map_chart.WorldMapChart: headless render (new GUI surface, no
compiler check on Qt/matplotlib wiring - see SKILL.md #1), marker color/size encode the
right rows, theme switching flips the sequential score ramp's anchor, and the hover
tooltip shows/hides correctly (nearest-marker hit-testing within a fixed pixel radius)."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ati.gui.widgets.world_map_chart import WorldMapChart  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


class _FakeEvent:
    inaxes = None
    x = None
    y = None


def _row(country="United States", count=5, avg_score=70.0, verified_pct=50.0, lat=39.8, lon=-98.6) -> dict:
    return {"country": country, "count": count, "avg_score": avg_score, "verified_pct": verified_pct, "lat": lat, "lon": lon}


def test_renders_with_no_data(qapp):
    chart = WorldMapChart("dark")
    chart.update_data([], unmapped_count=0)
    chart.show()
    qapp.processEvents()
    assert chart._scatter is None
    chart.close()


def test_renders_real_country_outlines_behind_the_markers(qapp):
    """Regression guard for the "proper world map" upgrade: the background layer must
    actually be drawn (a PatchCollection of country polygons), not just the bare lat/lon
    grid from the earlier bubbles-only version, and it must sit behind the data markers."""
    chart = WorldMapChart("light")
    chart.update_data([_row()])
    chart.show()
    qapp.processEvents()

    from matplotlib.collections import PatchCollection

    collections = [c for c in chart._ax.collections if isinstance(c, PatchCollection)]
    assert len(collections) == 1, "expected exactly one country-outline PatchCollection"
    land_collection = collections[0]
    assert len(land_collection.get_paths()) > 150  # roughly one path per country/ring
    assert land_collection.get_zorder() < chart._scatter.get_zorder(), "land must render behind the markers"
    chart.close()


def test_renders_markers_for_each_row(qapp):
    chart = WorldMapChart("light")
    chart.update_data([_row(country="United States"), _row(country="India", lat=20.6, lon=79.0)])
    chart.show()
    qapp.processEvents()
    assert chart._scatter is not None
    assert len(chart._scatter.get_offsets()) == 2
    chart.close()


def test_title_shows_unmapped_count(qapp):
    chart = WorldMapChart("dark")
    chart.update_data([_row()], unmapped_count=3)
    qapp.processEvents()
    assert "3 leads from unmapped locations" in chart._ax.get_title()
    chart.close()


def test_title_uses_singular_for_one_unmapped_lead(qapp):
    chart = WorldMapChart("dark")
    chart.update_data([_row()], unmapped_count=1)
    qapp.processEvents()
    assert "1 lead from unmapped locations" in chart._ax.get_title()
    chart.close()


def test_hover_near_a_marker_shows_tooltip_with_its_data(qapp):
    chart = WorldMapChart("light")
    chart.update_data([_row(country="United States", count=12, avg_score=78.0, verified_pct=60.0)])
    chart.show()
    qapp.processEvents()

    x_px, y_px = chart._ax.transData.transform((-98.6, 39.8))
    event = _FakeEvent()
    event.inaxes = chart._ax
    event.x, event.y = x_px, y_px
    chart._on_hover(event)

    assert chart._tooltip is not None
    text = chart._tooltip.get_text()
    assert "United States" in text and "12" in text and "78" in text and "60%" in text
    chart.close()


def test_hover_far_from_any_marker_hides_tooltip(qapp):
    chart = WorldMapChart("light")
    chart.update_data([_row()])
    chart.show()
    qapp.processEvents()

    near_event = _FakeEvent()
    near_event.inaxes = chart._ax
    near_event.x, near_event.y = chart._ax.transData.transform((-98.6, 39.8))
    chart._on_hover(near_event)
    assert chart._tooltip is not None

    far_event = _FakeEvent()
    far_event.inaxes = chart._ax
    far_event.x, far_event.y = 2, 2
    chart._on_hover(far_event)
    assert chart._tooltip is None
    chart.close()


def test_hover_outside_the_axes_hides_tooltip(qapp):
    chart = WorldMapChart("light")
    chart.update_data([_row()])
    chart.show()
    qapp.processEvents()

    near_event = _FakeEvent()
    near_event.inaxes = chart._ax
    near_event.x, near_event.y = chart._ax.transData.transform((-98.6, 39.8))
    chart._on_hover(near_event)
    assert chart._tooltip is not None

    outside_event = _FakeEvent()
    outside_event.inaxes = None  # cursor left the axes entirely
    outside_event.x, outside_event.y = 50, 50
    chart._on_hover(outside_event)
    assert chart._tooltip is None
    chart.close()


def test_higher_score_is_darker_in_light_theme_and_lighter_in_dark_theme(qapp):
    """Sequential ramp direction: light theme keeps the published light->dark==low->high
    ramp; dark theme flips it (per the dataviz skill's color-formula "flips anchor in
    dark") so low values still recede into the (now dark) surface."""
    low = _row(country="Low", count=1, avg_score=10.0, lat=0, lon=-100)
    high = _row(country="High", count=1, avg_score=90.0, lat=0, lon=100)

    light_chart = WorldMapChart("light")
    light_chart.update_data([low, high])
    qapp.processEvents()
    light_colors = light_chart._scatter.get_facecolors()
    # Lower score should be lighter (higher RGB channel values) than the higher score in light mode.
    assert sum(light_colors[0][:3]) > sum(light_colors[1][:3])
    light_chart.close()

    dark_chart = WorldMapChart("dark")
    dark_chart.update_data([low, high])
    qapp.processEvents()
    dark_colors = dark_chart._scatter.get_facecolors()
    # Flipped: lower score should be darker (lower RGB channel values) than the higher score in dark mode.
    assert sum(dark_colors[0][:3]) < sum(dark_colors[1][:3])
    dark_chart.close()


def test_set_theme_redraws_without_error(qapp):
    chart = WorldMapChart("dark")
    chart.update_data([_row()])
    chart.show()
    qapp.processEvents()
    chart.set_theme("light")
    qapp.processEvents()
    assert chart._theme == "light"
    chart.close()
