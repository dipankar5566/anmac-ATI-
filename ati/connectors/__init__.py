"""Pluggable search/data-source connectors (Tavily, optional Google Places, future sources).

Importing this package registers every built-in connector with the ConnectorRegistry
(see ati.connectors.registry) via the @register_connector decorator on each module.
"""

from ati.connectors import google_places, tavily_search  # noqa: F401  (side-effect: registration)
