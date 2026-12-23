"""NASA GIBS satellite overlay metadata (chlorophyll-a, SST)."""
from __future__ import annotations

import xml.etree.ElementTree as ET

from src.util import CACHE_DIR, http_json, iso_utc, read_json, regions, write_json

TTL = 24 * 3600
NS = {
    "wmts": "http://www.opengis.net/wmts/1.0",
    "ows": "http://www.opengis.net/ows/1.1",
}


def _capabilities() -> ET.Element | None:
    cache = CACHE_DIR / "gibs" / "capabilities.xml"
    if cache.exists() and cache.stat().st_mtime + TTL > __import__("time").time():
        try:
            return ET.parse(cache).getroot()
        except ET.ParseError:
            pass
    import requests

    url = regions()["sources"]["gibs"]["wmts"] + "/1.0.0/WMTSCapabilities.xml"
    try:
        resp = requests.get(url, timeout=90)
        resp.raise_for_status()
    except requests.RequestException:
        return None
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_bytes(resp.content)
    return ET.fromstring(resp.content)


def _layer_default(root: ET.Element, identifier: str) -> str | None:
    for layer in root.findall(".//wmts:Layer", NS):
        ident = layer.findtext("ows:Identifier", default="", namespaces=NS)
        if ident != identifier:
            continue
        for dim in layer.findall(".//wmts:Dimension", NS):
            dim_id = (dim.findtext("ows:Identifier", default="", namespaces=NS) or "").lower()
            if dim_id != "time":
                continue
            value = dim.findtext("wmts:Default", default=None, namespaces=NS)
            if value is None:
                value = dim.findtext("Default")
            if value is None:
                value = dim.get("default")
            return value
    return None


def fetch() -> dict:
    cfg = regions()["sources"]["gibs"]
    root = _capabilities()
    chlorophyll_layers = cfg.get("chlorophyll_layers") or [
        cfg.get("chlorophyll_layer", "MODIS_Aqua_L2_Chlorophyll_A")
    ]
    result = {
        "source": "NASA GIBS WMTS",
        "retrieved_at": iso_utc(),
        "wmts": cfg["wmts"],
        "chlorophyll": {"layer": chlorophyll_layers[0], "time": None},
        "sst": {"layer": cfg["sst_layer"], "time": None},
        "missing_fields": [],
    }
    if root is None:
        result["missing_fields"] = ["satellite_metadata"]
        return result
    for layer in chlorophyll_layers:
        t = _layer_default(root, layer)
        if t:
            result["chlorophyll"] = {"layer": layer, "time": t}
            break
    result["sst"]["time"] = _layer_default(root, cfg["sst_layer"])
    if not result["chlorophyll"]["time"]:
        result["missing_fields"].append("chlorophyll_time")
    if not result["sst"]["time"]:
        result["missing_fields"].append("sst_time")
    return result
