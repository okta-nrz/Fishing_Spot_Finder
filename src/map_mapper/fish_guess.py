"""Likely fish species at a spot from habitat weighting and species research.

Bobot komponen memakai ``config/thresholds.yaml`` -> ``habitat.weights``
(kedalaman, kenaikan dasar, karang, klorofil, SST). Tabel spesies ada di
``config/fish_species.yaml``. Komponen yang tidak tersedia untuk suatu spot
diabaikan dan bobotnya dinormalisasi ulang, sama seperti skor habitat.
"""
from __future__ import annotations

import math
from datetime import datetime

from src.map_mapper import scoring
from src.util import WIB, clamp

MONTH_ABBR = [
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "Mei",
    "Jun",
    "Jul",
    "Agu",
    "Sep",
    "Okt",
    "Nov",
    "Des",
]

DEFAULT_WEIGHTS = {"depth": 20, "rise": 10, "reef": 15, "chlorophyll": 25, "sst": 30}

# Musim di luar daftar bulan tetap mungkin, tapi peluangnya lebih kecil.
OFF_SEASON_FACTOR = 0.75

# Skala prior tertinggi dari data tangkapan (0.9 = 90% sebelum faktor lain).
CATCH_PRIOR_SCALE = 0.9


def _species_list(species_cfg) -> list[dict]:
    if isinstance(species_cfg, dict):
        return species_cfg.get("species") or []
    return species_cfg or []


def _catch_prior(species: dict, max_catch: float | None) -> float:
    """Prior dari hasil tangkapan, atau base_probability riset bila tak ada data.

    Produksi tangkapan dipakai sebagai indeks kelimpahan relatif. Akar kuadrat
    meredam selisih antar-spesies (ribuan ton vs puluhan ton) agar spesies
    sampingan tidak langsung hilang.
    """
    catch = species.get("catch_ton_2022")
    if catch is None or not max_catch:
        return float(species.get("base_probability") or 0)
    return CATCH_PRIOR_SCALE * math.sqrt(float(catch) / float(max_catch))


def season_label(months: list[int] | None) -> str:
    """[4,5,6,7,8,9] -> 'Apr–Sep'; [10..12,1..3] -> 'Okt–Mar'."""
    if not months:
        return "–"
    months = sorted({int(m) for m in months if 1 <= int(m) <= 12})
    if len(months) == 12:
        return "Sepanjang tahun"
    runs: list[tuple[int, int]] = []
    start = prev = months[0]
    for m in months[1:]:
        if m == prev + 1:
            prev = m
        else:
            runs.append((start, prev))
            start = prev = m
    runs.append((start, prev))
    if len(runs) > 1 and runs[0][0] == 1 and runs[-1][1] == 12:
        first = runs.pop(0)
        last = runs.pop()
        runs.append((last[0], first[1]))
    return " · ".join(f"{MONTH_ABBR[a - 1]}–{MONTH_ABBR[b - 1]}" for a, b in runs)


def _depth_fraction(depth_m, low, high) -> float | None:
    if depth_m is None or low is None or high is None:
        return None
    depth_m = float(depth_m)
    if low <= depth_m <= high:
        return 1.0
    span = max(float(high) - float(low), 5.0)
    taper = max(5.0, 0.25 * span)
    if depth_m < low:
        return clamp(1 - (low - depth_m) / taper)
    return clamp(1 - (depth_m - high) / taper)


def _temp_fraction(sst, low, high) -> float | None:
    if sst is None or low is None or high is None:
        return None
    sst = float(sst)
    if low <= sst <= high:
        return 1.0
    edge = 2.0
    if sst < low:
        return clamp((sst - (low - edge)) / edge)
    return clamp(((high + edge) - sst) / edge)


def _reef_fraction(spot: dict) -> float:
    if spot.get("kind") in ("reef", "wreck"):
        return 1.0
    if spot.get("kind") in ("rock", "obstruction"):
        return 0.9
    rise = spot.get("relative_rise_m")
    if rise is not None and rise >= 3:
        return 0.75
    return 0.35


def _rise_fraction(spot: dict) -> float | None:
    rise = spot.get("relative_rise_m")
    if rise is None:
        return None
    return clamp(float(rise) / 10.0)


def _season_factor(months: list[int] | None, month: int) -> float:
    if not months:
        return 1.0
    return 1.0 if month in {int(m) for m in months} else OFF_SEASON_FACTOR


def likelihood_for_species(
    spot: dict,
    species: dict,
    hcfg: dict,
    month: int | None = None,
    max_catch: float | None = None,
) -> dict:
    month = month or datetime.now(WIB).month
    weights = hcfg.get("weights") or DEFAULT_WEIGHTS
    habitat = str(species.get("habitat") or "")
    is_reef = "karang" in habitat.lower()
    is_demersal = habitat.lower().startswith(("demersal", "benthik"))

    parts: list[tuple[float, float]] = []
    depth_frac = _depth_fraction(
        spot.get("depth_m"), species.get("depth_min_m"), species.get("depth_max_m")
    )
    if depth_frac is not None:
        parts.append((weights["depth"], depth_frac))
    if is_demersal:
        rise_frac = _rise_fraction(spot)
        if rise_frac is not None:
            parts.append((weights["rise"], rise_frac))
    if is_reef:
        parts.append((weights["reef"], _reef_fraction(spot)))

    chl_pts = scoring.chlorophyll_score(spot.get("chlorophyll_mg_m3"), hcfg)
    if chl_pts is not None:
        parts.append((weights["chlorophyll"], chl_pts / 15.0))

    sst = spot.get("sst_c")
    if species.get("temp_min_c") is not None and species.get("temp_max_c") is not None:
        sst_frac = _temp_fraction(sst, species["temp_min_c"], species["temp_max_c"])
    else:
        sst_pts = scoring.sst_score(sst, hcfg)
        sst_frac = None if sst_pts is None else sst_pts / 10.0
    if sst_frac is not None:
        parts.append((weights["sst"], sst_frac))

    if parts:
        total_weight = sum(weight for weight, _ in parts)
        match = sum(weight * frac for weight, frac in parts) / total_weight
    else:
        match = 0.5

    # Kedalaman di luar rentang spesies menekan peluang, bukan sekadar menurunkan match:
    # ikan dengan maksimum 15 m tidak mungkin dominan di spot 100 m.
    depth_gate = 1.0 if depth_frac is None else 0.05 + 0.95 * depth_frac

    likelihood = (
        _catch_prior(species, max_catch)
        * (0.45 + 0.55 * match)
        * _season_factor(species.get("months"), month)
        * depth_gate
    )
    return {
        "id": species.get("id"),
        "name": species.get("name"),
        "latin": species.get("latin"),
        "badge": species.get("badge"),
        "likelihood": round(min(likelihood, 0.95) * 100),
        "habitat": habitat,
        "depth": f"{species.get('depth_min_m')}–{species.get('depth_max_m')} m",
        "season": season_label(species.get("months")),
        "technique": species.get("technique"),
    }


def likely_fish(
    spot: dict,
    species_cfg,
    hcfg: dict,
    month: int | None = None,
    limit: int = 5,
) -> list[dict]:
    """Top `limit` species for a spot, descending likelihood."""
    species_list = _species_list(species_cfg)
    max_catch = max(
        (float(s.get("catch_ton_2022") or 0) for s in species_list), default=0.0
    )
    items = [
        likelihood_for_species(spot, species, hcfg, month, max_catch=max_catch)
        for species in species_list
    ]
    items.sort(key=lambda item: item["likelihood"], reverse=True)
    return items[:limit]
