"""ati.utils.geo_data: centroid lookup for the Dashboard world map
(ati.gui.widgets.world_map_chart.WorldMapChart) - exact match, the alias table for common
free-text country variants, and the "no guess" behavior for names that don't resolve
(the caller, CompanyRepository.stats_by_country(), counts these as unmapped rather than
silently dropping or mis-plotting them)."""

from __future__ import annotations

from ati.utils.geo_data import (
    list_country_names,
    load_country_centroids,
    load_world_country_shapes,
    resolve_country_centroid,
)


def test_resolve_exact_match():
    assert resolve_country_centroid("United States") == (39.8, -98.6)


def test_resolve_is_case_and_whitespace_insensitive():
    assert resolve_country_centroid("united states") == (39.8, -98.6)
    assert resolve_country_centroid("  United States  ") == (39.8, -98.6)


def test_resolve_common_aliases():
    assert resolve_country_centroid("USA") == resolve_country_centroid("United States")
    assert resolve_country_centroid("UK") == resolve_country_centroid("United Kingdom")
    assert resolve_country_centroid("UAE") == resolve_country_centroid("United Arab Emirates")
    assert resolve_country_centroid("Czechia") == resolve_country_centroid("Czech Republic")


def test_resolve_returns_none_for_unknown_or_empty():
    assert resolve_country_centroid("Narnia") is None
    assert resolve_country_centroid("") is None
    assert resolve_country_centroid(None) is None


def test_every_curated_country_name_has_a_centroid():
    """The 66-country curated list (data/geo/countries.json, used by the GeoSelector) must
    all resolve on the map - a lead found via a specific-country search should never be
    silently unmapped just because the two data files drifted out of sync."""
    centroids = load_country_centroids()
    missing = [name for name in list_country_names() if name not in centroids]
    assert missing == []


def test_load_country_centroids_returns_lat_lon_tuples():
    centroids = load_country_centroids()
    assert len(centroids) > 100
    lat, lon = centroids["United States"]
    assert -90 <= lat <= 90
    assert -180 <= lon <= 180


def test_load_world_country_shapes_returns_polygons_for_recognizable_countries():
    shapes = load_world_country_shapes()
    assert len(shapes) > 150
    by_name = {s["name"]: s for s in shapes}
    us = by_name["United States of America"]
    assert len(us["rings"]) >= 1
    # Every ring is a real closed-able polygon boundary (at least a triangle) of (lon, lat) pairs.
    for ring in us["rings"]:
        assert len(ring) >= 3
        for lon, lat in ring:
            assert -180 <= lon <= 180
            assert -90 <= lat <= 90


def test_load_world_country_shapes_flattens_multipolygons_into_multiple_rings():
    """Angola (mainland + the Cabinda exclave) is a MultiPolygon - each part should
    contribute its own ring rather than being merged or dropped."""
    shapes = load_world_country_shapes()
    angola = next(s for s in shapes if s["name"] == "Angola")
    assert len(angola["rings"]) >= 2
