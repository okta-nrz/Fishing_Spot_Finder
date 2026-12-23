"""Isi ringkasan Open-Meteo spot rekomendasi dari spot terdekat (tanpa fetch).

Dipakai saat kuota Open-Meteo habis atau untuk artefak lama: hanya menyalin
ringkasan donor nyata ke spot yang kosong, lalu menghitung ulang skor.
Jalankan dari repo: py -3.12 scripts/backfill_neighbors.py
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import orchestrator  # noqa: E402
from src.util import (  # noqa: E402
    WEB_DATA_DIR,
    fish_species,
    read_json,
    thresholds,
    write_json,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--max-km",
        type=float,
        default=None,
        help="radius donor; default dari thresholds.yaml (recommendations.neighbor_max_km)",
    )
    parser.add_argument("--dry-run", action="store_true", help="hitung saja, jangan tulis file")
    args = parser.parse_args(argv)

    th = thresholds()
    species_cfg = fish_species()["species"]
    max_km = args.max_km
    if max_km is None:
        max_km = float((th.get("recommendations") or {}).get("neighbor_max_km", 100))
    app_data = read_json(WEB_DATA_DIR / "app_data.json") or {}
    main_spots = app_data.get("spots") or []
    files = sorted((WEB_DATA_DIR / "rec").glob("*.json"))
    recs = {path: read_json(path) or [] for path in files}
    all_recs = [spot for items in recs.values() for spot in items]
    donors = [
        spot
        for spot in all_recs + main_spots
        if orchestrator._has_window(spot.get("window_openmeteo"))
        and (spot.get("window_openmeteo_source") or {}).get("type") != "neighbor"
    ]

    filled = unfilled = changed_files = 0
    for path, items in recs.items():
        raw = path.read_text(encoding="utf-8")
        stats = orchestrator._fill_windows_from_neighbors(items, donors, max_km)
        filled += stats["filled"]
        unfilled += stats["unfilled"]
        for spot in items:
            source = spot.get("window_openmeteo_source") or {}
            if source.get("type") == "neighbor":
                orchestrator._apply_recommendation_window(
                    spot, spot.get("window_openmeteo") or {}, th, species_cfg
                )
        items.sort(key=lambda spot: spot["score"], reverse=True)
        if json.dumps(items, ensure_ascii=False, indent=1) != raw and not args.dry_run:
            write_json(path, items)
            changed_files += 1
    print(
        json.dumps(
            {
                "max_km": max_km,
                "dry_run": args.dry_run,
                "donors": len(donors),
                "files": len(files),
                "files_changed": changed_files,
                "neighbor_filled": filled,
                "neighbor_unfilled": unfilled,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
