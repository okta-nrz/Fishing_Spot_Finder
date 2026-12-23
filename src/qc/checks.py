"""QC checks: schema, data consistency, spatial mapping, execution."""
from __future__ import annotations

from datetime import datetime, timezone

from src.util import bbox_contains, haversine_km

OWNER = {
    "schema": "app_builder",
    "units": "data_fetcher",
    "timestamps": "data_fetcher",
    "data_consistency": "app_builder",
    "mapping": "map_mapper",
    "layers": "app_builder",
    "spots": "map_mapper",
    "api": "app_builder",
    "browser": "app_builder",
    "recommendations": "map_mapper",
}


def _finding(check: str, ok: bool, message: str, severity: str = "FAIL") -> dict:
    return {
        "check": check,
        "status": "PASS" if ok else severity,
        "owner": OWNER.get(check, "orchestrator"),
        "message": message,
    }


def check_schema(app_data: dict, weather: dict) -> list[dict]:
    findings = []
    spots = app_data.get("spots") or []
    required = {"id", "lon", "lat", "name", "source", "kind", "status", "score", "depth_m"}
    bad = [s.get("id") for s in spots if not required.issubset(s.keys())]
    findings.append(
        _finding("schema", not bad, f"{len(spots)} spot; field kurang: {bad[:5]}")
    )
    mismatched = []
    for spot_id, series in (weather.get("spots") or {}).items():
        lengths = {
            len(series.get(k) or [])
            for k in (
                "time",
                "wave_height",
                "wind_speed",
                "wind_gust",
            )
        }
        if len(lengths) > 1:
            mismatched.append(spot_id)
    findings.append(
        _finding("schema", not mismatched, f"panjang seri tidak konsisten: {mismatched[:5]}")
    )
    bad_fish = [
        s.get("id")
        for s in spots
        if not isinstance(s.get("likely_fish"), list) or not s.get("likely_fish")
    ]
    findings.append(
        _finding("schema", not bad_fish, f"likely_fish kurang: {bad_fish[:5]}")
    )
    return findings


def check_units(weather: dict) -> list[dict]:
    bad = []
    for spot_id, series in (weather.get("spots") or {}).items():
        for value in series.get("wave_height") or []:
            if value is not None and not (0 <= value <= 15):
                bad.append((spot_id, "wave", value))
        for value in (series.get("wind_speed") or []) + (series.get("wind_gust") or []):
            if value is not None and not (0 <= value <= 120):
                bad.append((spot_id, "wind", value))
    return [_finding("units", not bad, f"nilai di luar satuan wajar: {bad[:5]}")]


def check_timestamps(app_data: dict, weather: dict) -> list[dict]:
    findings = []
    bad = []
    for spot_id, series in (weather.get("spots") or {}).items():
        for t in series.get("time") or []:
            try:
                datetime.fromisoformat(t)
            except (TypeError, ValueError):
                bad.append((spot_id, t))
                break
    findings.append(_finding("timestamps", not bad, f"timestamp tidak valid: {bad[:5]}"))
    updated = weather.get("updated_at")
    ok = True
    try:
        age = (
            datetime.now(timezone.utc)
            - datetime.fromisoformat(updated.replace("Z", "+00:00"))
        ).total_seconds() / 60
        ok = age <= 30
        msg = f"usia data cuaca {age:.1f} menit (batas 30 menit)"
    except (AttributeError, ValueError):
        ok = False
        msg = f"updated_at tidak valid: {updated}"
    findings.append(_finding("timestamps", ok, msg, severity="WARN"))
    return findings


