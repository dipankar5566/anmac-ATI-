"""Dashboard page: summary stat cards + lead score distribution, top countries, and
source-breakdown charts (CompanyRepository.stats()), plus a world map of leads by country
(CompanyRepository.stats_by_country()).
"""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ati.core.repository import ApiUsageRepository, CompanyRepository, SettingsRepository
from ati.gui.widgets.charts import ScoreHistogram, SourceBreakdownPie, TopCountriesBar
from ati.gui.widgets.world_map_chart import WorldMapChart


def _stat_card(label: str, value: str) -> QWidget:
    card = QWidget()
    card.setObjectName("Card")
    layout = QVBoxLayout(card)
    value_label = QLabel(value)
    value_label.setObjectName("StatValue")
    text_label = QLabel(label)
    text_label.setObjectName("StatLabel")
    layout.addWidget(value_label)
    layout.addWidget(text_label)
    return card


class DashboardPage(QWidget):
    def __init__(
        self,
        company_repo: CompanyRepository,
        usage_repo: ApiUsageRepository,
        settings_repo: SettingsRepository,
        theme: str,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._company_repo = company_repo
        self._usage_repo = usage_repo
        self._settings_repo = settings_repo

        outer = QVBoxLayout(self)
        title = QLabel("Dashboard")
        title.setStyleSheet("font-size: 20px; font-weight: 700;")
        outer.addWidget(title)

        self._cards_row = QHBoxLayout()
        outer.addLayout(self._cards_row)

        charts_row = QHBoxLayout()
        self._score_chart = ScoreHistogram(theme)
        self._countries_chart = TopCountriesBar(theme)
        self._source_chart = SourceBreakdownPie(theme)
        charts_row.addWidget(self._score_chart)
        charts_row.addWidget(self._countries_chart)
        charts_row.addWidget(self._source_chart)
        # Stretch factor 1: without an explicit claim on leftover vertical space, Qt was
        # inserting it as a gap above the stat cards instead of giving it to the charts
        # (the same class of bug fixed in ResultsPage's title/splitter layout).
        outer.addLayout(charts_row, 1)

        # The map gets its own full-width row below the other three - it wants more
        # horizontal room than a quarter of the charts_row would give it.
        self._map_chart = WorldMapChart(theme)
        outer.addWidget(self._map_chart, 1)

        self.refresh()

    def refresh(self) -> None:
        stats = self._company_repo.stats()
        while self._cards_row.count():
            item = self._cards_row.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # setParent(None) detaches it from the visual hierarchy immediately;
                # deleteLater() alone only schedules destruction for later, so an old
                # card taken out of the (now-unmanaged) layout would keep rendering at
                # its stale position/size until Qt got around to the deferred deletion -
                # visible as duplicate stat cards whenever refresh() runs more than once
                # (which it does: once in __init__, again when the initial nav selection
                # fires _on_nav_changed -> refresh()).
                widget.setParent(None)
                widget.deleteLater()

        daily_budget = self._settings_repo.get("daily_budget_usd", 1.0)
        spent_today = self._usage_repo.spend_today()

        self._cards_row.addWidget(_stat_card("Total Leads", str(stats["total_companies"])))
        self._cards_row.addWidget(_stat_card("Average Score", f"{stats['avg_score']:.0f}"))
        self._cards_row.addWidget(_stat_card("Spend Today", f"${spent_today:.2f} / ${daily_budget:.2f}"))

        self._score_chart.update_data(stats["score_distribution"])
        self._countries_chart.update_data(stats["top_countries"])

        source_counts: dict[str, int] = {}
        for company in self._company_repo.list_leads(limit=2000, with_related=True):
            for source in company.sources:
                source_counts[source.connector_name] = source_counts.get(source.connector_name, 0) + 1
        self._source_chart.update_data(sorted(source_counts.items(), key=lambda kv: -kv[1])[:6])

        by_country = self._company_repo.stats_by_country()
        self._map_chart.update_data(by_country["rows"], by_country["unmapped_count"])

    def set_theme(self, theme: str) -> None:
        self._score_chart.set_theme(theme)
        self._countries_chart.set_theme(theme)
        self._source_chart.set_theme(theme)
        self._map_chart.set_theme(theme)
