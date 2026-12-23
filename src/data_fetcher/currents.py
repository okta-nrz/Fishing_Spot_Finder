"""Arus atas (permukaan) & arus bawah dari HYCOM ESPC-D-V02 via OPeNDAP.

Sumber: THREDDS publik tds.hycom.org (US Navy ESPC Global 1/12°, 3-jam,
tanpa API key). Satu run terbaru diambil dari katalog FMRC, lalu nilai
water_u/water_v di seluruh bbox wilayah diminta sekaligus (satu request per
komponen) dan dipetakan ke tiap spot pada kedalaman permukaan dan dasar.
"""
from __future__ import annotations

import hashlib
import math
import re
import time
from datetime import datetime, timezone

import requests

from src.util import CACHE_DIR, iso_utc, regions

CACHE_TTL = 3 * 3600  # run baru tiap hari; 3 jam cukup segar
CATALOG_TTL = 3600
AXES_TTL = 24 * 3600
MS_TO_KN = 1.943844
STEP_HOURS = 3
MAX_LEVELS = 40

_LINE_RE = re.compile(r"^((?:\[\d+\])+),\s*(.+)$")


# ------------------------------------------------------------------ HTTP text
def _http_text(url: str, cache_name: str, ttl: int, retries: int = 4) -> str:
    cache_path = CACHE_DIR / "hycom" / cache_name
    if cache_path.exists() and time.time() - cache_path.stat().st_mtime < ttl:
        return cache_path.read_text(encoding="utf-8")
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            # connect cepat, baca besar boleh lama
            resp = requests.get(url, timeout=(30, 180))
            resp.raise_for_status()
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(resp.text, encoding="utf-8")
            return resp.text
        except requests.RequestException as exc:
            last_error = exc
            status = getattr(getattr(exc, "response", None), "status_code", None)
            # server sibuk/menolak sementara: tunggu lebih lama sebelum mengulang
            delay = 5 * 2**attempt if status in (429, 500, 502, 503, 504) else 2**attempt
            time.sleep(delay)
    raise last_error  # type: ignore[misc]


def _key(raw: str) -> str:
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


# ------------------------------------------------------------------ parsing
def _parse_1d(text: str, name: str) -> list[float]:
    """Baris 'lat[4251]' diikuti daftar angka yang bisa terlipat baris."""
    values: list[float] = []
    started = False
    for line in text.splitlines():
        line = line.strip()
        if not started:
            if line.startswith(f"{name}["):
                started = True
            continue
        if not line or line.startswith("}"):
            if values:
                break
            continue
        if re.match(r"^[A-Za-z_]", line) and not re.match(r"^[A-Za-z_]+\[", line):
            break
        for token in line.split(","):
            token = token.strip()
            if not token:
                continue
            try:
                value = float(token)
            except ValueError:
                continue
            if math.isfinite(value):
                values.append(value)
    return values


def _parse_grid(
    text: str, name: str, lat_start: int = 0, lon_start: int = 0
) -> dict[tuple[int, int, int], float]:
    """Baris '[t][d][la], v1, v2, ...' -> {(d, la, lo): v}; fill value dibuang.

    DAP2 mencetak indeks untuk semua dimensi kecuali dimensi terakhir (bujur);
    nilai dimensi terakhir menyusul dipisah koma pada baris yang sama. Indeks
    bersifat relatif terhadap awal subset, jadi offset awal ditambahkan.
    """
    out: dict[tuple[int, int, int], float] = {}
    started = False
    for line in text.splitlines():
        line = line.strip()
        if not started:
            if line.startswith(f"{name}.{name}["):
                started = True
            continue
        if line.startswith(f"{name}."):
            break
        match = _LINE_RE.match(line)
        if not match:
            continue
        idx = [int(x) for x in re.findall(r"\[(\d+)\]", match.group(1))]
        if len(idx) != 3:  # [time][depth][lat]
            continue
        _t, d, la = idx
        la += lat_start
        for k, token in enumerate(match.group(2).split(",")):
            try:
                value = float(token)
            except ValueError:
                continue
            if math.isfinite(value) and value > -29000:  # _FillValue HYCOM
                out[(d, la, lon_start + k)] = value
    return out


