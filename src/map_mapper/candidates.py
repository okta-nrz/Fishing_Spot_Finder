"""Candidate fishing spot generation from GPX, OSM and GEBCO morphology."""
from __future__ import annotations

import statistics

from src.util import haversine_km, slugify


def _depth_at(values: dict, lon: float, lat: float) -> float | None:
    key = f"{round(lon, 4)},{round(lat, 4)}"
    if key in values:
        return values[key]
    # nearest key fallback (grid is regular, so exact match normally works)
    best, best_d = None, 1e9
    for k, v in values.items():
        if v is None:
            continue
        klon, klat = map(float, k.split(","))
        d = abs(klon - lon) + abs(klat - lat)
        if d < best_d:
            best, best_d = v, d
    return best if best_d < 1e-6 else None


def relief_metrics(values: dict, spacing: float) -> dict[str, dict]:
    """Metrik relief per titik grid: kenaikan relatif vs median tetangga & kemiringan."""
    out = {}
    for key, elev in values.items():
        if elev is None:
            continue
        lon, lat = map(float, key.split(","))
        neighbours = []
        for dlon in (-spacing, 0, spacing):
            for dlat in (-spacing, 0, spacing):
                if dlon == 0 and dlat == 0:
                    continue
                n = values.get(f"{round(lon + dlon, 4)},{round(lat + dlat, 4)}")
                if n is not None:
                    neighbours.append(n)
        if len(neighbours) < 4:
            continue
        median = statistics.median(neighbours)
        out[key] = {
            "relative_rise_m": round(elev - median, 2),
            "slope_m": round(max(abs(elev - n) for n in neighbours), 2),
        }
    return out


def morphology(values: dict, spacing: float, cfg: dict) -> list[dict]:
    points = []
    metrics = relief_metrics(values, spacing)
    for key, elev in values.items():
        if elev is None or elev >= 0:
            continue
        depth = -elev
        if depth < cfg["min_depth_m"] or depth > cfg["max_depth_m"]:
            continue
        m = metrics.get(key)
        if not m:
            continue
        if m["relative_rise_m"] >= cfg["min_relative_rise_m"] and m["slope_m"] <= cfg["max_slope_m"]:
            lon, lat = map(float, key.split(","))
            points.append(
                {
                    "lon": lon,
                    "lat": lat,
                    "depth_m": depth,
                    "relative_rise_m": m["relative_rise_m"],
                    "slope_m": m["slope_m"],
                }
            )
    points.sort(key=lambda p: p["relative_rise_m"], reverse=True)
    return points


def build(
    bathy_values: dict,
    grid_spacing: float,
    osm_items: list[dict],
    gpx_items: list[dict],
    cfg: dict,
) -> list[dict]:
    candidates: list[dict] = []
    for item in gpx_items:
        depth = _depth_at(bathy_values, item["lon"], item["lat"])
        candidates.append(
            {
                "id": f"gpx-{slugify(item.get('file', 'garmin'))}-{len(candidates)}",
                "source": "garmin_gpx",
                "kind": item.get("kind", "garmin_wpt"),
                "name": item.get("name") or "Waypoint Garmin",
                "lon": item["lon"],
                "lat": item["lat"],
                "depth_m": None if depth is None else round(-depth, 1),
                "relative_rise_m": None,
                "slope_m": None,
            }
        )
    for item in osm_items:
        if item.get("kind") not in ("reef", "wreck", "rock", "obstruction"):
            continue
        depth = _depth_at(bathy_values, item["lon"], item["lat"])
        candidates.append(
            {
                "id": f"osm-{slugify(item['id'])}",
                "source": "openseamap_osm",
                "kind": item.get("kind"),
                "name": item.get("name") or f"OSM {item.get('kind')}",
                "lon": item["lon"],
                "lat": item["lat"],
                "depth_m": None if depth is None else round(-depth, 1),
                "relative_rise_m": None,
                "slope_m": None,
            }
        )
    for point in morphology(bathy_values, grid_spacing, cfg):
        candidates.append(
            {
                "id": f"gebco-{point['lon']:.3f}-{point['lat']:.3f}",
                "source": "gebco_morphology",
                "kind": "morfologi",
                "name": "Kandidat morfologi dasar laut",
                "lon": point["lon"],
                "lat": point["lat"],
                "depth_m": round(point["depth_m"], 1),
                "relative_rise_m": point["relative_rise_m"],
                "slope_m": point["slope_m"],
            }
        )
    # Deduplicate by minimum distance, keep the first (higher priority source).
    kept: list[dict] = []
    for cand in candidates:
        if any(
            haversine_km(cand["lon"], cand["lat"], k["lon"], k["lat"])
            < cfg["min_spot_distance_deg"] * 111
            for k in kept
        ):
            continue
        kept.append(cand)
        if len(kept) >= cfg["max_spots"]:
            break
    return kept
