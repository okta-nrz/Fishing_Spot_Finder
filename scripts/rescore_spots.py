"""Hitung ulang skor spot tersimpan setelah bobot thresholds.yaml berubah.

Komponen skor (keamanan, habitat, akses) sudah tersimpan di artefak, jadi tidak
perlu menarik data lagi. Menulis ulang app_data.json dan web/data/rec/*.json
(diurutkan ulang per area).
Jalankan dari repo: py -3.12 scripts/rescore_spots.py [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.map_mapper import scoring  # noqa: E402
from src.util import WEB_DATA_DIR, read_json, thresholds, write_json  # noqa: E402


def _rescore(spot: dict, weights: dict) -> bool:
    old = spot.get("score")
    spot["score"] = scoring.total_score(
        spot.get("safety_score"),
        spot.get("habitat_score") or 0,
        spot.get("access_score") or 0,
        weights,
    )
    return spot["score"] != old


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="hitung saja, jangan tulis file")
    args = parser.parse_args(argv)
    weights = thresholds()["weights"]

    app_path = WEB_DATA_DIR / "app_data.json"
    app_data = read_json(app_path) or {}
    main_changed = sum(1 for spot in app_data.get("spots") or [] if _rescore(spot, weights))
    if main_changed and not args.dry_run:
        write_json(app_path, app_data)

    files = sorted((WEB_DATA_DIR / "rec").glob("*.json"))
    rec_changed = files_changed = 0
    for path in files:
        raw = path.read_text(encoding="utf-8")
        items = json.loads(raw)
        rec_changed += sum(1 for spot in items if _rescore(spot, weights))
        items.sort(key=lambda spot: spot["score"], reverse=True)
        if json.dumps(items, ensure_ascii=False, indent=1) != raw and not args.dry_run:
            write_json(path, items)
            files_changed += 1

    geo_path = WEB_DATA_DIR / "spots.geojson"
    geo = read_json(geo_path) or {}
    geo_changed = 0
    for feature in geo.get("features") or []:
        props = feature.get("properties") or {}
        new = scoring.total_score(
            props.get("safety_score"),
            props.get("habitat_score") or 0,
            props.get("access_score") or 0,
            weights,
        )
        if props.get("score") != new:
            props["score"] = new
            geo_changed += 1
    if geo_changed and not args.dry_run:
        write_json(geo_path, geo)
    print(
        json.dumps(
            {
                "weights": weights,
                "dry_run": args.dry_run,
                "main_spots_changed": main_changed,
                "rec_spots_changed": rec_changed,
                "rec_files_changed": files_changed,
                "geojson_spots_changed": geo_changed,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
