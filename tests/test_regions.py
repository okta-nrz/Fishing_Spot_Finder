"""Unit tests for the national BMKG region catalog and region helpers."""
import pytest

from src import region_catalog
from src.orchestrator import _grid_spacing_for, _representative_point
from src.util import point_in_geometry


def test_catalog_covers_every_bmkg_area():
    groups = region_catalog.groups()
    areas = region_catalog.areas_by_code()
    assert groups and areas
    covered = {code for group in groups for code in group["bmkg_areas"]}
    assert covered == set(areas)


def test_select_groups_by_group_id_and_area_code():
    first = region_catalog.groups()[0]
    assert region_catalog.select_groups([first["id"]])[0]["id"] == first["id"]
    area = first["bmkg_areas"][0]
    assert region_catalog.select_groups([area])[0]["id"] == first["id"]
    assert len(region_catalog.select_groups(None)) == len(region_catalog.groups())


def test_select_groups_unknown_region_raises():
    with pytest.raises(ValueError):
        region_catalog.select_groups(["tidak-ada"])


def test_group_bbox_clipped_to_national_coverage():
    outer = region_catalog.coverage()["bbox"]
    for group in region_catalog.groups():
        west, south, east, north = region_catalog.group_bbox(group)
        assert outer[0] <= west < east <= outer[2]
        assert outer[1] <= south < north <= outer[3]


def test_reference_only_groups_exist_in_catalog():
    ids = {group["id"] for group in region_catalog.groups()}
    for group_id in region_catalog.coverage().get("reference_only_groups") or []:
        assert group_id in ids


def test_grid_spacing_respects_max_points():
    bbox = region_catalog.coverage()["bbox"]
    spacing = _grid_spacing_for(bbox, 0.03, 4000)
    assert spacing > 0.03
    west, south, east, north = bbox
    count = (int((east - west) / spacing) + 1) * (int((north - south) / spacing) + 1)
    assert count <= 4500


def test_grid_spacing_unchanged_for_small_region():
    assert _grid_spacing_for([112.3, -8.1, 114.6, -6.6], 0.03, 4000) == 0.03


def test_representative_point_inside_concave_polygon():
    geometry = {
        "type": "Polygon",
        "coordinates": [[[0, 0], [10, 0], [10, 2], [2, 2], [2, 10], [0, 10], [0, 0]]],
    }
    # Centroid (4,4) berada di luar bentuk L, jadi harus dicari titik lain.
    point = _representative_point(geometry)
    assert point is not None
    assert point_in_geometry(point[0], point[1], geometry)


# ------------------------------------------------------------ cakupan area
MORPH_CFG = {
    "min_depth_m": 5,
    "max_depth_m": 120,
    "min_relative_rise_m": 3.0,
    "max_slope_m": 25.0,
}


def _flat_grid(spacing: float = 0.1, size: int = 10, peak=(5, 5)) -> dict:
    return {
        f"{round(i * spacing, 4)},{round(j * spacing, 4)}": (
            -30.0 if (i, j) == peak else -50.0
        )
        for i in range(size)
        for j in range(size)
    }


def test_area_morphology_only_scans_area_bbox():
    from src.orchestrator import _area_morphology

    values = _flat_grid()
    near = _area_morphology(values, 0.1, [0.4, 0.4, 0.6, 0.6], MORPH_CFG)
    far = _area_morphology(values, 0.1, [0.0, 0.0, 0.2, 0.2], MORPH_CFG)
    assert len(near) == 1
    assert (near[0]["lon"], near[0]["lat"]) == (0.5, 0.5)
    assert far == []


def test_dedupe_candidates_keeps_first_within_distance():
    from src.orchestrator import _dedupe_candidates

    spots = [
        {"id": "a", "lon": 113.0, "lat": -7.0},
        {"id": "b", "lon": 113.001, "lat": -7.0},
        {"id": "c", "lon": 114.0, "lat": -7.0},
    ]
    assert [s["id"] for s in _dedupe_candidates(spots, 0.015)] == ["a", "c"]


def test_rect_grid_points_contiguous():
    from src.orchestrator import _rect_grid_points

    points = _rect_grid_points([0, 0, 0.2, 0.1], 0.1)
    assert len(points) == 6  # 3 kolom x 2 baris


def test_pick_distinct_min_distance():
    from src.orchestrator import _pick_distinct

    items = [
        {"lon": 113.0, "lat": -7.0},
        {"lon": 113.001, "lat": -7.0},
        {"lon": 114.0, "lat": -7.0},
    ]
    assert len(_pick_distinct(items, 10, 0.5)) == 2


def test_relief_metrics_peak():
    from src.map_mapper.candidates import relief_metrics

    values = {
        "0.0,0.0": -50.0, "0.1,0.0": -50.0, "0.2,0.0": -50.0,
        "0.0,0.1": -50.0, "0.1,0.1": -30.0, "0.2,0.1": -50.0,
        "0.0,0.2": -50.0, "0.1,0.2": -50.0, "0.2,0.2": -50.0,
    }
    metrics = relief_metrics(values, 0.1)
    assert metrics["0.1,0.1"] == {"relative_rise_m": 20.0, "slope_m": 20.0}


def test_point_index_lookup():
    from src.util import build_point_index, lookup_point_index

    index = build_point_index(
        [
            {"lon": 113.4, "lat": -7.0, "chlorophyll": 0.4},
            {"lon": 113.6, "lat": -7.2, "chlorophyll": 0.9},
        ],
        "chlorophyll",
    )
    assert lookup_point_index(index, 113.41, -7.01) == 0.4
    assert lookup_point_index(index, 113.61, -7.19) == 0.9
    assert lookup_point_index(index, 120.0, -7.0) is None


def test_sst_fetch_parses(monkeypatch):
    from src.data_fetcher import sst

    payload = {
        "table": {
            "columnNames": ["time", "latitude", "longitude", "analysed_sst"],
            "rows": [
                ["2026-12-18T12:00:00Z", -7.0, 113.4, 29.5],
                ["2026-12-18T12:00:00Z", -7.1, 113.5, None],
            ],
        }
    }
    monkeypatch.setattr(sst, "http_json", lambda *args, **kwargs: (payload, {}))
    grid = sst.fetch([112.3, -8.1, 114.6, -6.6])
    assert grid["time"] == "2026-12-18T12:00:00Z"
    assert grid["points"] == [{"lat": -7.0, "lon": 113.4, "sst": 29.5}]
    assert grid["missing_fields"] == []
    assert sst.lookup(grid, 113.41, -7.01) == 29.5
    assert sst.lookup(grid, 120.0, -7.0) is None
