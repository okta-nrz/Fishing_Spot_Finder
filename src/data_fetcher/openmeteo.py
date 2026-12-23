"""Open-Meteo marine and wind fetcher (multi-location, no API key)."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from src.util import (
    CACHE_DIR,
    RateLimited,
    http_json,
    iso_utc,
    read_json,
    regions,
    thresholds,
    write_json,
)

BATCH = 40

COOLDOWN_PATH = CACHE_DIR / "openmeteo" / "cooldown.json"


def cooldown_remaining() -> int:
    """Detik tersisa sebelum Open-Meteo boleh dipanggil lagi (0 = bebas)."""
    until = (read_json(COOLDOWN_PATH) or {}).get("until")
    if not until:
        return 0
    try:
        end = datetime.fromisoformat(str(until).replace("Z", "+00:00"))
    except ValueError:
        return 0
    return max(0, int((end - datetime.now(timezone.utc)).total_seconds()))


def _start_cooldown(seconds: int) -> None:
    """Catat cooldown agar batch berikutnya tidak menghantam 429 berulang."""
    seconds = max(60, int(seconds))
    until = datetime.fromtimestamp(
        datetime.now(timezone.utc).timestamp() + seconds, timezone.utc
    )
    write_json(COOLDOWN_PATH, {"until": iso_utc(until), "seconds": seconds})


def _ttl_seconds() -> int:
    """TTL cache mengikuti interval refresh cuaca di thresholds.yaml."""
    cfg = thresholds().get("refresh") or {}
    return int(cfg.get("weather_interval_minutes", 15)) * 60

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
    wait = cooldown_remaining()
    if wait:
        return {
            "marine": marine_out,
            "wind": wind_out,
            "errors": [f"cooldown Open-Meteo: {wait} detik"],
            "source": "Open-Meteo Marine + Forecast API",
            "retrieved_at": iso_utc(),
        }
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
                ttl_seconds=_ttl_seconds(),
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
        except RateLimited as exc:
            errors.append(f"marine: {exc}")
            _start_cooldown(exc.retry_after or 3600)
            break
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
                ttl_seconds=_ttl_seconds(),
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
        except RateLimited as exc:
            errors.append(f"wind: {exc}")
            _start_cooldown(exc.retry_after or 3600)
            break
        except RuntimeError as exc:
            errors.append(f"wind: {exc}")
    return {
        "marine": marine_out,
        "wind": wind_out,
        "errors": errors,
        "source": "Open-Meteo Marine + Forecast API",
        "retrieved_at": iso_utc(),
    }


SUMMARY_MARINE_CURRENT = [
    "wave_height",
    "sea_surface_temperature",
    "ocean_current_velocity",
    "ocean_current_direction",
]
SUMMARY_MARINE_DAILY = ["wave_height_max"]
SUMMARY_WIND_DAILY = ["wind_speed_10m_max", "wind_gusts_10m_max"]


def fetch_summary(points: list[tuple[float, float]]) -> dict:
    """Ringkasan per titik: kondisi terkini + maksimum harian (payload kecil).

    Dipakai untuk spot rekomendasi yang jumlahnya ribuan: bukan seri 72 jam,
    jadi respons dan penyimpanan tetap ringan.
    """
    cfg = regions()["sources"]["open_meteo"]
    marine_out: list[dict] = []
    wind_out: list[dict] = []
    errors: list[str] = []
    wait = cooldown_remaining()
    if wait:
        return {
            "marine": marine_out,
            "wind": wind_out,
            "errors": [f"cooldown Open-Meteo: {wait} detik"],
            "source": "Open-Meteo Marine + Forecast API (ringkasan)",
            "retrieved_at": iso_utc(),
        }
    for batch in _split(points):
        lat = ",".join(f"{p[1]:.4f}" for p in batch)
        lon = ",".join(f"{p[0]:.4f}" for p in batch)
        try:
            payload, meta = http_json(
                cfg["marine"],
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "current": ",".join(SUMMARY_MARINE_CURRENT),
                    "daily": ",".join(SUMMARY_MARINE_DAILY),
                    "timezone": "Asia/Jakarta",
                    "forecast_days": 4,
                    "cell_selection": "sea",
                },
                cache_path=CACHE_DIR / "openmeteo" / f"marine_summary_{_key('marine_summary', batch)}.json",
                ttl_seconds=_ttl_seconds(),
            )
            rows = payload if isinstance(payload, list) else [payload]
            for row, (plon, plat) in zip(rows, batch):
                marine_out.append(
                    {
                        "requested": {"lon": plon, "lat": plat},
                        "current": row.get("current") or {},
                        "daily": row.get("daily") or {},
                        "retrieved_at": meta["retrieved_at"],
                    }
                )
        except RateLimited as exc:
            errors.append(f"marine_summary: {exc}")
            _start_cooldown(exc.retry_after or 3600)
            break
        except RuntimeError as exc:
            errors.append(f"marine_summary: {exc}")
        try:
            payload, meta = http_json(
                cfg["forecast"],
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "daily": ",".join(SUMMARY_WIND_DAILY),
                    "wind_speed_unit": "kn",
                    "timezone": "Asia/Jakarta",
                    "forecast_days": 4,
                },
                cache_path=CACHE_DIR / "openmeteo" / f"wind_summary_{_key('wind_summary', batch)}.json",
                ttl_seconds=_ttl_seconds(),
            )
            rows = payload if isinstance(payload, list) else [payload]
            for row, (plon, plat) in zip(rows, batch):
                wind_out.append(
                    {
                        "requested": {"lon": plon, "lat": plat},
                        "daily": row.get("daily") or {},
                        "retrieved_at": meta["retrieved_at"],
                    }
                )
        except RateLimited as exc:
            errors.append(f"wind_summary: {exc}")
            _start_cooldown(exc.retry_after or 3600)
            break
        except RuntimeError as exc:
            errors.append(f"wind_summary: {exc}")
    return {
        "marine": marine_out,
        "wind": wind_out,
        "errors": errors,
        "source": "Open-Meteo Marine + Forecast API (ringkasan)",
        "retrieved_at": iso_utc(),
    }
