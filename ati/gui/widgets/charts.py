"""Dashboard chart widgets: matplotlib canvases embedded via FigureCanvasQTAgg, re-themed
to match the active light/dark palette (see ati.gui.theme.theme_manager). BaseChart is
shared with ati.gui.widgets.world_map_chart.WorldMapChart - not module-private since it's
reused across files.
"""

from __future__ import annotations

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure

from ati.gui.theme.theme_manager import chart_palette


class BaseChart(FigureCanvasQTAgg):
    # Subclasses that want a different aspect ratio (e.g. WorldMapChart, which wants to be
    # wide rather than the other charts' roughly-square default) override this class attribute.
    FIGSIZE: tuple[float, float] = (4, 3)

    def __init__(self, theme: str, parent=None) -> None:
        self._figure = Figure(figsize=self.FIGSIZE, tight_layout=True)
        super().__init__(self._figure)
        if parent is not None:
            self.setParent(parent)
        self._ax = self._figure.add_subplot(111)
        self._palette = chart_palette(theme)

    def set_theme(self, theme: str) -> None:
        self._palette = chart_palette(theme)
        self._style_axes()
        self.draw()

    def _style_axes(self) -> None:
        p = self._palette
        self._figure.set_facecolor(p["figure_bg"])
        self._ax.set_facecolor(p["axes_bg"])
        self._ax.tick_params(colors=p["text"])
        for spine in self._ax.spines.values():
            spine.set_color(p["grid"])
        self._ax.title.set_color(p["text"])
        self._ax.xaxis.label.set_color(p["text"])
        self._ax.yaxis.label.set_color(p["text"])


class ScoreHistogram(BaseChart):
    def update_data(self, buckets: list[tuple[int, int]]) -> None:
        self._ax.clear()
        if buckets:
            labels = [f"{bucket}-{bucket + 9}" for bucket, _ in buckets]
            values = [count for _, count in buckets]
            self._ax.bar(labels, values, color=self._palette["accent"])
        self._ax.set_title("Lead Score Distribution")
        self._ax.tick_params(axis="x", rotation=45)
        self._style_axes()
        self.draw()


class TopCountriesBar(BaseChart):
    def update_data(self, countries: list[tuple[str, int]]) -> None:
        self._ax.clear()
        if countries:
            labels = [country for country, _ in reversed(countries)]
            values = [count for _, count in reversed(countries)]
            self._ax.barh(labels, values, color=self._palette["accent"])
        self._ax.set_title("Top Countries")
        self._style_axes()
        self.draw()


class SourceBreakdownPie(BaseChart):
    def update_data(self, breakdown: list[tuple[str, int]]) -> None:
        self._ax.clear()
        if breakdown:
            labels = [source for source, _ in breakdown]
            values = [count for _, count in breakdown]
            self._ax.pie(
                values, labels=labels, autopct="%1.0f%%",
                textprops={"color": self._palette["text"]},
            )
        self._ax.set_title("Leads by Source")
        self._style_axes()
        self.draw()
