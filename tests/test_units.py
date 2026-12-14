"""Unit tests for geometry and scoring."""
from src.map_mapper import scoring
from src.util import bbox_contains, haversine_km, point_in_polygon

LIMIT = {"wave_max_m": 1.25, "wind_max_kn": 15, "gust_max_kn": 20, "waspada_multiplier": 1.5}


def test_bbox():
    assert bbox_contains([112.3, -8.1, 114.6, -6.6], 113.4, -7.2)
    assert not bbox_contains([112.3, -8.1, 114.6, -6.6], 120.0, -7.2)


def test_point_in_polygon_with_hole():
    square = [[[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]]]
    hole = [[4, 4], [6, 4], [6, 6], [4, 6], [4, 4]]
    assert point_in_polygon(2, 2, square)
    assert not point_in_polygon(5, 5, square + [hole])
    assert point_in_polygon(5, 2, square + [hole])


def test_haversine():
    # ~111 km per degree of latitude
    assert 110 < haversine_km(113, -7, 113, -8) < 112


def test_status_thresholds():
    assert scoring.status_for(LIMIT, {"max_wave_m": 0.8, "max_wind_kn": 10, "max_gust_kn": 14}) == "LAYAK"
    assert scoring.status_for(LIMIT, {"max_wave_m": 1.6, "max_wind_kn": 10, "max_gust_kn": 14}) == "WASPADA"
    assert scoring.status_for(LIMIT, {"max_wave_m": 2.5, "max_wind_kn": 10, "max_gust_kn": 14}) == "TIDAK_LAYAK"
    assert scoring.status_for(LIMIT, {"max_wave_m": None, "max_wind_kn": None, "max_gust_kn": None}) == "DATA_TERBATAS"


def test_safety_score_order():
    calm = scoring.safety_score(LIMIT, {"max_wave_m": 0.3, "max_wind_kn": 5, "max_gust_kn": 8})
    rough = scoring.safety_score(LIMIT, {"max_wave_m": 2.0, "max_wind_kn": 25, "max_gust_kn": 35})
    assert calm > rough


def test_habitat_prefers_target_depth():
    hcfg = {"depth_target_min_m": 10, "depth_target_max_m": 80, "reef_proximity_deg": 0.05}
    target = scoring.habitat_score({"lon": 0, "lat": 0, "depth_m": 40}, hcfg, [])
    too_deep = scoring.habitat_score({"lon": 0, "lat": 0, "depth_m": 300}, hcfg, [])
    assert target > too_deep


def test_access_score():
    assert scoring.access_score({"distance_km": 0}, 80) == 100
    assert scoring.access_score({"distance_km": 40}, 80) == 50


HCFG = {
    "weights": {"depth": 20, "rise": 10, "reef": 15, "chlorophyll": 25, "sst": 30},
    "depth_target_min_m": 10,
    "depth_target_max_m": 80,
    "reef_proximity_deg": 0.05,
    "chlorophyll_min_mg_m3": 0.05,
    "chlorophyll_good_min_mg_m3": 0.3,
    "chlorophyll_good_max_mg_m3": 2.5,
    "chlorophyll_max_mg_m3": 5.0,
    "sst_optimal_min_c": 28,
    "sst_optimal_max_c": 31,
    "sst_edge_c": 3,
}


def test_chlorophyll_score_curve():
    assert scoring.chlorophyll_score(None, HCFG) is None
    assert scoring.chlorophyll_score(0.01, HCFG) == 0
    assert scoring.chlorophyll_score(1.0, HCFG) == 15
    assert 0 < scoring.chlorophyll_score(0.2, HCFG) < 15
    assert 0 < scoring.chlorophyll_score(4.0, HCFG) < 15
    assert scoring.chlorophyll_score(6.0, HCFG) == 0


def test_sst_score_curve():
    assert scoring.sst_score(None, HCFG) is None
    assert scoring.sst_score(29, HCFG) == 10
    assert scoring.sst_score(25, HCFG) == 0
    assert scoring.sst_score(34, HCFG) == 0
    assert 0 < scoring.sst_score(27, HCFG) < 10


def test_habitat_satellite_components():
    cand = {"lon": 0, "lat": 0, "depth_m": 40, "relative_rise_m": 5}
    base = scoring.habitat_score(cand, HCFG, [])
    good = scoring.habitat_score(cand, HCFG, [], chlorophyll=0.5, sst=28)
    poor = scoring.habitat_score(cand, HCFG, [], chlorophyll=0.01, sst=34)
    assert 0 <= poor < good <= 100
    assert good != base


def test_habitat_max_is_100():
    cand = {"lon": 0, "lat": 0, "depth_m": 40, "relative_rise_m": 20}
    reef = [{"lon": 0.01, "lat": 0.01}]
    assert scoring.habitat_score(cand, HCFG, reef, chlorophyll=1.0, sst=28) == 100.0


def test_ocean_color_lookup():
    from src.data_fetcher import ocean_color

    grid = {
        "points": [
            {"lon": 113.4, "lat": -7.0, "chlorophyll": 0.4},
            {"lon": 113.6, "lat": -7.2, "chlorophyll": 0.9},
        ]
    }
    assert ocean_color.lookup(grid, 113.41, -7.01) == 0.4
    assert ocean_color.lookup(grid, 113.61, -7.19) == 0.9
    assert ocean_color.lookup(grid, 120.0, -7.0) is None
    assert ocean_color.lookup({}, 113.4, -7.0) is None


def test_ocean_color_fetch_parses(monkeypatch):
    from src.data_fetcher import ocean_color

    payload = {
        "table": {
            "columnNames": ["time", "latitude", "longitude", "chlor_a"],
            "rows": [
                ["2026-09-22T00:00:00Z", -7.0, 113.4, 0.5],
                ["2026-09-22T00:00:00Z", -7.1, 113.5, None],
            ],
        }
    }
    monkeypatch.setattr(ocean_color, "http_json", lambda *args, **kwargs: (payload, {}))
    grid = ocean_color.fetch([112.3, -8.1, 114.6, -6.6])
    assert grid["time"] == "2026-09-22T00:00:00Z"
    assert len(grid["points"]) == 1
    assert grid["points"][0]["chlorophyll"] == 0.5
    assert grid["missing_fields"] == []
