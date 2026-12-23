"""Bangun katalog wilayah BMKG nasional dari GeoJSON resmi FISP.

Sumber: cache/bmkg/wilpro_wport_en-id.json (diambil oleh bmkg.fetch_geojson)
atau diunduh ulang dari dataweb.bmkg.go.id bila cache belum ada.

Hasil: config/bmkg_catalog.json berisi
- groups: pengelompokan area per kode wilayah BMKG (mis. P.O = Jawa Timur),
- areas:  seluruh area prakiraan perairan (P.*) dan samudra (M.*),
- ports:  seluruh pelabuhan prakiraan maritim.

Jalankan ulang setiap BMKG menambah/mengubah area:
    py -3.12 scripts/build_bmkg_catalog.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import requests  # noqa: E402

from src.util import CACHE_DIR, CONFIG_DIR, iso_utc, read_json, regions, write_json  # noqa: E402

# Nama wilayah kerja per prefiks kode BMKG. Diverifikasi dari provinsi
# pelabuhan di dalam polygon masing-masing kelompok.
GROUP_NAMES = {
    "M": "Samudra & Laut Lepas",
    "M.TL": "Laut Timor",
    "P.TL": "Timor Leste",
    "P.A": "Aceh",
    "P.AA": "Sulawesi Utara",
    "P.AB": "Gorontalo",
    "P.AC": "Sulawesi Tengah",
    "P.AD": "Sulawesi Barat",
    "P.AE": "Sulawesi Selatan",
    "P.AF": "Sulawesi Tenggara",
    "P.AG": "Maluku Utara",
    "P.AH": "Maluku",
    "P.AI": "Papua Barat Daya",
    "P.AJ": "Papua Barat",
    "P.AK": "Papua Tengah",
    "P.AL": "Papua",
    "P.AM": "Papua Selatan",
    "P.B": "Sumatra Utara",
    "P.C": "Riau",
    "P.D": "Sumatra Barat",
    "P.E": "Jambi",
    "P.F": "Sumatra Selatan",
    "P.G": "Bengkulu",
    "P.H": "Lampung",
    "P.I": "Banten & Selat Sunda",
    "P.J": "DKI Jakarta & Jawa Barat",
    "P.K": "Jawa Tengah – Pantai Utara",
    "P.L": "Jawa Tengah – Pantai Barat",
    "P.M": "Jawa Tengah – Pantai Selatan",
    "P.N": "DI Yogyakarta",
    "P.O": "Jawa Timur",
    "P.P": "Bali",
    "P.Q": "Kep. Riau – Natuna & Anambas",
    "P.R": "Kep. Riau – Batam & Bintan",
    "P.S": "Bangka Belitung",
    "P.T": "Nusa Tenggara Barat",
    "P.U": "Nusa Tenggara Timur",
    "P.V": "Kalimantan Barat",
    "P.W": "Kalimantan Tengah",
    "P.X": "Kalimantan Selatan",
    "P.Y": "Kalimantan Timur",
    "P.Z": "Kalimantan Utara",
}


def _walk(node, acc: list) -> None:
    if isinstance(node, (list, tuple)) and node and isinstance(node[0], (int, float)):
        acc.append(node)
    elif isinstance(node, (list, tuple)):
        for child in node:
            _walk(child, acc)


def _geometry_bbox(geometry: dict) -> list[float] | None:
    points: list = []
    _walk(geometry.get("coordinates") or [], points)
    if not points:
        return None
    lons = [p[0] for p in points]
    lats = [p[1] for p in points]
    return [round(min(lons), 4), round(min(lats), 4), round(max(lons), 4), round(max(lats), 4)]


def _point_in_ring(lon: float, lat: float, ring: list) -> bool:
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > lat) != (yj > lat):
            x_cross = (xj - xi) * (lat - yi) / (yj - yi) + xi
            if lon < x_cross:
                inside = not inside
        j = i
    return inside


def _point_in_geometry(lon: float, lat: float, geometry: dict) -> bool:
    gtype = geometry.get("type")
    coords = geometry.get("coordinates") or []
    if gtype == "Polygon":
        if not coords or not _point_in_ring(lon, lat, coords[0]):
            return False
        return not any(_point_in_ring(lon, lat, hole) for hole in coords[1:])
    if gtype == "MultiPolygon":
        return any(_point_in_geometry(lon, lat, {"type": "Polygon", "coordinates": poly}) for poly in coords)
    return False


def _prefix(code: str) -> str:
    parts = code.split(".")
    return ".".join(parts[:-1]) if len(parts) > 1 else code


# Pengelompokan pulau untuk filter bertingkat di aplikasi (pulau -> wilayah BMKG).
ISLANDS = [
    ("sumatra", "Sumatra"),
    ("kep-riau", "Kep. Riau"),
    ("jawa", "Jawa"),
    ("bali", "Bali"),
    ("nusa-tenggara", "Nusa Tenggara"),
    ("kalimantan", "Kalimantan"),
    ("sulawesi", "Sulawesi"),
    ("maluku", "Maluku"),
    ("papua", "Papua"),
    ("laut-lepas", "Samudra & Laut Lepas"),
]

ISLAND_BY_PREFIX = {
    "P.A": "sumatra",
    "P.B": "sumatra",
    "P.C": "sumatra",
    "P.D": "sumatra",
    "P.E": "sumatra",
    "P.F": "sumatra",
    "P.G": "sumatra",
    "P.H": "sumatra",
    "P.S": "sumatra",
    "P.Q": "kep-riau",
    "P.R": "kep-riau",
    "P.I": "jawa",
    "P.J": "jawa",
    "P.K": "jawa",
    "P.L": "jawa",
    "P.M": "jawa",
    "P.N": "jawa",
    "P.O": "jawa",
    "P.P": "bali",
    "P.T": "nusa-tenggara",
    "P.U": "nusa-tenggara",
    "P.TL": "nusa-tenggara",
    "P.V": "kalimantan",
    "P.W": "kalimantan",
    "P.X": "kalimantan",
    "P.Y": "kalimantan",
    "P.Z": "kalimantan",
    "P.AA": "sulawesi",
    "P.AB": "sulawesi",
    "P.AC": "sulawesi",
    "P.AD": "sulawesi",
    "P.AE": "sulawesi",
    "P.AF": "sulawesi",
    "P.AG": "maluku",
    "P.AH": "maluku",
    "P.AI": "papua",
    "P.AJ": "papua",
    "P.AK": "papua",
    "P.AL": "papua",
    "P.AM": "papua",
    "M": "laut-lepas",
    "M.TL": "laut-lepas",
}


def _group_id(prefix: str) -> str:
    return prefix.lower().replace(".", "-")


def _load_geojson() -> dict:
    cached = read_json(CACHE_DIR / "bmkg" / "wilpro_wport_en-id.json")
    if cached:
        return cached
    base = regions()["sources"]["bmkg"]["base"]
    url = f"{base}/multi-api/wilpro_wport_en-id.json"
    print(f"mengunduh {url} ...")
    resp = requests.get(url, timeout=120)
    resp.raise_for_status()
    payload = resp.json()
    write_json(CACHE_DIR / "bmkg" / "wilpro_wport_en-id.json", payload)
    return payload


def build() -> dict:
    geojson = _load_geojson()
    features = geojson.get("features") or []
    areas: dict[str, dict] = {}
    area_shapes: list[tuple[str, dict]] = []
    for feature in features:
        geometry = feature.get("geometry") or {}
        if geometry.get("type") not in ("Polygon", "MultiPolygon"):
            continue
        props = feature.get("properties") or {}
        code = props.get("ID_MAR")
        perairan = props.get("perairan") or {}
        if not code or not perairan.get("id"):
            continue
        prefix = _prefix(code)
        entry = {
            "code": code,
            "name": perairan.get("id"),
            "name_en": perairan.get("en"),
            "slug": props.get("slug"),
            "group": _group_id(prefix),
            "bbox": _geometry_bbox(geometry),
        }
        areas[code] = entry
        area_shapes.append((_group_id(prefix), geometry))

    ports: dict[str, dict] = {}
    for feature in features:
        geometry = feature.get("geometry") or {}
        if geometry.get("type") != "Point":
            continue
        coords = geometry.get("coordinates") or []
        if len(coords) < 2:
            continue
        props = feature.get("properties") or {}
        code = props.get("code") or props.get("ID")
        if not code or code in ports:
            continue
        name = props.get("pelabuhan") or props.get("name") or {}
        lon, lat = coords[0], coords[1]
        group = None
        for gid, shape in area_shapes:
            if _point_in_geometry(lon, lat, shape):
                group = gid
                break
        if group is None:
            # Pelabuhan di luar polygon perairan: pakai bbox kelompok terkecil.
            best, best_area = None, None
            for gid, shape in area_shapes:
                box = _geometry_bbox(shape)
                if not box:
                    continue
                west, south, east, north = box
                if west <= lon <= east and south <= lat <= north:
                    size = (east - west) * (north - south)
                    if best_area is None or size < best_area:
                        best, best_area = gid, size
            group = best
        ports[code] = {
            "code": code,
            "name": name.get("id") if isinstance(name, dict) else name,
            "name_en": name.get("en") if isinstance(name, dict) else None,
            "province": props.get("province"),
            "lon": round(lon, 5),
            "lat": round(lat, 5),
            "group": group,
        }

    groups: dict[str, dict] = {}
    for area in areas.values():
        group = groups.setdefault(
            area["group"],
            {"id": area["group"], "prefix": _prefix(area["code"]), "name": None, "bmkg_areas": [], "bbox": None},
        )
        group["bmkg_areas"].append(area["code"])
        box = area.get("bbox")
        if box:
            if group["bbox"] is None:
                group["bbox"] = list(box)
            else:
                g = group["bbox"]
                group["bbox"] = [min(g[0], box[0]), min(g[1], box[1]), max(g[2], box[2]), max(g[3], box[3])]
    for group in groups.values():
        group["prefix"] = _prefix(areas[group["bmkg_areas"][0]]["code"])
        group["name"] = GROUP_NAMES.get(group["prefix"], group["prefix"])
        group["island"] = ISLAND_BY_PREFIX.get(group["prefix"], "laut-lepas")
        group["bmkg_areas"].sort()
        group["bbox"] = [round(v, 4) for v in group["bbox"]] if group["bbox"] else None
        group["port_codes"] = sorted(code for code, port in ports.items() if port["group"] == group["id"])

    ordered_groups = sorted(
        groups.values(),
        key=lambda g: (g["prefix"].startswith("M"), g["prefix"]),
    )
    islands = [
        {
            "id": island_id,
            "name": island_name,
            "groups": [g["id"] for g in ordered_groups if g["island"] == island_id],
        }
        for island_id, island_name in ISLANDS
    ]
    return {
        "source": "BMKG FISP wilpro_wport (dataweb.bmkg.go.id/maritim/fisp)",
        "generated_at": iso_utc(),
        "islands": islands,
        "groups": ordered_groups,
        "areas": [areas[code] for code in sorted(areas)],
        "ports": [ports[code] for code in sorted(ports)],
    }


def main() -> int:
    catalog = build()
    target = CONFIG_DIR / "bmkg_catalog.json"
    write_json(target, catalog)
    print(
        f"OK {target}: {len(catalog['groups'])} kelompok, "
        f"{len(catalog['areas'])} area perairan, {len(catalog['ports'])} pelabuhan"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
