"""Isi ulang arus HYCOM (atas/bawah) yang kosong di artefak web tanpa run penuh.

Membaca `web/data/app_data.json` dan `web/data/rec/*.json`, hanya meminta ulang
arus untuk spot yang komponen permukaan atau dasarnya kosong, lalu menulis
kembali secara atomik. Dijalankan di bawah `runs/.lock` yang sama dengan
orchestrator agar tidak berlomba dengan refresh scheduler.

Contoh:
    py -3.12 scripts\\backfill_currents.py            # spot utama + rekomendasi
    py -3.12 scripts\\backfill_currents.py --main-only
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.data_fetcher import currents  # noqa: E402
from src.util import RUNS_DIR, WEB_DATA_DIR, ensure_dirs, read_json, write_json  # noqa: E402

LOCK_STALE_SECONDS = 30 * 60
PARTS = ("surface", "bottom")


def acquire_lock(wait_seconds: int = 900):
    """Ambil runs/.lock; tunggu run lain selesai (maks wait_seconds)."""
    ensure_dirs()
    lock = RUNS_DIR / ".lock"
    deadline = time.time() + wait_seconds
    while True:
        if lock.exists() and time.time() - lock.stat().st_mtime > LOCK_STALE_SECONDS:
            lock.unlink(missing_ok=True)
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            return fd, lock
        except FileExistsError:
            if time.time() > deadline:
                return None, lock
            print("menunggu run lain selesai (runs/.lock)...", flush=True)
            time.sleep(15)


def touch_lock(lock: Path) -> None:
    try:
        os.utime(lock, None)
    except OSError:
        pass


def missing_parts(spot: dict) -> list[str]:
    entry = spot.get("currents") or {}
    return [part for part in PARTS if not entry.get(part)]


def merge_currents(spot: dict, got: dict) -> int:
    """Isi hanya komponen yang kosong; kembalikan jumlah komponen terisi."""
    filled = 0
    entry = spot.get("currents") or {"surface": None, "bottom": None}
    for part in PARTS:
        if not entry.get(part) and got.get(part):
            entry[part] = got[part]
            filled += 1
    spot["currents"] = entry
    return filled


def backfill_group(spots: list[dict], max_levels: int | None, lock: Path, label: str) -> tuple[int, int]:
    """Retry satu kelompok spot kecil (satu area). Hasil: (spot terisi, komponen terisi)."""
    todo = [s for s in spots if missing_parts(s)]
    if not todo:
        return 0, 0
    items = [
        {"id": s["id"], "lon": s["lon"], "lat": s["lat"], "depth_m": s.get("depth_m")}
        for s in todo
    ]
    result = currents.fetch(items, max_levels=max_levels)
    filled_spots = filled_parts = 0
    for spot in todo:
        filled = merge_currents(spot, result["spots"].get(spot["id"]) or {})
        if filled:
            filled_spots += 1
            filled_parts += filled
    touch_lock(lock)
    status = "ok" if not result["missing_fields"] else "partial"
    print(
        f"  {label}: {filled_spots}/{len(todo)} spot terisi ({filled_parts} komponen, {status})",
        flush=True,
    )
    return filled_spots, filled_parts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backfill arus HYCOM yang kosong")
    parser.add_argument("--main-only", action="store_true", help="hanya app_data.json (tanpa rec)")
    parser.add_argument("--wait", type=int, default=900, help="detik menunggu lock (default 900)")
    args = parser.parse_args(argv)

    lock_fd, lock = acquire_lock(args.wait)
    if lock_fd is None:
        print("Run lain masih berjalan; coba lagi nanti.")
        return 3
    try:
        app_path = WEB_DATA_DIR / "app_data.json"
        app_data = read_json(app_path)
        if not app_data:
            print("app_data.json belum ada; jalankan full refresh dulu.")
            return 1

        backup_dir = ROOT / "var" / "backup" / f"backfill-currents-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
        backup_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(app_path, backup_dir / "app_data.json")
        print(f"backup: {backup_dir}", flush=True)

        # ---- spot utama: kelompokkan per area BMKG agar bbox tetap kecil ----
        groups: dict[str, list[dict]] = {}
        for spot in app_data.get("spots") or []:
            if not missing_parts(spot):
                continue
            area = (spot.get("bmkg_area") or {}).get("code") or spot.get("region_id") or "?"
            groups.setdefault(area, []).append(spot)
        print(f"spot utama perlu diisi: {sum(len(v) for v in groups.values())} di {len(groups)} area", flush=True)
        main_spots = main_parts = 0
        for i, (area, spots) in enumerate(sorted(groups.items()), 1):
            s, p = backfill_group(spots, None, lock, f"[{i}/{len(groups)}] {area}")
            main_spots += s
            main_parts += p
            if s:  # simpan berkala agar hasil tidak hilang bila proses terhenti
                write_json(app_path, app_data)
        write_json(app_path, app_data)
        print(f"spot utama: {main_spots} spot / {main_parts} komponen terisi", flush=True)

        # ---- file rekomendasi per area ----
        rec_spots = rec_parts = 0
        if not args.main_only:
            rec_dir = WEB_DATA_DIR / "rec"
            rec_files = sorted(rec_dir.glob("*.json")) if rec_dir.exists() else []
            if rec_files:
                shutil.copytree(rec_dir, backup_dir / "rec", dirs_exist_ok=True)
            changed_files = 0
            for i, path in enumerate(rec_files, 1):
                items = read_json(path) or []
                s, p = backfill_group(items, 20, lock, f"[{i}/{len(rec_files)}] rec/{path.name}")
                if s:
                    write_json(path, items)
                    changed_files += 1
                rec_spots += s
                rec_parts += p
            print(
                f"rekomendasi: {rec_spots} spot / {rec_parts} komponen terisi di {changed_files} file",
                flush=True,
            )

        print("selesai.", flush=True)
        return 0
    finally:
        try:
            os.close(lock_fd)
        finally:
            lock.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