def vector_to_speed_dir(u: float, v: float) -> tuple[float, float]:
    """Komponen timur/laut (m/s) -> (kecepatan kn, arah ke mana arus menuju)."""
    speed_kn = math.hypot(u, v) * MS_TO_KN
    direction = (math.degrees(math.atan2(u, v)) + 360) % 360
    return round(speed_kn, 2), round(direction, 0)


def _nearest(axis: list[float], value: float) -> int:
    best, best_d = 0, 1e18
    for i, item in enumerate(axis):
        d = abs(item - value)
        if d < best_d:
            best, best_d = i, d
    return best


def _nearest_below(axis: list[float], value: float) -> int:
    """Indeks level kedalaman terbesar yang <= value."""
    idx = 0
    for i, item in enumerate(axis):
        if item <= value:
            idx = i
        else:
            break
    return idx


def _pick(
    gu: dict, gv: dict, start: int, la: int, lo: int, step: int
) -> tuple[int, float, float] | None:
    d = start
    while 0 <= d < MAX_LEVELS:
        if (d, la, lo) in gu and (d, la, lo) in gv:
            return d, gu[(d, la, lo)], gv[(d, la, lo)]
        d += step
    return None


def _cell_current(
    gu: dict, gv: dict, depth_axis: list[float], la: int, lo: int, want: int
) -> dict:
    """Arus permukaan & dasar untuk satu sel; masing-masing bisa None."""
    entry = {"surface": None, "bottom": None}
    surface = _pick(gu, gv, 0, la, lo, 1)
    if surface:
        speed, direction = vector_to_speed_dir(surface[1], surface[2])
        entry["surface"] = {
            "speed_kn": speed,
            "dir_deg": direction,
            "depth_m": depth_axis[surface[0]],
        }
    bottom = _pick(gu, gv, want, la, lo, -1)
    if bottom:
        speed, direction = vector_to_speed_dir(bottom[1], bottom[2])
        entry["bottom"] = {
            "speed_kn": speed,
            "dir_deg": direction,
            "depth_m": depth_axis[bottom[0]],
        }
    return entry


# Radius pencarian sel: standar 2 (cincin 1-2), diperluas untuk perairan
# dangkal/pesisir yang sering dimasker model global.
_SEARCH_RADIUS = 2
_COASTAL_SEARCH_RADIUS = 6  # ±54 km pada grid 1/12°
_COASTAL_DEPTH_M = 50.0  # spot lebih dangkal dari ini dianggap pesisir/dangkal


def _cell_offsets(max_radius: int) -> tuple[tuple[int, int], ...]:
    """Offset sel diurutkan dari yang terdekat (cincin lalu jarak)."""
    cells = [
        (dla, dlo)
        for dla in range(-max_radius, max_radius + 1)
        for dlo in range(-max_radius, max_radius + 1)
    ]
    cells.sort(key=lambda c: (max(abs(c[0]), abs(c[1])), c[0] ** 2 + c[1] ** 2))
    return tuple(cells)


def _spot_current(
    gu: dict,
    gv: dict,
    depth_axis: list[float],
    la: int,
    lo: int,
    depth_m: float | None,
    max_radius: int | None = None,
) -> dict:
    """Arus permukaan & dasar; sel darat diganti sel tetangga terdekat.

    Tiap komponen diambil dari sel terdekat yang punya nilai valid, sehingga
    arus permukaan dan dasar tidak saling meniadakan bila salah satu kosong.
    Untuk spot dangkal/pesisir (atau bila max_radius diberikan), pencarian
    diperluas bila komponen masih kosong; nilai yang sudah ada tidak ditimpa.
    """
    want = _nearest_below(depth_axis, depth_m or 50)
    coastal = depth_m is None or depth_m <= _COASTAL_DEPTH_M
    if max_radius is None:
        max_radius = _COASTAL_SEARCH_RADIUS if coastal else _SEARCH_RADIUS
    best = {"surface": None, "bottom": None}
    for dla, dlo in _cell_offsets(max_radius):
        entry = _cell_current(gu, gv, depth_axis, la + dla, lo + dlo, want)
        if entry["surface"] and not best["surface"]:
            best["surface"] = entry["surface"]
        if entry["bottom"] and not best["bottom"]:
            best["bottom"] = entry["bottom"]
        if best["surface"] and best["bottom"]:
            return best
    return best


