"""Connector registration: a name -> class map populated by @register_connector, so
ati.orchestration.search_pipeline can resolve the active connector list purely from
AppSettings.enabled_connectors without importing every connector module by hand.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ati.connectors.base import SearchConnector

_REGISTRY: dict[str, type["SearchConnector"]] = {}


def register_connector(name: str):
    """Class decorator: @register_connector("tavily") registers a SearchConnector subclass."""

    def decorator(cls: type["SearchConnector"]) -> type["SearchConnector"]:
        _REGISTRY[name] = cls
        return cls

    return decorator


class ConnectorRegistry:
    @staticmethod
    def available() -> dict[str, type["SearchConnector"]]:
        return dict(_REGISTRY)

    @staticmethod
    def get(name: str) -> type["SearchConnector"] | None:
        return _REGISTRY.get(name)
