"""Extension-point architecture: lets future modules (CRM, quotation generator, WhatsApp
integration, tariff lookup, government/customs connectors, etc.) attach to the running app
without any changes to core files. Phase 1 ships zero real extensions - see README.md in
this package for how each candidate future module would plug in.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget

    from ati.config.settings import AppSettings
    from ati.core.db import DatabaseManager
    from ati.orchestration.search_pipeline import SearchPipeline


@dataclass
class AppContext:
    """Everything an extension needs to attach itself: DB access, current settings, a way
    to build a SearchPipeline, and callbacks to add a sidebar page or a pipeline hook."""

    db: "DatabaseManager"
    settings: "AppSettings"
    pipeline_factory: Callable[[], "SearchPipeline"]
    register_sidebar_page: Callable[[str, Callable[[], "QWidget"]], None]
    register_pipeline_hook: Callable[[str, Callable], None]


class ExtensionModule(ABC):
    """Base class every future extension module implements."""

    name: str
    version: str = "0.1.0"

    @abstractmethod
    def on_register(self, context: AppContext) -> None:
        """Called once at startup for every discovered extension. Use
        context.register_sidebar_page(...) and/or context.register_pipeline_hook(...) here."""

    def get_menu_items(self) -> list[tuple[str, Callable[[], "QWidget"]]]:
        """Optional (label, widget_factory) pairs to add to the sidebar. Default: none."""
        return []

    def get_extension_points(self) -> dict[str, str]:
        """Optional {hook_name: description} map of what this extension attaches to,
        surfaced in Settings -> About for diagnostics."""
        return {}
