"""Shared utilities: config, HTTP with cache/retry, geometry, time."""
from __future__ import annotations

import json
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
CACHE_DIR = ROOT / "cache"
DATA_DIR = ROOT / "data"
RUNS_DIR = ROOT / "runs"
WEB_DATA_DIR = ROOT / "web" / "data"

WIB = timezone(timedelta(hours=7), name="WIB")


class RateLimited(RuntimeError):
    """Batas laju API (HTTP 429); `retry_after` detik bila dikirim server."""

    def __init__(self, message: str, retry_after: int | None = None):
        super().__init__(message)
        self.retry_after = retry_after


def _retry_after_seconds(resp) -> int | None:
    value = resp.headers.get("Retry-After")
    if not value:
        return None
    try:
        return max(0, int(float(value)))
    except ValueError:
        return None


def load_yaml(name: str) -> dict:
    with open(CONFIG_DIR / name, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def regions() -> dict:
    return load_yaml("regions.yaml")


def thresholds() -> dict:
    return load_yaml("thresholds.yaml")


def fish_species() -> dict:
    return load_yaml("fish_species.yaml")


def ensure_dirs() -> None:
    for path in (CACHE_DIR, DATA_DIR, RUNS_DIR, WEB_DATA_DIR, DATA_DIR / "gpx"):
        path.mkdir(parents=True, exist_ok=True)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso_utc(dt: datetime | None = None) -> str:
    dt = dt or now_utc()
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_bmkg_time(value: str) -> str | None:
    """'2026-12-10 00:00 UTC' -> '2026-12-10T00:00:00Z'."""
    if not value:
        return None
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d %H:%M UTC").strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    except ValueError:
        return None


def read_json(path: Path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return default


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)
    tmp.replace(path)


def http_json(
    url: str,
    *,
    params: dict | None = None,
    cache_path: Path | None = None,
    ttl_seconds: int | None = None,
    retries: int = 3,
    timeout: int = 60,
    headers: dict | None = None,
):
    """GET JSON with on-disk cache and exponential backoff.

    Returns (payload, meta) where meta has source, retrieved_at, cached.
    """
    if cache_path is not None and ttl_seconds:
        cached = read_json(cache_path)
        if cached is not None:
            age = time.time() - cache_path.stat().st_mtime
            if age < ttl_seconds:
                return cached, {
                    "source": url,
                    "retrieved_at": iso_utc(
                        datetime.fromtimestamp(cache_path.stat().st_mtime, timezone.utc)
                    ),
                    "cached": True,
                }
    last_error = None
    for attempt in range(retries):
        try:
            resp = requests.get(
                url, params=params, timeout=timeout, headers=headers or {}
            )
            if resp.status_code == 200:
                payload = resp.json()
                if cache_path is not None:
                    write_json(cache_path, payload)
                return payload, {
                    "source": url,
                    "retrieved_at": iso_utc(),
                    "cached": False,
                }
            last_error = f"HTTP {resp.status_code}"
            if resp.status_code == 429:
                wait = _retry_after_seconds(resp)
                if wait is not None and wait <= 120:
                    time.sleep(wait)
                    continue
                raise RateLimited(
                    f"Gagal mengambil {url}: batas laju API (HTTP 429)",
                    retry_after=wait,
                )
        except (requests.RequestException, ValueError) as exc:
            last_error = str(exc)
        time.sleep(2**attempt)
    raise RuntimeError(f"Gagal mengambil {url}: {last_error}")


# ---------------------------------------------------------------- geometry
def point_in_ring(lon: float, lat: float, ring: list) -> bool:
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > lat) != (yj > lat):
            x_cross = (xj - xi) * (lat - yi) / (yj - yi) + xi
            if lon < x_cross:
                inside = not inside
        j = i
    return inside


def point_in_polygon(lon: float, lat: float, polygon: list) -> bool:
    """Polygon = [outer_ring, hole1, ...]."""
    if not polygon or not point_in_ring(lon, lat, polygon[0]):
        return False
    for hole in polygon[1:]:
        if point_in_ring(lon, lat, hole):
            return False
    return True


def point_in_geometry(lon: float, lat: float, geometry: dict) -> bool:
    gtype = geometry.get("type")
    coords = geometry.get("coordinates") or []
    if gtype == "Polygon":
        return point_in_polygon(lon, lat, coords)
    if gtype == "MultiPolygon":
        return any(point_in_polygon(lon, lat, poly) for poly in coords)
    if gtype == "Point":
        return abs(coords[0] - lon) < 1e-9 and abs(coords[1] - lat) < 1e-9
    return False


def haversine_km(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def slugify(text: str) -> str:
    out = []
    for ch in text.lower():
        if ch.isalnum():
            out.append(ch)
        elif out and out[-1] != "-":
            out.append("-")
    return "".join(out).strip("-")


def bbox_contains(bbox: list, lon: float, lat: float) -> bool:
    west, south, east, north = bbox
    return west <= lon <= east and south <= lat <= north


# ------------------------------------------------- titik terdekat (indeks)
def build_point_index(points: list[dict], value_key: str, cell: float = 0.2) -> dict:
    """Indeks grid per sel supaya pencarian nilai terdekat cepat untuk ribuan titik."""
    buckets: dict[tuple[int, int], list[tuple[float, float, float]]] = {}
    for point in points or []:
        value = point.get(value_key)
        if value is None:
            continue
        lon, lat = point.get("lon"), point.get("lat")
        if lon is None or lat is None:
            continue
        buckets.setdefault((int(lon // cell), int(lat // cell)), []).append(
            (lon, lat, value)
        )
    return {"cell": cell, "buckets": buckets}


def lookup_point_index(
    index: dict, lon: float, lat: float, max_deg: float = 0.15
) -> float | None:
    """Nilai terdekat dari indeks; None jika di luar radius max_deg."""
    if not index or not index.get("buckets"):
        return None
    cell = index["cell"]
    best, best_d = None, max_deg * max_deg
    cx, cy = int(lon // cell), int(lat // cell)
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            for plon, plat, value in index["buckets"].get((cx + dx, cy + dy), ()):
                d = (plon - lon) ** 2 + (plat - lat) ** 2
                if d <= best_d:
                    best, best_d = value, d
    return best
