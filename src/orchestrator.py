"""Orchestrator: fetch -> map -> build -> QC with a hard 3-attempt limit."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from src.app_builder import build_artifacts
from src.data_fetcher import (
    bathymetry,
    bmkg,
    garmin_gpx,
    ocean_color,
    openmeteo,
    openseamap,
    satellite,
)
from src.map_mapper import candidates as candidate_mod
from src.map_mapper import export, fish_guess, scoring, validation
from src.qc import checks
from src.util import (
    RUNS_DIR,
    WEB_DATA_DIR,
    ensure_dirs,
    fish_species,
    iso_utc,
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
        lock.unlink(missing_ok=True)
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        return fd, lock
    except FileExistsError:
        return None, lock


def _centroid(geometry: dict) -> tuple[float, float] | None:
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
    return (
        sum(p[0] for p in points) / len(points),
        sum(p[1] for p in points) / len(points),
    )


def _fallback_spots(features: list[dict], bbox: list, bathy: dict) -> list[dict]:
    spots = []
    for feature in features:
        props = feature.get("properties") or {}
        perairan = props.get("perairan") or {}
        geometry = feature.get("geometry") or {}
        if not perairan.get("id") or geometry.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        center = _centroid(geometry)
        if not center:
            continue
        lon, lat = center
        west, south, east, north = bbox
        if not (west <= lon <= east and south <= lat <= north):
            continue
        depth = bathy["values"].get(f"{round(lon, 4)},{round(lat, 4)}")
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


def _match_openmeteo(points: list[dict], lon: float, lat: float) -> dict | None:
    best, best_d = None, 1e9
    for item in points:
        req = item.get("requested") or {}
        d = abs(req.get("lon", 0) - lon) + abs(req.get("lat", 0) - lat)
        if d < best_d:
            best, best_d = item, d
    return best if best_d < 0.02 else None


def full_pipeline(attempt: int, run_id: str) -> dict:
    cfg = regions()
    th = thresholds()
    species_cfg = fish_species()["species"]
    pilot = cfg["pilot"]
    bbox = pilot["bbox"]
    notes = []

    bmkg_data = bmkg.fetch_all()
    bathy_points = bathymetry.grid_points(bbox, th["candidates"]["grid_spacing_deg"])
    bathy = bathymetry.fetch_points(bathy_points)
    osm = openseamap.fetch(bbox)
    gpx = garmin_gpx.fetch()
    sat = satellite.fetch()
    ocean = ocean_color.fetch(bbox)

    candidates = candidate_mod.build(
        bathy["values"],
        th["candidates"]["grid_spacing_deg"],
        osm["items"],
        gpx["items"],
        th["candidates"],
    )
    # Each retry slightly relaxes the morphology threshold for more candidates.
    if attempt > 1 and len(candidates) < 10:
        relaxed = dict(th["candidates"])
        relaxed["min_relative_rise_m"] = max(
            0.5, th["candidates"]["min_relative_rise_m"] / attempt
        )
        candidates = candidate_mod.build(
            bathy["values"], th["candidates"]["grid_spacing_deg"], osm["items"], gpx["items"], relaxed
        )
        notes.append(f"attempt {attempt}: morfologi dilonggarkan")

    features = bmkg_data["geojson"]["features"]
    validated, rejected = [], []
    for cand in candidates:
        result = validation.validate(cand, bbox=bbox, features=features)
        if result["ok"]:
            validated.append({**cand, "bmkg_area": result["bmkg_area"], "port": result["port"]})
        else:
            rejected.append({"id": cand["id"], "reason": result["reason"]})

    if not validated:
        fallback = _fallback_spots(features, bbox, bathy)
        for spot in fallback:
            result = validation.validate(spot, bbox=bbox, features=features, require_bmkg_area=False)
            if result["ok"]:
                validated.append({**spot, "bmkg_area": result["bmkg_area"], "port": result["port"]})
        notes.append("tidak ada kandidat; memakai titik referensi area BMKG")

    points = [(spot["lon"], spot["lat"]) for spot in validated]
    meteo = openmeteo.fetch_points(points) if points else {"marine": [], "wind": [], "errors": []}

    marine_by_spot, wind_by_spot = {}, {}
    for spot in validated:
        marine_by_spot[spot["id"]] = _match_openmeteo(meteo["marine"], spot["lon"], spot["lat"])
        wind_by_spot[spot["id"]] = _match_openmeteo(meteo["wind"], spot["lon"], spot["lat"])

    reef_points = [
        item for item in osm["items"] if item.get("kind") in ("reef", "wreck", "rock")
    ]
    area_entries = {area["code"]: area["entries"] for area in bmkg_data["areas"]}
    spots = []
    for spot in validated:
        series = build_artifacts.weather_series(
            spot["id"], marine_by_spot.get(spot["id"]), wind_by_spot.get(spot["id"])
        )
        window_openmeteo = scoring.weather_window(
            spot["id"], {"spots": {spot["id"]: series}}
        )
        area_code = (spot.get("bmkg_area") or {}).get("code")
        window_bmkg = scoring.window_from_entries(area_entries.get(area_code, []))
        window = scoring.combine_windows(window_openmeteo, window_bmkg)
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
        spots.append(
            {
                "id": spot["id"],
                "name": spot["name"],
                "source": spot["source"],
                "kind": spot["kind"],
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
            }
        )
    spots.sort(key=lambda s: s["score"], reverse=True)

    layers = {
        "spots": export.spots_geojson(spots),
        "contours": export.depth_contours_geojson(
            bathy["values"], bbox, th["contours"]["levels_m"]
        ),
        "reefs": export.reefs_geojson(osm["items"], bbox),
        "ports": export.ports_geojson(features, bbox),
        "areas": export.areas_geojson(features, bbox, pilot["bmkg_areas"]),
    }

    missing = []
    if gpx["missing_fields"]:
        missing.append("garmin_gpx (tidak ada file GPX)")
    if bathy["missing"]:
        missing.append(f"bathymetry_points ({len(bathy['missing'])} titik kosong)")
    if osm["errors"]:
        missing.append("osm_partial")
    if meteo["errors"]:
        missing.append("open_meteo_partial")
    missing.extend(sat.get("missing_fields") or [])
    if ocean["missing_fields"]:
        missing.append("chlorophyll (" + ", ".join(ocean["missing_fields"]) + ")")

    sources = {
        "bmkg": {
            "status": "ok",
            "retrieved_at": bmkg_data["retrieved_at"],
            "areas": len(bmkg_data["areas"]),
            "ports": len(bmkg_data["ports"]),
            "note": "MCP BMKG tidak tersedia; memakai API FISP publik",
        },
        "open_meteo": {"status": "ok" if not meteo["errors"] else "partial", "retrieved_at": meteo["retrieved_at"]},
        "gebco": {"status": "ok" if not bathy["errors"] else "partial", "retrieved_at": bathy["retrieved_at"]},
        "osm": {"status": "ok" if not osm["errors"] else "partial", "items": len(osm["items"]), "cached": osm.get("cached")},
        "garmin_gpx": {"status": "ok" if gpx["items"] else "empty", "files": gpx["files"], "items": len(gpx["items"])},
        "satellite": {"status": "ok" if not sat.get("missing_fields") else "partial", "chlorophyll": sat["chlorophyll"], "sst": sat["sst"]},
        "ocean_color": {
            "status": "ok" if not ocean["missing_fields"] else "partial",
            "retrieved_at": ocean["retrieved_at"],
            "dataset": ocean["dataset"],
            "time": ocean["time"],
            "points": len(ocean["points"]),
        },
    }

    bundle = {
        "pilot": pilot,
        "thresholds": th,
        "spots": spots,
        "marine_by_spot": marine_by_spot,
        "wind_by_spot": wind_by_spot,
        "bmkg_areas": bmkg_data["areas"],
        "bmkg_ports": bmkg_data["ports"],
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
        "rejected": rejected[:20],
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
    weather = {
        "updated_at": iso_utc(),
        "spots": {
            spot["id"]: build_artifacts.weather_series(
                spot["id"], marine_by_spot.get(spot["id"]), wind_by_spot.get(spot["id"])
            )
            for spot in spots
        },
    }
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


def _payload(run_id: str, attempt: int, status: str, artifacts: dict, notes: str) -> dict:
    return {
        "run_id": run_id,
        "attempt": attempt,
        "status": status,
        "data_or_artifacts": artifacts,
        "notes": notes,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fishing Spot Finder orchestrator")
    parser.add_argument("--mode", choices=["full", "weather"], default="full")
    parser.add_argument("--run-id", default=None)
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

    last = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        print(f"[attempt {attempt}/{MAX_ATTEMPTS}] run {run_id}")
        try:
            result = full_pipeline(attempt, run_id)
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
