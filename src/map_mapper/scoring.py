"""Spot scoring: safety, habitat, access."""
from __future__ import annotations

import math

from src.util import clamp, haversine_km


def _mean(values: list[float]) -> float | None:
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def weather_window(spot_id: str, weather: dict, horizon: int = 72) -> dict:
    """Aggregate the next `horizon` hours for one spot from normalized series."""
    series = (weather.get("spots") or {}).get(spot_id) or {}
    times = series.get("time") or []
    waves = series.get("wave_height") or []
    winds = series.get("wind_speed") or []
    gusts = series.get("wind_gust") or []
    n = min(len(times), horizon)
    return {
        "max_wave_m": max([w for w in waves[:n] if w is not None], default=None),
        "mean_wave_m": _mean(waves[:n]),
        "max_wind_kn": max([w for w in winds[:n] if w is not None], default=None),
        "max_gust_kn": max([g for g in gusts[:n] if g is not None], default=None),
        "samples": n,
    }


def window_from_entries(entries: list[dict], horizon_hours: int = 72) -> dict:
    """Aggregate BMKG area/port forecast entries from now to `horizon_hours`."""
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    end = now + timedelta(hours=horizon_hours)
    rows = []
    for entry in entries or []:
        t = entry.get("time")
        if not t:
            continue
        try:
            dt = datetime.fromisoformat(t.replace("Z", "+00:00"))
        except ValueError:
            continue
        if now <= dt <= end:
            rows.append(entry)
    waves = [r["wave_height_m"] for r in rows if r.get("wave_height_m") is not None]
    winds = [r["wind_speed_kn"] for r in rows if r.get("wind_speed_kn") is not None]
    gusts = [r["wind_gust_kn"] for r in rows if r.get("wind_gust_kn") is not None]
    return {
        "max_wave_m": max(waves, default=None),
        "mean_wave_m": _mean(waves),
        "max_wind_kn": max(winds, default=None),
        "max_gust_kn": max(gusts, default=None),
        "samples": len(rows),
    }


def combine_windows(primary: dict, secondary: dict) -> dict:
    """Worst-case combination; a missing component falls back to the other."""
    def worst(a, b):
        if a is None:
            return b
        if b is None:
            return a
        return max(a, b)

    return {
        "max_wave_m": worst(primary.get("max_wave_m"), secondary.get("max_wave_m")),
        "mean_wave_m": primary.get("mean_wave_m") or secondary.get("mean_wave_m"),
        "max_wind_kn": worst(primary.get("max_wind_kn"), secondary.get("max_wind_kn")),
        "max_gust_kn": worst(primary.get("max_gust_kn"), secondary.get("max_gust_kn")),
        "samples": primary.get("samples", 0) + secondary.get("samples", 0),
    }


def select_window(primary: dict, secondary: dict, source: str | None = None) -> dict:
    """Pilih sumber jendela keamanan sesuai `window_source` di thresholds.

    ``bmkg`` memakai prakiraan BMKG bila tersedia (resmi untuk perairan
    Indonesia), ``openmeteo`` memakai Open-Meteo, selain itu kombinasi
    terburuk dari keduanya.
    """
    def has(window: dict) -> bool:
        return window.get("max_wave_m") is not None or window.get("max_wind_kn") is not None

    if source == "bmkg" and has(secondary):
        return dict(secondary)
    if source == "openmeteo" and has(primary):
        return dict(primary)
    return combine_windows(primary, secondary)


def safety_score(limit: dict, window: dict) -> float | None:
    if window.get("max_wave_m") is None and window.get("max_wind_kn") is None:
        return None
    wave = window.get("max_wave_m") or 0
    wind = max(window.get("max_wind_kn") or 0, window.get("max_gust_kn") or 0)
    wave_ref = limit["wave_max_m"] * 1.6
    wind_ref = limit["gust_max_kn"] * 1.6
    wave_score = clamp((wave_ref - wave) / wave_ref)
    wind_score = clamp((wind_ref - wind) / wind_ref)
    return round((0.6 * wave_score + 0.4 * wind_score) * 100, 1)


def chlorophyll_score(value: float | None, hcfg: dict) -> float | None:
    """0-15 poin: naik ke dataran optimal, lalu turun bila terlalu pekat."""
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if value != value or value <= 0:  # NaN / kosong
        return None
    low = hcfg["chlorophyll_min_mg_m3"]
    good_low = hcfg["chlorophyll_good_min_mg_m3"]
    good_high = hcfg["chlorophyll_good_max_mg_m3"]
    high = hcfg["chlorophyll_max_mg_m3"]
    if good_low <= value <= good_high:
        frac = 1.0
    elif value < good_low:
        if value <= low or good_low <= low:
            frac = 0.0
        else:
            frac = (math.log10(value) - math.log10(low)) / (
                math.log10(good_low) - math.log10(low)
            )
    elif value >= high or high <= good_high:
        frac = 0.0
    else:
        frac = (math.log10(high) - math.log10(value)) / (
            math.log10(high) - math.log10(good_high)
        )
    return 15.0 * clamp(frac)


