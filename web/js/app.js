/* Fishing Spot Finder - mobile web app (vanilla JS + Leaflet + Chart.js) */
(() => {
  "use strict";

  const STATUS_COLORS = {
    LAYAK: "#16a34a",
    WASPADA: "#d97706",
    TIDAK_LAYAK: "#dc2626",
    DATA_TERBATAS: "#6b7280",
  };

  const state = {
    app: null,
    weather: null,
    layers: {},
    layerDrawn: new Set(),
    layerPromises: {},
    layerGeneration: 0,
    groups: {},
    markers: new Map(),
    markerCache: new Map(),
    listLimit: 40,
    recSpots: [],
    windMarkers: [],
    chart: null,
    activeSpot: null,
    filters: {
      island: "",
      region: "",
      fish: "",
      statuses: new Set(Object.keys(STATUS_COLORS)),
      wave: 1.8,
      wind: 25,
      score: 0,
    },
    visible: {
      spots: true,
      areas: false,
      contours: true,
      reefs: true,
      ports: true,
      wind: false,
      gebco: false,
      chlorophyll: false,
      sst: false,
    },
    geo: {
      watchId: null,
      position: null,
      marker: null,
      accuracy: null,
      group: null,
      target: null,
      line: null,
      dest: null,
      follow: true,
      wakeLock: null,
      centerOnFirst: false,
    },
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  async function fetchJson(url, cache = "default") {
    const options = { cache };
    if (typeof AbortSignal !== "undefined" && AbortSignal.timeout) {
      options.signal = AbortSignal.timeout(45000);
    }
    const resp = await fetch(url, options);
    if (!resp.ok) throw new Error(`${url}: HTTP ${resp.status}`);
    return resp.json();
  }

  // weather.json (~1.4 MB) dimuat saat dibutuhkan, bukan saat boot.
  let weatherPromise = null;
  function ensureWeather() {
    if (state.weather) return Promise.resolve(state.weather);
    if (!weatherPromise) {
      weatherPromise = fetchJson("data/weather.json")
        .then((data) => (state.weather = data))
        .catch((err) => {
          weatherPromise = null;
          throw err;
        });
    }
    return weatherPromise;
  }

  function statusBadge(status) {
    return `<span class="badge ${status}">${status.replace("_", " ")}</span>`;
  }

  function fmt(value, unit = "", digits = 1) {
    if (value === null || value === undefined || Number.isNaN(value)) return "–";
    return `${Number(value).toFixed(digits)}${unit ? " " + unit : ""}`;
  }

  function gmapsUrl(spot) {
    return `https://www.google.com/maps/search/?api=1&query=${spot.lat.toFixed(6)},${spot.lon.toFixed(6)}`;
  }

  function coordText(spot) {
    return `${spot.lat.toFixed(5)}, ${spot.lon.toFixed(5)}`;
  }

  function haversineKm(a, b) {
    const R = 6371;
    const toRad = (v) => (v * Math.PI) / 180;
    const dLat = toRad(b.lat - a.lat);
    const dLon = toRad(b.lon - a.lon);
    const h =
      Math.sin(dLat / 2) ** 2 +
      Math.cos(toRad(a.lat)) * Math.cos(toRad(b.lat)) * Math.sin(dLon / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(h));
  }

  function bearingDeg(a, b) {
    const toRad = (v) => (v * Math.PI) / 180;
    const la1 = toRad(a.lat);
    const la2 = toRad(b.lat);
    const dLon = toRad(b.lon - a.lon);
    const y = Math.sin(dLon) * Math.cos(la2);
    const x = Math.cos(la1) * Math.sin(la2) - Math.sin(la1) * Math.cos(la2) * Math.cos(dLon);
    return ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360;
  }

  function compassLabel(deg) {
    const dirs = ["U", "TL", "T", "TG", "S", "BD", "B", "BL"];
    return dirs[Math.round(deg / 45) % 8];
  }

  function fmtDistance(km) {
    return km < 1 ? `${Math.round(km * 1000)} m` : `${km.toFixed(1)} km`;
  }

  // Open-Meteo mengirim arus dalam km/h; tampilan memakai knot.
  function kmhToKn(value) {
    return value === null || value === undefined ? null : value / 1.852;
  }

  function currentText(current, withDepth = false) {
    if (!current || current.speed_kn == null) return "–";
    const depth = withDepth && current.depth_m != null ? ` @ ${fmt(current.depth_m, "m", 0)}` : "";
    return `${fmt(current.speed_kn, "kn", 1)} ke ${compassLabel(current.dir_deg)} (${Math.round(current.dir_deg)}°)${depth}`;
  }

  function currentShort(spot) {
    const current = spot.currents && spot.currents.surface;
    if (!current || current.speed_kn == null) return "";
    return ` · Arus ${fmt(current.speed_kn, "kn")} ${compassLabel(current.dir_deg)}`;
  }

  function fmtWib(iso) {
    if (!iso) return "";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return String(iso);
    const text = date.toLocaleString("id-ID", {
      timeZone: "Asia/Jakarta",
      day: "numeric",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
    });
    return `${text} WIB`;
  }

  function nearestTimeIndex(times) {
    const now = Date.now();
    let best = 0;
    let bestDelta = Infinity;
    (times || []).forEach((t, i) => {
      const ms = Date.parse(t);
      if (Number.isNaN(ms)) return;
      const delta = Math.abs(ms - now);
      if (delta < bestDelta) {
        bestDelta = delta;
        best = i;
      }
    });
    return best;
  }

  function nearestBmkgEntry(area) {
    const now = Date.now();
    let best = null;
    let bestDelta = Infinity;
    for (const entry of area.entries || []) {
      const ms = Date.parse(entry.time);
      if (Number.isNaN(ms)) continue;
      const delta = Math.abs(ms - now);
      if (delta < bestDelta) {
        bestDelta = delta;
        best = entry;
      }
    }
    return best;
  }

  function fmtEta(minutes) {
    if (!Number.isFinite(minutes) || minutes <= 0) return "–";
    if (minutes < 60) return `${Math.max(1, Math.round(minutes))} mnt`;
    const h = Math.floor(minutes / 60);
    const m = Math.round(minutes % 60);
    return `${h}j ${m}m`;
  }

  let toastTimer = null;
  function showToast(text, ms = 3500) {
    const el = $("#toast");
    el.textContent = text;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), ms);
  }

  function ageMinutes(iso) {
    if (!iso) return Infinity;
    return (Date.now() - new Date(iso).getTime()) / 60000;
  }

  function updateAgePill() {
    const pill = $("#data-age");
    const meta = state.app ? state.app.meta : null;
    if (!meta) {
      pill.textContent = "belum ada data";
      pill.className = "pill bad";
      return;
    }
    const cfg = meta.thresholds || {};
    if (cfg.window_source === "bmkg") {
      // Status & keamanan mengikuti prakiraan BMKG -> kesegaran dari full refresh.
      const mins = ageMinutes(meta.full_updated_at);
      const limitMin = ((cfg.staleness || {}).full_hours || 24) * 60;
      if (mins < 60) {
        pill.textContent = `BMKG ${Math.max(1, Math.round(mins))} mnt lalu`;
        pill.className = "pill";
      } else if (mins < limitMin) {
        pill.textContent = `BMKG ${Math.round(mins / 60)} jam lalu`;
        pill.className = "pill stale";
      } else {
        pill.textContent = "data kedaluwarsa";
        pill.className = "pill bad";
      }
      return;
    }
    const mins = ageMinutes(meta.weather_updated_at);
    const bmkgMins = ageMinutes(meta.bmkg_updated_at);
    if (mins >= 180 && bmkgMins < 180) {
      // Open-Meteo tertahan limit; prakiraan BMKG tetap diperbarui berkala.
      const label =
        bmkgMins < 60 ? `${Math.max(1, Math.round(bmkgMins))} mnt` : `${Math.round(bmkgMins / 60)} jam`;
      pill.textContent = `BMKG ${label} lalu`;
      pill.className = "pill stale";
      return;
    }
    if (mins < 30) {
      pill.textContent = `cuaca ${Math.max(1, Math.round(mins))} mnt lalu`;
      pill.className = "pill";
    } else if (mins < 180) {
      pill.textContent = `cuaca ${Math.round(mins)} mnt lalu`;
      pill.className = "pill stale";
    } else {
      pill.textContent = "data kedaluwarsa";
      pill.className = "pill bad";
    }
  }

  // Auto update ringan: pantau meta.json (file kecil) dan muat ulang hanya data
  // yang berubah, tanpa reload halaman. Poll dihentikan saat tab tidak terlihat.
  const POLL_MS = 120000;
  let pollBusy = false;
  let lastMeta = "";

  function metaSignature(meta) {
    return [meta.data_version || "", meta.full_updated_at || "", meta.weather_updated_at || ""].join("|");
  }

  function syncSelect(sel, entries, current) {
    const wanted = new Map(entries);
    for (const opt of Array.from(sel.options)) {
      if (opt.value && !wanted.has(opt.value)) opt.remove();
    }
    const have = new Set(Array.from(sel.options).map((o) => o.value));
    for (const [value, label] of wanted) {
      if (have.has(value)) continue;
      const opt = document.createElement("option");
      opt.value = value;
      opt.textContent = label;
      sel.appendChild(opt);
    }
    if (current && !wanted.has(current)) sel.value = "";
  }

  function fishEntries() {
    const names = new Map();
    for (const spot of (state.app.spots || []).concat(state.recSpots)) {
      for (const fish of spot.likely_fish || []) {
        if (fish.id && !names.has(fish.id)) names.set(fish.id, fish.name);
      }
    }
    return [...names.entries()].sort((a, b) => a[1].localeCompare(b[1], "id"));
  }

  async function applyUpdate(meta, fullChanged, weatherChanged) {
    if (fullChanged) {
      const app = await fetchJson("data/app_data.json", "no-cache");
      state.app = app;
      // Layer dibuang dari memori; dimuat ulang malas hanya bila ditampilkan.
      state.layerGeneration += 1;
      state.layerDrawn.clear();
      state.layerPromises = {};
      state.markerCache.clear();
      setLayerVisibility();
      renderInfo();
      renderIslandSelect($("#f-island"), state.filters.island);
      renderRegionSelect($("#f-region"), state.filters.region);
      await loadAreaRecommendations();
      syncSelect($("#f-fish"), fishEntries(), state.filters.fish);
      drawSpots();
      renderSpotList();
    } else if (meta && state.app) {
      // Hanya cuaca yang berubah: cukup perbarui metadata kecil,
      // app_data.json (5 MB) tidak perlu diunduh ulang.
      state.app.meta = { ...(state.app.meta || {}), ...meta };
    }

    if (weatherChanged && state.weather) {
      state.weather = await fetchJson("data/weather.json", "no-cache");
      weatherPromise = null;
    }

    if (state.activeSpot) {
      const current = (state.app.spots || []).find((s) => s.id === state.activeSpot.id);
      if (current && (fullChanged || weatherChanged)) openDetail(current, { keepTab: true });
      else if (!current) closeDetail();
    }
    updateAgePill();
    showToast("Data terbaru dari server sudah dimuat.");
  }

  async function pollMeta() {
    if (pollBusy || !state.app || document.visibilityState !== "visible") return;
    pollBusy = true;
    try {
      const resp = await fetch("data/meta.json", { cache: "no-cache" });
      if (!resp.ok) return;
      const meta = await resp.json();
      const sig = metaSignature(meta);
      if (sig === lastMeta) return;
      const prev = state.app.meta || {};
      lastMeta = sig;
      await applyUpdate(
        meta,
        meta.full_updated_at !== prev.full_updated_at,
        meta.weather_updated_at !== prev.weather_updated_at
      );
    } catch (_) {
      /* offline / server sementara tidak merespons: coba lagi pada poll berikutnya */
    } finally {
      pollBusy = false;
    }
  }

  function initMap() {
    // Tampilan awal: seluruh Indonesia (Sabang–Merauke).
    // preferCanvas: ribuan titik/lines (reef, pelabuhan, kontur, spot) digambar
    // di satu canvas, jauh lebih ringan daripada ribuan elemen SVG.
    const map = L.map("map", { zoomControl: false, preferCanvas: true }).setView([-2.5, 118.0], 5);
    L.control.zoom({ position: "bottomleft" }).addTo(map);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 18,
      attribution: "&copy; OpenStreetMap contributors",
    }).addTo(map);
    state.map = map;
    state.groups = {
      areas: L.layerGroup().addTo(map),
      contours: L.layerGroup().addTo(map),
      reefs: L.layerGroup().addTo(map),
      ports: L.layerGroup().addTo(map),
      spots: L.layerGroup().addTo(map),
      wind: L.layerGroup(),
    };
  }

  function drawAreas() {
    const group = state.groups.areas;
    group.clearLayers();
    const geojson = state.layers.areas;
    if (!geojson) return;
    L.geoJSON(geojson, {
      style: { color: "#2563eb", weight: 1.5, fillOpacity: 0.04, dashArray: "4 3" },
      onEachFeature: (feature, layer) => {
        const p = feature.properties || {};
        const area = (state.app.bmkg_areas || []).find((a) => a.code === p.code);
        let info = `<b>${p.name || ""}</b><br>${p.code || ""}`;
        if (area && area.entries && area.entries.length) {
          const e = area.entries[0];
          info += `<br>Angin ${e.wind_speed_kn ?? "–"} kn, gelombang ${e.wave_height_m ?? "–"} m<br>${e.weather || ""}`;
          info += `<br><small>Prakiraan: ${area.issued || ""}</small>`;
        }
        layer.bindPopup(info);
      },
    }).addTo(group);
  }

  function drawContours() {
    const group = state.groups.contours;
    group.clearLayers();
    const geojson = state.layers.contours;
    if (!geojson) return;
    const palette = { 10: "#7dd3fc", 25: "#38bdf8", 50: "#0ea5e9", 100: "#0369a1", 200: "#1e3a8a" };
    L.geoJSON(geojson, {
      style: (feature) => ({
        color: palette[feature.properties.depth_m] || "#0ea5e9",
        weight: 1.2,
        opacity: 0.8,
      }),
      onEachFeature: (feature, layer) => {
        layer.bindTooltip(`${feature.properties.depth_m} m`, { sticky: true });
      },
    }).addTo(group);
  }

  // Simbol karang untuk wreck: bentuk bercabang, bukan titik amber yang mirip
  // warna status WASPADA. Garis putih di bawahnya agar tetap terlihat di peta.
  const CORAL_PATH = `M12 22v-5
M12 17c-2 0-4-1.6-4.4-4.2
M12 17c2 0 4-1.6 4.4-4.2
M7.6 12.8c-1.4-1-2-2.6-2-4.6
M7.6 12.8c0-2 1-3.6 2.6-4.6
M16.4 12.8c1.4-1 2-2.6 2-4.6
M16.4 12.8c0-2-1-3.6-2.6-4.6
M5.6 8.2C5.6 6.4 6.6 5 8 4.6
M10.2 8.2C10.2 5.8 11 4.4 12 3.4
M13.8 8.2c0-2.4.8-3.8 1.8-4.8
M18.4 8.2c0-1.8-1-3.2-2.4-3.6`;
  function coralIcon(color) {
    return `<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">
      <g fill="none" stroke-linecap="round">
        <path d="${CORAL_PATH}" stroke="#fff" stroke-width="3.6"/>
        <path d="${CORAL_PATH}" stroke="${color}" stroke-width="2.2"/>
      </g>
    </svg>`;
  }
  // Warna per jenis: tidak ada lagi amber yang bersaing dengan status WASPADA.
  const REEF_STYLES = {
    reef: { color: "#0f766e", fill: "#2dd4bf" },
    rock: { color: "#475569", fill: "#94a3b8" },
    obstruction: { color: "#6d28d9", fill: "#c4b5fd" },
  };

  function drawReefs() {
    const group = state.groups.reefs;
    group.clearLayers();
    const geojson = state.layers.reefs;
    if (!geojson) return;
    L.geoJSON(geojson, {
      pointToLayer: (feature, latlng) => {
        const kind = String((feature.properties || {}).kind || "").toLowerCase();
        if (kind === "wreck") {
          return L.marker(latlng, {
            icon: L.divIcon({
              className: "coral-icon",
              html: coralIcon("#0d9488"),
              iconSize: [18, 18],
              iconAnchor: [9, 18],
            }),
          });
        }
        const style = REEF_STYLES[kind] || REEF_STYLES.reef;
        return L.circleMarker(latlng, {
          radius: 5,
          color: style.color,
          fillColor: style.fill,
          fillOpacity: 0.85,
          weight: 1,
        });
      },
      onEachFeature: (feature, layer) => {
        // Konten popup dibuat saat dibuka, bukan untuk ribuan fitur sekaligus.
        layer.bindPopup(() => {
          const p = feature.properties || {};
          return `<b>${p.kind || "reef"}</b>${p.name ? "<br>" + p.name : ""}`;
        });
      },
    }).addTo(group);
  }

  function drawPorts() {
    const group = state.groups.ports;
    group.clearLayers();
    const geojson = state.layers.ports;
    if (!geojson) return;
    L.geoJSON(geojson, {
      pointToLayer: (feature, latlng) =>
        L.circleMarker(latlng, {
          radius: 5,
          color: "#1d4ed8",
          fillColor: "#bfdbfe",
          fillOpacity: 0.9,
          weight: 1.5,
        }),
      onEachFeature: (feature, layer) => {
        layer.bindPopup(() => {
          const p = feature.properties || {};
          return `⚓ <b>${p.name || "Pelabuhan"}</b><br>${p.code || ""}`;
        });
      },
    }).addTo(group);
  }

  // Grup BMKG efektif satu spot. Area BMKG diutamakan karena itulah yang
  // ditampilkan di UI dan dipakai filter area; region_id hanya fallback.
  function spotSubregion(spot) {
    const subs = state.app.meta.subregions || [];
    const code = spot.bmkg_area ? spot.bmkg_area.code : null;
    return (
      (code && subs.find((s) => (s.bmkg_areas || []).includes(code))) ||
      subs.find((s) => s.id === spot.region_id) ||
      null
    );
  }

  function spotMatches(spot, opts = {}) {
    const f = state.filters;
    if (!f.statuses.has(spot.status)) return false;
    if (spot.score < f.score) return false;
    if (f.fish && !(spot.likely_fish || []).some((fish) => fish.id === f.fish)) return false;
    if (!opts.ignoreWeather) {
      const win = spot.window || {};
      if (win.max_wave_m != null && win.max_wave_m > f.wave) return false;
      if (win.max_wind_kn != null && win.max_wind_kn > f.wind) return false;
    }
    if (f.region) {
      const code = spot.bmkg_area ? spot.bmkg_area.code : null;
      if (f.region.startsWith("area:")) {
        if (code !== f.region.slice(5)) return false;
      } else if (f.region.startsWith("group:")) {
        // Klasifikasi sama dengan filter pulau di bawah (satu sumber kebenaran).
        const sub = spotSubregion(spot);
        if (!sub || sub.id !== f.region.slice(6)) return false;
      } else {
        return false;
      }
    }
    if (f.island) {
      const sub = spotSubregion(spot);
      if (!sub || sub.island !== f.island) return false;
    }
    return true;
  }

  // Spot yang lolos semua filter KECUALI ambang gelombang/angin: berapa yang
  // sebenarnya hanya tertahan batas cuaca (bisa muncul bila slider dinaikkan).
  function weatherBlocked(spots) {
    const f = state.filters;
    let wave = 0;
    let wind = 0;
    for (const spot of spots) {
      if (!spotMatches(spot, { ignoreWeather: true })) continue;
      const win = spot.window || {};
      if (win.max_wave_m != null && win.max_wave_m > f.wave) wave += 1;
      if (win.max_wind_kn != null && win.max_wind_kn > f.wind) wind += 1;
    }
    return { wave, wind };
  }

  function regionEntries() {
    const areaNames = new Map((state.app.bmkg_areas || []).map((a) => [a.code, a.name]));
    const island = state.filters.island;
    return (state.app.meta.subregions || [])
      .filter((sub) => !island || sub.island === island)
      .map((sub) => ({
        id: sub.id,
        name: sub.name,
        areas: (sub.bmkg_areas || [])
          .filter((code) => areaNames.has(code))
          .map((code) => [code, areaNames.get(code)]),
      }));
  }

  function renderIslandSelect(sel, current) {
    sel.innerHTML = "";
    const all = document.createElement("option");
    all.value = "";
    all.textContent = "Semua pulau";
    sel.appendChild(all);
    for (const island of state.app.meta.islands || []) {
      const opt = document.createElement("option");
      opt.value = island.id;
      opt.textContent = island.name;
      sel.appendChild(opt);
    }
    sel.value = current || "";
  }

  function renderRegionSelect(sel, current) {
    sel.innerHTML = "";
    const all = document.createElement("option");
    all.value = "";
    all.textContent = "Semua wilayah";
    sel.appendChild(all);
    for (const sub of regionEntries()) {
      const og = document.createElement("optgroup");
      og.label = sub.name;
      const groupOpt = document.createElement("option");
      groupOpt.value = `group:${sub.id}`;
      groupOpt.textContent = `Semua ${sub.name}`;
      og.appendChild(groupOpt);
      for (const [code, name] of sub.areas) {
        const opt = document.createElement("option");
        opt.value = `area:${code}`;
        opt.textContent = `${code} · ${name}`;
        og.appendChild(opt);
      }
      sel.appendChild(og);
    }
    sel.value = current || "";
  }

  function fitToFilteredSpots() {
    const pts = (state.app.spots || [])
      .concat(state.recSpots)
      .filter(spotMatches)
      .map((s) => [s.lat, s.lon]);
    if (!pts.length) return;
    state.map.fitBounds(L.latLngBounds(pts).pad(0.2), { maxZoom: 12 });
  }

  const recCache = new Map(); // kunci pilihan -> daftar spot rekomendasi
  let recAbort = null;
  let recToken = 0;
  async function loadAreaRecommendations() {
    // Spot rekomendasi dimuat untuk semua perairan BMKG yang sedang dipilih:
    // satu area, satu grup wilayah, atau seluruh area satu pulau. Semua file
    // digabung server dalam SATU request (/api/rec) lalu di-cache di memori.
    const value = state.filters.region || "";
    let codes = [];
    let key = "";
    if (value.startsWith("area:")) {
      codes = [value.slice(5)];
      key = value;
    } else if (value.startsWith("group:")) {
      const sub = (state.app.meta.subregions || []).find((s) => s.id === value.slice(6));
      codes = (sub && sub.bmkg_areas) || [];
      key = value;
    } else if (state.filters.island) {
      const subs = (state.app.meta.subregions || []).filter(
        (s) => s.island === state.filters.island
      );
      codes = subs.flatMap((s) => s.bmkg_areas || []);
      key = `island:${state.filters.island}`;
    }
    const token = ++recToken;
    if (recAbort) {
      recAbort.abort(); // batalkan unduhan pilihan sebelumnya
      recAbort = null;
    }
    if (!key || !codes.length) {
      state.recSpots = [];
      return;
    }
    if (recCache.has(key)) {
      state.recSpots = recCache.get(key);
      return;
    }
    state.recSpots = [];
    const controller = new AbortController();
    recAbort = controller;
    try {
      const resp = await fetch(`api/rec?codes=${encodeURIComponent(codes.join(","))}`, {
        signal: controller.signal,
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const items = await resp.json();
      const spots = Array.isArray(items) ? items : [];
      recCache.set(key, spots);
      if (token === recToken) state.recSpots = spots;
    } catch (err) {
      if (err.name === "AbortError" || token !== recToken) return;
      // Fallback: endpoint tidak tersedia -> muat per file.
      const results = await Promise.all(
        codes.map((code) =>
          fetchJson(`data/rec/${encodeURIComponent(code)}.json`).catch(() => [])
        )
      );
      if (token !== recToken) return;
      const seen = new Set();
      state.recSpots = results
        .flatMap((spots) => (Array.isArray(spots) ? spots : []))
        .filter((spot) => spot.id && !seen.has(spot.id) && seen.add(spot.id));
      recCache.set(key, state.recSpots);
    } finally {
      if (recAbort === controller) recAbort = null;
    }
  }

  function spotPopupHtml(spot) {
    return (
      `<b>${spot.name}</b><br>${statusBadge(spot.status)} skor <b>${spot.score}</b>` +
      `<br>Kedalaman ${fmt(spot.depth_m, "m")}` +
      `<br>🧭 Arus atas ${currentText(spot.currents && spot.currents.surface)}` +
      `<br>⬇️ Arus bawah ${currentText(spot.currents && spot.currents.bottom, true)}` +
      `<br>📍 ${coordText(spot)}` +
      `<br><a href="${gmapsUrl(spot)}" target="_blank" rel="noopener">Buka di Google Maps ↗</a>`
    );
  }

  function spotMarker(spot) {
    // Marker dipakai ulang antar-perubahan filter; dibuat ulang hanya bila
    // objek spot berubah (mis. setelah refresh data).
    const cached = state.markerCache.get(spot.id);
    if (cached && cached.spot === spot) return cached.marker;
    const marker = L.circleMarker([spot.lat, spot.lon], {
      radius: 7,
      color: "#fff",
      weight: 1.5,
      fillColor: STATUS_COLORS[spot.status] || "#6b7280",
      fillOpacity: 0.95,
    });
    marker.bindPopup(() => spotPopupHtml(spot)); // HTML dibuat saat popup dibuka
    marker.on("click", () => openDetail(spot));
    state.markerCache.set(spot.id, { spot, marker });
    return marker;
  }

  function drawSpots() {
    const group = state.groups.spots;
    group.clearLayers();
    state.markers.clear();
    state.windMarkers.forEach((m) => m.remove());
    state.windMarkers = [];
    const spots = (state.app.spots || []).concat(state.recSpots);
    for (const spot of spots) {
      if (!spotMatches(spot)) continue;
      const marker = spotMarker(spot);
      marker.addTo(group);
      state.markers.set(spot.id, marker);
      if (state.visible.wind) addWindArrow(spot);
    }
  }

  function addWindArrow(spot) {
    const series = ((state.weather || {}).spots || {})[spot.id] || {};
    const dir = (series.wind_direction || [])[0];
    if (dir == null) return;
    const rotation = Number(dir) + 180;
    const icon = L.divIcon({
      className: "",
      html: `<div class="wind-arrow" style="transform: rotate(${rotation}deg)">➤</div>`,
      iconSize: [16, 16],
      iconAnchor: [8, 8],
    });
    state.windMarkers.push(L.marker([spot.lat, spot.lon], { icon, interactive: false }).addTo(state.groups.wind));
  }

  // ---- layer dimuat malas: hanya saat benar-benar ditampilkan ----
  const LAYER_DRAWERS = {
    areas: drawAreas,
    contours: drawContours,
    reefs: drawReefs,
    ports: drawPorts,
  };

  function ensureLayer(name) {
    const drawer = LAYER_DRAWERS[name];
    if (!drawer || state.layerDrawn.has(name) || state.layerPromises[name]) return;
    const path = (state.app.layers || {})[name];
    if (!path) return;
    const gen = state.layerGeneration;
    const promise = fetchJson(path)
      .then((data) => {
        if (gen !== state.layerGeneration) return;
        state.layers[name] = data;
        drawer();
        state.layerDrawn.add(name);
      })
      .catch((err) => {
        console.warn(`layer ${name} gagal dimuat: ${err.message}`);
      })
      .finally(() => {
        if (state.layerPromises[name] === promise) state.layerPromises[name] = null;
      });
    state.layerPromises[name] = promise;
  }

  function setLayerVisibility() {
    for (const [name, group] of Object.entries(state.groups)) {
      const visible = state.visible[name];
      if (visible) ensureLayer(name);
      if (visible && !state.map.hasLayer(group)) group.addTo(state.map);
      if (!visible && state.map.hasLayer(group)) group.removeFrom(state.map);
    }
    if (state.visible.gebco && !state.gebcoLayer) {
      state.gebcoLayer = L.tileLayer.wms(state.app.meta.sources ? "https://wms.gebco.net/mapserv" : "", {
        layers: "GEBCO_LATEST_2",
        format: "image/png",
        transparent: true,
        opacity: 0.45,
        version: "1.3.0",
        attribution: "GEBCO",
      });
    }
    if (state.gebcoLayer) {
      if (state.visible.gebco && !state.map.hasLayer(state.gebcoLayer)) state.gebcoLayer.addTo(state.map);
      if (!state.visible.gebco && state.map.hasLayer(state.gebcoLayer)) state.map.removeLayer(state.gebcoLayer);
    }
    toggleSatellite("chlorophyll", state.visible.chlorophyll);
    toggleSatellite("sst", state.visible.sst);
  }

  function satelliteMeta() {
    // Artefak baru: meta.satellite. Artefak lama: satellite di level atas.
    return (state.app.meta && state.app.meta.satellite) || state.app.satellite || {};
  }

  function satelliteUrl(key) {
    const satellite = satelliteMeta();
    const sat = satellite[key] || {};
    const wmts = satellite.wmts;
    if (!sat.layer || !sat.time || !wmts) return null;
    return `${wmts}/${sat.layer}/default/${sat.time}/GoogleMapsCompatible_Level7/{z}/{y}/{x}.png`;
  }

  function toggleSatellite(key, on) {
    state.satLayers = state.satLayers || {};
    if (!on) {
      const existing = state.satLayers[key];
      if (existing && state.map.hasLayer(existing)) state.map.removeLayer(existing);
      return;
    }
    if (!state.satLayers[key]) {
      const url = satelliteUrl(key);
      if (!url) {
        showToast("Metadata satelit belum tersedia. Jalankan refresh penuh.");
        return;
      }
      state.satLayers[key] = L.tileLayer(url, {
        opacity: 0.55,
        maxNativeZoom: 7,
        maxZoom: 18,
        attribution: "NASA GIBS",
      });
      state.satLayers[key].on("tileerror", () => {
        if (state.satErrorShown) return;
        state.satErrorShown = true;
        showToast("Sebagian tile satelit gagal dimuat (jaringan) atau data kosong di area ini.");
      });
    }
    const layer = state.satLayers[key];
    if (on && !state.map.hasLayer(layer)) layer.addTo(state.map);
  }

  function startGeoWatch() {
    if (!("geolocation" in navigator)) {
      showToast("Browser ini tidak mendukung GPS.");
      return;
    }
    if (state.geo.watchId !== null) return;
    state.geo.watchId = navigator.geolocation.watchPosition(onGeoFix, onGeoError, {
      enableHighAccuracy: true,
      maximumAge: 3000,
      timeout: 20000,
    });
  }

  function onGeoFix(pos) {
    const c = pos.coords;
    const first = !state.geo.position;
    state.geo.position = { lat: c.latitude, lon: c.longitude, accuracy: c.accuracy };
    if (!state.geo.group) state.geo.group = L.layerGroup().addTo(state.map);
    if (!state.geo.marker) {
      const icon = L.divIcon({
        className: "",
        html: '<div class="me-dot"></div>',
        iconSize: [22, 22],
        iconAnchor: [11, 11],
      });
      state.geo.marker = L.marker([c.latitude, c.longitude], {
        icon,
        interactive: false,
        zIndexOffset: 1000,
      }).addTo(state.geo.group);
    } else {
      state.geo.marker.setLatLng([c.latitude, c.longitude]);
    }
    if (!state.geo.accuracy) {
      state.geo.accuracy = L.circle([c.latitude, c.longitude], {
        radius: c.accuracy || 0,
        color: "#1a73e8",
        weight: 1,
        fillColor: "#1a73e8",
        fillOpacity: 0.08,
        interactive: false,
      }).addTo(state.geo.group);
    } else {
      state.geo.accuracy.setLatLng([c.latitude, c.longitude]).setRadius(c.accuracy || 0);
    }
    $("#locate-btn").classList.add("active");
    if (state.geo.centerOnFirst) {
      state.geo.centerOnFirst = false;
      state.map.setView([c.latitude, c.longitude], Math.max(state.map.getZoom(), 13));
    }
    if (state.geo.target) updateNav();
  }

  function onGeoError(err) {
    const haveFix = !!state.geo.position;
    const msg =
      err.code === 1
        ? "Izin lokasi ditolak. Aktifkan izin lokasi situs ini di pengaturan browser."
        : err.code === 2
          ? "GPS belum tersedia. Pindah ke area terbuka lalu coba lagi."
          : "Sinyal GPS timeout. Coba lagi.";
    const shouldNotify = err.code === 1 || !haveFix;
    const now = Date.now();
    if (shouldNotify && now - (state.geo.lastErrorAt || 0) > 15000) {
      state.geo.lastErrorAt = now;
      showToast(msg, 5000);
    }
    if (shouldNotify && state.geo.target) $("#nav-note").textContent = msg;
    if (err.code === 1 && state.geo.watchId !== null) {
      navigator.geolocation.clearWatch(state.geo.watchId);
      state.geo.watchId = null;
    }
  }

  function locateMe() {
    startGeoWatch();
    if (state.geo.position) {
      const p = state.geo.position;
      state.map.setView([p.lat, p.lon], Math.max(state.map.getZoom(), 13));
      state.geo.follow = true;
      $("#nav-follow").checked = true;
    } else {
      state.geo.centerOnFirst = true;
      showToast("Mencari sinyal GPS…");
    }
  }

  function startNavigation(spot) {
    if (!spot) return;
    state.geo.target = spot;
    state.geo.follow = true;
    $("#nav-panel").classList.remove("hidden");
    $("#nav-target").textContent = spot.name;
    $("#nav-note").textContent =
      "Garis lurus ke tujuan, bukan rute aman. Perhatikan karang, arus, dan cuaca.";
    $("#nav-follow").checked = true;
    startGeoWatch();
    closeSheet();
    if (!state.geo.position) {
      state.geo.centerOnFirst = true;
      $("#nav-note").textContent = "Menunggu sinyal GPS…";
    } else {
      const p = state.geo.position;
      state.map.fitBounds(
        [
          [p.lat, p.lon],
          [spot.lat, spot.lon],
        ],
        {
          paddingTopLeft: [40, 240],
          paddingBottomRight: [40, 120],
          maxZoom: 13,
        }
      );
    }
    state.geo.skipPan = true;
    updateNav();
    state.geo.skipPan = false;
    keepAwake(true);
  }

  function stopNavigation() {
    state.geo.target = null;
    state.geo.follow = false;
    if (state.geo.line) {
      state.map.removeLayer(state.geo.line);
      state.geo.line = null;
    }
    if (state.geo.dest) {
      state.map.removeLayer(state.geo.dest);
      state.geo.dest = null;
    }
    $("#nav-panel").classList.add("hidden");
    keepAwake(false);
  }

  function updateNav() {
    const target = state.geo.target;
    if (!target) return;
    const p = state.geo.position;
    if (!p) {
      $("#nav-distance").textContent = "–";
      $("#nav-distance-sub").textContent = "Jarak";
      $("#nav-bearing").textContent = "–";
      $("#nav-eta").textContent = "–";
      return;
    }
    const km = haversineKm(p, target);
    const brg = bearingDeg(p, target);
    const speed = Math.max(1, Number($("#nav-speed").value) || 10);
    const etaMin = (km / 1.852 / speed) * 60;
    $("#nav-distance").textContent = fmtDistance(km);
    $("#nav-distance-sub").textContent = `Jarak · ${(km / 1.852).toFixed(1)} nmi`;
    $("#nav-bearing").textContent = `${Math.round(brg) % 360}° ${compassLabel(brg)}`;
    $("#nav-eta").textContent = fmtEta(etaMin);
    $("#nav-note").textContent =
      "Garis lurus ke tujuan, bukan rute aman. Perhatikan karang, arus, dan cuaca.";
    const latlngs = [
      [p.lat, p.lon],
      [target.lat, target.lon],
    ];
    if (!state.geo.line) {
      state.geo.line = L.polyline(latlngs, {
        color: "#1a73e8",
        weight: 3,
        opacity: 0.9,
        dashArray: "8 6",
      }).addTo(state.map);
    } else {
      state.geo.line.setLatLngs(latlngs);
    }
    if (!state.geo.dest) {
      state.geo.dest = L.marker([target.lat, target.lon], {
        icon: L.divIcon({
          className: "",
          html: '<div class="dest-flag">🚩</div>',
          iconSize: [24, 24],
          iconAnchor: [6, 22],
        }),
        interactive: false,
        zIndexOffset: 900,
      }).addTo(state.map);
    } else {
      state.geo.dest.setLatLng([target.lat, target.lon]);
    }
    if (state.geo.follow && !state.geo.skipPan) {
      state.map.panTo([p.lat, p.lon], { animate: true, duration: 0.4 });
    }
  }

  async function keepAwake(on) {
    try {
      if (on && "wakeLock" in navigator && !state.geo.wakeLock) {
        state.geo.wakeLock = await navigator.wakeLock.request("screen");
        state.geo.wakeLock.addEventListener("release", () => {
          state.geo.wakeLock = null;
        });
      } else if (!on && state.geo.wakeLock) {
        await state.geo.wakeLock.release();
        state.geo.wakeLock = null;
      }
    } catch (_) {
      /* wake lock opsional */
    }
  }

  function selectedFishText(spot) {
    if (!state.filters.fish) return "";
    const fish = (spot.likely_fish || []).find((item) => item.id === state.filters.fish);
    return fish ? ` · ${fish.name} ${fish.likelihood}%` : "";
  }

  function filterSummary(visible, total, blocked) {
    const f = state.filters;
    const bits = [];
    if (f.island) bits.push("pulau");
    if (f.region) bits.push("wilayah");
    if (f.fish) bits.push("ikan");
    if (f.wave < 3) bits.push(`gelombang ≤ ${f.wave.toFixed(1)} m`);
    if (f.wind < 40) bits.push(`angin ≤ ${f.wind} kn`);
    if (f.score > 0) bits.push(`skor ≥ ${f.score}`);
    if (f.statuses.size < Object.keys(STATUS_COLORS).length) bits.push("status");
    const extra = [];
    if (blocked && blocked.wave) extra.push(`${blocked.wave} tertahan batas gelombang`);
    if (blocked && blocked.wind) extra.push(`${blocked.wind} tertahan batas angin`);
    if (!bits.length && !extra.length) return "";
    const detail = bits.length ? `filter: ${bits.join(", ")}` : "";
    const tail = [detail, ...extra].filter(Boolean).join(" · ");
    return `<div class="filter-summary"><span>${visible} dari ${total} spot tampil · ${tail}</span><button type="button" id="reset-filters">Tampilkan semua</button></div>`;
  }

  function resetFilters() {
    state.filters.island = "";
    state.filters.region = "";
    recToken += 1;
    state.recSpots = [];
    state.filters.fish = "";
    state.filters.statuses = new Set(Object.keys(STATUS_COLORS));
    state.filters.wave = 3;
    state.filters.wind = 40;
    state.filters.score = 0;
    $("#f-island").value = "";
    renderRegionSelect($("#f-region"), "");
    $("#f-fish").value = "";
    $("#f-wave").value = 3;
    $("#f-wind").value = 40;
    $("#f-score").value = 0;
    $("#f-wave-val").textContent = "3.0 m";
    $("#f-wind-val").textContent = "40 kn";
    $("#f-score-val").textContent = "0";
    $$("#f-status .chip").forEach((chip) => chip.classList.add("on"));
    drawSpots();
    renderSpotList();
  }

  function bindFilterSummary() {
    const btn = $("#reset-filters");
    if (btn) btn.addEventListener("click", resetFilters);
  }

  const LIST_PAGE = 40;

  function spotCardHtml(spot) {
    return `
      <button class="spot-card" data-spot="${spot.id}">
        <div>
          <h3>${spot.name}</h3>
          <p>${statusBadge(spot.status)} ${spot.bmkg_area ? spot.bmkg_area.name : "–"}</p>
          <p>Gel ${fmt((spot.window || {}).max_wave_m, "m", 2)} · Angin ${fmt((spot.window || {}).max_wind_kn, "kn", 0)} · ${fmt(spot.depth_m, "m", 0)}${currentShort(spot)}${selectedFishText(spot)}</p>
        </div>
        <div class="score" style="color:${STATUS_COLORS[spot.status] || "#6b7280"}">${spot.score}</div>
      </button>`;
  }

  function bindSpotCards() {
    const list = $("#spot-list");
    list.querySelectorAll("[data-spot]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const spot = (state.app.spots || [])
          .concat(state.recSpots)
          .find((s) => s.id === btn.dataset.spot);
        if (spot) openDetail(spot);
      });
    });
  }

  function renderSpotList(keepLimit = false) {
    if (!keepLimit) state.listLimit = LIST_PAGE;
    const list = $("#spot-list");
    const all = (state.app.spots || []).concat(state.recSpots);
    const spots = all.filter(spotMatches);
    const summary = filterSummary(spots.length, all.length, weatherBlocked(all));
    if (!spots.length) {
      list.innerHTML =
        summary +
        `<p style="font-size:13px;color:#64748b">Tidak ada spot yang cocok dengan filter.</p>`;
      bindFilterSummary();
      return;
    }
    // Daftar dirender bertahap: ribuan kartu DOM sekaligus membuat HP tersendat.
    const shown = spots.slice(0, state.listLimit);
    const more = spots.length - shown.length;
    list.innerHTML =
      summary +
      shown.map(spotCardHtml).join("") +
      (more > 0
        ? `<button type="button" id="more-spots" class="more-spots">Muat ${Math.min(
            LIST_PAGE,
            more
          )} lagi · ${more} spot tersisa</button>`
        : "");
    bindFilterSummary();
    const moreBtn = $("#more-spots");
    if (moreBtn) {
      moreBtn.addEventListener("click", () => {
        state.listLimit += LIST_PAGE;
        renderSpotList(true);
      });
    }
    bindSpotCards();
  }

  function escapeHtml(value) {
    return String(value ?? "").replace(
      /[&<>"']/g,
      (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]
    );
  }

  const FISH_BADGES = {
    common: "Umum",
    seasonal: "Musiman",
    rare: "Langka",
  };

  function renderLikelyFish(spot) {
    const box = $("#detail-fish");
    const items = Array.isArray(spot.likely_fish) ? spot.likely_fish.slice(0, 5) : [];
    if (!items.length) {
      box.innerHTML = "";
      return;
    }
    box.innerHTML = `
      <h3 class="fish-title">🐟 Kemungkinan ikan di spot</h3>
      <div class="fish-list">
        ${items
          .map(
            (f) => `
          <div class="fish-item">
            <div class="fish-head">
              <span class="fish-name">${escapeHtml(f.name)}
                <small class="fish-badge ${escapeHtml(f.badge)}">${FISH_BADGES[f.badge] || escapeHtml(f.badge)}</small>
              </span>
              <span class="fish-pct">${Math.round(Number(f.likelihood) || 0)}%</span>
            </div>
            <div class="fish-latin">${escapeHtml(f.latin)}${f.habitat ? ` · ${escapeHtml(f.habitat)}` : ""}</div>
            <div class="fish-bar"><i style="width:${Math.max(4, Math.min(100, Number(f.likelihood) || 0))}%"></i></div>
            <div class="fish-tags">
              <span>📏 ${escapeHtml(f.depth)}</span>
              <span>📅 ${escapeHtml(f.season)}</span>
              ${f.technique ? `<span>🪝 ${escapeHtml(f.technique)}</span>` : ""}
            </div>
          </div>`
          )
          .join("")}
      </div>
      <p class="fish-note">Perkiraan dari bobot habitat (kedalaman, relief, karang, klorofil, SST) dan data riset spesies. Bukan jaminan tangkapan.</p>`;
  }

  function openDetail(spot, opts = {}) {
    state.activeSpot = spot;
    $("#spot-list").style.display = "none";
    $("#detail").classList.remove("hidden");
    $("#detail-title").textContent = spot.name;
    $("#detail-badges").innerHTML = `${statusBadge(spot.status)} <b>skor ${spot.score}</b> · ${spot.source}`;
    $("#detail-coord-text").textContent = coordText(spot);
    $("#detail-maps").href = gmapsUrl(spot);
    const rows = [
      ["Kedalaman", fmt(spot.depth_m, "m")],
      ["Kenaikan relatif", fmt(spot.relative_rise_m, "m")],
      ["Kemiringan", fmt(spot.slope_m, "m")],
      ["Area BMKG", spot.bmkg_area ? `${spot.bmkg_area.name} (${spot.bmkg_area.code})` : "–"],
      ["Wilayah BMKG", spot.region_name || "–"],
      ["Pelabuhan terdekat", spot.port ? `${spot.port.name} (${spot.port.distance_km} km)` : "–"],
      ["Gelombang maks 72j", fmt((spot.window || {}).max_wave_m, "m", 2)],
      ["Angin maks 72j", fmt((spot.window || {}).max_wind_kn, "kn", 0)],
      ["Gust maks 72j", fmt((spot.window || {}).max_gust_kn, "kn", 0)],
      ["Gel. BMKG area", fmt((spot.window_bmkg || {}).max_wave_m, "m", 2)],
      ["Gel. Open-Meteo", fmt((spot.window_openmeteo || {}).max_wave_m, "m", 2)],
      ...(spot.window_openmeteo_source && spot.window_openmeteo_source.type === "neighbor"
        ? [
            [
              "Sumber Open-Meteo",
              `spot terdekat ${escapeHtml(spot.window_openmeteo_source.from_area || spot.window_openmeteo_source.from_id || "-")} · ${fmt(spot.window_openmeteo_source.distance_km, "km", 1)}`,
            ],
          ]
        : []),
      ["Arus atas (0 m)", currentText(spot.currents && spot.currents.surface)],
      ["Arus bawah", currentText(spot.currents && spot.currents.bottom, true)],
      ["Skor keamanan", fmt(spot.safety_score)],
      ["Skor habitat", fmt(spot.habitat_score)],
      ["Skor akses", fmt(spot.access_score)],
      ["Klorofil satelit", fmt(spot.chlorophyll_mg_m3, "mg/m³", 2)],
      ["SST rata-rata 24j", fmt(spot.sst_c, "°C", 1)],
    ];
    $("#detail-list").innerHTML = rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("");
    renderLikelyFish(spot);
    $("#detail-note").textContent =
      "Spot otomatis adalah kandidat morfologi/OSM, bukan jaminan lokasi ikan. Prakiraan indikatif, bukan untuk navigasi.";
    renderChart(spot);
    if (!opts.keepTab) switchTab("spots");
    openSheet();
  }

  let chartPromise = null;
  function ensureChart() {
    // Chart.js (~200 KB) baru dimuat saat detail spot pertama kali dibuka.
    if (window.Chart) return Promise.resolve();
    if (!chartPromise) {
      chartPromise = new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = "vendor/chart.umd.min.js";
        script.onload = () => resolve();
        script.onerror = () => {
          chartPromise = null;
          reject(new Error("Chart.js gagal dimuat"));
        };
        document.head.appendChild(script);
      });
    }
    return chartPromise;
  }

  function renderChart(spot) {
    if (state.weather && window.Chart) {
      drawChart(spot);
      return;
    }
    Promise.all([state.weather ? null : ensureWeather(), ensureChart()])
      .then(() => {
        if (state.activeSpot && state.activeSpot.id === spot.id) drawChart(spot);
      })
      .catch(() => {});
  }

  function drawChart(spot) {
    const wrap = $(".chart-wrap");
    const series = (state.weather.spots || {})[spot.id];
    if (!series) {
      // Spot rekomendasi area BMKG tidak punya seri Open-Meteo per titik.
      if (state.chart) {
        state.chart.destroy();
        state.chart = null;
      }
      if (wrap) wrap.style.display = "none";
      renderWeatherInfo(spot, {});
      $("#detail-note").textContent =
        "Spot rekomendasi area BMKG: grafik seri 72 jam tidak tersedia; info memakai ringkasan Open-Meteo, arus HYCOM, dan prakiraan BMKG area.";
      return;
    }
    if (wrap) wrap.style.display = "";
    const labels = (series.time || []).map((t) => (t || "").slice(11, 16));
    const ctx = $("#detail-chart");
    if (state.chart) state.chart.destroy();
    const limits = state.app.meta.thresholds || {};
    state.chart = new Chart(ctx, {
      type: "line",
      data: {
        labels,
        datasets: [
          {
            label: "Gelombang (m)",
            data: series.wave_height || [],
            borderColor: "#0ea5e9",
            backgroundColor: "rgba(14,165,233,.12)",
            fill: true,
            tension: 0.3,
            pointRadius: 0,
            yAxisID: "y",
          },
          {
            label: "Angin (kn)",
            data: series.wind_speed || [],
            borderColor: "#f59e0b",
            pointRadius: 0,
            tension: 0.3,
            yAxisID: "y1",
          },
          {
            label: "Gust (kn)",
            data: series.wind_gust || [],
            borderColor: "#ef4444",
            borderDash: [4, 3],
            pointRadius: 0,
            yAxisID: "y1",
          },
          {
            label: "Arus atas (kn)",
            data: (series.ocean_current_velocity || []).map(kmhToKn),
            borderColor: "#06b6d4",
            borderDash: [5, 3],
            pointRadius: 0,
            tension: 0.3,
            yAxisID: "y1",
          },
          {
            label: `Batas gelombang ${limits.wave_max_m ?? 1.25} m`,
            data: labels.map(() => limits.wave_max_m ?? 1.25),
            borderColor: "#94a3b8",
            borderDash: [2, 4],
            pointRadius: 0,
            yAxisID: "y",
          },
          {
            label: `Batas angin ${limits.wind_max_kn ?? 15} kn`,
            data: labels.map(() => limits.wind_max_kn ?? 15),
            borderColor: "#cbd5e1",
            borderDash: [2, 4],
            pointRadius: 0,
            yAxisID: "y1",
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { labels: { boxWidth: 10, font: { size: 9 } } },
          tooltip: { titleFont: { size: 10 }, bodyFont: { size: 10 } },
        },
        scales: {
          x: { ticks: { autoSkip: true, maxTicksLimit: 6, font: { size: 9 } } },
          y: {
            position: "left",
            suggestedMin: 0,
            suggestedMax: 2.5,
            title: { display: true, text: "m", font: { size: 9 } },
            ticks: { font: { size: 9 } },
          },
          y1: {
            position: "right",
            suggestedMin: 0,
            suggestedMax: 40,
            grid: { drawOnChartArea: false },
            title: { display: true, text: "kn", font: { size: 9 } },
            ticks: { font: { size: 9 } },
          },
        },
      },
    });
    renderWeatherInfo(spot, series);
  }

  function renderWeatherInfo(spot, series) {
    const box = $("#detail-weather");
    const cards = [];
    const area = (state.app.bmkg_areas || []).find(
      (a) => spot.bmkg_area && a.code === spot.bmkg_area.code
    );
    const entry = area ? nearestBmkgEntry(area) : null;
    if (entry) {
      const rows = [
        `${escapeHtml(entry.weather || "–")} · ${fmt(entry.temp_c, "°C", 0)} · RH ${fmt(entry.rh_pct, "%", 0)}`,
        `💨 Angin ${fmt(entry.wind_speed_kn, "kn", 0)}${entry.wind_from ? " dari " + escapeHtml(entry.wind_from) : ""}${entry.wind_gust_kn != null ? " · gust " + fmt(entry.wind_gust_kn, "kn", 0) : ""}`,
        `🌊 Gelombang ${fmt(entry.wave_height_m, "m", 1)}${entry.wave_cat ? " (" + escapeHtml(entry.wave_cat) + ")" : ""}`,
      ];
      if (entry.current_speed_kn != null) {
        rows.push(
          `🧭 Arus ${fmt(entry.current_speed_kn, "kn", 1)}${entry.current_to ? " ke " + escapeHtml(entry.current_to) : ""}`
        );
      }
      const extra = [];
      if (entry.visibility_km != null) extra.push(`👁 ${fmt(entry.visibility_km, "km", 0)}`);
      if (entry.tides_m != null) extra.push(`🌗 Pasut ${fmt(entry.tides_m, "m", 1)}`);
      if (extra.length) rows.push(extra.join(" · "));
      cards.push(
        `<div class="wx-card"><div class="wx-head">🌦️ BMKG · ${escapeHtml(area.name || area.code)} <small>${fmtWib(entry.time)}</small></div>${rows
          .map((row) => `<p>${row}</p>`)
          .join("")}</div>`
      );
    }
    if (series && series.time && series.time.length) {
      const i = nearestTimeIndex(series.time);
      const surfaceKn = series.ocean_current_velocity
        ? kmhToKn(series.ocean_current_velocity[i])
        : null;
      const dir = series.ocean_current_direction ? series.ocean_current_direction[i] : null;
      cards.push(
        `<div class="wx-card"><div class="wx-head">🌐 Open-Meteo <small>${fmtWib(series.time[i])}</small></div>
        <p>Gelombang ${fmt(series.wave_height && series.wave_height[i], "m", 1)} · Angin ${fmt(series.wind_speed && series.wind_speed[i], "kn", 0)} · SST ${fmt(series.sea_surface_temperature && series.sea_surface_temperature[i], "°C", 1)}</p>
        <p>🧭 Arus atas ${fmt(surfaceKn, "kn", 1)}${dir != null ? " ke " + compassLabel(dir) + " (" + Math.round(dir) + "°)" : ""}</p></div>`
      );
    }
    box.innerHTML = cards.length
      ? `<h3 class="fish-title">Info cuaca</h3>${cards.join("")}`
      : "";
  }

  function closeDetail() {
    $("#detail").classList.add("hidden");
    $("#spot-list").style.display = "";
    if (state.chart) {
      state.chart.destroy();
      state.chart = null;
    }
  }

  function openSheet() {
    $("#sheet").classList.add("open");
  }

  function closeSheet() {
    $("#sheet").classList.remove("open");
  }

  function switchTab(name) {
    $$(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
    $$(".tab").forEach((t) => t.classList.toggle("active", t.id === `tab-${name}`));
  }

  function renderInfo() {
    const meta = state.app.meta;
    const sources = meta.sources || {};
    const lines = [
      `<p><b>${meta.region}</b></p>`,
      `<p>Data lengkap: ${meta.full_updated_at || "–"}<br>Cuaca: ${meta.weather_updated_at || "–"}</p>`,
      "<h3>Sumber data</h3>",
      ...Object.entries(sources).map(
        ([name, info]) =>
          `<p>${name}: <b>${info.status || "–"}</b>${info.note ? " – " + info.note : ""}</p>`
      ),
      "<h3>Keterbatasan</h3>",
      `<p>${meta.disclaimer}</p>`,
      `<p class="warn">${(meta.missing_fields || []).length ? "Data belum tersedia: " + meta.missing_fields.join(", ") : "Semua sumber utama tersedia."}</p>`,
      ...((meta.garmin_files || []).length
        ? ["<h3>Garmin</h3>", `<p>File GPX: ${meta.garmin_files.join(", ")}</p>`]
        : []),
      "<h3>Satelit</h3>",
      `<p>Klorofil: ${satelliteMeta().chlorophyll?.time || "–"}<br>SST: ${satelliteMeta().sst?.time || "–"}<br><small>NASA GIBS, overlay visual.</small></p>`,
      "<h3>Panduan layer</h3>",
      "<p><b>Relief GEBCO</b> – bentuk dasar laut. Dipakai mencari drop-off, punggungan, dan kenaikan dasar; kedalaman &amp; kemiringan dari sini menjadi skor habitat.</p>",
      "<p><b>Kontur kedalaman</b> – garis kedalaman dari GEBCO. Garis rapat = dasar laut curam; spot morfologi biasanya di dekat perubahan kedalaman.</p>",
      "<p><b>Satelit klorofil</b> – sebaran klorofil-a (plankton). Area subur umumnya jadi tempat berkumpulnya ikan kecil dan pemangsanya. Nilai titiknya ikut menaikkan skor habitat.</p>",
      "<p><b>Satelit SST</b> – suhu permukaan laut. Membantu melihat batas massa air dan area hangat/dingin yang disukai ikan. SST di sekitar interval optimal ikut menaikkan skor habitat.</p>",
      "<p><small>Layer GEBCO hanya overlay visual; klorofil &amp; SST juga dipakai di skor habitat. Untuk keputusan memancing tetap pakai tab Spot.</small></p>",
      "<h3>Arus &amp; info cuaca</h3>",
      "<p><b>Arus atas</b> (permukaan 0 m) dan <b>arus bawah</b> (kedalaman dasar spot) berasal dari model HYCOM ESPC-D-V02 global 1/12° US Navy via tds.hycom.org. Nilai ditampilkan dalam knot (kn) dengan arah ke mana arus menuju; kurva arus permukaan per jam (Open-Meteo) tampil di grafik tiap spot.</p>",
      "<p><b>Info cuaca per spot</b> menggabungkan prakiraan BMKG untuk area perairan spot (cuaca, angin, gelombang, arus) dengan kondisi Open-Meteo saat ini. Layer area perairan BMKG bisa dinyalakan lagi lewat tab Layer.</p>",
      "<h3>Kemungkinan ikan</h3>",
      "<p>Di tiap detail spot ada perkiraan spesies yang mungkin ada. Nilainya menggabungkan bobot habitat yang dipakai penilaian spot (kedalaman, kenaikan dasar, karang, klorofil, SST) dengan tabel riset spesies (BMKG · KKP · LIPI · PUSHIDROSAL), lalu disesuaikan dengan musim berjalan.</p>",
      "<p><small>Angka % adalah kecenderungan, bukan jaminan tangkapan. Patuhi aturan KKP, terutama untuk jenis yang dilindungi.</small></p>",
      "<h3>Navigasi &amp; GPS</h3>",
      "<p>Tekan tombol 📍 untuk menampilkan posisi HP (titik biru + lingkaran akurasi). Tombol <b>Arahkan</b> di detail spot menggambar garis lurus, jarak, arah kompas, dan ETA berdasarkan kecepatan kapal (default 10 knot).</p>",
      "<p><b>Garis lurus bukan rute aman</b> — tidak menghindari karang, area dangkal, atau arus. Gunakan bersama kontur GEBCO, reef OSM, dan prakiraan cuaca.</p>",
      "<h3>Ambang default</h3>",
      `<p>Gelombang ≤ ${meta.thresholds.wave_max_m} m · Angin ≤ ${meta.thresholds.wind_max_kn} kn · Gust ≤ ${meta.thresholds.gust_max_kn} kn</p>`,
    ];
    $("#info-content").innerHTML = lines.join("");
  }

  function bindUi() {
    $("#sheet-toggle").addEventListener("click", openSheet);
    $(".sheet-handle").addEventListener("click", closeSheet);
    $$(".tabs button").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
    $("#detail-back").addEventListener("click", closeDetail);
    $("#locate-btn").addEventListener("click", locateMe);
    $("#detail-nav").addEventListener("click", () => startNavigation(state.activeSpot));
    $("#nav-stop").addEventListener("click", stopNavigation);
    $("#nav-speed").addEventListener("input", updateNav);
    $("#nav-follow").addEventListener("change", (e) => {
      state.geo.follow = e.target.checked;
      if (e.target.checked && state.geo.position) {
        state.map.panTo([state.geo.position.lat, state.geo.position.lon], { animate: true });
      }
    });
    state.map.on("dragstart", () => {
      if (!state.geo.target) return;
      state.geo.follow = false;
      $("#nav-follow").checked = false;
    });
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && state.geo.target) keepAwake(true);
    });

    const island = $("#f-island");
    renderIslandSelect(island, state.filters.island);
    island.addEventListener("change", async (e) => {
      state.filters.island = e.target.value;
      state.filters.region = "";
      renderRegionSelect($("#f-region"), "");
      await loadAreaRecommendations();
      syncSelect($("#f-fish"), fishEntries(), state.filters.fish);
      drawSpots();
      renderSpotList();
      fitToFilteredSpots();
    });

    const region = $("#f-region");
    renderRegionSelect(region, state.filters.region);
    region.addEventListener("change", async (e) => {
      state.filters.region = e.target.value;
      await loadAreaRecommendations();
      syncSelect($("#f-fish"), fishEntries(), state.filters.fish);
      drawSpots();
      renderSpotList();
      fitToFilteredSpots();
    });

    const fishSelect = $("#f-fish");
    const fishNames = new Map();
    for (const spot of state.app.spots || []) {
      for (const fish of spot.likely_fish || []) {
        if (fish.id && !fishNames.has(fish.id)) fishNames.set(fish.id, fish.name);
      }
    }
    [...fishNames.entries()]
      .sort((a, b) => a[1].localeCompare(b[1], "id"))
      .forEach(([id, name]) => {
        const opt = document.createElement("option");
        opt.value = id;
        opt.textContent = name;
        fishSelect.appendChild(opt);
      });
    fishSelect.addEventListener("change", (e) => {
      state.filters.fish = e.target.value;
      drawSpots();
      renderSpotList();
    });

    $$("#f-status .chip").forEach((chip) =>
      chip.addEventListener("click", () => {
        const status = chip.dataset.status;
        if (state.filters.statuses.has(status)) state.filters.statuses.delete(status);
        else state.filters.statuses.add(status);
        chip.classList.toggle("on");
        drawSpots();
        renderSpotList();
      })
    );

    const bindRange = (id, key, label, unit, digits = 1) => {
      const input = $(id);
      input.addEventListener("input", () => {
        state.filters[key] = Number(input.value);
        $(label).textContent = `${Number(input.value).toFixed(digits)} ${unit}`.trim();
        drawSpots();
        renderSpotList();
      });
      input.dispatchEvent(new Event("input"));
    };
    bindRange("#f-wave", "wave", "#f-wave-val", "m");
    bindRange("#f-wind", "wind", "#f-wind-val", "kn", 0);
    bindRange("#f-score", "score", "#f-score-val", "", 0);

    $$("#tab-layers input[data-layer]").forEach((input) =>
      input.addEventListener("change", async () => {
        const name = input.dataset.layer;
        state.visible[name] = input.checked;
        if (name === "wind") {
          if (input.checked) {
            try {
              await ensureWeather();
            } catch {
              showToast("Data cuaca belum bisa dimuat.");
            }
          }
          drawSpots();
        }
        setLayerVisibility();
      })
    );
  }

  async function boot() {
    initMap();
    try {
      state.app = await fetchJson("data/app_data.json");
    } catch (err) {
      $("#data-age").textContent = "data belum siap";
      $("#data-age").className = "pill bad";
      $("#spot-list").innerHTML = `<p style="font-size:13px">${err.message}. Jalankan pipeline refresh terlebih dahulu.</p>`;
      return;
    }
    bindUi();
    drawSpots();
    renderSpotList();
    renderInfo();
    setLayerVisibility(); // memuat layer yang terlihat saja (area BMKG default mati)
    updateAgePill();
    lastMeta = metaSignature(state.app.meta || {});
    setInterval(updateAgePill, 60000);
    setInterval(pollMeta, POLL_MS);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") pollMeta();
    });
    window.addEventListener("online", pollMeta);
    window.__app = state; // used by QC
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
