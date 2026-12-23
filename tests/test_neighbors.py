"""Unit tests for the nearest-neighbor Open-Meteo window fallback."""
from src import orchestrator

DONOR_WINDOW = {
    "max_wave_m": 1.1,
    "max_wind_kn": 12.0,
    "max_gust_kn": 18.0,
    "samples": 3,
}


def _spot(spot_id, lat, lon, area=None, window=None):
    return {
        "id": spot_id,
        "lat": lat,
        "lon": lon,
        "bmkg_area": {"code": area, "name": f"Perairan {area}"} if area else None,
        "window_openmeteo": window
        if window is not None
        else {"max_wave_m": None, "max_wind_kn": None, "max_gust_kn": None, "samples": 0},
    }


def test_neighbor_copies_donor_values_exactly():
    donor = _spot("d1", -6.0, 106.0, "P.A.01", DONOR_WINDOW)
    spot = _spot("s1", -6.1, 106.1, "P.A.02")
    stats = orchestrator._fill_windows_from_neighbors([spot], [donor], 100)
    assert stats["filled"] == 1
    assert spot["window_openmeteo"]["max_wave_m"] == DONOR_WINDOW["max_wave_m"]
    assert spot["window_openmeteo"]["max_wind_kn"] == DONOR_WINDOW["max_wind_kn"]
    source = spot["window_openmeteo_source"]
    assert source["type"] == "neighbor"
    assert source["from_id"] == "d1"
    assert source["from_area"] == "P.A.01"
    assert source["distance_km"] > 0


def test_neighbor_prefers_nearest_donor():
    near = _spot("near", -6.01, 106.0, "A", {**DONOR_WINDOW, "max_wave_m": 0.5})
    far = _spot("far", -6.5, 106.0, "B", {**DONOR_WINDOW, "max_wave_m": 2.0})
    spot = _spot("s1", -6.0, 106.0)
    orchestrator._fill_windows_from_neighbors([spot], [far, near], 100)
    assert spot["window_openmeteo_source"]["from_id"] == "near"
    assert spot["window_openmeteo"]["max_wave_m"] == 0.5


def test_neighbor_respects_max_distance():
    donor = _spot("d1", -8.0, 106.0, "A", DONOR_WINDOW)  # ~222 km
    spot = _spot("s1", -6.0, 106.0)
    stats = orchestrator._fill_windows_from_neighbors([spot], [donor], 100)
    assert stats == {"filled": 0, "unfilled": 1, "median_km": None, "farthest_km": None}
    assert spot["window_openmeteo_source"] == {"type": "none"}
    assert spot["window_openmeteo"]["max_wave_m"] is None


def test_neighbor_skips_spot_with_data():
    donor = _spot("d1", -6.0, 106.0, "A", DONOR_WINDOW)
    spot = _spot("s1", -6.01, 106.0, "B", {**DONOR_WINDOW, "max_wave_m": 0.9})
    stats = orchestrator._fill_windows_from_neighbors([spot], [donor], 100)
    assert stats["filled"] == 0
    assert spot["window_openmeteo"]["max_wave_m"] == 0.9
    assert "window_openmeteo_source" not in spot


def test_neighbor_ignores_donor_without_data():
    empty = _spot("d1", -6.0, 106.0, "A")
    spot = _spot("s1", -6.01, 106.0, "B")
    stats = orchestrator._fill_windows_from_neighbors([spot], [empty], 100)
    assert stats["unfilled"] == 1
    assert spot["window_openmeteo_source"] == {"type": "none"}


TH = {
    "limits": {
        "wave_max_m": 1.25,
        "wind_max_kn": 15,
        "gust_max_kn": 20,
        "waspada_multiplier": 1.5,
    },
    "weights": {"safety": 0.4, "habitat": 0.5, "access": 0.1},
    "habitat": {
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
    },
}


def test_apply_window_keeps_worst_case_and_source_label():
    spot = {
        **_spot("s1", -6.0, 106.0, "P.A.02"),
        "depth_m": 30,
        "habitat_score": 50,
        "access_score": 80,
        "window_bmkg": {"max_wave_m": 2.0, "max_wind_kn": 5, "max_gust_kn": 8, "samples": 4},
        "window_openmeteo_source": {
            "type": "neighbor",
            "from_area": "P.A.01",
            "distance_km": 10.0,
        },
    }
    orchestrator._apply_recommendation_window(
        spot,
        {"max_wave_m": 0.5, "max_wind_kn": 20, "max_gust_kn": 25, "samples": 3},
        TH,
        [],
    )
    assert spot["window"]["max_wave_m"] == 2.0  # BMKG lebih tinggi
    assert spot["window"]["max_wind_kn"] == 20  # Open-Meteo lebih tinggi
    assert spot["status"] == "TIDAK_LAYAK"
    assert spot["window_openmeteo_source"]["type"] == "neighbor"
