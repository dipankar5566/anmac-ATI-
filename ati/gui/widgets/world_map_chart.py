"""Dashboard world map: real country outlines (data/geo/world_countries.geojson, vendored
from the python-visualization/folium project's example data - see
ati.utils.geo_data.load_world_country_shapes) as a background layer, with a marker per
country at its approximate centroid (ati.utils.geo_data.resolve_country_centroid) on top.

Color = average lead score (sequential, one hue light->dark, per the dataviz skill's
color-formula: magnitude gets a sequential ramp, never a rainbow). Size = lead count
(sqrt-scaled so one large country doesn't dwarf the rest). Verified-contact % is shown only
in the hover tooltip, not as a third visual channel - color and size already spend the two
available encodings.
"""

from __future__ import annotations

import math

from matplotlib.collections import PatchCollection
from matplotlib.colors import LinearSegmentedColormap, Normalize
from matplotlib.patches import Polygon as MplPolygon

from ati.config.constants import THEME_DARK
from ati.gui.theme.theme_manager import chart_palette
from ati.gui.widgets.charts import BaseChart
from ati.utils.geo_data import load_world_country_shapes

# Sequential "blue" ramp, steps 100->700, light->dark (dataviz skill references/palette.md).
# Documented-palette-only: every stop here is one of that ramp's published hex steps, none
# invented. Light mode uses it as published (low score recedes toward the white surface,
# high score is the darkest/most saturated step). Dark mode "flips anchor" (per the skill's
# color-formula table) since the *dark* surface is what low values should recede into now -
# reversing the same ramp does that without inventing new hex values.
_SEQUENTIAL_BLUE_LIGHT_TO_DARK = [
    "#cde2fb", "#b7d3f6", "#9ec5f4", "#86b6ef", "#6da7ec", "#5598e7",
    "#3987e5", "#2a78d6", "#256abf", "#1c5cab", "#184f95", "#104281", "#0d366b",
]

_MIN_MARKER_AREA = 60.0   # points^2 - keeps single-lead countries clearly visible/hittable
_MAX_MARKER_AREA = 900.0
_HOVER_HIT_RADIUS_PX = 24  # dataviz skill: "give each point a transparent hit area of at least 24px"


def _score_colormap(theme: str) -> LinearSegmentedColormap:
    hex_stops = _SEQUENTIAL_BLUE_LIGHT_TO_DARK
    if theme == THEME_DARK:
        hex_stops = list(reversed(hex_stops))
    return LinearSegmentedColormap.from_list("lead_score_sequential", hex_stops)


def _marker_area(count: int, max_count: int) -> float:
    if max_count <= 0:
        return _MIN_MARKER_AREA
    fraction = math.sqrt(count) / math.sqrt(max_count)
    return _MIN_MARKER_AREA + fraction * (_MAX_MARKER_AREA - _MIN_MARKER_AREA)


