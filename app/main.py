"""FastAPI app: serves the mobile web app and JSON artifacts."""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
DATA_DIR = WEB_DIR / "data"

app = FastAPI(title="Fishing Spot Finder - Situbondo & Selat Madura")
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
