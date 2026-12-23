"""SST numerik dari ERDDAP (NOAA Coral Reef Watch CoralTemp v3.1 harian).

Satu query bbox mengambil grid SST global 5 km, lalu tiap spot memakai sel
valid terdekat (dipakai untuk spot rekomendasi yang tidak punya seri Open-Meteo).
"""
from __future__ import annotations

import hashlib

from src.util import CACHE_DIR, http_json, iso_utc, regions

TTL = 6 * 3600


def _encode_query(query: str) -> str:
    for raw, enc in (("[", "%5B"), ("]", "%5D"), ("(", "%28"), (")", "%29")):
        query = query.replace(raw, enc)
    return query


def fetch(bbox: list[float]) -> dict:
    """Ambil grid SST terakhir untuk bbox [west, south, east, north]."""
    cfg = regions()["sources"]["erddap"]
    west, south, east, north = bbox
    var = cfg.get("sst_variable", "analysed_sst")
    dataset = cfg.get("sst_dataset", "CRW_sst_v3_1")
    query = f"{var}[(last)][({south}):1:({north})][({west}):1:({east})]"
    url = f"{cfg['base']}/griddap/{dataset}.json?{_encode_query(query)}"
    result = {
        "source": f"ERDDAP {dataset}",
        "dataset": dataset,
        "retrieved_at": iso_utc(),
        "time": None,
        "points": [],
        "missing_fields": [],
    }
    key = hashlib.sha1("|".join(f"{v:.3f}" for v in bbox).encode()).hexdigest()[:12]
    try:
        payload, _meta = http_json(
            url,
            cache_path=CACHE_DIR / "erddap" / f"sst_{key}.json",
            ttl_seconds=TTL,
            timeout=120,
        )
    except RuntimeError:
        result["missing_fields"].append("erddap_sst")
        return result
    table = payload.get("table") or {}
    names = table.get("columnNames") or []
    rows = table.get("rows") or []
    try:
        i_time = names.index("time")
        i_lat = names.index("latitude")
        i_lon = names.index("longitude")
        i_val = names.index(var)
    except ValueError:
        result["missing_fields"].append("sst_columns")
        return result
    times = set()
    for row in rows:
        value = row[i_val]
        if value is None:
            continue
        try:
            value = float(value)
        except (TypeError, ValueError):
            continue
        if value != value or value < -2 or value > 40:  # NaN / di luar wajar
            continue
        result["points"].append(
            {"lat": row[i_lat], "lon": row[i_lon], "sst": round(value, 2)}
        )
        if row[i_time]:
            times.add(row[i_time])
    result["time"] = max(times) if times else None
    if not result["points"]:
        result["missing_fields"].append("sst_values")
    return result


def lookup(grid: dict, lon: float, lat: float, max_deg: float = 0.15) -> float | None:
    """SST dari sel valid terdekat; None jika di luar radius max_deg."""
    best = None
    best_d = max_deg * max_deg
    for point in grid.get("points") or []:
        d = (point["lon"] - lon) ** 2 + (point["lat"] - lat) ** 2
        if d <= best_d:
            best_d = d
            best = point["sst"]
    return best