class WorldMapChart(BaseChart):
    FIGSIZE = (10, 4.2)  # wide, full-width row below the other three charts - see DashboardPage

    def __init__(self, theme: str, parent=None) -> None:
        super().__init__(theme, parent)
        self._theme = theme
        self._rows: list[dict] = []
        self._unmapped_count = 0
        self._scatter = None
        self._tooltip = None
        self._hovered_index: int | None = None
        self.mpl_connect("motion_notify_event", self._on_hover)

    def update_data(self, rows: list[dict], unmapped_count: int = 0) -> None:
        self._rows = rows
        self._unmapped_count = unmapped_count
        self._hovered_index = None
        self._redraw()

    def set_theme(self, theme: str) -> None:
        # Overrides BaseChart.set_theme (rather than just calling _style_axes()) because
        # the score color ramp direction itself depends on the theme (see _score_colormap's
        # "flips anchor in dark" comment), not just axis chrome colors.
        self._theme = theme
        self._palette = chart_palette(theme)
        self._redraw()

    def _redraw(self) -> None:
        self._ax.clear()
        self._tooltip = None
        self._scatter = None
        p = self._palette

        self._ax.set_xlim(-180, 180)
        self._ax.set_ylim(-90, 90)
        self._ax.set_xticks(range(-180, 181, 30))
        self._ax.set_yticks(range(-90, 91, 30))
        self._ax.set_aspect("equal")

        # Country outlines, zorder 1 (below gridlines and the data markers). Reuses the
        # theme's own "grid" color (a light fill + a slightly stronger border) rather than
        # inventing a new "land" hex - documented-palette-only, per the dataviz skill.
        land_patches = [
            MplPolygon(ring, closed=True)
            for shape in load_world_country_shapes()
            for ring in shape["rings"]
            if len(ring) >= 3
        ]
        if land_patches:
            self._ax.add_collection(PatchCollection(
                land_patches, facecolor=p["grid"], edgecolor=p["grid"],
                linewidths=0.5, alpha=0.45, zorder=1,
            ))

        self._ax.grid(True, color=p["grid"], linewidth=0.6, alpha=0.6, zorder=2)
        # Equator / prime meridian: a slightly stronger recessive line, not a bold one -
        # orientation cue only, never competing with the data ink.
        self._ax.axhline(0, color=p["grid"], linewidth=1.1, alpha=0.9, zorder=2)
        self._ax.axvline(0, color=p["grid"], linewidth=1.1, alpha=0.9, zorder=2)

        if self._rows:
            max_count = max(r["count"] for r in self._rows)
            lons = [r["lon"] for r in self._rows]
            lats = [r["lat"] for r in self._rows]
            sizes = [_marker_area(r["count"], max_count) for r in self._rows]
            scores = [r["avg_score"] for r in self._rows]
            cmap = _score_colormap(self._theme)
            self._scatter = self._ax.scatter(
                lons, lats, s=sizes, c=scores, cmap=cmap, norm=Normalize(vmin=0, vmax=100),
                edgecolors=p["axes_bg"], linewidths=1.2, zorder=3,
            )

        title = "Leads by Country"
        if self._unmapped_count:
            noun = "lead" if self._unmapped_count == 1 else "leads"
            title += f"  ({self._unmapped_count} {noun} from unmapped locations)"
        self._ax.set_title(title, fontsize=9)
        self._ax.set_xlabel("")
        self._ax.set_ylabel("")
        self._style_axes()
        self.draw()

    # -- hover tooltip ----------------------------------------------------------------

    def _on_hover(self, event) -> None:
        if self._scatter is None or event.inaxes != self._ax or event.x is None:
            self._hide_tooltip()
            return

        nearest_index = self._nearest_within_radius(event)
        if nearest_index is None:
            self._hide_tooltip()
            return
        if nearest_index == self._hovered_index:
            return
        self._hovered_index = nearest_index
        self._show_tooltip(nearest_index)

    def _nearest_within_radius(self, event) -> int | None:
        # Nearest-point matching within a generous fixed hit radius (not pixel-perfect on
        # the dot) - the dataviz skill's interaction guidance for scatter/bubble hover:
        # "give each point a transparent hit area... the pointer only has to be closest,
        # not dead-center."
        if not self._rows:
            return None
        offsets = self._scatter.get_offsets()
        best_index, best_dist = None, _HOVER_HIT_RADIUS_PX
        for i, (lon, lat) in enumerate(offsets):
            x_px, y_px = self._ax.transData.transform((lon, lat))
            dist = math.hypot(x_px - event.x, y_px - event.y)
            if dist <= best_dist:
                best_index, best_dist = i, dist
        return best_index

    def _show_tooltip(self, index: int) -> None:
        row = self._rows[index]
        text = (
            f"{row['country']}\n"
            f"Leads: {row['count']}\n"
            f"Avg score: {row['avg_score']:.0f}\n"
            f"Verified contacts: {row['verified_pct']:.0f}%"
        )
        p = self._palette
        if self._tooltip is not None:
            self._tooltip.remove()
        self._tooltip = self._ax.annotate(
            text, xy=(row["lon"], row["lat"]), xytext=(12, 12), textcoords="offset points",
            fontsize=8, color=p["text"],
            bbox={"boxstyle": "round,pad=0.4", "fc": p["axes_bg"], "ec": p["grid"], "alpha": 0.95},
            zorder=5,
        )
        self.draw_idle()

    def _hide_tooltip(self) -> None:
        if self._hovered_index is None and self._tooltip is None:
            return
        self._hovered_index = None
        if self._tooltip is not None:
            self._tooltip.remove()
            self._tooltip = None
        self.draw_idle()
