"""Assemble web artifacts (app_data.json, weather.json, meta.json, GeoJSON)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.util import WEB_DATA_DIR, WIB, iso_utc, now_utc, write_json

LAYERS = {
    "spots": "spots.geojson",
    "contours": "contours.geojson",
    "reefs": "reefs.geojson",
    "ports": "ports.geojson",
    "areas": "areas.geojson",
}


def _local_time(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(WIB)


def weather_series(spot_id: str, marine: dict, wind: dict, horizon_hours: int = 72) -> dict:
    m = (marine or {}).get("hourly") or {}
    w = (wind or {}).get("hourly") or {}
    times = m.get("time") or w.get("time") or []
    wind_by_time = {t: i for i, t in enumerate(w.get("time") or [])}
    cutoff = datetime.now(WIB)
    series = {
        "time": [],
        "wave_height": [],
        "wave_direction": [],
        "wave_period": [],
        "swell_wave_height": [],
        "sea_surface_temperature": [],
        "ocean_current_velocity": [],
        "ocean_current_direction": [],
        "wind_speed": [],
        "wind_direction": [],
        "wind_gust": [],
    }
    def val(arr, i):
        return arr[i] if arr and i < len(arr) else None
    for i, t in enumerate(times):
        try:
            if datetime.fromisoformat(t) < cutoff.replace(tzinfo=None):
                continue
        except ValueError:
            pass
        if len(series["time"]) >= horizon_hours:
            break
        series["time"].append(t)
        series["wave_height"].append(val(m.get("wave_height"), i))
        series["wave_direction"].append(val(m.get("wave_direction"), i))
        series["wave_period"].append(val(m.get("wave_period"), i))
        series["swell_wave_height"].append(val(m.get("swell_wave_height"), i))
        series["sea_surface_temperature"].append(val(m.get("sea_surface_temperature"), i))
        series["ocean_current_velocity"].append(val(m.get("ocean_current_velocity"), i))
        series["ocean_current_direction"].append(val(m.get("ocean_current_direction"), i))
        j = wind_by_time.get(t)
        series["wind_speed"].append(val(w.get("wind_speed_10m"), j) if j is not None else None)
        series["wind_direction"].append(val(w.get("wind_direction_10m"), j) if j is not None else None)
        series["wind_gust"].append(val(w.get("wind_gusts_10m"), j) if j is not None else None)
    return series


def build(bundle: dict) -> dict:
    region = bundle["region"]
    spots = bundle["spots"]
    weather = {
        "updated_at": bundle.get("weather_updated_at") or iso_utc(),
        "spots": {
            spot["id"]: weather_series(
                spot["id"],
                bundle["marine_by_spot"].get(spot["id"]),
                bundle["wind_by_spot"].get(spot["id"]),
            )
            for spot in spots
        },
    }
    write_json(WEB_DATA_DIR / "weather.json", weather)

    for name, filename in LAYERS.items():
        write_json(WEB_DATA_DIR / filename, bundle["layers"][name])

    # Rekomendasi per area laut BMKG: file terpisah agar aplikasi hanya
    # mengunduh area yang dipilih di filter (30+ spot per area).
    recommendations = bundle.get("recommendations") or {}
    rec_dir = WEB_DATA_DIR / "rec"
    if rec_dir.exists():
        for old in rec_dir.glob("*.json"):
            old.unlink()
    rec_dir.mkdir(parents=True, exist_ok=True)
    for code, area_spots in recommendations.items():
        write_json(rec_dir / f"{code}.json", area_spots)
    rec_cfg = (bundle["thresholds"] or {}).get("recommendations") or {}

    warnings = bundle.get("warnings") or {}
    warning_regions = warnings.get("regions") or {}
    bmkg_areas = []
    for area in bundle["bmkg_areas"]:
        bmkg_areas.append(
            {
                "code": area["code"],
                "name": area["name_id"],
                "issued": area["issued"],
                "valid_from": area["valid_from"],
                "valid_to": area["valid_to"],
                # 24 jam pertama cukup untuk info kondisi terkini di aplikasi;
                # prakiraan penuh tetap tersimpan di bundle run.
                "entries": (area["entries"] or [])[:24],
            }
        )
    # Prakiraan pelabuhan tidak dipakai UI peta; simpan ringkas saja.
    bmkg_ports = [
        {"code": port["code"], "name": port["name_id"], "issued": port["issued"]}
        for port in bundle["bmkg_ports"]
    ]

    app_data = {
        "meta": {
            "region": region["name"],
            "bbox": region["bbox"],
            "islands": region.get("islands") or [],
            "subregions": region["subregions"],
            "recommendations": {
                "min_per_area": rec_cfg.get("min_per_area", 30),
                "areas": len(recommendations),
                "total": sum(len(items) for items in recommendations.values()),
            },
            "data_version": bundle["data_version"],
            "weather_updated_at": bundle["weather_updated_at"],
            "full_updated_at": bundle["full_updated_at"],
            "generated_at": iso_utc(),
            "thresholds": bundle["thresholds"]["limits"],
            "sources": bundle["sources"],
            "missing_fields": bundle["missing_fields"],
            "disclaimer": (
                "Data prakiraan dan batimetri bersifat indikatif, bukan untuk navigasi. "
                "Spot otomatis adalah kandidat morfologi, bukan jaminan lokasi ikan."
            ),
            "satellite": bundle["satellite"],
            "garmin_files": bundle["garmin_files"],
        },
        "spots": spots,
        "layers": {name: f"data/{filename}" for name, filename in LAYERS.items()},
        "bmkg_areas": bmkg_areas,
        "bmkg_ports": bmkg_ports,
        "warnings": {
            "title": warnings.get("title"),
            "retrieved_at": warnings.get("retrieved_at"),
            "regions": warning_regions,
        },
    }
    write_json(WEB_DATA_DIR / "app_data.json", app_data)
    meta = {
        "data_version": bundle["data_version"],
        "weather_updated_at": bundle["weather_updated_at"],
        "full_updated_at": bundle["full_updated_at"],
        "spot_count": len(spots),
        "missing_fields": bundle["missing_fields"],
        "sources": bundle["sources"],
    }
    write_json(WEB_DATA_DIR / "meta.json", meta)
    return {"app_data": app_data, "weather": weather, "meta": meta}