# ------------------------------------------------------------------ catalog
def _base() -> str:
    cfg = (regions().get("sources") or {}).get("hycom") or {}
    return cfg.get("base", "https://tds.hycom.org/thredds"), cfg.get(
        "dataset", "FMRC_ESPC-D-V02"
    )


def _run_info(var: str) -> dict | None:
    """Run terbaru + rentang waktunya dari katalog FMRC."""
    base, dataset = _base()
    url = f"{base}/catalog/{dataset}_{var}/runs/catalog.xml"
    try:
        xml = _http_text(url, f"catalog_{var}.xml", CATALOG_TTL)
    except requests.RequestException:
        return None
    runs = []
    for match in re.finditer(
        rf'<dataset name="{re.escape(dataset)}_{var}_RUN_([^"]+)"(.*?)</dataset>',
        xml,
        re.S,
    ):
        name, body = match.group(1), match.group(2)
        span = re.search(r"<start>([^<]+)</start>\s*<end>([^<]+)</end>", body)
        if span:
            runs.append({"run": name, "start": span.group(1), "end": span.group(2)})
    return max(runs, key=lambda r: r["run"]) if runs else None


def _dataset_url(var: str, run: str) -> str:
    base, dataset = _base()
    return f"{base}/dodsC/{dataset}_{var}/runs/{dataset}_{var}_RUN_{run}"


def _axes(var: str, run: str) -> dict:
    import json

    cache_path = CACHE_DIR / "hycom" / f"axes_{var}.json"
    if cache_path.exists() and time.time() - cache_path.stat().st_mtime < AXES_TTL:
        return json.loads(cache_path.read_text(encoding="utf-8"))
    url = _dataset_url(var, run)
    axes = {
        "lat": _parse_1d(_http_text(f"{url}.ascii?lat", _key(f"{var}{run}lat"), AXES_TTL), "lat"),
        "lon": _parse_1d(_http_text(f"{url}.ascii?lon", _key(f"{var}{run}lon"), AXES_TTL), "lon"),
        "depth": _parse_1d(
            _http_text(f"{url}.ascii?depth", _key(f"{var}{run}depth"), AXES_TTL), "depth"
        ),
    }
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(axes), encoding="utf-8")
    return axes


