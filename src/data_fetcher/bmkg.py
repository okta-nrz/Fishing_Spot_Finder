"""BMKG marine forecast fetcher (FISP multi-api, no auth)."""
from __future__ import annotations

from pathlib import Path

from src.util import (
    CACHE_DIR,
    http_json,
    iso_utc,
    parse_bmkg_time,
    regions,
)

CACHE_TTL = 30 * 60  # BMKG publishes a few cycles per day
GEOJSON_TTL = 24 * 3600


def _normalize_entries(entries: list) -> list[dict]:
    out = []
    for row in entries or []:
        out.append(
            {
                "time": parse_bmkg_time(row.get("time", "")),
                "weather": row.get("weather"),
                "temp_c": row.get("temp_avg"),
                "rh_pct": row.get("rh_avg"),
                "wind_from": row.get("wind_from"),
                "wind_speed_kn": row.get("wind_speed"),
                "wind_gust_kn": row.get("wind_gust"),
                "wave_cat": row.get("wave_cat"),
                "wave_height_m": row.get("wave_height"),
                "current_to": row.get("current_to"),
                "current_speed_kn": row.get("current_speed"),
                "visibility_km": row.get("visibility"),
                "tides_m": row.get("tides"),
            }
        )
    return [row for row in out if row["time"]]


def _forecast(base: str, kind: str, code: str) -> dict:
    url = f"{base}/multi-api/{kind}/{code}.json"
    payload, meta = http_json(
        url,
        cache_path=CACHE_DIR / "bmkg" / f"{kind}_{code}.json",
        ttl_seconds=CACHE_TTL,
    )
    name = payload.get("name") or {}
    return {
        "code": code,
        "kind": kind,
        "name_id": name.get("id"),
        "name_en": name.get("en"),
        "issued": parse_bmkg_time(payload.get("issued", "")),
        "valid_from": parse_bmkg_time(payload.get("valid_from", "")),
        "valid_to": parse_bmkg_time(payload.get("valid_to", "")),
        "entries": _normalize_entries(payload.get("forecast_day1", []))
        + _normalize_entries(payload.get("forecast_day2-4", [])),
        "retrieved_at": meta["retrieved_at"],
        "cached": meta["cached"],
    }


def fetch_geojson() -> dict:
    base = regions()["sources"]["bmkg"]["base"]
    url = f"{base}/multi-api/wilpro_wport_en-id.json"
    payload, meta = http_json(
        url,
        cache_path=CACHE_DIR / "bmkg" / "wilpro_wport_en-id.json",
        ttl_seconds=GEOJSON_TTL,
        timeout=90,
    )
    return {"features": payload.get("features", []), "retrieved_at": meta["retrieved_at"]}


def fetch_warnings() -> dict:
    base = regions()["sources"]["bmkg"]["base"]
    url = f"{base}/multi-api/wave-warning.json"
    try:
        payload, meta = http_json(
            url,
            cache_path=CACHE_DIR / "bmkg" / "wave-warning.json",
            ttl_seconds=CACHE_TTL,
        )
    except RuntimeError as exc:
        return {"regions": {}, "error": str(exc), "retrieved_at": iso_utc()}
    return {
        "title": (payload.get("title") or {}).get("id"),
        "regions": payload.get("regions") or {},
        "retrieved_at": meta["retrieved_at"],
    }


def fetch_all() -> dict:
    cfg = regions()
    pilot = cfg["pilot"]
    base = cfg["sources"]["bmkg"]["base"]
    areas = [_forecast(base, "perairan", code) for code in pilot["bmkg_areas"]]
    ports = [_forecast(base, "pelabuhan", code) for code in pilot["bmkg_ports"]]
    return {
        "areas": areas,
        "ports": ports,
        "warnings": fetch_warnings(),
        "geojson": fetch_geojson(),
        "source": "MCP BMKG (fallback: dataweb.bmkg.go.id FISP multi-api)",
        "retrieved_at": iso_utc(),
        "missing_fields": [],
    }
