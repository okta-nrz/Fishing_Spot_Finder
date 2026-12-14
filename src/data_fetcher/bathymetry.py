"""GEBCO bathymetry via OpenTopoData (batch, cached per coordinate)."""
from __future__ import annotations

import time

from src.util import CACHE_DIR, http_json, iso_utc, read_json, regions, write_json

BATCH = 100
MIN_INTERVAL = 1.1  # public instance: <= 1 request/second


def _cache_path():
    return CACHE_DIR / "bathymetry" / "gebco_points.json"


def _load_cache() -> dict:
    return read_json(_cache_path(), {}) or {}


def _coord_key(lon: float, lat: float) -> str:
    return f"{round(lon, 4)},{round(lat, 4)}"


def fetch_points(points: list[tuple[float, float]]) -> dict:
    """Return {coords: {key: elevation_m}, missing: [...]}."""
    url = regions()["sources"]["opentopodata"]["gebco"]
    cache = _load_cache()
    todo = [p for p in points if _coord_key(*p) not in cache]
    errors: list[str] = []
    last_call = 0.0
    for i in range(0, len(todo), BATCH):
        chunk = todo[i : i + BATCH]
        locations = "|".join(f"{lat:.4f},{lon:.4f}" for lon, lat in chunk)
        wait = MIN_INTERVAL - (time.time() - last_call)
        if wait > 0:
            time.sleep(wait)
        try:
            payload, _meta = http_json(url, params={"locations": locations}, retries=2)
            last_call = time.time()
            for result in payload.get("results", []):
                loc = result.get("location", {})
                key = _coord_key(loc.get("lng", 0), loc.get("lat", 0))
                cache[key] = result.get("elevation")
        except RuntimeError as exc:
            errors.append(str(exc))
            break
    write_json(_cache_path(), cache)
    values = {_coord_key(lon, lat): cache.get(_coord_key(lon, lat)) for lon, lat in points}
    missing = [key for key, value in values.items() if value is None]
    return {
        "values": values,
        "missing": missing,
        "errors": errors,
        "source": "GEBCO 2020 via OpenTopoData",
        "retrieved_at": iso_utc(),
    }


def grid_points(bbox: list, spacing: float) -> list[tuple[float, float]]:
    west, south, east, north = bbox
    points = []
    lat = south
    while lat <= north + 1e-9:
        lon = west
        while lon <= east + 1e-9:
            points.append((round(lon, 4), round(lat, 4)))
            lon += spacing
        lat += spacing
    return points
