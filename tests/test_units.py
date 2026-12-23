"""Unit tests for geometry and scoring."""
from src.map_mapper import fish_guess, scoring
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


def test_total_score_weights():
    weights = {"safety": 0.2, "habitat": 0.7, "access": 0.1}
    assert scoring.total_score(100, 100, 100, weights) == 100
    assert scoring.total_score(0, 100, 0, weights) == 70
    # tanpa komponen keamanan: habitat dan akses dibagi rata
    assert scoring.total_score(None, 80, 40, weights) == 60.0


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


def test_chlorophyll_curve_matches_research_optimum():
    from src.util import thresholds

    hcfg = thresholds()["habitat"]
    # 0.2 mg/m3 adalah puncak studi skipjack/mackerel di perairan Indonesia.
    assert scoring.chlorophyll_score(0.2, hcfg) == 15
    # Perairan sangat keruh tidak boleh dianggap optimal.
    assert scoring.chlorophyll_score(2.5, hcfg) < scoring.chlorophyll_score(0.6, hcfg)
    assert scoring.chlorophyll_score(hcfg["chlorophyll_max_mg_m3"], hcfg) == 0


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


# ------------------------------------------------------------- fish guess
def _fish_species(**overrides):
    species = {
        "id": "uji",
        "name": "Ikan Uji",
        "latin": "Testus testus",
        "badge": "common",
        "base_probability": 0.8,
        "habitat": "Pelagis Kecil",
        "depth_min_m": 10,
        "depth_max_m": 40,
        "months": list(range(1, 13)),
        "technique": "Pancing",
    }
    species.update(overrides)
    return species


FISH_SPOT = {
    "kind": "morfologi",
    "depth_m": 20,
    "relative_rise_m": 4,
    "chlorophyll_mg_m3": 1.0,
    "sst_c": 29,
}


def test_fish_season_label():
    assert fish_guess.season_label(list(range(1, 13))) == "Sepanjang tahun"
    assert fish_guess.season_label([4, 5, 6, 7, 8, 9]) == "Apr–Sep"
    assert fish_guess.season_label([10, 11, 12, 1, 2, 3]) == "Okt–Mar"


def test_fish_depth_match_prefers_inside_range():
    species = [_fish_species(depth_min_m=10, depth_max_m=30)]
    inside = fish_guess.likely_fish(FISH_SPOT, species, HCFG, month=1)[0]["likelihood"]
    outside = fish_guess.likely_fish(
        {**FISH_SPOT, "depth_m": 90}, species, HCFG, month=1
    )[0]["likelihood"]
    assert inside > outside


def test_fish_depth_mismatch_suppresses_strongly():
    species = [_fish_species(depth_min_m=5, depth_max_m=20, base_probability=0.9)]
    near = fish_guess.likely_fish(
        {**FISH_SPOT, "depth_m": 15}, species, HCFG, month=1
    )[0]["likelihood"]
    far = fish_guess.likely_fish(
        {**FISH_SPOT, "depth_m": 120}, species, HCFG, month=1
    )[0]["likelihood"]
    assert far < near / 3


def test_fish_season_changes_likelihood():
    species = [_fish_species(months=[1, 2, 3])]
    in_season = fish_guess.likely_fish(FISH_SPOT, species, HCFG, month=2)[0]["likelihood"]
    off_season = fish_guess.likely_fish(FISH_SPOT, species, HCFG, month=8)[0]["likelihood"]
    assert in_season > off_season


def test_fish_reef_species_prefers_structure():
    species = [_fish_species(habitat="Demersal Karang")]
    base = {"depth_m": 25, "chlorophyll_mg_m3": 1.0, "sst_c": 29}
    on_reef = fish_guess.likely_fish(
        {**base, "kind": "reef", "relative_rise_m": 8}, species, HCFG, month=1
    )[0]["likelihood"]
    flat = fish_guess.likely_fish(
        {**base, "kind": "morfologi", "relative_rise_m": 0}, species, HCFG, month=1
    )[0]["likelihood"]
    assert on_reef > flat


def test_fish_uses_habitat_weights():
    species = [_fish_species()]  # pelagis: komponen rise/reef tidak dipakai
    good = {**FISH_SPOT, "chlorophyll_mg_m3": 1.0, "sst_c": 29}
    poor = {**FISH_SPOT, "chlorophyll_mg_m3": 0.01, "sst_c": 34}
    good_score = fish_guess.likely_fish(good, species, HCFG, month=1)[0]["likelihood"]
    poor_score = fish_guess.likely_fish(poor, species, HCFG, month=1)[0]["likelihood"]
    assert good_score > poor_score


def test_fish_catch_prior_scales_with_landings():
    assert fish_guess._catch_prior({"catch_ton_2022": 250.0}, 1000.0) == 0.45
    # Tanpa data tangkapan, prior riset tetap dipakai.
    assert fish_guess._catch_prior({"base_probability": 0.8}, 1000.0) == 0.8


def test_fish_landed_species_outranks_rare_one():
    common = _fish_species(id="umum", catch_ton_2022=1000.0, base_probability=0.1)
    bycatch = _fish_species(id="sampingan", catch_ton_2022=5.0, base_probability=0.9)
    result = fish_guess.likely_fish(FISH_SPOT, [common, bycatch], HCFG, month=1)
    assert result[0]["id"] == "umum"


def test_fish_returns_sorted_top_limit():
    species = [
        _fish_species(id=f"sp{i}", base_probability=i / 10) for i in range(1, 8)
    ]
    result = fish_guess.likely_fish(FISH_SPOT, species, HCFG, month=1, limit=5)
    assert len(result) == 5
    scores = [item["likelihood"] for item in result]
    assert scores == sorted(scores, reverse=True)