def _time_index(info: dict) -> int:
    start = datetime.fromisoformat(info["start"].replace("Z", "+00:00"))
    end = datetime.fromisoformat(info["end"].replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    step = STEP_HOURS * 3600
    ntime = int((end - start).total_seconds() // step) + 1
    idx = round((now - start).total_seconds() / step)
    return max(0, min(ntime - 1, idx))


# ------------------------------------------------------------------ main API
def fetch(spots: list[dict], max_levels: int | None = None) -> dict:
    """spots = [{id, lon, lat, depth_m}]. Hasil: {"spots": {id: {surface, bottom}}}.

    max_levels membatasi jumlah level kedalaman yang diminta (mis. untuk
    ribuan spot rekomendasi agar respons OPeNDAP tetap ringan).
    """
    result = {
        "source": "HYCOM ESPC-D-V02 (US Navy ESPC Global 1/12°) via tds.hycom.org",
        "run": None,
        "time": None,
        "retrieved_at": iso_utc(),
        "spots": {},
        "missing_fields": [],
    }
    if not spots:
        return result
    info = _run_info("u3z")
    if not info:
        result["missing_fields"].append("hycom_currents")
        return result
    try:
        axes = _axes("u3z", info["run"])
        lat_axis, lon_axis, depth_axis = axes["lat"], axes["lon"], axes["depth"]
        if not lat_axis or not lon_axis or not depth_axis:
            raise ValueError("axis kosong")
        t_idx = _time_index(info)
        result["run"] = info["run"]
        result["time"] = info["start"]

        lat_idx = [_nearest(lat_axis, s["lat"]) for s in spots]
        lon_idx = [_nearest(lon_axis, s["lon"]) for s in spots]
        max_depth = max((s.get("depth_m") or 50) for s in spots)
        d_max = _nearest_below(depth_axis, max_depth)
        if max_levels is not None:
            d_max = min(d_max, max_levels)

        v_run = (_run_info("v3z") or info)["run"]
        gu: dict = {}
        gv: dict = {}
        failures = 0

        def _collect(indexes: list[int], depth: int, pad_override: int | None = None) -> None:
            """Ambil grid untuk subset spot; pecah bbox bila server menolak."""
            nonlocal failures
            la_values = [lat_idx[i] for i in indexes]
            lo_values = [lon_idx[i] for i in indexes]
            # bbox harus mencakup radius pencarian sel tetangga
            coastal = any(
                spots[i].get("depth_m") is None
                or spots[i].get("depth_m") <= _COASTAL_DEPTH_M
                for i in indexes
            )
            pad = pad_override or (_COASTAL_SEARCH_RADIUS if coastal else _SEARCH_RADIUS)
            la0 = max(0, min(la_values) - pad)
            la1 = min(len(lat_axis) - 1, max(la_values) + pad)
            lo0 = max(0, min(lo_values) - pad)
            lo1 = min(len(lon_axis) - 1, max(lo_values) + pad)
            try:
                for var, run, target in (("u3z", info["run"], gu), ("v3z", v_run, gv)):
                    url = (
                        f"{_dataset_url(var, run)}.ascii?"
                        f"water_{'u' if var == 'u3z' else 'v'}[{t_idx}][0:1:{d_max}]"
                        f"[{la0}:1:{la1}][{lo0}:1:{lo1}]"
                    )
                    text = _http_text(url, _key(url), CACHE_TTL)
                    parsed = _parse_grid(
                        text,
                        f"water_{'u' if var == 'u3z' else 'v'}",
                        lat_start=la0,
                        lon_start=lo0,
                    )
                    if not parsed:
                        raise ValueError("grid kosong")
                    target.update(parsed)
            except (requests.HTTPError, KeyError, IndexError):
                # bbox terlalu besar / respons tidak valid: pecah jadi bagian lebih kecil
                if depth < 2 and len(indexes) > 1:
                    mid = len(indexes) // 2
                    _collect(indexes[:mid], depth + 1)
                    _collect(indexes[mid:], depth + 1)
                else:
                    failures += 1
            except ValueError:
                # grid kosong = semua sel darat/dimasker; coba pecah, tapi ini
                # bukan kegagalan request sehingga tidak menandai data partial.
                if depth < 2 and len(indexes) > 1:
                    mid = len(indexes) // 2
                    _collect(indexes[:mid], depth + 1)
                    _collect(indexes[mid:], depth + 1)
            except requests.RequestException:
                # jaringan/timeout: memperbanyak request tidak membantu
                failures += 1

        _collect(list(range(len(spots))), 0)
        if not gu or not gv:
            # Sebelum menyerah, coba sekali lagi dengan jendela lebih lebar.
            _collect(list(range(len(spots))), 0, pad_override=_COASTAL_SEARCH_RADIUS)
        if not gu or not gv:
            raise ValueError("grid kosong")

        for spot, la, lo in zip(spots, lat_idx, lon_idx):
            result["spots"][spot["id"]] = _spot_current(
                gu, gv, depth_axis, la, lo, spot.get("depth_m")
            )
        # Spot yang masih belum lengkap (mis. sel pesisir melebar): satu request
        # tambahan berjendela lebih lebar, hanya untuk spot itu.
        missing_idx = [
            i
            for i, spot in enumerate(spots)
            if not (result["spots"].get(spot["id"]) or {}).get("surface")
            or not (result["spots"].get(spot["id"]) or {}).get("bottom")
        ]
        if missing_idx:
            _collect(missing_idx, 0, pad_override=_COASTAL_SEARCH_RADIUS)
            for i in missing_idx:
                spot = spots[i]
                result["spots"][spot["id"]] = _spot_current(
                    gu,
                    gv,
                    depth_axis,
                    lat_idx[i],
                    lon_idx[i],
                    spot.get("depth_m"),
                    max_radius=_COASTAL_SEARCH_RADIUS,
                )
        if failures or not any(
            (e.get("surface") or e.get("bottom")) for e in result["spots"].values()
        ):
            result["missing_fields"].append("hycom_currents")
    except (requests.RequestException, ValueError, KeyError, IndexError):
        result["missing_fields"].append("hycom_currents")
    return result
