"""Spatial validation: bbox, sea/land, BMKG marine area, port distance."""
from __future__ import annotations

from src.util import bbox_contains, haversine_km, point_in_geometry


def bmkg_area_for(lon: float, lat: float, features: list[dict]) -> dict | None:
    for feature in features:
        props = feature.get("properties") or {}
        perairan = props.get("perairan") or {}
        if not perairan.get("id"):
            continue
        geometry = feature.get("geometry") or {}
        if geometry.get("type") in ("Polygon", "MultiPolygon") and point_in_geometry(
            lon, lat, geometry
        ):
            return {
                "code": props.get("ID_MAR"),
                "name": perairan.get("id"),
                "slug": props.get("slug"),
            }
    return None


def nearest_port(lon: float, lat: float, features: list[dict]) -> dict | None:
    best, best_d = None, 1e9
    for feature in features:
        geometry = feature.get("geometry") or {}
        if geometry.get("type") != "Point":
            continue
        coords = geometry.get("coordinates") or []
        if len(coords) < 2:
            continue
        d = haversine_km(lon, lat, coords[0], coords[1])
        if d < best_d:
            props = feature.get("properties") or {}
            name = props.get("pelabuhan") or props.get("name") or {}
            best = {
                "code": props.get("code") or props.get("ID"),
                "name": name.get("id") if isinstance(name, dict) else name,
                "lon": coords[0],
                "lat": coords[1],
            }
            best_d = d
    if best is None:
        return None
    best["distance_km"] = round(best_d, 1)
    return best


def validate(
    candidate: dict,
    *,
    bbox: list,
    features: list[dict],
    require_bmkg_area: bool = True,
) -> dict:
    lon, lat = candidate["lon"], candidate["lat"]
    result = {"ok": True, "reason": None, "bmkg_area": None, "port": None}
    if not bbox_contains(bbox, lon, lat):
        return {**result, "ok": False, "reason": "di luar bbox pilot"}
    depth = candidate.get("depth_m")  # positive metres below sea level
    if depth is not None and depth <= 0.5:
        return {**result, "ok": False, "reason": "titik di darat/pantai (kedalaman <= 0)"}
    area = bmkg_area_for(lon, lat, features)
    result["bmkg_area"] = area
    if require_bmkg_area and area is None:
        return {**result, "ok": False, "reason": "di luar polygon perairan BMKG"}
    result["port"] = nearest_port(lon, lat, features)
    return result
