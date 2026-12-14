"""Scheduler: 15-minute weather refresh while running, daily full refresh with catch-up."""
from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime, timedelta

from src.util import ROOT, WEB_DATA_DIR, WIB, read_json, thresholds


def _last_full() -> datetime | None:
    meta = read_json(WEB_DATA_DIR / "meta.json", {}) or {}
    value = meta.get("full_updated_at")
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(WIB)


def _last_weather() -> datetime | None:
    meta = read_json(WEB_DATA_DIR / "meta.json", {}) or {}
    value = meta.get("weather_updated_at")
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(WIB)


def _run(mode: str) -> None:
    print(f"[scheduler] {datetime.now(WIB):%Y-%m-%d %H:%M} refresh {mode}", flush=True)
    subprocess.run(
        [sys.executable, "-m", "src.orchestrator", "--mode", mode],
        cwd=str(ROOT),
        check=False,
    )


def main() -> int:
    cfg = thresholds()["refresh"]
    print("[scheduler] mulai; Ctrl+C untuk berhenti", flush=True)
    while True:
        try:
            now = datetime.now(WIB)
            target = now.replace(
                hour=cfg["full_hour_wib"],
                minute=cfg["full_minute_wib"],
                second=0,
                microsecond=0,
            )
            last_full = _last_full()
            if now >= target and (last_full is None or last_full < target):
                _run("full")
            else:
                last_weather = _last_weather()
                stale = last_weather is None or now - last_weather > timedelta(
                    minutes=15
                )
                if stale:
                    _run("weather")
        except Exception as exc:  # noqa: BLE001
            print(f"[scheduler] error: {exc}", flush=True)
        time.sleep(60)


if __name__ == "__main__":
    raise SystemExit(main())
