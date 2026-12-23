"""Scheduler: periodic weather and full refresh with catch-up.

Interval diatur di `config/thresholds.yaml` bagian `refresh`
(`weather_interval_minutes`, `full_interval_hours`).
"""
from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime, timedelta

from src.data_fetcher import openmeteo
from src.util import ROOT, WEB_DATA_DIR, WIB, read_json, thresholds


def _last(mode: str) -> datetime | None:
    meta = read_json(WEB_DATA_DIR / "meta.json", {}) or {}
    value = meta.get(f"{mode}_updated_at")
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(WIB)


def _due(now: datetime, last: datetime | None, interval: timedelta) -> bool:
    return last is None or now - last >= interval


def _run(mode: str) -> None:
    print(f"[scheduler] {datetime.now(WIB):%Y-%m-%d %H:%M} refresh {mode}", flush=True)
    subprocess.run(
        [sys.executable, "-m", "src.orchestrator", "--mode", mode],
        cwd=str(ROOT),
        check=False,
    )


def main() -> int:
    cfg = thresholds().get("refresh") or {}
    weather_every = timedelta(minutes=int(cfg.get("weather_interval_minutes", 5)))
    full_every = timedelta(hours=int(cfg.get("full_interval_hours", 12)))
    bmkg_every = timedelta(minutes=int(cfg.get("bmkg_interval_minutes", 15)))
    print(
        f"[scheduler] mulai; cuaca tiap {weather_every}, lengkap tiap {full_every}, "
        f"BMKG tiap {bmkg_every} saat Open-Meteo kena limit; Ctrl+C untuk berhenti",
        flush=True,
    )
    skipping = False
    while True:
        try:
            now = datetime.now(WIB)
            full_due = _due(now, _last("full"), full_every)
            weather_due = _due(now, _last("weather"), weather_every)
            bmkg_due = _due(now, _last("bmkg"), bmkg_every)
            wait = openmeteo.cooldown_remaining()
            if wait:
                # Open-Meteo diblokir: jangan jalankan pipeline yang butuh cuaca,
                # tapi prakiraan BMKG tetap diperbarui tiap bmkg_interval.
                if bmkg_due:
                    skipping = False
                    _run("bmkg")
                elif (full_due or weather_due) and not skipping:
                    print(
                        f"[scheduler] Open-Meteo cooldown {wait} detik; refresh penuh/cuaca dilewati",
                        flush=True,
                    )
                    skipping = True
            elif full_due:
                skipping = False
                _run("full")
            elif weather_due:
                skipping = False
                _run("weather")
            else:
                skipping = False
        except Exception as exc:  # noqa: BLE001
            print(f"[scheduler] error: {exc}", flush=True)
        time.sleep(60)


if __name__ == "__main__":
    raise SystemExit(main())
