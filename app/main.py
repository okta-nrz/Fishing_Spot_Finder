"""FastAPI app: serves the mobile web app and JSON artifacts."""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
DATA_DIR = WEB_DIR / "data"

app = FastAPI(title="Fishing Spot Finder - Indonesia (wilayah BMKG)")
# JSON/JS berukuran besar (weather.json ~1.4 MB) dikompres untuk akses HP.
app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.middleware("http")
async def cache_headers(request, call_next):
    """Avoid stale HTML/JS/CSS on mobile browsers after redeploy."""
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    elif path == "/" or path.endswith((".html", ".js", ".css", ".json")):
        response.headers["Cache-Control"] = "no-cache"
    return response


def _read(name: str):
    import json

    path = DATA_DIR / name
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"{name} belum tersedia; jalankan refresh pipeline")
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


_REC_CACHE: dict[str, tuple[tuple[float, ...], bytes, bytes]] = {}


@app.get("/api/rec")
def rec_bundle(codes: str = "", request: Request = None):
    """Gabungan spot rekomendasi dari beberapa area BMKG dalam satu request.

    `codes` dipisah koma (mis. P.O.24,P.O.25). Salah satu kode tidak valid
    dilewati; kode di luar katalog tidak error agar pilihan wilayah tetap jalan.
    Hasil diserialisasi dan digzip sekali lalu di-cache selama file sumber tidak
    berubah, jadi request berikutnya hanya mengirim byte yang sudah siap.
    """
    import gzip
    import json
    import re

    safe = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-]*$")
    paths = []
    for code in [c.strip() for c in codes.split(",") if c.strip()]:
        if not safe.match(code):
            continue
        path = DATA_DIR / "rec" / f"{code}.json"
        if path.exists():
            paths.append(path)
    stamp = tuple(path.stat().st_mtime for path in paths)
    cached = _REC_CACHE.get(codes)
    if cached and cached[0] == stamp:
        _, plain, packed = cached
    else:
        items: list = []
        seen: set[str] = set()
        for path in paths:
            with open(path, "r", encoding="utf-8") as fh:
                for item in json.load(fh):
                    sid = item.get("id")
                    if sid and sid not in seen:
                        seen.add(sid)
                        items.append(item)
        plain = json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode()
        packed = gzip.compress(plain, compresslevel=6)
        _REC_CACHE[codes] = (stamp, plain, packed)
    accept = (request.headers.get("accept-encoding") or "") if request else ""
    if "gzip" in accept:
        # Sudah terkompres: GZipMiddleware melewati respons ber-content-encoding.
        return Response(
            packed,
            media_type="application/json",
            headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"},
        )
    return Response(plain, media_type="application/json")


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/meta")
def meta():
    return _read("meta.json")


@app.get("/api/spots")
def spots():
    return _read("app_data.json").get("spots", [])


@app.get("/api/weather/{spot_id}")
def weather(spot_id: str):
    series = (_read("weather.json").get("spots") or {}).get(spot_id)
    if series is None:
        raise HTTPException(status_code=404, detail="spot tidak ditemukan")
    return {"spot_id": spot_id, **series}


@app.get("/api/layers/{name}")
def layer(name: str):
    allowed = {"spots", "contours", "reefs", "ports", "areas"}
    if name not in allowed:
        raise HTTPException(status_code=404, detail="layer tidak dikenal")
    return JSONResponse(_read(f"{name}.geojson"))


app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
