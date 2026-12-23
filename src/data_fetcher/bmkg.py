"""BMKG marine forecast fetcher (FISP multi-api, no auth)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from src import region_catalog
from src.util import (
    CACHE_DIR,
    http_json,
    iso_utc,
    parse_bmkg_time,
    regions,
    thresholds,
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


def fetch_areas(codes: list[str]) -> list[dict]:
    """Prakiraan tambahan untuk area yang dipakai spot tapi di luar daftar awal."""
    base = regions()["sources"]["bmkg"]["base"]
    out = []
    for code in codes:
        try:
            out.append(_forecast(base, "perairan", code))
        except RuntimeError:
            continue  # area tanpa prakiraan: lewati, spot tetap tampil tanpa info cuaca
    return out


def _fetch_many(base: str, kind: str, codes: list[str], workers: int) -> tuple[list[dict], list[str]]:
    """Ambil prakiraan banyak kode secara paralel; kode gagal dicatat, tidak crash."""
    results: list[dict] = []
    missing: list[str] = []

    def one(code: str):
        try:
            return _forecast(base, kind, code), None
        except RuntimeError:
            return None, code

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for result, failed in pool.map(one, codes):
            if result is not None:
                results.append(result)
            if failed:
                missing.append(failed)
    return results, missing


def fetch_all(
    area_codes: list[str] | None = None, port_codes: list[str] | None = None
) -> dict:
    """Prakiraan seluruh area/pelabuhan BMKG untuk wilayah yang dipilih.

    Tanpa argumen: semua area perairan/samudra dan pelabuhan dalam katalog BMKG
    nasional (config/bmkg_catalog.json).
    """
    cfg = regions()
    base = cfg["sources"]["bmkg"]["base"]
    workers = int((thresholds().get("regions") or {}).get("bmkg_workers", 4))
    if area_codes is None:
        area_codes = region_catalog.area_codes(region_catalog.groups())
    if port_codes is None:
        port_codes = region_catalog.port_codes(region_catalog.groups())
    areas, missing_areas = _fetch_many(base, "perairan", area_codes, workers)
    ports, missing_ports = _fetch_many(base, "pelabuhan", port_codes, workers)
    return {
        "areas": areas,
        "ports": ports,
        "warnings": fetch_warnings(),
        "geojson": fetch_geojson(),
        "source": "MCP BMKG (fallback: dataweb.bmkg.go.id FISP multi-api)",
        "retrieved_at": iso_utc(),
        "missing_fields": [f"bmkg_area_{code}" for code in missing_areas]
        + [f"bmkg_port_{code}" for code in missing_ports],
    }