def sst_score(value: float | None, hcfg: dict) -> float | None:
    """0-10 poin: optimal di rentang SST hangat, turun linear ke tepi."""
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if value != value:
        return None
    low = hcfg["sst_optimal_min_c"]
    high = hcfg["sst_optimal_max_c"]
    edge = hcfg["sst_edge_c"] or 1
    if low <= value <= high:
        frac = 1.0
    elif value < low:
        frac = clamp((value - (low - edge)) / edge)
    else:
        frac = clamp(((high + edge) - value) / edge)
    return 10.0 * frac


def habitat_score(
    candidate: dict,
    hcfg: dict,
    reef_points: list[dict],
    chlorophyll: float | None = None,
    sst: float | None = None,
) -> float:
    """Skor habitat 0-100 dari morfologi, karang, klorofil, dan SST.

    Bobot tiap komponen dibaca dari hcfg["weights"] (default di
    config/thresholds.yaml). Komponen satelit yang tidak tersedia diabaikan
    dan bobot dinormalisasi ulang, sehingga spot tanpa data tidak dihukum.
    """
    depth = candidate.get("depth_m")
    if depth is None:
        depth_pts = 15.0
    elif hcfg["depth_target_min_m"] <= depth <= hcfg["depth_target_max_m"]:
        depth_pts = 45.0
    elif depth < hcfg["depth_target_min_m"]:
        depth_pts = 30.0
    else:
        depth_pts = max(0.0, 30.0 - (depth - hcfg["depth_target_max_m"]) * 0.3)
    rise = candidate.get("relative_rise_m") or 0
    rise_pts = clamp(rise / 10.0) * 12
    near_reef = any(
        haversine_km(candidate["lon"], candidate["lat"], r["lon"], r["lat"])
        <= hcfg["reef_proximity_deg"] * 111
        for r in reef_points
    )
    if near_reef:
        reef_pts = 18.0
    elif candidate.get("kind") in ("reef", "wreck"):
        reef_pts = 14.0
    else:
        reef_pts = 0.0
    weights = hcfg.get("weights") or {
        "depth": 45,
        "rise": 12,
        "reef": 18,
        "chlorophyll": 15,
        "sst": 10,
    }
    parts: list[tuple[float, float]] = [
        (weights["depth"], depth_pts / 45.0),
        (weights["rise"], rise_pts / 12.0),
        (weights["reef"], reef_pts / 18.0),
    ]
    chl_pts = chlorophyll_score(chlorophyll, hcfg)
    if chl_pts is not None:
        parts.append((weights["chlorophyll"], chl_pts / 15.0))
    sst_pts = sst_score(sst, hcfg)
    if sst_pts is not None:
        parts.append((weights["sst"], sst_pts / 10.0))
    total_weight = sum(weight for weight, _ in parts)
    return round(sum(weight * frac for weight, frac in parts) / total_weight * 100, 1)


def access_score(port: dict | None, max_km: float) -> float:
    if not port:
        return 40.0
    return round(clamp(1 - port["distance_km"] / max_km) * 100, 1)


def status_for(limit: dict, window: dict) -> str:
    wave = window.get("max_wave_m")
    wind = window.get("max_wind_kn")
    gust = window.get("max_gust_kn")
    if wave is None and wind is None:
        return "DATA_TERBATAS"
    mult = limit["waspada_multiplier"]
    if (
        (wave is None or wave <= limit["wave_max_m"])
        and (wind is None or wind <= limit["wind_max_kn"])
        and (gust is None or gust <= limit["gust_max_kn"])
    ):
        return "LAYAK"
    if (wave is None or wave <= limit["wave_max_m"] * mult) and (
        wind is None or wind <= limit["wind_max_kn"] * mult
    ):
        return "WASPADA"
    return "TIDAK_LAYAK"


def total_score(
    safety: float | None, habitat: float, access: float, weights: dict
) -> float:
    """Skor akhir 0-100; tanpa komponen keamanan, habitat & akses dibagi rata."""
    if safety is None:
        return round(0.5 * habitat + 0.5 * access, 1)
    return round(
        weights["safety"] * safety
        + weights["habitat"] * habitat
        + weights["access"] * access,
        1,
    )


def score_spot(
    candidate: dict,
    *,
    limit: dict,
    weights: dict,
    hcfg: dict,
    acfg: dict,
    window: dict,
    port: dict | None,
    reef_points: list[dict],
    chlorophyll: float | None = None,
    sst: float | None = None,
) -> dict:
    safety = safety_score(limit, window)
    habitat = habitat_score(candidate, hcfg, reef_points, chlorophyll=chlorophyll, sst=sst)
    access = access_score(port, acfg["max_port_distance_km"])
    total = total_score(safety, habitat, access, weights)
    return {
        "score": total,
        "safety_score": safety,
        "habitat_score": habitat,
        "access_score": access,
        "status": status_for(limit, window),
    }
