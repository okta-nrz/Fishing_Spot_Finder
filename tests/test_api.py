"""API and artifact tests (skipped until the pipeline has produced data)."""
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "web" / "data"
requires_data = pytest.mark.skipif(
    not (DATA / "app_data.json").exists(), reason="jalankan pipeline terlebih dahulu"
)


@requires_data
def test_health():
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    assert client.get("/api/health").json() == {"status": "ok"}


@requires_data
def test_meta_and_spots():
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    meta = client.get("/api/meta").json()
    assert meta["spot_count"] > 0
    spots = client.get("/api/spots").json()
    assert len(spots) == meta["spot_count"]


@requires_data
def test_index_served():
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "id=\"map\"" in resp.text or 'id="map"' in resp.text


@requires_data
def test_artifacts_schema():
    app_data = json.loads((DATA / "app_data.json").read_text(encoding="utf-8"))
    weather = json.loads((DATA / "weather.json").read_text(encoding="utf-8"))
    meta = app_data["meta"]
    west, south, east, north = meta["bbox"]
    for spot in app_data["spots"]:
        assert {"id", "lon", "lat", "status", "score", "source"}.issubset(spot)
        assert west <= spot["lon"] <= east
        assert south <= spot["lat"] <= north
        assert spot["status"] in {"LAYAK", "WASPADA", "TIDAK_LAYAK", "DATA_TERBATAS"}
        if spot.get("depth_m") is not None:
            assert spot["depth_m"] > 0, f"{spot['id']} berada di darat"
        assert spot.get("bmkg_area"), f"{spot['id']} di luar area BMKG"
        series = weather["spots"][spot["id"]]
        lengths = {len(series[k]) for k in ("time", "wave_height", "wind_speed")}
        assert len(lengths) == 1


@requires_data
def test_layers_exist():
    app_data = json.loads((DATA / "app_data.json").read_text(encoding="utf-8"))
    for name, rel in app_data["layers"].items():
        path = ROOT / "web" / rel
        assert path.exists(), f"layer {name} tidak ada"
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["type"] == "FeatureCollection"


@requires_data
def test_spots_have_likely_fish():
    app_data = json.loads((DATA / "app_data.json").read_text(encoding="utf-8"))
    for spot in app_data["spots"]:
        fish = spot.get("likely_fish") or []
        assert fish, f"{spot['id']} tanpa likely_fish"
        scores = [item["likelihood"] for item in fish]
        assert scores == sorted(scores, reverse=True)
        assert all(0 <= score <= 95 for score in scores)
