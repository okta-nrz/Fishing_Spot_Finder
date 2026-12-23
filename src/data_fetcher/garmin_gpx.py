"""Garmin GPX import (waypoints, routes, tracks). No Garmin API is used."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from src.util import DATA_DIR, iso_utc


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _parse(path: Path) -> list[dict]:
    items = []
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return items
    for el in root.iter():
        name = _local(el.tag)
        if name not in ("wpt", "trkpt", "rtept"):
            continue
        lat, lon = el.get("lat"), el.get("lon")
        if lat is None or lon is None:
            continue
        label = None
        for child in el:
            if _local(child.tag) == "name" and child.text:
                label = child.text.strip()
                break
        items.append(
            {
                "lat": float(lat),
                "lon": float(lon),
                "name": label,
                "kind": "garmin_" + name.replace("pt", ""),
                "file": path.name,
            }
        )
    return items


def fetch() -> dict:
    gpx_dir = DATA_DIR / "gpx"
    gpx_dir.mkdir(parents=True, exist_ok=True)
    files = sorted(gpx_dir.glob("*.gpx"))
    items: list[dict] = []
    for path in files:
        items.extend(_parse(path))
    return {
        "items": items,
        "files": [f.name for f in files],
        "source": "Garmin GPX import (user-provided)",
        "retrieved_at": iso_utc(),
        # Impor GPX bersifat opsional: tanpa file bukan berarti data hilang.
        "missing_fields": [],
    }
