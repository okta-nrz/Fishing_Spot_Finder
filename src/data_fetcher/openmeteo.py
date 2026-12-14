"""Open-Meteo marine and wind fetcher (multi-location, no API key)."""
from __future__ import annotations

import hashlib
import json

from src.util import CACHE_DIR, http_json, iso_utc, regions

TTL = 15 * 60
BATCH = 40

MARINE_VARS = [
    "wave_height",
    "wave_direction",
    "wave_period",
    "swell_wave_height",
    "sea_surface_temperature",
    "ocean_current_velocity",
    "ocean_current_direction",
]
WIND_VARS = ["wind_speed_10m", "wind_direction_10m", "wind_gusts_10m"]


def _key(kind: str, points: list[tuple[float, float]]) -> str:
    raw = json.dumps([kind, [[round(lon, 3), round(lat, 3)] for lon, lat in points]])
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def _split(points: list[tuple[float, float]]):
    for i in range(0, len(points), BATCH):
        yield points[i : i + BATCH]


def fetch_points(points: list[tuple[float, float]]) -> dict:
    """points = [(lon, lat), ...]. Returns {'marine': [...], 'wind': [...], meta}."""
    cfg = regions()["sources"]["open_meteo"]
    marine_out: list[dict] = []
    wind_out: list[dict] = []
    errors: list[str] = []
    for batch in _split(points):
        lat = ",".join(f"{p[1]:.4f}" for p in batch)
        lon = ",".join(f"{p[0]:.4f}" for p in batch)
        try:
            payload, meta = http_json(
                cfg["marine"],
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "hourly": ",".join(MARINE_VARS),
                    "timezone": "Asia/Jakarta",
                    "forecast_days": 4,
                    "cell_selection": "sea",
                },
                cache_path=CACHE_DIR / "openmeteo" / f"marine_{_key('marine', batch)}.json",
                ttl_seconds=TTL,
            )
            rows = payload if isinstance(payload, list) else [payload]
            for row, (plon, plat) in zip(rows, batch):
                marine_out.append(
                    {
                        "requested": {"lon": plon, "lat": plat},
                        "grid": {"lon": row.get("longitude"), "lat": row.get("latitude")},
                        "hourly": row.get("hourly", {}),
                        "units": row.get("hourly_units", {}),
                        "retrieved_at": meta["retrieved_at"],
                    }
                )
        except RuntimeError as exc:
            errors.append(f"marine: {exc}")
        try:
            payload, meta = http_json(
                cfg["forecast"],
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "hourly": ",".join(WIND_VARS),
                    "wind_speed_unit": "kn",
                    "timezone": "Asia/Jakarta",
                    "forecast_days": 4,
                },
                cache_path=CACHE_DIR / "openmeteo" / f"wind_{_key('wind', batch)}.json",
                ttl_seconds=TTL,
            )
            rows = payload if isinstance(payload, list) else [payload]
            for row, (plon, plat) in zip(rows, batch):
                wind_out.append(
                    {
                        "requested": {"lon": plon, "lat": plat},
                        "grid": {"lon": row.get("longitude"), "lat": row.get("latitude")},
                        "hourly": row.get("hourly", {}),
                        "units": row.get("hourly_units", {}),
                        "retrieved_at": meta["retrieved_at"],
                    }
                )
        except RuntimeError as exc:
            errors.append(f"wind: {exc}")
    return {
        "marine": marine_out,
        "wind": wind_out,
        "errors": errors,
        "source": "Open-Meteo Marine + Forecast API",
        "retrieved_at": iso_utc(),
    }
