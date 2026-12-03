"""Azure Maps Static Image — render a small per-route reference map.

Uses the **Get Map Static Image v2** endpoint (a single PNG, GET-friendly
URL, no SDK). Pins are numbered in route sequence; a straight polyline
connects stops in order. Both wear the Acme palette: blue pins with
white numbers, a red route line.

This is intentionally NOT a road-snapped route — that would cost an
extra Route Directions call per route. Driver-schedule maps are
reference imagery for orientation (where the loop runs, which stop is
which), not turn-by-turn navigation.

The single public function :func:`fetch_route_static_map_png` returns
``None`` on every failure mode (no key, no stop coordinates, HTTP error,
URL too long, etc.) so the exporter falls back to a no-image workbook
without breaking.

Caching: results are memoised per ``(route signature, width, height)``
for the process lifetime. Two callers in the same request (manifest +
driver schedule) share the same PNG instead of double-billing Azure
Maps.

API note (2026-06-05): the v2 Static Image endpoint (api-version
2024-04-01) rejects ``bbox`` combined with ``width``/``height`` — it
forces an explicit ``center`` + ``zoom`` when the caller wants a
specific output size. We compute zoom ourselves from the stops' bounding
box; otherwise the image either picks an awkward extent or 400s.
"""
from __future__ import annotations

import logging
import math

import httpx

from ..config import settings
from ..models import Route
from . import branding as brand

log = logging.getLogger("export.route_map")

_STATIC_MAP_URL = "https://atlas.microsoft.com/map/static"
_API_VERSION = "2024-04-01"
_TIMEOUT_SECONDS = 8.0

# Azure Maps Static Image GET URL caps at ~16 KiB in our observed deploys
# (atlas frontends + intermediate proxies). 30 numbered pins + a 30-vertex
# polyline lands ~1.4 KiB so we have plenty of headroom; cap at 50 for
# safety on very long routes.
_MAX_PINS = 50

# Tile math constants. The static image API (2024-04-01) draws the world as one
# 512-px tile at zoom 0 (checked live: 91 px per degree of longitude at zoom 6);
# each zoom doubles linear resolution. Used to derive a zoom level from a
# desired lon/lat span + image dimensions.
_TILE_SIZE_PX = 512
_MAX_ZOOM = 18  # API hard limit
_MIN_ZOOM = 1


