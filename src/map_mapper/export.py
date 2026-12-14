"""GeoJSON export: spots, depth contours, reefs, ports, BMKG areas."""
from __future__ import annotations

import numpy as np

from src.util import bbox_contains, point_in_geometry


def spots_geojson(spots: list[dict]) -> dict:
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "id": spot["id"],
                "geometry": {"type": "Point", "coordinates": [spot["lon"], spot["lat"]]},
                "properties": {
                    k: v
                    for k, v in spot.items()
                    if k not in ("lon", "lat")
                },
            }
            for spot in spots
        ],
    }


def reefs_geojson(items: list[dict], bbox: list) -> dict:
    features = []
    for item in items:
        if item.get("kind") not in ("reef", "wreck", "rock", "obstruction"):
            continue
        if not bbox_contains(bbox, item["lon"], item["lat"]):
            continue
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [item["lon"], item["lat"]]},
                "properties": {
                    "kind": item.get("kind"),
                    "name": item.get("name"),
                    **item.get("tags", {}),
                },
            }
        )
    return {"type": "FeatureCollection", "features": features}


def ports_geojson(features: list[dict], bbox: list) -> dict:
    out = []
    for feature in features:
        geometry = feature.get("geometry") or {}
        if geometry.get("type") != "Point":
            continue
        lon, lat = (geometry.get("coordinates") or [None, None])[:2]
        if lon is None or not bbox_contains(bbox, lon, lat):
            continue
        props = feature.get("properties") or {}
        port = props.get("pelabuhan") or {}
        out.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [lon, lat]},
                "properties": {
                    "code": props.get("code"),
                    "name": port.get("id") if isinstance(port, dict) else port,
                    "province": props.get("province"),
                },
            }
        )
    return {"type": "FeatureCollection", "features": out}


def areas_geojson(features: list[dict], bbox: list, codes: list[str]) -> dict:
    out = []
    for feature in features:
        props = feature.get("properties") or {}
        perairan = props.get("perairan") or {}
        if props.get("ID_MAR") not in codes or not perairan.get("id"):
            continue
        geometry = feature.get("geometry") or {}
        if geometry.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        coords = geometry.get("coordinates") or []
        sample = coords[0][0] if geometry["type"] == "Polygon" else coords[0][0][0]
        if not bbox_contains(bbox, sample[0], sample[1]) and not any(
            bbox_contains(bbox, c[0], c[1])
            for c in (coords[0] if geometry["type"] == "Polygon" else coords[0][0])[:50]
        ):
            continue
        out.append(
            {
                "type": "Feature",
                "geometry": geometry,
                "properties": {
                    "code": props.get("ID_MAR"),
                    "name": perairan.get("id"),
                    "name_en": perairan.get("en"),
                    "slug": props.get("slug"),
                },
            }
        )
    return {"type": "FeatureCollection", "features": out}


def depth_contours_geojson(values: dict, bbox: list, levels: list[float]) -> dict:
    """Marching-squares contours from the GEBCO grid using matplotlib."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    if not values:
        return {"type": "FeatureCollection", "features": []}
    lookup = {}
    for key, value in values.items():
        klon, klat = map(float, key.split(","))
        lookup[(round(klon, 4), round(klat, 4))] = value
    lons = sorted({k[0] for k in lookup})
    lats = sorted({k[1] for k in lookup})
    if len(lons) < 3 or len(lats) < 3:
        return {"type": "FeatureCollection", "features": []}
    grid = np.full((len(lats), len(lons)), np.nan)
    for j, lat in enumerate(lats):
        for i, lon in enumerate(lons):
            v = lookup.get((round(lon, 4), round(lat, 4)))
            if v is not None:
                grid[j, i] = v
    if np.isnan(grid).all():
        return {"type": "FeatureCollection", "features": []}
    # Fill missing cells with nearest valid value so contours stay continuous.
    mask = np.isnan(grid)
    if mask.any() and (~mask).any():
        from scipy import ndimage

        _, idx = ndimage.distance_transform_edt(mask, return_indices=True)
        grid = grid[tuple(idx)]
    gmin, gmax = float(np.nanmin(grid)), float(np.nanmax(grid))
    valid_levels = sorted(l for l in levels if gmin < l < gmax)
    if not valid_levels:
        return {"type": "FeatureCollection", "features": []}
    fig, ax = plt.subplots()
    try:
        cs = ax.contour(lons, lats, grid, levels=valid_levels)
        segments = cs.allsegs
    finally:
        plt.close(fig)
    features = []
    for level, segs in zip(valid_levels, segments):
        for seg in segs:
            if len(seg) < 2:
                continue
            features.append(
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [[float(x), float(y)] for x, y in seg],
                    },
                    "properties": {"depth_m": abs(level), "level": level},
                }
            )
    return {"type": "FeatureCollection", "features": features}
