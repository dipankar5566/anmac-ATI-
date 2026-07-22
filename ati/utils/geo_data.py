"""Loads data/geo/countries.json and exposes country/state lookups for the GUI's
GeoSelector widget and for best-effort country-mention detection during extraction. Also
loads data/geo/country_centroids.json for the Dashboard world map
(ati.gui.widgets.world_map_chart.WorldMapChart) - a separate, broader dataset since
Company.country can hold free-text/AI-extracted values from a Worldwide search, not just
the 66-country curated list countries.json covers for the GeoSelector. And
data/geo/world_countries.geojson for that same map's background country outlines.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path


def _countries_path() -> Path:
    # data/geo/countries.json lives three levels above this file (ati/utils/geo_data.py).
    return Path(__file__).resolve().parents[2] / "data" / "geo" / "countries.json"


def _centroids_path() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "geo" / "country_centroids.json"


def _world_shapes_path() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "geo" / "world_countries.geojson"


@lru_cache(maxsize=1)
def load_countries() -> list[dict]:
    with _countries_path().open(encoding="utf-8") as f:
        data = json.load(f)
    return data["countries"]


def list_country_names() -> list[str]:
    return [c["name"] for c in load_countries()]


def list_states(country_name: str) -> list[str]:
    for country in load_countries():
        if country["name"] == country_name:
            return country.get("states", [])
    return []


# Common name variants seen in AI-extracted/free-text country values that don't exactly
# match a data/geo/country_centroids.json key - mapped to the canonical key. Best-effort,
# not exhaustive: a name that isn't here (or in the centroids file itself) is simply
# reported as "unmapped" by resolve_country_centroid() rather than guessed at.
_COUNTRY_ALIASES: dict[str, str] = {
    "usa": "United States",
    "us": "United States",
    "u.s.": "United States",
    "u.s.a.": "United States",
    "united states of america": "United States",
    "uk": "United Kingdom",
    "u.k.": "United Kingdom",
    "great britain": "United Kingdom",
    "britain": "United Kingdom",
    "england": "United Kingdom",
    "uae": "United Arab Emirates",
    "u.a.e.": "United Arab Emirates",
    "korea, south": "South Korea",
    "republic of korea": "South Korea",
    "korea, north": "North Korea",
    "dprk": "North Korea",
    "czechia": "Czech Republic",
    "russian federation": "Russia",
    "viet nam": "Vietnam",
    "lao pdr": "Laos",
    "syrian arab republic": "Syria",
    "united republic of tanzania": "Tanzania",
    "burma": "Myanmar",
    "drc": "Democratic Republic of the Congo",
    "dr congo": "Democratic Republic of the Congo",
    "congo-kinshasa": "Democratic Republic of the Congo",
    "congo, democratic republic of the": "Democratic Republic of the Congo",
    "congo-brazzaville": "Republic of the Congo",
    "congo, republic of the": "Republic of the Congo",
    "fyrom": "North Macedonia",
    "macedonia (fyrom)": "North Macedonia",
    "holland": "Netherlands",
    "swaziland": "Eswatini",
    "east timor": "Timor-Leste",
    "cabo verde": "Cape Verde",
    "bosnia": "Bosnia and Herzegovina",
    "hong kong sar": "Hong Kong",
    "taiwan, china": "Taiwan",
    "republic of ireland": "Ireland",
    "south korea (republic of korea)": "South Korea",
}


@lru_cache(maxsize=1)
def load_country_centroids() -> dict[str, tuple[float, float]]:
    with _centroids_path().open(encoding="utf-8") as f:
        data = json.load(f)
    return {name: (lat, lon) for name, (lat, lon) in data["centroids"].items()}


@lru_cache(maxsize=1)
def _normalized_centroid_lookup() -> dict[str, tuple[float, float]]:
    """Case/whitespace-insensitive index over both the canonical centroid names and the
    alias table, built once and cached - resolve_country_centroid() does a single dict
    lookup per call instead of re-normalizing the whole dataset every time."""
    centroids = load_country_centroids()
    lookup: dict[str, tuple[float, float]] = {name.strip().casefold(): v for name, v in centroids.items()}
    for alias, canonical in _COUNTRY_ALIASES.items():
        if canonical in centroids:
            lookup[alias] = centroids[canonical]
    return lookup


def resolve_country_centroid(country_name: str | None) -> tuple[float, float] | None:
    """Best-effort (lat, lon) for a Company.country value: exact match against
    country_centroids.json first, then the alias table, else None (the caller - see
    CompanyRepository.stats_by_country() - counts these as "unmapped" rather than guessing)."""
    if not country_name:
        return None
    return _normalized_centroid_lookup().get(country_name.strip().casefold())


@lru_cache(maxsize=1)
def load_world_country_shapes() -> list[dict]:
    """Country boundary polygons for the Dashboard world map's background layer
    (ati.gui.widgets.world_map_chart.WorldMapChart) - data/geo/world_countries.geojson,
    plain GeoJSON (177 countries), vendored from the python-visualization/folium project's
    example data (MIT-licensed; the boundary data itself traces back to public-domain
    sources). Returns [{"name": str, "rings": [[(lon, lat), ...], ...]}] - one ring per
    polygon part, so a MultiPolygon country (e.g. an archipelago) contributes multiple
    rings. Only each part's exterior boundary is kept - interior holes (small lakes,
    enclaves) are dropped, since this is a small dashboard widget giving geographic
    context, not a precision cartographic tool."""
    with _world_shapes_path().open(encoding="utf-8") as f:
        data = json.load(f)

    shapes: list[dict] = []
    for feature in data["features"]:
        name = feature["properties"].get("name", "")
        geometry = feature["geometry"]
        polygons = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
        rings = [
            [(lon, lat) for lon, lat in polygon[0]]  # first ring per part = exterior boundary
            for polygon in polygons if polygon
        ]
        shapes.append({"name": name, "rings": rings})
    return shapes
