"""OpenSeaMap / OSM seamark fetcher via Overpass (cached, backoff)."""
from __future__ import annotations

import hashlib
import time

import requests

from src.util import CACHE_DIR, iso_utc, read_json, regions, write_json

TTL = 7 * 24 * 3600


def _cache_path(bbox: list):
    """Satu cache per bbox wilayah supaya hasil antarwilayah tidak saling timpa."""
    key = hashlib.sha1("|".join(f"{v:.3f}" for v in bbox).encode()).hexdigest()[:12]
    return CACHE_DIR / "osm" / f"seamark_{key}.json"


def _query(bbox: list) -> str:
    west, south, east, north = bbox
    box = f"{south},{west},{north},{east}"
    parts = []
    for key in (
        'node["seamark:type"~"^(reef|wreck|rock|obstruction|harbour)$"]',
        'way["seamark:type"~"^(reef|wreck|rock|obstruction|harbour)$"]',
        'node["natural"="reef"]',
        'way["natural"="reef"]',
        'node["historic"="wreck"]',
        'way["historic"="wreck"]',
        'node["seamark:type"="anchorage"]',
        'way["seamark:type"="anchorage"]',
    ):
        parts.append(f"{key}({box});")
    return "[out:json][timeout:90];(" + "".join(parts) + ");out center tags;"


def _normalize(elements: list) -> list[dict]:
    out = []
    for el in elements:
        tags = el.get("tags") or {}
        lat = el.get("lat")
        lon = el.get("lon")
        if lat is None or lon is None:
            center = el.get("center") or {}
            lat, lon = center.get("lat"), center.get("lon")
        if lat is None or lon is None:
            continue
        kind = tags.get("seamark:type") or tags.get("natural") or tags.get("historic")
        if tags.get("seamark:type") == "harbour":
            kind = "harbour"
        out.append(
            {
                "id": f"{el.get('type')}/{el.get('id')}",
                "kind": kind,
                "name": tags.get("name") or tags.get("seamark:name"),
                "lat": lat,
                "lon": lon,
                "tags": {
                    k: v
                    for k, v in tags.items()
                    if k
                    in (
                        "seamark:type",
                        "seamark:name",
                        "natural",
                        "historic",
                        "name",
                        "depth",
                        "seamark:bottom_nature",
                    )
                },
            }
        )
    return out


def fetch(bbox: list) -> dict:
    cache = _cache_path(bbox)
    if cache.exists() and time.time() - cache.stat().st_mtime < TTL:
        data = read_json(cache, {}) or {}
        return {**data, "cached": True}
    query = _query(bbox)
    errors = []
    for endpoint in regions()["sources"]["overpass"]["endpoints"]:
        try:
            resp = requests.post(
                endpoint,
                data={"data": query},
                headers={"User-Agent": "fishing-spot-finder/0.1 (Indonesia)"},
                timeout=100,
            )
            if resp.status_code == 200 and resp.text.lstrip().startswith("{"):
                payload = resp.json()
                result = {
                    "items": _normalize(payload.get("elements", [])),
                    "source": f"Overpass / OpenStreetMap ({endpoint})",
                    "retrieved_at": iso_utc(),
                    "cached": False,
                    "errors": [],
                }
                write_json(cache, result)
                return result
            errors.append(f"{endpoint}: HTTP {resp.status_code}")
        except (requests.RequestException, ValueError) as exc:
            errors.append(f"{endpoint}: {exc}")
        time.sleep(2)
    # Fall back to stale cache if a fresh fetch fails.
    if cache.exists():
        data = read_json(cache, {}) or {}
        return {**data, "cached": True, "errors": errors}
    return {
        "items": [],
        "source": "Overpass / OpenStreetMap",
        "retrieved_at": iso_utc(),
        "cached": False,
        "errors": errors,
    }
