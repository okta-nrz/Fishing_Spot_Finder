"""Orchestrator: fetch -> map -> build -> QC with a hard 3-attempt limit.

Cakupan: seluruh wilayah perairan Indonesia sesuai pembagian BMKG
(`config/bmkg_catalog.json`). Satu run memproses banyak kelompok wilayah;
`--region` membatasi ke kelompok/kode area tertentu.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import traceback
from datetime import datetime, timezone

from src import region_catalog
from src.app_builder import build_artifacts
from src.data_fetcher import (
    bathymetry,
    bmkg,
    currents,
    garmin_gpx,
    ocean_color,
    openmeteo,
    openseamap,
    satellite,
    sst as sst_data,
)
from src.map_mapper import candidates as candidate_mod
from src.map_mapper import export, fish_guess, scoring, validation
from src.qc import checks
from src.util import (
    RUNS_DIR,
    WEB_DATA_DIR,
    build_point_index,
    ensure_dirs,
    fish_species,
    haversine_km,
    iso_utc,
    lookup_point_index,
    point_in_geometry,
    read_json,
    regions,
    thresholds,
    write_json,
)

MAX_ATTEMPTS = 3
LOCK_STALE_SECONDS = 30 * 60


def _acquire_lock():
    ensure_dirs()
    lock = RUNS_DIR / ".lock"
    if lock.exists() and time.time() - lock.stat().st_mtime > LOCK_STALE_SECONDS:
        try:
            lock.unlink(missing_ok=True)
        except OSError:
            pass  # masih dipegang proses lain: anggap terkunci
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        return fd, lock
    except FileExistsError:
        return None, lock


def _representative_point(geometry: dict) -> tuple[float, float] | None:
    """Titik yang dijamin berada di dalam polygon (centroid bila valid)."""
    coords = geometry.get("coordinates") or []
    points: list[list[float]] = []

    def walk(node):
        if isinstance(node, (list, tuple)) and node and isinstance(node[0], (int, float)):
            points.append(node)
        elif isinstance(node, (list, tuple)):
            for child in node:
                walk(child)

    walk(coords)
    if not points:
        return None
    cx = sum(p[0] for p in points) / len(points)
    cy = sum(p[1] for p in points) / len(points)
    if point_in_geometry(cx, cy, geometry):
        return (round(cx, 4), round(cy, 4))
    west = min(p[0] for p in points)
    east = max(p[0] for p in points)
    south = min(p[1] for p in points)
    north = max(p[1] for p in points)
    best, best_d = None, 1e18
    steps = 24
    for i in range(1, steps):
        lon = west + (east - west) * i / steps
        for j in range(1, steps):
            lat = south + (north - south) * j / steps
            if not point_in_geometry(lon, lat, geometry):
                continue
            d = (lon - cx) ** 2 + (lat - cy) ** 2
            if d < best_d:
                best, best_d = (round(lon, 4), round(lat, 4)), d
    return best


def _fallback_spots(features: list[dict], bbox: list, bathy: dict) -> list[dict]:
    spots = []
    for feature in features:
        props = feature.get("properties") or {}
        perairan = props.get("perairan") or {}
        geometry = feature.get("geometry") or {}
        if not perairan.get("id") or geometry.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        center = _representative_point(geometry)
        if not center:
            continue
        lon, lat = center
        west, south, east, north = bbox
        if not (west <= lon <= east and south <= lat <= north):
            continue
        depth = (bathy.get("values") or {}).get(f"{round(lon, 4)},{round(lat, 4)}")
        spots.append(
            {
                "id": f"ref-{props.get('ID_MAR')}",
                "source": "bmkg_area_reference",
                "kind": "area_reference",
                "name": f"Referensi {perairan.get('id')}",
                "lon": round(lon, 4),
                "lat": round(lat, 4),
                "depth_m": None if depth is None else round(-depth, 1),
                "relative_rise_m": None,
                "slope_m": None,
            }
        )
    return spots


def _reference_candidates(group: dict, features: list[dict]) -> list[dict]:
    """Titik referensi untuk kelompok samudra/laut lepas (tanpa batimetri/OSM)."""
    codes = set(group.get("bmkg_areas") or [])
    out = []
    for feature in features:
        props = feature.get("properties") or {}
        perairan = props.get("perairan") or {}
        code = props.get("ID_MAR")
        geometry = feature.get("geometry") or {}
        if code not in codes or not perairan.get("id"):
            continue
        if geometry.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        center = _representative_point(geometry)
        if not center:
            continue
        out.append(
            {
                "id": f"ref-{code}",
                "source": "bmkg_area_reference",
                "kind": "area_reference",
                "name": f"Referensi {perairan.get('id')}",
                "lon": center[0],
                "lat": center[1],
                "depth_m": None,
                "relative_rise_m": None,
                "slope_m": None,
            }
        )
    return out


def _grid_spacing_for(bbox: list, base_spacing: float, max_points: int) -> float:
    """Perbesar spacing bila bbox wilayah terlalu luas (batas titik GEBCO)."""
    west, south, east, north = bbox
    width = max(east - west, base_spacing)
    height = max(north - south, base_spacing)
    count = (width / base_spacing + 1) * (height / base_spacing + 1)
    if count <= max_points:
        return base_spacing
    return round(base_spacing * math.sqrt(count / max_points), 4)


def _validate(
    candidates: list[dict], bbox: list, features: list[dict], require_bmkg_area: bool
) -> tuple[list[dict], list[dict]]:
    validated, rejected = [], []
    for cand in candidates:
        result = validation.validate(
            cand, bbox=bbox, features=features, require_bmkg_area=require_bmkg_area
        )
        if result["ok"]:
            validated.append(
                {**cand, "bmkg_area": result["bmkg_area"], "port": result["port"]}
            )
        else:
            rejected.append({"id": cand["id"], "reason": result["reason"]})
    return validated, rejected


def _area_morphology(
    values: dict, spacing: float, area_bbox: list, cfg: dict
) -> list[dict]:
    """Morfologi dari grid kelompok yang dibatasi ke bbox satu area BMKG."""
    margin = spacing
    west, south, east, north = area_bbox
    subset = {}
    for key, value in values.items():
        lon, lat = map(float, key.split(","))
        if west - margin <= lon <= east + margin and south - margin <= lat <= north + margin:
            subset[key] = value
    return [
        {
            "id": f"gebco-{point['lon']:.3f}-{point['lat']:.3f}",
            "source": "gebco_morphology",
            "kind": "morfologi",
            "name": "Kandidat morfologi dasar laut",
            **point,
        }
        for point in candidate_mod.morphology(subset, spacing, cfg)
    ]


def _dedupe_candidates(spots: list[dict], min_distance_deg: float) -> list[dict]:
    from src.util import haversine_km

    kept: list[dict] = []
    for spot in spots:
        if any(
            haversine_km(spot["lon"], spot["lat"], other["lon"], other["lat"])
            < min_distance_deg * 111
            for other in kept
        ):
            continue
        kept.append(spot)
    return kept


def _collect_candidates(
    group: dict,
    attempt: int,
    th: dict,
    features: list[dict],
    gpx_items: list[dict],
    limits: dict,
) -> dict:
    """Kandidat tervalidasi untuk satu kelompok wilayah BMKG."""
    bbox = region_catalog.group_bbox(group)
    result = {
        "group": group,
        "bbox": bbox,
        "spacing": None,
        "bathy": {"values": {}, "missing": []},
        "osm": {"items": [], "errors": []},
        "ocean": {"points": [], "missing_fields": ["chlorophyll_no_bbox"]},
        "sst": {"points": [], "missing_fields": []},
        "candidates": [],
        "rejected": [],
        "notes": [],
        "currents": True,
    }
    if region_catalog.is_reference_only(group):
        result["currents"] = False
        result["ocean"]["missing_fields"] = []
        raw = _reference_candidates(group, features)
        result["candidates"], result["rejected"] = _validate(raw, bbox, features, True)
        return result

    spacing = _grid_spacing_for(
        bbox, th["candidates"]["grid_spacing_deg"], limits["max_grid_points"]
    )
    result["spacing"] = spacing
    if spacing != th["candidates"]["grid_spacing_deg"]:
        result["notes"].append(
            f"{group['id']}: grid {spacing}° (bbox luas, dibatasi {limits['max_grid_points']} titik)"
        )
    bathy = bathymetry.fetch_points(bathymetry.grid_points(bbox, spacing))
    osm = openseamap.fetch(bbox)
    ocean = ocean_color.fetch(bbox)
    sst_grid = sst_data.fetch(bbox)
    result.update({"bathy": bathy, "osm": osm, "ocean": ocean, "sst": sst_grid})

    budget = int(limits["max_spots_per_region"])
    primary_cap = max(1, min(4, budget // 4))
    cand_cfg = {
        **th["candidates"],
        "max_spots": primary_cap,
    }
    used_cfg = cand_cfg
    cands = candidate_mod.build(bathy["values"], spacing, osm["items"], gpx_items, cand_cfg)
    if not cands:
        relax = th["candidates"].get("relax_when_empty") or {}
        if relax:
            used_cfg = {**cand_cfg, **relax}
            cands = candidate_mod.build(
                bathy["values"], spacing, osm["items"], gpx_items, used_cfg
            )
            result["notes"].append(
                f"kandidat kosong di {group['id']}; ambang morfologi dilonggarkan"
            )
    if attempt > 1 and len(cands) < 3:
        relaxed = {
            **used_cfg,
            "min_relative_rise_m": max(
                0.5, th["candidates"]["min_relative_rise_m"] / attempt
            ),
        }
        cands = candidate_mod.build(
            bathy["values"], spacing, osm["items"], gpx_items, relaxed
        )
        result["notes"].append(f"attempt {attempt}: morfologi dilonggarkan ({group['id']})")

    validated, rejected = _validate(cands, bbox, features, True)

    # Pass cakupan: satu titik per area BMKG agar area seperti Selat Madura
    # tidak kosong hanya karena kalah oleh relief yang lebih kuat di area lain.
    own = set(group["bmkg_areas"])
    validated.sort(
        key=lambda s: 0 if ((s.get("bmkg_area") or {}).get("code") in own) else 1
    )
    seen = {(s.get("bmkg_area") or {}).get("code") for s in validated}
    areas = region_catalog.areas_by_code()
    pool: list[dict] = []
    for code in group["bmkg_areas"]:
        if code in seen:
            continue
        box = (areas.get(code) or {}).get("bbox")
        if not box:
            continue
        pts = _area_morphology(bathy["values"], spacing, box, th["candidates"])
        if not pts:
            continue
        got, extra_rejected = _validate(pts[:1], bbox, features, True)
        rejected.extend(extra_rejected)
        pool.extend(got)
    # Selama kuota tersisa, pilih titik yang paling jauh dari spot terpilih
    # supaya sebaran wilayah merata, bukan hanya relief terkuat.
    while pool and len(validated) < budget:
        best, best_d = None, -1.0
        for spot in pool:
            distance = min(
                (
                    haversine_km(spot["lon"], spot["lat"], other["lon"], other["lat"])
                    for other in validated
                ),
                default=1e9,
            )
            if distance > best_d:
                best, best_d = spot, distance
        validated.append(best)
        pool.remove(best)
    validated = _dedupe_candidates(validated, th["candidates"]["min_spot_distance_deg"])

    if not validated:
        fallback = _fallback_spots(features, bbox, bathy)
        validated, extra_rejected = _validate(fallback, bbox, features, False)
        rejected += extra_rejected
        result["notes"].append(
            f"tidak ada kandidat di {group['id']}; memakai titik referensi area BMKG"
        )
    result["candidates"] = validated
    result["rejected"] = rejected
    return result


def _rect_grid_points(bbox: list, spacing: float) -> list[tuple[float, float]]:
    """Titik grid persegi (kontigu) supaya tetangga tersedia untuk metrik relief."""
    west, south, east, north = bbox
    points = []
    lat = south
    while lat <= north + 1e-9:
        lon = west
        while lon <= east + 1e-9:
            points.append((round(lon, 5), round(lat, 5)))
            lon += spacing
        lat += spacing
    return points


def _pick_distinct(items: list[dict], limit: int, min_km: float) -> list[dict]:
    kept: list[dict] = []
    for item in items:
        if len(kept) >= limit:
            break
        if any(
            haversine_km(item["lon"], item["lat"], other["lon"], other["lat"]) < min_km
            for other in kept
        ):
            continue
        kept.append(item)
    return kept


def _recommendation_spots(
    group: dict,
    features: list[dict],
    values: dict,
    spacing: float | None,
    ocean: dict,
    sst_grid: dict,
    area_entries: dict,
    th: dict,
    species_cfg: list[dict],
    reef_points: list[dict],
) -> dict[str, list[dict]]:
    """Spot rekomendasi terbaik untuk tiap area laut BMKG di kelompok ini.

    Tiap titik kandidat dianalisis: relief dasar laut (kenaikan relatif dan
    kemiringan dari tetangga GEBCO), kedalaman, jarak karang/wreck, klorofil,
    SST satelit, pelabuhan terdekat, dan prakiraan BMKG area. Diambil maksimum
    `max_per_area` spot terbaik, minimal `min_per_area`.
    """
    rec_cfg = th.get("recommendations") or {}
    min_per = int(rec_cfg.get("min_per_area", 10))
    max_per = int(rec_cfg.get("max_per_area", 30))
    min_habitat = float(rec_cfg.get("min_habitat_score", 25))
    min_cells = int(rec_cfg.get("min_grid_cells", 120))
    target_points = int(rec_cfg.get("grid_target_points", 400))
    max_points = int(rec_cfg.get("max_points_per_area", 900))
    min_distance_km = float(rec_cfg.get("min_distance_km", 0.3))
    min_spacing = float(rec_cfg.get("min_spacing_deg", 0.005))
    base_spacing = float(spacing or rec_cfg.get("start_spacing_deg", 0.05))
    chl_max_deg = th["habitat"].get("chlorophyll_max_distance_deg", 0.15)

    areas = region_catalog.areas_by_code()
    geometries: dict[str, dict] = {}
    for feature in features:
        code = (feature.get("properties") or {}).get("ID_MAR")
        geometry = feature.get("geometry") or {}
        if code and code not in geometries and geometry.get("type") in ("Polygon", "MultiPolygon"):
            geometries[code] = geometry

    ocean_index = build_point_index(ocean.get("points") or [], "chlorophyll")
    sst_index = build_point_index(sst_grid.get("points") or [], "sst")

    out: dict[str, list[dict]] = {}
    for code in group["bmkg_areas"]:
        area = areas.get(code) or {}
        geometry = geometries.get(code)
        if not area.get("bbox") or not geometry:
            continue
        bbox = area["bbox"]

        # Grid kelompok sudah kontigu; pakai bila cukup banyak titik di area.
        subset: dict = {}
        area_spacing = base_spacing
        if values and spacing:
            margin = spacing
            subset = {
                key: value
                for key, value in values.items()
                if bbox[0] - margin <= float(key.split(",")[0]) <= bbox[2] + margin
                and bbox[1] - margin <= float(key.split(",")[1]) <= bbox[3] + margin
            }
        if len(subset) < min_cells:
            width = max(bbox[2] - bbox[0], min_spacing)
            height = max(bbox[3] - bbox[1], min_spacing)
            area_spacing = max(
                min_spacing, min(base_spacing, math.sqrt(width * height / target_points))
            )
            while (width / area_spacing + 1) * (height / area_spacing + 1) > max_points:
                area_spacing *= 1.15
            points = _rect_grid_points(bbox, area_spacing)
            depths = bathymetry.fetch_points(points)
            subset = dict(depths["values"])

        metrics = candidate_mod.relief_metrics(subset, area_spacing)
        window_bmkg = scoring.window_from_entries(area_entries.get(code, []))

        pool = []
        for key, elevation in subset.items():
            if elevation is None or elevation >= 0:
                continue
            lon, lat = map(float, key.split(","))
            if not point_in_geometry(lon, lat, geometry):
                continue
            relief = metrics.get(key) or {}
            candidate = {
                "lon": round(lon, 4),
                "lat": round(lat, 4),
                "depth_m": round(-elevation, 1),
                "relative_rise_m": relief.get("relative_rise_m"),
                "slope_m": relief.get("slope_m"),
            }
            chlorophyll = lookup_point_index(ocean_index, lon, lat, chl_max_deg)
            sea_temp = lookup_point_index(sst_index, lon, lat, chl_max_deg)
            habitat = scoring.habitat_score(
                candidate,
                th["habitat"],
                reef_points,
                chlorophyll=chlorophyll,
                sst=sea_temp,
            )
            pool.append(
                {
                    **candidate,
                    "_chlorophyll": chlorophyll,
                    "_sst": sea_temp,
                    "_habitat": habitat,
                }
            )
        if not pool:
            continue
        pool.sort(key=lambda item: item["_habitat"], reverse=True)

        scored = []
        for candidate in pool[: max_per * 2]:
            port = validation.nearest_port(candidate["lon"], candidate["lat"], features)
            result = scoring.score_spot(
                candidate,
                limit=th["limits"],
                weights=th["weights"],
                hcfg=th["habitat"],
                acfg=th["access"],
                window=window_bmkg,
                port=port,
                reef_points=reef_points,
                chlorophyll=candidate["_chlorophyll"],
                sst=candidate["_sst"],
            )
            scored.append({**candidate, "port": port, **result})
        scored.sort(key=lambda item: item["score"], reverse=True)

        good = [item for item in scored if item["_habitat"] >= min_habitat]
        if len(good) >= min_per:
            keep = _pick_distinct(good, max_per, min_distance_km)
        else:
            keep = _pick_distinct(
                good + [item for item in scored if item not in good],
                min_per,
                min_distance_km,
            )

        spots = []
        for index, item in enumerate(keep):
            likely_fish = fish_guess.likely_fish(
                {
                    "kind": "rekomendasi",
                    "depth_m": item["depth_m"],
                    "relative_rise_m": item.get("relative_rise_m"),
                    "chlorophyll_mg_m3": item["_chlorophyll"],
                    "sst_c": item["_sst"],
                },
                species_cfg,
                th["habitat"],
                limit=3,
            )
            spots.append(
                {
                    "id": f"rec-{code}-{index + 1}",
                    "name": f"Rekomendasi {area['name']} #{index + 1}",
                    "source": "bmkg_area_grid",
                    "kind": "rekomendasi",
                    "region_id": group["id"],
                    "region_name": group["name"],
                    "lon": item["lon"],
                    "lat": item["lat"],
                    "depth_m": item["depth_m"],
                    "relative_rise_m": item.get("relative_rise_m"),
                    "slope_m": item.get("slope_m"),
                    "bmkg_area": {
                        "code": code,
                        "name": area["name"],
                        "slug": area.get("slug"),
                    },
                    "port": item.get("port"),
                    "status": item["status"],
                    "score": item["score"],
                    "safety_score": item["safety_score"],
                    "habitat_score": item["habitat_score"],
                    "access_score": item["access_score"],
                    "chlorophyll_mg_m3": item["_chlorophyll"],
                    "sst_c": item["_sst"],
                    "likely_fish": likely_fish,
                    "window": window_bmkg,
                    "window_bmkg": window_bmkg,
                    "currents": None,
                }
            )
        if spots:
            out[code] = spots
    return out


def _match_openmeteo(points: list[dict], lon: float, lat: float) -> dict | None:
    best, best_d = None, 1e9
    for item in points:
        req = item.get("requested") or {}
        d = abs(req.get("lon", 0) - lon) + abs(req.get("lat", 0) - lat)
        if d < best_d:
            best, best_d = item, d
    return best if best_d < 0.02 else None


def _build_spot(
    spot: dict,
    group: dict,
    *,
    marine: dict | None,
    wind: dict | None,
    area_entries: dict,
    reef_points: list[dict],
    ocean: dict,
    sst_index: dict,
    th: dict,
    species_cfg: list[dict],
    currents_entry: dict | None,
) -> dict:
    series = build_artifacts.weather_series(spot["id"], marine, wind)
    window_openmeteo = scoring.weather_window(spot["id"], {"spots": {spot["id"]: series}})
    area_code = (spot.get("bmkg_area") or {}).get("code")
    window_bmkg = scoring.window_from_entries(area_entries.get(area_code, []))
    window = scoring.select_window(
        window_openmeteo, window_bmkg, (thresholds().get("window_source") or "worst")
    )
    chlorophyll = ocean_color.lookup(
        ocean,
        spot["lon"],
        spot["lat"],
        th["habitat"].get("chlorophyll_max_distance_deg", 0.15),
    )
    sst_values = [
        v for v in (series.get("sea_surface_temperature") or [])[:24] if v is not None
    ]
    sst = round(sum(sst_values) / len(sst_values), 2) if sst_values else None
    if sst is None:  # lengkapi dari SST satelit bila Open-Meteo tidak tersedia
        sst = lookup_point_index(
            sst_index,
            spot["lon"],
            spot["lat"],
            th["habitat"].get("chlorophyll_max_distance_deg", 0.15),
        )
    scored = scoring.score_spot(
        spot,
        limit=th["limits"],
        weights=th["weights"],
        hcfg=th["habitat"],
        acfg=th["access"],
        window=window,
        port=spot.get("port"),
        reef_points=reef_points,
        chlorophyll=chlorophyll,
        sst=sst,
    )
    likely_fish = fish_guess.likely_fish(
        {
            "kind": spot["kind"],
            "depth_m": spot.get("depth_m"),
            "relative_rise_m": spot.get("relative_rise_m"),
            "chlorophyll_mg_m3": chlorophyll,
            "sst_c": sst,
        },
        species_cfg,
        th["habitat"],
        limit=len(species_cfg),
    )
    return {
        "id": spot["id"],
        "name": spot["name"],
        "source": spot["source"],
        "kind": spot["kind"],
        "region_id": group["id"],
        "region_name": group["name"],
        "bmkg_area_name": (spot.get("bmkg_area") or {}).get("name"),
        "lon": spot["lon"],
        "lat": spot["lat"],
        "depth_m": spot.get("depth_m"),
        "relative_rise_m": spot.get("relative_rise_m"),
        "slope_m": spot.get("slope_m"),
        "bmkg_area": spot.get("bmkg_area"),
        "port": spot.get("port"),
        "status": scored["status"],
        "score": scored["score"],
        "safety_score": scored["safety_score"],
        "habitat_score": scored["habitat_score"],
        "access_score": scored["access_score"],
        "chlorophyll_mg_m3": chlorophyll,
        "sst_c": sst,
        "likely_fish": likely_fish,
        "window": window,
        "window_openmeteo": window_openmeteo,
        "window_bmkg": window_bmkg,
        "currents": currents_entry,
    }


def _dedupe_spots(spots: list[dict]) -> list[dict]:
    """Buang duplikat id / spot yang terlalu berdekatan antarwilayah."""
    from src.util import haversine_km

    kept: list[dict] = []
    seen_ids: set[str] = set()
    for spot in sorted(spots, key=lambda s: s["score"], reverse=True):
        if spot["id"] in seen_ids:
            continue
        if any(
            haversine_km(spot["lon"], spot["lat"], other["lon"], other["lat"]) < 0.5
            for other in kept
        ):
            continue
        kept.append(spot)
        seen_ids.add(spot["id"])
    return kept


def _window_from_summary(marine: dict | None, wind: dict | None) -> dict:
    """Gabungkan ringkasan Open-Meteo (harian) menjadi window 72 jam."""
    m_daily = (marine or {}).get("daily") or {}
    w_daily = (wind or {}).get("daily") or {}
    waves = [v for v in (m_daily.get("wave_height_max") or [])[:3] if v is not None]
    winds = [v for v in (w_daily.get("wind_speed_10m_max") or [])[:3] if v is not None]
    gusts = [v for v in (w_daily.get("wind_gusts_10m_max") or [])[:3] if v is not None]
    return {
        "max_wave_m": max(waves) if waves else None,
        "max_wind_kn": max(winds) if winds else None,
        "max_gust_kn": max(gusts) if gusts else None,
        "samples": len(waves),
    }


def _has_window(window: dict | None) -> bool:
    """True bila window berisi minimal satu nilai maksimum cuaca."""
    return bool(window) and any(
        window.get(key) is not None for key in ("max_wave_m", "max_wind_kn", "max_gust_kn")
    )


def _fill_windows_from_neighbors(
    spots: list[dict], donors: list[dict], max_km: float
) -> dict:
    """Isi ringkasan Open-Meteo kosong dari spot terdekat yang punya data.

    Nilai tidak dikarang: ringkasan disalin apa adanya dari donor nyata dan
    spot diberi label `window_openmeteo_source` (id donor, area, jarak km).
    """
    distances: list[float] = []
    unfilled = 0
    lat_span = max_km / 111.0 if max_km > 0 else 0.0
    usable = [donor for donor in donors if _has_window(donor.get("window_openmeteo"))]
    for spot in spots:
        if _has_window(spot.get("window_openmeteo")):
            continue
        best, best_km = None, max_km
        for donor in usable:
            if donor is spot or abs(donor["lat"] - spot["lat"]) > lat_span:
                continue
            km = haversine_km(spot["lon"], spot["lat"], donor["lon"], donor["lat"])
            if km <= best_km:
                best, best_km = donor, km
        if best is None:
            spot["window_openmeteo_source"] = {"type": "none"}
            unfilled += 1
            continue
        window = best["window_openmeteo"]
        spot["window_openmeteo"] = {
            "max_wave_m": window.get("max_wave_m"),
            "max_wind_kn": window.get("max_wind_kn"),
            "max_gust_kn": window.get("max_gust_kn"),
            "samples": window.get("samples"),
        }
        area = best.get("bmkg_area") or {}
        spot["window_openmeteo_source"] = {
            "type": "neighbor",
            "from_id": best["id"],
            "from_area": area.get("code"),
            "from_area_name": area.get("name"),
            "distance_km": round(best_km, 1),
        }
        distances.append(best_km)
    distances.sort()
    return {
        "filled": len(distances),
        "unfilled": unfilled,
        "median_km": round(distances[len(distances) // 2], 1) if distances else None,
        "farthest_km": round(distances[-1], 1) if distances else None,
    }


def _apply_recommendation_window(
    spot: dict, window_om: dict, th: dict, species_cfg: list[dict]
) -> None:
    """Hitung ulang window gabungan, skor, status, dan ikan spot rekomendasi."""
    window = scoring.select_window(
        window_om, spot.get("window_bmkg") or {}, (th.get("window_source") or "worst")
    )
    safety = scoring.safety_score(th["limits"], window)
    habitat = spot.get("habitat_score") or 0
    access = spot.get("access_score") or 0
    total = scoring.total_score(safety, habitat, access, th["weights"])
    spot.update(
        {
            "window_openmeteo": window_om,
            "window": window,
            "safety_score": safety,
            "score": total,
            "status": scoring.status_for(th["limits"], window),
        }
    )
    spot["likely_fish"] = fish_guess.likely_fish(
        {
            "kind": "rekomendasi",
            "depth_m": spot.get("depth_m"),
            "relative_rise_m": spot.get("relative_rise_m"),
            "chlorophyll_mg_m3": spot.get("chlorophyll_mg_m3"),
            "sst_c": spot.get("sst_c"),
        },
        species_cfg,
        th["habitat"],
        limit=3,
    )


def _enrich_recommendations(
    recommendations: dict[str, list[dict]],
    th: dict,
    species_cfg: list[dict],
    extra_donors: list[dict] | None = None,
) -> dict:
    """Lengkapi spot rekomendasi: Open-Meteo ringkas + arus atas/bawah HYCOM.

    Spot yang ringkasan Open-Meteo-nya gagal diambil diisi dari spot terdekat
    yang berhasil (`neighbor_max_km`), dengan label sumber di tiap spot.
    """
    spots = [spot for items in recommendations.values() for spot in items]
    if not spots:
        return {
            "spots": 0,
            "errors": 0,
            "currents_missing": 0,
            "neighbor_filled": 0,
            "neighbor_unfilled": 0,
            "neighbor_max_km": 0,
            "neighbor_median_km": None,
            "neighbor_farthest_km": None,
        }
    summary = openmeteo.fetch_summary([(spot["lon"], spot["lat"]) for spot in spots])
    by_region: dict[str, list[dict]] = {}
    for spot in spots:
        by_region.setdefault(spot["region_id"], []).append(spot)
    current_by_spot: dict[str, dict] = {}
    currents_missing = 0
    for region_id, items in by_region.items():
        if region_id.startswith("m"):  # kelompok samudra: subset HYCOM terlalu luas
            continue
        data = currents.fetch(items, max_levels=20)
        currents_missing += len(data["missing_fields"])
        current_by_spot.update(data["spots"])
    for spot in spots:
        marine = _match_openmeteo(summary["marine"], spot["lon"], spot["lat"])
        wind = _match_openmeteo(summary["wind"], spot["lon"], spot["lat"])
        window_om = _window_from_summary(marine, wind)
        spot["window_openmeteo"] = window_om
        spot["window_openmeteo_source"] = (
            {"type": "direct"} if _has_window(window_om) else {"type": "none"}
        )
        current = (marine or {}).get("current") or {}
        sst_now = current.get("sea_surface_temperature")
        if spot.get("sst_c") is None and sst_now is not None:
            spot["sst_c"] = round(float(sst_now), 2)
    donors = [
        spot
        for spot in spots
        if (spot.get("window_openmeteo_source") or {}).get("type") == "direct"
    ]
    donors.extend(extra_donors or [])
    max_km = float((th.get("recommendations") or {}).get("neighbor_max_km", 100))
    neighbor = _fill_windows_from_neighbors(spots, donors, max_km)
    for spot in spots:
        _apply_recommendation_window(
            spot, spot.get("window_openmeteo") or {}, th, species_cfg
        )
        spot["currents"] = current_by_spot.get(spot["id"])
    for items in recommendations.values():
        items.sort(key=lambda s: s["score"], reverse=True)
    return {
        "spots": len(spots),
        "errors": len(summary["errors"]),
        "currents_missing": currents_missing,
        "neighbor_filled": neighbor["filled"],
        "neighbor_unfilled": neighbor["unfilled"],
        "neighbor_max_km": max_km,
        "neighbor_median_km": neighbor["median_km"],
        "neighbor_farthest_km": neighbor["farthest_km"],
    }


def full_pipeline(attempt: int, run_id: str, region_ids: list[str] | None = None) -> dict:
    cfg = regions()
    th = thresholds()
    limits = th.get("regions") or {}
    species_cfg = fish_species()["species"]
    coverage = cfg["region"]
    selected = region_catalog.select_groups(region_ids)
    if not selected:
        raise RuntimeError("tidak ada wilayah dipilih")
    selected_islands = {group.get("island") for group in selected}
    region_meta = {
        "id": coverage["id"],
        "name": coverage["name"],
        "bbox": coverage["bbox"],
        "islands": [
            {"id": island["id"], "name": island["name"]}
            for island in region_catalog.islands()
            if island["id"] in selected_islands
        ],
        "subregions": region_catalog.subregion_meta(selected),
    }
    boxes = [region_catalog.group_bbox(group) for group in selected]
    selection_bbox = (
        coverage["bbox"]
        if len(selected) == len(region_catalog.groups())
        else [
            min(box[0] for box in boxes),
            min(box[1] for box in boxes),
            max(box[2] for box in boxes),
            max(box[3] for box in boxes),
        ]
    )
    notes = [f"wilayah diproses: {len(selected)} kelompok BMKG"]

    bmkg_data = bmkg.fetch_all(
        region_catalog.area_codes(selected), region_catalog.port_codes(selected)
    )
    # Perairan pesisir (P.*) dicek sebelum samudra (M.*) agar spot pesisir
    # tidak dilabeli area samudra yang polygonnya tumpang tindih.
    features = validation.order_features(bmkg_data["geojson"]["features"])
    sat = satellite.fetch()
    gpx = garmin_gpx.fetch()

    # ---- Tahap 1: kandidat per wilayah (batimetri/OSM/klorofil per bbox) ----
    region_ctx = []
    all_rejected: list[dict] = []
    bathy_missing_total = 0
    for group in selected:
        ctx = _collect_candidates(group, attempt, th, features, gpx["items"], limits)
        region_ctx.append(ctx)
        all_rejected.extend(ctx["rejected"])
        bathy_missing_total += len(ctx["bathy"].get("missing") or [])
        notes.extend(ctx["notes"])

    # ---- Tahap 2: cuaca Open-Meteo untuk semua spot sekaligus (batch 40) ----
    all_candidates = [spot for ctx in region_ctx for spot in ctx["candidates"]]
    points = [(spot["lon"], spot["lat"]) for spot in all_candidates]
    meteo = openmeteo.fetch_points(points) if points else {"marine": [], "wind": [], "errors": []}

    # ---- Tahap 3: arus, skor, dan layer per wilayah ----
    area_entries = {area["code"]: area["entries"] for area in bmkg_data["areas"]}
    known_codes = set(area_entries)
    extra_codes = sorted(
        {
            (spot.get("bmkg_area") or {}).get("code")
            for ctx in region_ctx
            for spot in ctx["candidates"]
        }
        - known_codes
        - {None}
    )
    if extra_codes:
        extra = bmkg.fetch_areas(extra_codes)
        bmkg_data["areas"] += extra
        area_entries = {area["code"]: area["entries"] for area in bmkg_data["areas"]}
        notes.append(f"prakiraan BMKG tambahan: {len(extra_codes)} area")

    spots_all: list[dict] = []
    recommendations: dict[str, list[dict]] = {}
    layers_acc = {"spots": [], "contours": [], "reefs": [], "ports": [], "areas": []}
    currents_missing = 0
    currents_run = None
    for ctx in region_ctx:
        group = ctx["group"]
        reef_points = [
            item
            for item in ctx["osm"]["items"]
            if item.get("kind") in ("reef", "wreck", "rock")
        ]
        recommendations.update(
            _recommendation_spots(
                group,
                features,
                ctx["bathy"]["values"],
                ctx["spacing"],
                ctx["ocean"],
                ctx["sst"],
                area_entries,
                th,
                species_cfg,
                reef_points,
            )
        )
        currents_data = (
            currents.fetch(ctx["candidates"])
            if ctx["candidates"] and ctx["currents"]
            else {"spots": {}, "missing_fields": [], "run": None}
        )
        currents_missing += len(currents_data["missing_fields"])
        currents_run = currents_run or currents_data.get("run")
        sst_idx = build_point_index(ctx["sst"].get("points") or [], "sst")
        for spot in ctx["candidates"]:
            spots_all.append(
                _build_spot(
                    spot,
                    group,
                    marine=_match_openmeteo(meteo["marine"], spot["lon"], spot["lat"]),
                    wind=_match_openmeteo(meteo["wind"], spot["lon"], spot["lat"]),
                    area_entries=area_entries,
                    reef_points=reef_points,
                    ocean=ctx["ocean"],
                    sst_index=sst_idx,
                    th=th,
                    species_cfg=species_cfg,
                    currents_entry=currents_data["spots"].get(spot["id"]),
                )
            )
        layers_acc["contours"].extend(
            export.depth_contours_geojson(
                ctx["bathy"]["values"], ctx["bbox"], th["contours"]["levels_m"]
            )["features"]
        )
        layers_acc["reefs"].extend(
            export.reefs_geojson(ctx["osm"]["items"], ctx["bbox"])["features"]
        )

    enrich = _enrich_recommendations(
        recommendations, th, species_cfg, extra_donors=spots_all
    )
    if enrich["errors"]:
        notes.append(f"ringkasan Open-Meteo rekomendasi gagal: {enrich['errors']} batch")
    if enrich["neighbor_filled"]:
        notes.append(
            f"ringkasan Open-Meteo tetangga: {enrich['neighbor_filled']} spot "
            f"(median {enrich['neighbor_median_km']} km, terjauh "
            f"{enrich['neighbor_farthest_km']} km, batas {enrich['neighbor_max_km']:.0f} km)"
        )
    if enrich["neighbor_unfilled"]:
        notes.append(
            f"ringkasan Open-Meteo tidak tersedia: {enrich['neighbor_unfilled']} spot "
            f"(tetangga > {enrich['neighbor_max_km']:.0f} km); memakai prakiraan BMKG area"
        )
    if enrich["currents_missing"]:
        notes.append(f"arus HYCOM rekomendasi tidak lengkap: {enrich['currents_missing']} wilayah")

    spots_all = _dedupe_spots(spots_all)
    max_total = int(limits.get("max_spots_total", len(spots_all) or 1))
    if len(spots_all) > max_total:
        notes.append(f"spot dibatasi {max_total} dari {len(spots_all)}")
        spots_all = spots_all[:max_total]

    area_codes = sorted(
        {code for group in selected for code in group["bmkg_areas"]} | set(extra_codes)
    )
    layers = {
        "spots": export.spots_geojson(spots_all),
        "contours": {"type": "FeatureCollection", "features": layers_acc["contours"]},
        "reefs": {"type": "FeatureCollection", "features": layers_acc["reefs"]},
        "ports": export.ports_geojson(features, selection_bbox),
        "areas": export.areas_geojson(features, coverage["bbox"], area_codes),
    }

    missing = []
    if bathy_missing_total:
        missing.append(f"bathymetry_points ({bathy_missing_total} titik kosong)")
    if any(ctx["osm"]["errors"] for ctx in region_ctx):
        missing.append("osm_partial")
    if meteo["errors"]:
        missing.append("open_meteo_partial")
    missing.extend(sat.get("missing_fields") or [])
    if any(ctx["ocean"].get("missing_fields") for ctx in region_ctx):
        missing.append("chlorophyll_partial")
    if currents_missing:
        missing.append("hycom_currents_partial")
    bmkg_missing = bmkg_data.get("missing_fields") or []
    if bmkg_missing:
        missing.append(f"bmkg_partial ({len(bmkg_missing)} kode)")

    sources = {
        "bmkg": {
            "status": "ok" if not bmkg_missing else "partial",
            "retrieved_at": bmkg_data["retrieved_at"],
            "areas": len(bmkg_data["areas"]),
            "ports": len(bmkg_data["ports"]),
            "note": "MCP BMKG tidak tersedia; memakai API FISP publik",
        },
        "open_meteo": {"status": "ok" if not meteo["errors"] else "partial", "retrieved_at": meteo["retrieved_at"]},
        "gebco": {
            "status": "partial" if bathy_missing_total else "ok",
            "retrieved_at": iso_utc(),
        },
        "osm": {
            "status": "ok" if not any(ctx["osm"]["errors"] for ctx in region_ctx) else "partial",
            "items": sum(len(ctx["osm"]["items"]) for ctx in region_ctx),
        },
        "satellite": {
            "status": "ok" if not sat.get("missing_fields") else "partial",
            "chlorophyll": sat["chlorophyll"],
            "sst": sat["sst"],
        },
        "ocean_color": {
            "status": "ok" if not any(ctx["ocean"].get("missing_fields") for ctx in region_ctx) else "partial",
            "dataset": "esa-cci-chla-8d-v6-0",
            "points": sum(len(ctx["ocean"].get("points") or []) for ctx in region_ctx),
        },
        "hycom_currents": {
            "status": "ok" if not currents_missing else "partial",
            "retrieved_at": iso_utc(),
            "run": currents_run,
            "note": "arus atas & bawah (model global 1/12°, indikatif)",
        },
    }
    if gpx["items"]:  # hanya muncul bila pengguna mengimpor file GPX Garmin
        sources["garmin_gpx"] = {
            "status": "ok",
            "files": gpx["files"],
            "items": len(gpx["items"]),
        }

    bundle = {
        "region": region_meta,
        "thresholds": th,
        "spots": spots_all,
        "marine_by_spot": {
            spot_id: item
            for spot_id, item in {
                spot["id"]: _match_openmeteo(meteo["marine"], spot["lon"], spot["lat"])
                for spot in spots_all
            }.items()
            if item
        },
        "wind_by_spot": {
            spot_id: item
            for spot_id, item in {
                spot["id"]: _match_openmeteo(meteo["wind"], spot["lon"], spot["lat"])
                for spot in spots_all
            }.items()
            if item
        },
        "bmkg_areas": bmkg_data["areas"],
        "bmkg_ports": bmkg_data["ports"],
        "recommendations": recommendations,
        "warnings": bmkg_data["warnings"],
        "layers": layers,
        "sources": sources,
        "missing_fields": missing,
        "garmin_files": gpx["files"],
        "satellite": {
            "chlorophyll": sat["chlorophyll"],
            "sst": sat["sst"],
            "wmts": sat["wmts"],
        },
        "data_version": iso_utc(),
        "weather_updated_at": iso_utc(),
        "full_updated_at": iso_utc(),
    }
    artifacts = build_artifacts.build(bundle)
    qc = checks.run_all(bundle, artifacts)
    return {
        "bundle": bundle,
        "artifacts": artifacts,
        "qc": qc,
        "notes": notes,
        "rejected": all_rejected[:20],
    }


def weather_pipeline(run_id: str) -> dict:
    """Light refresh: only Open-Meteo for existing spots + weather artifacts."""
    app_data = read_json(WEB_DATA_DIR / "app_data.json")
    if not app_data:
        return {"qc": {"status": "FAIL", "findings": [{"check": "api", "status": "FAIL", "owner": "orchestrator", "message": "app_data.json belum ada; jalankan full refresh"}]}}
    spots = app_data.get("spots") or []
    points = [(s["lon"], s["lat"]) for s in spots]
    meteo = openmeteo.fetch_points(points) if points else {"marine": [], "wind": [], "errors": []}
    marine_by_spot, wind_by_spot = {}, {}
    for spot in spots:
        marine_by_spot[spot["id"]] = _match_openmeteo(meteo["marine"], spot["lon"], spot["lat"])
        wind_by_spot[spot["id"]] = _match_openmeteo(meteo["wind"], spot["lon"], spot["lat"])
    previous = (read_json(WEB_DATA_DIR / "weather.json") or {}).get("spots") or {}
    series_by_spot: dict[str, dict] = {}
    fresh = 0
    for spot in spots:
        series = build_artifacts.weather_series(
            spot["id"], marine_by_spot.get(spot["id"]), wind_by_spot.get(spot["id"])
        )
        old = previous.get(spot["id"]) or {}
        if not series["time"] and old.get("time"):
            series = old  # sumber gagal: jangan timpa seri lama dengan data kosong
        elif series["time"]:
            fresh += 1
        series_by_spot[spot["id"]] = series
    if fresh == 0:
        return {
            "qc": {
                "status": "PASS",
                "findings": [
                    {
                        "check": "timestamps",
                        "status": "WARN",
                        "owner": "data_fetcher",
                        "message": "Open-Meteo tidak tersedia; data cuaca lama dipertahankan",
                    }
                ],
            },
            "sources": {"open_meteo": {"status": "partial"}},
        }
    weather = {"updated_at": iso_utc(), "spots": series_by_spot}
    write_json(WEB_DATA_DIR / "weather.json", weather)
    app_data["meta"]["weather_updated_at"] = weather["updated_at"]
    write_json(WEB_DATA_DIR / "app_data.json", app_data)
    meta = read_json(WEB_DATA_DIR / "meta.json", {}) or {}
    meta["weather_updated_at"] = weather["updated_at"]
    write_json(WEB_DATA_DIR / "meta.json", meta)
    findings = checks.check_units(weather) + checks.check_timestamps(app_data, weather)
    failed = [f for f in findings if f["status"] == "FAIL"]
    return {
        "qc": {
            "status": "PASS" if not failed else "FAIL",
            "findings": findings,
        },
        "sources": {"open_meteo": {"status": "ok" if not meteo["errors"] else "partial"}},
    }


def bmkg_pipeline(run_id: str) -> dict:
    """Light refresh: prakiraan BMKG saja (dipakai saat Open-Meteo kena limit).

    Memperbarui entries area/pelabuhan BMKG, jendela BMKG tiap spot, lalu
    menggabungkan ulang dengan jendela Open-Meteo yang sudah ada sesuai
    ``window_source``. Tidak memanggil Open-Meteo sama sekali.
    """
    app_data = read_json(WEB_DATA_DIR / "app_data.json")
    if not app_data:
        return {
            "qc": {
                "status": "FAIL",
                "findings": [
                    {
                        "check": "api",
                        "status": "FAIL",
                        "owner": "orchestrator",
                        "message": "app_data.json belum ada; jalankan full refresh",
                    }
                ],
            }
        }
    th = thresholds()
    selected = region_catalog.select_groups(None)
    bmkg_data = bmkg.fetch_all(
        region_catalog.area_codes(selected), region_catalog.port_codes(selected)
    )
    area_entries = {area["code"]: area["entries"] for area in bmkg_data["areas"]}
    source = th.get("window_source") or "worst"
    for spot in app_data.get("spots") or []:
        code = (spot.get("bmkg_area") or {}).get("code")
        window_bmkg = scoring.window_from_entries(area_entries.get(code, []))
        spot["window_bmkg"] = window_bmkg
        window = scoring.select_window(
            spot.get("window_openmeteo") or {}, window_bmkg, source
        )
        spot["window"] = window
        safety = scoring.safety_score(th["limits"], window)
        spot["safety_score"] = safety
        spot["score"] = scoring.total_score(
            safety, spot.get("habitat_score") or 0, spot.get("access_score") or 0, th["weights"]
        )
        spot["status"] = scoring.status_for(th["limits"], window)
    app_data["bmkg_areas"] = bmkg_data["areas"]
    app_data["bmkg_ports"] = bmkg_data["ports"]
    app_data["warnings"] = bmkg_data["warnings"]
    updated = iso_utc()
    app_data.setdefault("meta", {})["bmkg_updated_at"] = updated
    write_json(WEB_DATA_DIR / "app_data.json", app_data)
    meta = read_json(WEB_DATA_DIR / "meta.json", {}) or {}
    meta["bmkg_updated_at"] = updated
    write_json(WEB_DATA_DIR / "meta.json", meta)
    missing = len(bmkg_data.get("missing_fields") or [])
    findings = [
        {
            "check": "bmkg",
            "status": "PASS",
            "owner": "data_fetcher",
            "message": f"prakiraan BMKG diperbarui ({len(bmkg_data['areas'])} area, {len(bmkg_data['ports'])} pelabuhan); kode tanpa data: {missing}",
        }
    ]
    return {"qc": {"status": "PASS", "findings": findings}, "sources": {"bmkg": {"status": "ok" if not missing else "partial"}}}


def _payload(run_id: str, attempt: int, status: str, artifacts: dict, notes: str) -> dict:
    return {
        "run_id": run_id,
        "attempt": attempt,
        "status": status,
        "data_or_artifacts": artifacts,
        "notes": notes,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fishing Spot Finder orchestrator (Indonesia, wilayah BMKG)")
    parser.add_argument("--mode", choices=["full", "weather", "bmkg"], default="full")
    parser.add_argument("--run-id", default=None)
    parser.add_argument(
        "--region",
        action="append",
        default=None,
        help="id kelompok wilayah (mis. p-o) atau kode area BMKG (mis. P.O.24); boleh diulang; default semua",
    )
    args = parser.parse_args(argv)
    ensure_dirs()
    lock_fd, lock_path = _acquire_lock()
    if lock_fd is None:
        print("Run lain sedang berjalan (runs/.lock). Coba lagi nanti.")
        return 3
    import atexit

    atexit.register(lambda: (os.close(lock_fd), lock_path.unlink(missing_ok=True)))
    run_id = args.run_id or datetime.now(timezone.utc).strftime("run-%Y%m%dT%H%M%SZ")
    run_dir = RUNS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    if args.mode == "weather":
        result = weather_pipeline(run_id)
        status = result["qc"]["status"]
        write_json(
            run_dir / "payload_attempt1.json",
            _payload(run_id, 1, status, {"sources": result.get("sources", {})}, "weather refresh"),
        )
        print(json.dumps({"run_id": run_id, "mode": "weather", "status": status, "findings": result["qc"]["findings"]}, ensure_ascii=False, indent=1))
        return 0 if status == "PASS" else 1

    if args.mode == "bmkg":
        result = bmkg_pipeline(run_id)
        status = result["qc"]["status"]
        write_json(
            run_dir / "payload_attempt1.json",
            _payload(run_id, 1, status, {"sources": result.get("sources", {})}, "bmkg refresh"),
        )
        print(json.dumps({"run_id": run_id, "mode": "bmkg", "status": status, "findings": result["qc"]["findings"]}, ensure_ascii=False, indent=1))
        return 0 if status == "PASS" else 1

    last = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        print(f"[attempt {attempt}/{MAX_ATTEMPTS}] run {run_id}")
        try:
            result = full_pipeline(attempt, run_id, region_ids=args.region)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            write_json(
                run_dir / f"payload_attempt{attempt}.json",
                _payload(run_id, attempt, "FAIL", {}, f"exception: {exc}"),
            )
            last = {"qc": {"status": "FAIL", "findings": [{"check": "api", "status": "FAIL", "owner": "orchestrator", "message": str(exc)}]}}
            continue
        last = result
        qc = result["qc"]
        write_json(
            run_dir / f"payload_attempt{attempt}.json",
            _payload(
                run_id,
                attempt,
                qc["status"],
                {
                    "spots": len(result["bundle"]["spots"]),
                    "layers": {k: len(v.get("features", [])) for k, v in result["bundle"]["layers"].items()},
                    "rejected": result["rejected"],
                },
                "; ".join(result["notes"]) or "ok",
            ),
        )
        if qc["status"] == "PASS":
            break
        print(json.dumps(qc["failed"], ensure_ascii=False, indent=1))

    final = last["qc"]
    report = {
        "run_id": run_id,
        "status": final["status"],
        "attempts_used": attempt,
        "attempts_max": MAX_ATTEMPTS,
        "findings": final["findings"],
        "sources": last["bundle"]["sources"] if last and "bundle" in last else {},
        "spots": len(last["bundle"]["spots"]) if last and "bundle" in last else 0,
    }
    write_json(run_dir / "qc_report.json", report)
    lines = [
        f"# Laporan Run {run_id}",
        "",
        f"- Status: **{report['status']}**",
        f"- Percobaan: **{report['attempts_used']}/{MAX_ATTEMPTS}**",
        f"- Jumlah spot: {report['spots']}",
        "",
        "## Temuan QC",
        "",
        "| Check | Status | Owner | Pesan |",
        "|---|---|---|---|",
    ]
    for f in report["findings"]:
        lines.append(f"| {f['check']} | {f['status']} | {f['owner']} | {f['message'][:160]} |")
    (run_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"run_id": run_id, "status": report["status"], "attempts": report["attempts_used"]}, ensure_ascii=False))
    return 0 if report["status"] == "PASS" else 2


if __name__ == "__main__":
    sys.exit(main())
