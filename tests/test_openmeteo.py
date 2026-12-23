"""Open-Meteo cooldown and rate-limit handling."""
from src import util
from src.data_fetcher import openmeteo


def test_cooldown_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr(openmeteo, "COOLDOWN_PATH", tmp_path / "cooldown.json")
    assert openmeteo.cooldown_remaining() == 0
    openmeteo._start_cooldown(600)
    assert 590 <= openmeteo.cooldown_remaining() <= 600


def test_fetch_skips_http_during_cooldown(monkeypatch, tmp_path):
    monkeypatch.setattr(openmeteo, "COOLDOWN_PATH", tmp_path / "cooldown.json")
    openmeteo._start_cooldown(300)

    def boom(*args, **kwargs):
        raise AssertionError("http_json tidak boleh dipanggil saat cooldown")

    monkeypatch.setattr(openmeteo, "http_json", boom)
    result = openmeteo.fetch_summary([(106.0, -6.0)])
    assert result["marine"] == [] and result["wind"] == []
    assert "cooldown" in result["errors"][0]


def test_http_json_raises_rate_limited_with_retry_after(monkeypatch):
    class Response:
        status_code = 429
        headers = {"Retry-After": "70000"}

    monkeypatch.setattr(util.requests, "get", lambda *args, **kwargs: Response())
    try:
        util.http_json("https://example.test/forecast")
    except util.RateLimited as exc:
        assert exc.retry_after == 70000
    else:
        raise AssertionError("RateLimited tidak dilempar")
