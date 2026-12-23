"""Unit tests for the BMKG fetcher helpers."""
from src.data_fetcher import bmkg


def test_fetch_areas_skips_failed_codes(monkeypatch):
    calls = []

    def fake_forecast(base, kind, code):
        calls.append(code)
        if code == "BAD":
            raise RuntimeError("HTTP 404")
        return {"code": code, "entries": []}

    monkeypatch.setattr(bmkg, "_forecast", fake_forecast)
    result = bmkg.fetch_areas(["OK", "BAD", "OK2"])
    assert [area["code"] for area in result] == ["OK", "OK2"]
    assert calls == ["OK", "BAD", "OK2"]