def _compute_center_zoom(
    stops: list,
    width: int,
    height: int,
    *,
    padding_factor: float = 1.5,
) -> tuple[float, float, int]:
    """Derive (center_lon, center_lat, zoom) that fits all stops in view.

    Uses spherical Mercator pixel math so the chosen zoom actually fits
    both the lon span and the (Mercator-projected) lat span. Adds
    ``padding_factor`` of slack so pins don't jam against the edges.

    Degenerate cases (single stop, identical coords) fall back to a
    sensible neighbourhood zoom (12).
    """
    lats = [s.latitude for s in stops]
    lons = [s.longitude for s in stops]
    center_lat = (max(lats) + min(lats)) / 2.0
    center_lon = (max(lons) + min(lons)) / 2.0

    lat_span = max(lats) - min(lats)
    lon_span = max(lons) - min(lons)
    if lat_span <= 1e-6 and lon_span <= 1e-6:
        return center_lon, center_lat, 12

    # Mercator y coordinate at a given lat (in the unit square [0,1]).
    def _merc_y(lat_deg: float) -> float:
        rad = math.radians(lat_deg)
        return (1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0

    # Required world-pixel span at zoom z is span * TILE_SIZE * 2^z.
    # We want span_px <= viewport_dim / padding_factor.
    # Pick the limiting axis (whichever needs the lower zoom).
    avail_w = max(1.0, width / padding_factor)
    avail_h = max(1.0, height / padding_factor)

    if lon_span > 0:
        zoom_lon = math.log2(avail_w * 360.0 / (lon_span * _TILE_SIZE_PX))
    else:
        zoom_lon = _MAX_ZOOM

    if lat_span > 0:
        merc_span = abs(_merc_y(min(lats)) - _merc_y(max(lats)))
        # merc_span is in unit-square units; world-pixel height at zoom z
        # is TILE_SIZE * 2^z, so required is merc_span * TILE_SIZE * 2^z.
        zoom_lat = math.log2(avail_h / (merc_span * _TILE_SIZE_PX))
    else:
        zoom_lat = _MAX_ZOOM

    zoom = int(max(_MIN_ZOOM, min(_MAX_ZOOM, math.floor(min(zoom_lon, zoom_lat)))))
    return center_lon, center_lat, zoom


def _coord_signature(route: Route) -> tuple:
    """Hashable identity for the route's stop sequence + coords.

    Two reoptimize runs that produce structurally identical routes will
    reuse the cached PNG via this signature.
    """
    return tuple(
        (s.location_code, round(s.latitude or 0, 5), round(s.longitude or 0, 5))
        for s in route.stops
    )


# Process-lifetime cache. Key space is small (one entry per distinct
# route geometry × size) and a container restart wipes it; no eviction
# policy needed.
_CACHE: dict[tuple, bytes | None] = {}


def fetch_route_static_map_png(
    route: Route,
    *,
    width: int = 720,
    height: int = 360,
) -> bytes | None:
    """Return a PNG showing route stops + connecting straight-line polyline.

    Args:
      route: An optimization :class:`Route` with stops carrying lat/lon.
      width, height: Pixel dimensions (clamped to the Azure Maps 80-2000
        range). Defaults sized for landscape XLSX embedding.

    Returns:
      Raw PNG bytes, or ``None`` if Azure Maps isn't configured, the
      route has no usable coordinates, or the HTTP call fails. Callers
      should treat ``None`` as "skip the image, keep building the file".
    """
    key = (settings.azure_maps_key or "").strip()
    if not key:
        return None

    stops_with_coord = [
        s for s in route.stops
        if s.latitude is not None and s.longitude is not None
    ]
    if not stops_with_coord:
        return None

    width = max(80, min(int(width), 2000))
    height = max(80, min(int(height), 2000))
    cache_key = (_coord_signature(route), width, height)
    if cache_key in _CACHE:
        return _CACHE[cache_key]

    # Truncate evenly down to _MAX_PINS so the URL stays GET-able for long
    # routes. We always keep the first and last stop so the loop shape
    # reads correctly; the polyline still uses every stop we kept.
    if len(stops_with_coord) > _MAX_PINS:
        step = len(stops_with_coord) / _MAX_PINS
        sampled = [
            stops_with_coord[min(int(i * step), len(stops_with_coord) - 1)]
            for i in range(_MAX_PINS)
        ]
        if sampled[-1] is not stops_with_coord[-1]:
            sampled[-1] = stops_with_coord[-1]
        stops_with_coord = sampled

    center_lon, center_lat, zoom = _compute_center_zoom(
        stops_with_coord, width, height,
    )

    # Azure Maps Static Image pin syntax:
    #   pins=<style>|<style-opt>|...||'label'lon lat|'label'lon lat...
    # Pin style options used here:
    #   co — pin fill colour (hex)
    #   lc — label colour    (hex)
    # NB: ``la`` is label-anchor offset (two ints), NOT a colour — easy
    # to confuse with ``lc``. We rely on the default anchor.
    # NB: longitude FIRST, latitude SECOND, space separated — also easy
    # to flip.
    # Acme palette, colour values only: ``co`` pin colour 003DA5 and
    # ``lc`` label colour FFFFFF below, ``lc`` line colour E4002B on the path.
    # All are documented for this api-version as six-digit hex (no "#").
    pin_parts = [f"default|co{brand.BLUE}|lc{brand.WHITE}"]
    for i, s in enumerate(stops_with_coord, start=1):
        label = str(i)[:3]
        pin_parts.append(f"'{label}'{s.longitude} {s.latitude}")
    # One style, then a double bar, then every pin separated by single bars:
    # joining them all with double bars draws only the first pin.
    pins = pin_parts[0] + "||" + "|".join(pin_parts[1:])

    params: dict[str, str] = {
        "api-version": _API_VERSION,
        "subscription-key": key,
        "tilesetId": "microsoft.base.road",
        "center": f"{center_lon},{center_lat}",
        "zoom": str(zoom),
        "width": str(width),
        "height": str(height),
        "pins": pins,
    }

    # Polyline only meaningful with >=2 stops. Style: ``lc`` colour, ``lw``
    # width (px). Style segment separated from coords with ``||``.
    if len(stops_with_coord) >= 2:
        path_coords = "|".join(
            f"{s.longitude} {s.latitude}" for s in stops_with_coord
        )
        params["path"] = f"lc{brand.RED}|lw3||{path_coords}"

    try:
        with httpx.Client(timeout=_TIMEOUT_SECONDS) as c:
            resp = c.get(_STATIC_MAP_URL, params=params)
    except Exception as exc:
        log.warning(
            "azure_maps_static_image transport_error route=%s err=%s",
            route.route_id, exc,
        )
        _CACHE[cache_key] = None
        return None

    if resp.status_code != 200 or not resp.headers.get(
        "content-type", ""
    ).startswith("image/"):
        log.warning(
            "azure_maps_static_image non_image_response route=%s status=%s "
            "content_type=%s body_preview=%r",
            route.route_id,
            resp.status_code,
            resp.headers.get("content-type"),
            resp.text[:160],
        )
        _CACHE[cache_key] = None
        return None

    png = resp.content
    _CACHE[cache_key] = png
    return png
