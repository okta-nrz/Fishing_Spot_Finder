"""Katalog pembagian wilayah perairan BMKG untuk cakupan seluruh Indonesia.

Katalog (`config/bmkg_catalog.json`) dihasilkan dari GeoJSON resmi BMKG FISP
oleh `scripts/build_bmkg_catalog.py`. Setiap area prakiraan punya kode resmi
(mis. `P.O.24`, `M.21`) dan tergabung dalam kelompok wilayah kerja berdasarkan
prefiks kodenya (mis. `P.O` = Jawa Timur).
"""
from __future__ import annotations

from functools import lru_cache

from src.util import CONFIG_DIR, read_json, regions


@lru_cache(maxsize=1)
def catalog() -> dict:
    cfg = regions()["region"]
    name = cfg.get("catalog", "bmkg_catalog.json")
    data = read_json(CONFIG_DIR / name)
    if not data:
        raise RuntimeError(
            f"katalog wilayah BMKG belum ada ({name}); jalankan "
            "`py -3.12 scripts/build_bmkg_catalog.py`"
        )
    return data


def coverage() -> dict:
    return regions()["region"]


def groups() -> list[dict]:
    return list(catalog().get("groups") or [])


def islands() -> list[dict]:
    return list(catalog().get("islands") or [])


def areas_by_code() -> dict[str, dict]:
    return {area["code"]: area for area in catalog().get("areas") or []}


def ports_by_code() -> dict[str, dict]:
    return {port["code"]: port for port in catalog().get("ports") or []}


def group_by_id() -> dict[str, dict]:
    return {group["id"]: group for group in groups()}


def clip_bbox(box: list, outer: list) -> list:
    west = max(box[0], outer[0])
    south = max(box[1], outer[1])
    east = min(box[2], outer[2])
    north = min(box[3], outer[3])
    if west >= east or south >= north:
        return list(outer)
    return [west, south, east, north]


def group_bbox(group: dict) -> list:
    """bbox kelompok, dipotong ke cakupan nasional."""
    outer = coverage()["bbox"]
    box = group.get("bbox")
    return clip_bbox(box, outer) if box else list(outer)


def select_groups(selected: list[str] | None = None) -> list[dict]:
    """Pilih kelompok berdasarkan id kelompok atau kode area; None/'all' = semua."""
    all_groups = groups()
    if not selected or "all" in selected:
        return all_groups
    areas = areas_by_code()
    wanted: set[str] = set()
    for item in selected:
        if item in group_by_id():
            wanted.add(item)
        elif item in areas:
            wanted.add(areas[item]["group"])
        else:
            raise ValueError(
                f"wilayah tidak dikenal: {item} (pilih id kelompok seperti p-o atau kode area BMKG)"
            )
    return [group for group in all_groups if group["id"] in wanted]


def area_codes(selected_groups: list[dict]) -> list[str]:
    codes: list[str] = []
    for group in selected_groups:
        codes.extend(group.get("bmkg_areas") or [])
    return sorted(set(codes))


def port_codes(selected_groups: list[dict]) -> list[str]:
    codes: list[str] = []
    for group in selected_groups:
        codes.extend(group.get("port_codes") or [])
    return sorted(set(codes))


def is_reference_only(group: dict) -> bool:
    return group["id"] in set(coverage().get("reference_only_groups") or [])


def subregion_meta(selected_groups: list[dict]) -> list[dict]:
    """Ringkasan kelompok untuk meta aplikasi web."""
    return [
        {
            "id": group["id"],
            "name": group["name"],
            "prefix": group["prefix"],
            "island": group.get("island"),
            "bmkg_areas": group["bmkg_areas"],
        }
        for group in selected_groups
    ]