def check_data_consistency(bundle: dict, weather: dict) -> list[dict]:
    """Compare web values against the raw normalized Open-Meteo series."""
    bad = []
    for spot in bundle["spots"]:
        series = (weather.get("spots") or {}).get(spot["id"]) or {}
        marine = (bundle["marine_by_spot"].get(spot["id"]) or {}).get("hourly") or {}
        times = {t: i for i, t in enumerate(marine.get("time") or [])}
        for i, t in enumerate(series.get("time") or []):
            j = times.get(t)
            if j is None:
                continue
            raw = (marine.get("wave_height") or [None])[j]
            web = (series.get("wave_height") or [None])[i]
            if raw is not None and web is not None and abs(raw - web) > 1e-6:
                bad.append((spot["id"], t, raw, web))
    return [
        _finding(
            "data_consistency",
            not bad,
            f"selisih nilai gelombang web vs sumber: {bad[:5]}",
        )
    ]


def check_mapping(bundle: dict, app_data: dict) -> list[dict]:
    findings = []
    bbox = bundle["region"]["bbox"]
    spots = app_data.get("spots") or []
    outside = [s["id"] for s in spots if not bbox_contains(bbox, s["lon"], s["lat"])]
    findings.append(_finding("mapping", not outside, f"spot di luar bbox: {outside[:5]}"))
    land = [
        s["id"]
        for s in spots
        if s.get("depth_m") is not None and s["depth_m"] <= 0.5
    ]
    findings.append(_finding("mapping", not land, f"spot di darat: {land[:5]}"))
    no_area = [s["id"] for s in spots if not s.get("bmkg_area")]
    findings.append(
        _finding("mapping", not no_area, f"spot di luar polygon BMKG: {no_area[:5]}")
    )
    duplicates = []
    for i, a in enumerate(spots):
        for b in spots[i + 1 :]:
            if haversine_km(a["lon"], a["lat"], b["lon"], b["lat"]) < 0.5:
                duplicates.append((a["id"], b["id"]))
    findings.append(_finding("mapping", not duplicates, f"spot terlalu dekat: {duplicates[:5]}"))
    findings.append(_finding("spots", bool(spots), f"jumlah spot: {len(spots)}"))
    return findings


def check_layers(bundle: dict) -> list[dict]:
    findings = []
    layers = bundle["layers"]
    expected = {"spots", "contours", "reefs", "ports", "areas"}
    missing = expected - set(layers)
    findings.append(_finding("layers", not missing, f"layer hilang: {sorted(missing)}"))
    empty = [name for name in ("spots", "areas") if not (layers.get(name) or {}).get("features")]
    findings.append(_finding("layers", not empty, f"layer kosong: {empty}"))
    return findings


def check_recommendations(bundle: dict) -> list[dict]:
    """Tiap area laut BMKG yang diproses idealnya punya rekomendasi >= target."""
    recs = bundle.get("recommendations") or {}
    target = int(
        ((bundle.get("thresholds") or {}).get("recommendations") or {}).get(
            "min_per_area", 30
        )
    )
    expected = {
        code
        for sub in ((bundle.get("region") or {}).get("subregions") or [])
        for code in sub.get("bmkg_areas") or []
    }
    short = sorted(code for code, spots in recs.items() if len(spots) < target)
    empty = sorted(expected - set(recs))
    return [
        _finding("recommendations", not short, f"area dengan rekomendasi < {target}: {short[:5]}"),
        _finding(
            "recommendations",
            not empty,
            f"area tanpa rekomendasi: {empty[:5]}",
            severity="WARN",
        ),
    ]


def run_all(bundle: dict, artifacts: dict) -> dict:
    app_data = artifacts["app_data"]
    weather = artifacts["weather"]
    findings = []
    findings += check_schema(app_data, weather)
    findings += check_units(weather)
    findings += check_timestamps(app_data, weather)
    findings += check_data_consistency(bundle, weather)
    findings += check_mapping(bundle, app_data)
    findings += check_layers(bundle)
    findings += check_recommendations(bundle)
    failed = [f for f in findings if f["status"] == "FAIL"]
    return {
        "status": "PASS" if not failed else "FAIL",
        "findings": findings,
        "failed": failed,
    }
