"""Unit tests for the HYCOM 3D current fetcher (parsing & vector math)."""
from datetime import datetime, timedelta, timezone

import pytest

from src.data_fetcher import currents

GRID_TEXT = """Dataset {
    Grid {
     ARRAY:
        Float32 water_u[time = 1][depth = 2][lat = 2][lon = 2];
    } water_u;
} FMRC_ESPC-D-V02_u3z/runs/x;
---------------------------------------------
water_u.water_u[1][2][2][2]
[0][0][0], 0.133, 0.11100001
[0][0][1], 0.21400002, 0.17500001
[0][1][0], 0.156, -30000.0
[0][1][1], 0.254, 0.201

water_u.time[1]
216.0
"""


def test_parse_1d():
    text = "lat[4]\n-3.28, -3.24,\n-3.20, -3.16\n"
    assert currents._parse_1d(text, "lat") == [-3.28, -3.24, -3.20, -3.16]


def test_parse_grid_innermost_dimension():
    grid = currents._parse_grid(GRID_TEXT, "water_u")
    assert grid[(0, 0, 0)] == pytest.approx(0.133)
    assert grid[(0, 0, 1)] == pytest.approx(0.111)
    assert grid[(0, 1, 0)] == pytest.approx(0.214)
    assert grid[(1, 0, 0)] == pytest.approx(0.156)
    assert (1, 0, 1) not in grid  # fill value HYCOM dibuang
    assert grid[(1, 1, 1)] == pytest.approx(0.201)


def test_parse_grid_lon_offset():
    grid = currents._parse_grid(GRID_TEXT, "water_u", lon_start=1418)
    assert grid[(0, 0, 1418)] == pytest.approx(0.133)
    assert grid[(0, 0, 1419)] == pytest.approx(0.111)


def test_parse_grid_lat_offset():
    # Indeks DAP2 relatif terhadap awal subset -> offset ditambahkan.
    grid = currents._parse_grid(GRID_TEXT, "water_u", lat_start=1808, lon_start=1418)
    assert grid[(0, 1808, 1418)] == pytest.approx(0.133)
    assert grid[(0, 1809, 1418)] == pytest.approx(0.214)


def test_vector_to_speed_dir():
    speed, direction = currents.vector_to_speed_dir(0.1, 0.0)  # m/s ke timur
    assert round(speed, 2) == round(0.1944, 2)
    assert direction == 90
    speed, direction = currents.vector_to_speed_dir(0.0, -0.1)  # m/s ke selatan
    assert direction == 180
    speed, direction = currents.vector_to_speed_dir(-0.1, 0.0)  # m/s ke barat
    assert direction == 270


def test_nearest_axis():
    axis = [0.0, 10.0, 50.0, 100.0]
    assert currents._nearest(axis, 48.0) == 2
    assert currents._nearest_below(axis, 48.0) == 1  # level terbesar yang <= 48
    assert currents._nearest_below(axis, 60.0) == 2
    assert currents._nearest_below(axis, 7.0) == 0
    assert currents._nearest_below(axis, 0.5) == 0


def test_pick_searches_for_valid_level():
    gu = {(0, 1, 1): 0.2, (2, 1, 1): 0.1}
    gv = {(0, 1, 1): 0.1, (2, 1, 1): 0.1}
    # level 3 kosong -> turun ke level 2
    assert currents._pick(gu, gv, 3, 1, 1, -1) == (2, 0.1, 0.1)
    # permukaan tersedia langsung
    assert currents._pick(gu, gv, 0, 1, 1, 1) == (0, 0.2, 0.1)
    # sel tanpa data sama sekali
    assert currents._pick(gu, gv, 3, 0, 0, -1) is None


def test_spot_current_uses_valid_levels():
    depth_axis = [0.0, 10.0, 50.0]
    gu = {(0, 1, 2): 0.2, (1, 1, 2): 0.1}
    gv = {(0, 1, 2): 0.0, (1, 1, 2): 0.0}
    entry = currents._spot_current(gu, gv, depth_axis, 1, 2, 40)
    assert entry["surface"]["speed_kn"] == 0.39  # 0.2 m/s dibulatkan 2 desimal
    assert entry["bottom"]["depth_m"] == 10.0


def test_spot_current_falls_back_to_neighbor_cell():
    depth_axis = [0.0, 10.0, 50.0]
    # sel (1,2) darat total; tetangga (1,3) punya data.
    gu = {(0, 1, 3): 0.2}
    gv = {(0, 1, 3): 0.0}
    entry = currents._spot_current(gu, gv, depth_axis, 1, 2, 40)
    assert entry["surface"] is not None
    assert entry["surface"]["dir_deg"] == 90


def test_spot_current_coastal_search_wider():
    depth_axis = [0.0, 10.0, 50.0]
    # radius 3 dari (1,2): di luar jangkauan standar, di dalam jangkauan pesisir.
    gu = {(0, 1, 5): 0.2}
    gv = {(0, 1, 5): 0.0}
    assert currents._spot_current(gu, gv, depth_axis, 1, 2, 200)["surface"] is None
    entry = currents._spot_current(gu, gv, depth_axis, 1, 2, 10)
    assert entry["surface"] is not None


def test_spot_current_keeps_nearest_values():
    depth_axis = [0.0, 10.0]
    # sel terdekat punya arah timur; sel jauh arah barat -> yang terdekat menang.
    gu = {(0, 1, 2): 0.2, (0, 1, 6): -0.9}
    gv = {(0, 1, 2): 0.0, (0, 1, 6): 0.0}
    entry = currents._spot_current(gu, gv, depth_axis, 1, 2, 10)
    assert entry["surface"]["dir_deg"] == 90


def test_run_info_picks_latest(monkeypatch):
    xml = """<catalog>
<dataset name="FMRC_ESPC-D-V02_u3z_RUN_2026-12-15T12:00:00Z">
  <timeCoverage><start>2026-12-15T12:00:00Z</start><end>2026-12-23T12:00:00Z</end></timeCoverage>
</dataset>
<dataset name="FMRC_ESPC-D-V02_u3z_RUN_2026-12-16T12:00:00Z">
  <timeCoverage><start>2026-12-16T12:00:00Z</start><end>2026-12-21T00:00:00Z</end></timeCoverage>
</dataset>
</catalog>"""
    monkeypatch.setattr(currents, "_http_text", lambda *args, **kwargs: xml)
    info = currents._run_info("u3z")
    assert info["run"] == "2026-12-16T12:00:00Z"
    assert info["start"] == "2026-12-16T12:00:00Z"


def test_time_index_clamped():
    now = datetime.now(timezone.utc)
    start = now - timedelta(hours=9)
    end = start + timedelta(days=8)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    assert currents._time_index({"start": start.strftime(fmt), "end": end.strftime(fmt)}) == 3
    old = (now - timedelta(days=30)).strftime(fmt)
    assert currents._time_index({"start": old, "end": old}) == 0


def test_fetch_without_catalog_reports_missing(monkeypatch):
    monkeypatch.setattr(currents, "_run_info", lambda var: None)
    result = currents.fetch([{"id": "a", "lon": 113.4, "lat": -7.2, "depth_m": 30}])
    assert result["missing_fields"] == ["hycom_currents"]
    assert result["spots"] == {}
