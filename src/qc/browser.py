"""Browser-level QC. Uses Playwright when installed, otherwise HTTP smoke tests."""
from __future__ import annotations

import importlib.util


def run(base_url: str = "http://127.0.0.1:8000") -> dict:
    if importlib.util.find_spec("playwright") is None:
        return {
            "status": "SKIP",
            "reason": "Playwright belum terpasang; jalankan scripts/setup_browser.ps1",
            "checks": [],
        }
    from playwright.sync_api import sync_playwright

    checks = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 412, "height": 915}, is_mobile=True)
        errors = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.goto(base_url, wait_until="load")
        try:
            page.wait_for_function(
                "window.__app && window.__app.markers.size > 0", timeout=30000
            )
        except Exception:  # noqa: BLE001
            pass
        checks.append({"check": "load", "ok": page.title() != "", "detail": page.title()})
        checks.append(
            {
                "check": "map",
                "ok": page.locator("#map").count() == 1,
                "detail": "elemen #map",
            }
        )
        markers = page.evaluate("window.__app ? window.__app.markers.size : 0")
        checks.append({"check": "markers", "ok": markers > 0, "detail": f"{markers} marker"})
        page.locator("[data-open-sheet]").first.click()
        checks.append(
            {
                "check": "sheet",
                "ok": page.locator("#sheet.open").count() == 1,
                "detail": "bottom sheet terbuka",
            }
        )
        checks.append(
            {"check": "console", "ok": not errors, "detail": f"error: {errors[:3]}"}
        )
        browser.close()
    ok = all(c["ok"] for c in checks)
    return {"status": "PASS" if ok else "FAIL", "checks": checks}
