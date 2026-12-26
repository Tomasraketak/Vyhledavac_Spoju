"""Integrace Mapy.cz / Mapy.com REST API – geokódování adres, našeptávač a plánování pěších / cyklo tras.

Používá oficiální Mapy.com REST API (``https://api.mapy.com/v1/``):

* ``GET /v1/suggest`` – našeptávání adres, ulic, obcí a míst zájmu (POI);
* ``GET /v1/geocode`` – převod textové adresy (např. „Domanín 87“, „Telč náměstí“)
  na přesné souřadnice ``(lat, lon)``;
* ``GET /v1/routing/matrix-m`` – maticové plánování (1 dotaz spočítá vzdálenost
  i čas pěšky / na kole z adresy ke všem okolním zastávkám a uzlům najednou);
* ``GET /v1/routing/route`` – přesná trasa pěšky (``foot_fast``) nebo na kole
  (``bike_road`` / ``bike_mountain``).

API klíč (zdarma na ``developer.mapy.com``) lze nastavit:

1. proměnnou prostředí ``MAPY_CZ_API_KEY`` (nebo ``MAPY_API_KEY``),
2. v lokálním konfiguračním souboru ``~/.cache/vyhledavac/config.json``
   (lze uložit přímo z webového rozhraní),
3. parametrem ``--mapy-key`` v CLI nebo ``mapy_api_key`` v ``SearchQuery``.

Když klíč není nastavený (nebo API selže), modul se plynule přepne na zálohu
(geokódování přes OpenStreetMap Nominatim / Transitous + odhad délky a doby
cesty podle vzdušné vzdálenosti s koeficientem objížďky) a ke každému úseku
přesto přidá funkční odkaz na trasu v Mapy.com (``mapy.com/fnc/v1/route`` je
zdarma bez klíče).
"""

from __future__ import annotations

import json
import logging
import math
import os
import stat
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import httpx

from . import geo, transitous
from .cache import Cache, get_cache
from .normalize import normalize

log = logging.getLogger(__name__)

API_BASE = "https://api.mapy.com/v1"
MAPY_WEB_ROUTE = "https://mapy.com/fnc/v1/route"
NOMINATIM_SEARCH = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "vyhledavac-spoju (+https://github.com/Tomasraketak/Vyhledavac_Spoju)"

CONFIG_PATH = Path(os.environ.get("VYHLEDAVAC_CONFIG", "~/.cache/vyhledavac/config.json")).expanduser()
_CONFIG_LOCK = threading.RLock()

GEOCODE_TTL = 30 * 24 * 3600
SUGGEST_TTL = 3600
ROUTE_TTL = 7 * 24 * 3600

#: Převod našeho režimu přístupu na ``routeType`` v Mapy.com REST API i URL.
ROUTE_TYPES: dict[str, str] = {
    "walk": "foot_fast",
    "foot": "foot_fast",
    "foot_fast": "foot_fast",
    "foot_hiking": "foot_hiking",
    "bike": "bike_road",
    "bike_road": "bike_road",
    "bike_mountain": "bike_mountain",
    "car": "car_fast",
    "car_fast": "car_fast",
    "bus": "car_fast",
}

#: Odhad (záloha bez API klíče): (koeficient objížďky, rychlost m/s).
_FALLBACK_SPEED: dict[str, tuple[float, float]] = {
    "walk": (1.28, 1.25),   # ~4.5 km/h po cestách
    "bike": (1.22, 4.44),   # ~16 km/h na kole
}


# ---------------------------------------------------------------------------
#  Správa API klíče
# ---------------------------------------------------------------------------
def _config_path() -> Path:
    env = os.environ.get("VYHLEDAVAC_CONFIG")
    return Path(env).expanduser() if env else CONFIG_PATH


def _read_config() -> dict[str, Any]:
    path = _config_path()
    with _CONFIG_LOCK:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}


def _write_config(data: dict[str, Any]) -> None:
    path = _config_path()
    with _CONFIG_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        if os.name != "nt":
            try:
                os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
            except OSError:
                pass


def get_api_key(override: str | None = None) -> str | None:
    """Vrátí platný API klíč Mapy.cz (argument → prostředí → lokální konfigurace)."""
    if override and override.strip():
        return override.strip()
    for var in ("MAPY_CZ_API_KEY", "MAPY_API_KEY"):
        val = (os.environ.get(var) or "").strip()
        if val:
            return val
    saved = str(_read_config().get("mapy_api_key") or "").strip()
    return saved or None


def save_api_key(key: str | None) -> None:
    """Uloží (nebo při prázdné hodnotě smaže) Mapy.cz API klíč v lokální konfiguraci."""
    cfg = _read_config()
    clean = (key or "").strip()
    if clean:
        cfg["mapy_api_key"] = clean
    else:
        cfg.pop("mapy_api_key", None)
    _write_config(cfg)


def key_status() -> dict[str, Any]:
    """Bezpečný stav klíče pro UI (nikdy nevrací celý klíč)."""
    for var in ("MAPY_CZ_API_KEY", "MAPY_API_KEY"):
        val = (os.environ.get(var) or "").strip()
        if val:
            return {"configured": True, "source": "env", "masked": _mask_key(val)}
    saved = str(_read_config().get("mapy_api_key") or "").strip()
    if saved:
        return {"configured": True, "source": "file", "masked": _mask_key(saved)}
    return {"configured": False, "source": None, "masked": None}


def _mask_key(key: str) -> str:
    if len(key) <= 8:
        return "••••"
    return f"{key[:4]}…{key[-4:]}"


# ---------------------------------------------------------------------------
#  Datové modely
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class GeoPoint:
    """Geokódovaná adresa nebo místo zájmu."""

    name: str
    lat: float
    lon: float
    label: str = ""
    location: str = ""
    country_code: str = ""
    municipality: str = ""
    zip_code: str = ""
    entity_type: str = ""
    source: str = "mapy"

    @property
    def display_name(self) -> str:
        """Stručný název adresy pro itinerář („Domanín 87, Domanín“)."""
        if self.location and self.name and normalize(self.name) not in normalize(self.location):
            head = self.location.split(",")[0].strip()
            if head and normalize(head) not in normalize(self.name):
                return f"{self.name}, {head}"
        return self.name or self.location

    def to_suggest_dict(self) -> dict[str, Any]:
        """Formát pro našeptávač ``/api/stations`` (``kind: "a"`` = adresa / místo)."""
        return {
            "name": self.display_name,
            "kind": "a",
            "label": self.label or "adresa",
            "location": self.location or None,
            "obec": self.municipality or None,
            "zip": self.zip_code or None,
            "country": None if self.country_code in ("", "CZ") else self.country_code,
            "code": self.country_code or None,
            "lat": round(self.lat, 6),
            "lon": round(self.lon, 6),
            "source": self.source,
        }

    def to_cache(self) -> dict[str, Any]:
        return {
            "name": self.name, "lat": self.lat, "lon": self.lon, "label": self.label,
            "location": self.location, "country_code": self.country_code,
            "municipality": self.municipality, "zip_code": self.zip_code,
            "entity_type": self.entity_type, "source": self.source,
        }

    @classmethod
    def from_cache(cls, data: dict[str, Any]) -> "GeoPoint":
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})


@dataclass(frozen=True, slots=True)
class RouteInfo:
    """Výsledek plánování pěší nebo cyklistické trasy."""

    distance_m: int
    duration_s: int
    route_type: str
    map_link: str
    estimated: bool = False

    @property
    def duration_minutes(self) -> int:
        return max(1, math.ceil(self.duration_s / 60))

    @property
    def km_label(self) -> str:
        if self.distance_m < 1000:
            return f"{round(self.distance_m / 10) * 10} m"
        return f"{self.distance_m / 1000:.1f}".replace(".", ",") + " km"


# ---------------------------------------------------------------------------
#  Pomůcky
# ---------------------------------------------------------------------------
def route_type_for(access_mode: str) -> str:
    return ROUTE_TYPES.get((access_mode or "").lower(), "foot_fast")


def route_url(
    start_lat: float,
    start_lon: float,
    end_lat: float,
    end_lon: float,
    access_mode: str = "walk",
) -> str:
    """Veřejný odkaz na trasu v Mapy.com (nevyžaduje API klíč)."""
    rt = route_type_for(access_mode)
    return (
        f"{MAPY_WEB_ROUTE}?start={start_lon:.6f},{start_lat:.6f}"
        f"&end={end_lon:.6f},{end_lat:.6f}&routeType={rt}"
    )


def estimate_route(
    start: tuple[float, float],
    end: tuple[float, float],
    access_mode: str = "walk",
) -> RouteInfo:
    """Rychlý odhad pěší / cyklistické trasy bez Mapy.cz API klíče."""
    mode = "bike" if (access_mode or "").startswith("bike") else "walk"
    factor, speed = _FALLBACK_SPEED[mode]
    air_m = geo.km(start, end) * 1000.0
    dist_m = max(50, int(round(air_m * factor)))
    dur_s = max(60, int(round(dist_m / speed)))
    return RouteInfo(
        distance_m=dist_m,
        duration_s=dur_s,
        route_type=route_type_for(access_mode),
        map_link=route_url(start[0], start[1], end[0], end[1], access_mode),
        estimated=True,
    )


def _parse_mapy_item(item: dict[str, Any]) -> GeoPoint | None:
    pos = item.get("position") or {}
    lat, lon = pos.get("lat"), pos.get("lon")
    if lat is None or lon is None:
        return None
    municipality = ""
    country_code = ""
    for reg in item.get("regionalStructure") or []:
        rtype = str(reg.get("type") or "")
        if rtype == "regional.municipality" and not municipality:
            municipality = str(reg.get("name") or "")
        elif rtype == "regional.country" and not country_code:
            country_code = str(reg.get("isoCode") or "").upper()
    return GeoPoint(
        name=str(item.get("name") or "").strip(),
        lat=float(lat),
        lon=float(lon),
        label=str(item.get("label") or "").strip(),
        location=str(item.get("location") or "").strip(),
        country_code=country_code,
        municipality=municipality,
        zip_code=str(item.get("zip") or "").strip(),
        entity_type=str(item.get("type") or "").strip(),
        source="mapy",
    )


# ---------------------------------------------------------------------------
#  Klient Mapy.com REST API + zálohy
# ---------------------------------------------------------------------------
class MapyClient:
    """Asynchronní klient Mapy.com REST API s cache a zálohou bez klíče."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        cache: Cache | None = None,
        timeout: float = 12.0,
    ) -> None:
        self._explicit_key = api_key
        self.cache = cache or get_cache()
        self.timeout = timeout
        self._http: httpx.AsyncClient | None = None
        #: Zda poslední routování/geokódování běželo přes skutečné Mapy.cz API.
        self.used_mapy_api: bool = False
        self.last_error: str | None = None

    @property
    def api_key(self) -> str | None:
        return get_api_key(self._explicit_key)

    async def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                timeout=self.timeout,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                follow_redirects=True,
            )
        return self._http

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def __aenter__(self) -> "MapyClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    # ---- našeptávání adres (/v1/suggest) ------------------------------------
    async def suggest(self, query: str, limit: int = 6) -> list[GeoPoint]:
        """Našeptávač adres a míst z Mapy.cz (vyžaduje API klíč)."""
        text = (query or "").strip()
        key = self.api_key
        if not text or len(text) < 2 or not key:
            return []
        ck = f"suggest:{normalize(text)}:{limit}"
        cached = self.cache.get("mapy", ck)
        if cached is not None:
            return [GeoPoint.from_cache(row) for row in cached]

        client = await self._client()
        try:
            resp = await client.get(
                f"{API_BASE}/suggest",
                params={"apikey": key, "query": text, "lang": "cs", "limit": str(limit)},
            )
            if resp.status_code != 200:
                self.last_error = f"Mapy.cz suggest HTTP {resp.status_code}"
                log.warning("Mapy.cz suggest vrátil HTTP %d", resp.status_code)
                return []
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"Mapy.cz suggest: {exc}"
            log.warning("Mapy.cz suggest selhal: %s", exc)
            return []

        self.used_mapy_api = True
        points = [p for p in (_parse_mapy_item(it) for it in data.get("items") or []) if p is not None]
        self.cache.set("mapy", ck, [p.to_cache() for p in points], ttl=SUGGEST_TTL)
        return points

    # ---- geokódování (/v1/geocode + záloha Nominatim / Transitous) ----------
    async def geocode(self, query: str) -> GeoPoint | None:
        """Převede adresu nebo název místa na souřadnice ``(lat, lon)``."""
        text = (query or "").strip()
        if not text:
            return None
        key = self.api_key
        ck = f"geocode:{'mapy' if key else 'free'}:{normalize(text)}"
        cached = self.cache.get("mapy", ck)
        if cached is not None:
            pt = GeoPoint.from_cache(cached)
            if pt.source == "mapy":
                self.used_mapy_api = True
            return pt

        point: GeoPoint | None = None
        if key:
            point = await self._geocode_mapy(text, key)
        if point is None:
            point = await self._geocode_fallback(text)
        if point is not None:
            self.cache.set("mapy", ck, point.to_cache(), ttl=GEOCODE_TTL)
        return point

    async def _geocode_mapy(self, text: str, key: str) -> GeoPoint | None:
        client = await self._client()
        try:
            resp = await client.get(
                f"{API_BASE}/geocode",
                params={"apikey": key, "query": text, "lang": "cs", "limit": "5"},
            )
            if resp.status_code != 200:
                self.last_error = f"Mapy.cz geocode HTTP {resp.status_code}"
                log.warning("Mapy.cz geocode vrátil HTTP %d", resp.status_code)
                return None
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"Mapy.cz geocode: {exc}"
            log.warning("Mapy.cz geocode selhal: %s", exc)
            return None

        self.used_mapy_api = True
        items = [p for p in (_parse_mapy_item(it) for it in data.get("items") or []) if p is not None]
        return items[0] if items else None

    async def _geocode_fallback(self, text: str) -> GeoPoint | None:
        """Záloha bez Mapy.cz klíče: OpenStreetMap Nominatim → Transitous geocode."""
        client = await self._client()
        # 1. OpenStreetMap Nominatim (umí i čísla popisná a ulice, např. „Domanín 87“)
        try:
            resp = await client.get(
                NOMINATIM_SEARCH,
                params={"q": text, "format": "jsonv2", "limit": "5", "addressdetails": "1",
                        "accept-language": "cs"},
            )
            if resp.status_code == 200:
                rows = resp.json() or []
                if rows:
                    # Preferujeme ČR při shodě jména (Domanín u Třeboně / ČR).
                    rows.sort(key=lambda r: (
                        (r.get("address") or {}).get("country_code", "").lower() != "cz",
                        -float(r.get("importance") or 0),
                    ))
                    top = rows[0]
                    addr = top.get("address") or {}
                    muni = (addr.get("city") or addr.get("town") or addr.get("village")
                            or addr.get("municipality") or "")
                    return GeoPoint(
                        name=text,
                        lat=float(top["lat"]),
                        lon=float(top["lon"]),
                        label=str(top.get("addresstype") or "adresa"),
                        location=str(top.get("display_name") or ""),
                        country_code=str(addr.get("country_code") or "").upper(),
                        municipality=str(muni),
                        zip_code=str(addr.get("postcode") or ""),
                        source="nominatim",
                    )
        except Exception as exc:  # noqa: BLE001
            log.debug("Nominatim geocode selhal: %s", exc)

        # 2. Transitous geocode
        try:
            resp = await client.get(
                f"{transitous.API}/v1/geocode",
                params={"text": text, "language": "cs"},
            )
            if resp.status_code == 200:
                rows = resp.json() or []
                for row in rows:
                    if row.get("lat") is not None and row.get("lon") is not None:
                        return GeoPoint(
                            name=str(row.get("name") or text),
                            lat=float(row["lat"]),
                            lon=float(row["lon"]),
                            label=str(row.get("type") or "místo").lower(),
                            location=str(row.get("name") or ""),
                            source="transitous",
                        )
        except Exception as exc:  # noqa: BLE001
            log.debug("Transitous geocode selhal: %s", exc)
        return None

    # ---- plánování tras (/v1/routing/matrix-m a /v1/routing/route) ----------
    async def route_many(
        self,
        origin: tuple[float, float],
        targets: Sequence[tuple[float, float]],
        access_mode: str = "walk",
        *,
        reverse: bool = False,
    ) -> list[RouteInfo]:
        """Spočítá pěší / cyklo trasu mezi ``origin`` a každým bodem z ``targets``.

        ``reverse=False``: ``origin → target`` (první míle na zastávku).
        ``reverse=True``: ``target → origin`` (poslední míle ze zastávky do cíle).
        Používá jediný dotaz ``/v1/routing/matrix-m`` pro všechny ještě nenakešované
        body – šetří kredity i čas.
        """
        if not targets:
            return []
        rt = route_type_for(access_mode)
        key = self.api_key

        def pair_of(target: tuple[float, float]) -> tuple[tuple[float, float], tuple[float, float]]:
            return (target, origin) if reverse else (origin, target)

        def cache_key(a: tuple[float, float], b: tuple[float, float]) -> str:
            return f"rt:{rt}:{a[0]:.5f},{a[1]:.5f}->{b[0]:.5f},{b[1]:.5f}"

        results: list[RouteInfo | None] = [None] * len(targets)
        missing_idx: list[int] = []
        for i, tgt in enumerate(targets):
            a, b = pair_of(tgt)
            if key:
                cached = self.cache.get("mapy", cache_key(a, b))
                if cached is not None:
                    self.used_mapy_api = True
                    results[i] = RouteInfo(
                        distance_m=int(cached["length"]),
                        duration_s=int(cached["duration"]),
                        route_type=rt,
                        map_link=route_url(a[0], a[1], b[0], b[1], access_mode),
                        estimated=False,
                    )
                    continue
            missing_idx.append(i)

        if missing_idx and key:
            await self._fetch_matrix(origin, targets, missing_idx, rt, access_mode, reverse, key, results, cache_key)

        # Cokoli se nepodařilo přes Mapy.cz API (chybí klíč / chyba), doplníme odhadem.
        out: list[RouteInfo] = []
        for i, tgt in enumerate(targets):
            if results[i] is not None:
                out.append(results[i])  # type: ignore[arg-type]
            else:
                a, b = pair_of(tgt)
                out.append(estimate_route(a, b, access_mode))
        return out

    async def _fetch_matrix(
        self,
        origin: tuple[float, float],
        targets: Sequence[tuple[float, float]],
        missing_idx: list[int],
        rt: str,
        access_mode: str,
        reverse: bool,
        key: str,
        results: list[RouteInfo | None],
        cache_key: Any,
    ) -> None:
        client = await self._client()
        # Mapy.com matrix-m: max 100 dvojic (starts × ends).
        for chunk_start in range(0, len(missing_idx), 50):
            chunk = missing_idx[chunk_start:chunk_start + 50]
            params: list[tuple[str, str]] = [
                ("apikey", key),
                ("lang", "cs"),
                ("routeType", rt),
            ]
            if reverse:
                for idx in chunk:
                    la, lo = targets[idx]
                    params.append(("starts", f"{lo:.6f},{la:.6f}"))
                params.append(("ends", f"{origin[1]:.6f},{origin[0]:.6f}"))
            else:
                params.append(("starts", f"{origin[1]:.6f},{origin[0]:.6f}"))
                for idx in chunk:
                    la, lo = targets[idx]
                    params.append(("ends", f"{lo:.6f},{la:.6f}"))
            try:
                resp = await client.get(f"{API_BASE}/routing/matrix-m", params=params)
                if resp.status_code != 200:
                    self.last_error = f"Mapy.cz routing HTTP {resp.status_code}"
                    log.warning("Mapy.cz matrix-m vrátil HTTP %d", resp.status_code)
                    return
                data = resp.json() or {}
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"Mapy.cz routing: {exc}"
                log.warning("Mapy.cz matrix-m selhal: %s", exc)
                return

            matrix = data.get("matrix") or []
            self.used_mapy_api = True
            for pos, idx in enumerate(chunk):
                cell = None
                if reverse:
                    if pos < len(matrix) and matrix[pos]:
                        cell = matrix[pos][0]
                else:
                    if matrix and pos < len(matrix[0]):
                        cell = matrix[0][pos]
                if not isinstance(cell, dict):
                    continue
                length, duration = cell.get("length"), cell.get("duration")
                if length is None or duration is None or length < 0 or duration < 0:
                    continue
                a, b = (targets[idx], origin) if reverse else (origin, targets[idx])
                self.cache.set("mapy", cache_key(a, b),
                               {"length": int(length), "duration": int(duration)}, ttl=ROUTE_TTL)
                results[idx] = RouteInfo(
                    distance_m=int(length),
                    duration_s=int(duration),
                    route_type=rt,
                    map_link=route_url(a[0], a[1], b[0], b[1], access_mode),
                    estimated=False,
                )

    async def route(
        self,
        start: tuple[float, float],
        end: tuple[float, float],
        access_mode: str = "walk",
    ) -> RouteInfo:
        """Trasa mezi dvěma body (pěšky nebo na kole)."""
        return (await self.route_many(start, [end], access_mode, reverse=False))[0]

    async def route_geometry(
        self,
        start: tuple[float, float],
        end: tuple[float, float],
        access_mode: str = "walk",
        *,
        waypoints: Sequence[tuple[float, float]] = (),
        max_points: int = 180,
    ) -> list[tuple[float, float]] | None:
        """Vrátí skutečnou geometrii trasy ``[(lat, lon), ...]`` z Mapy.cz ``/v1/routing/route``.

        Pokud klíč není nastaven nebo API selže, vrací ``None``.
        """
        key = self.api_key
        if not key:
            return None
        rt = route_type_for(access_mode)
        wps = list(waypoints)[:15]
        wp_sig = "|".join(f"{la:.4f},{lo:.4f}" for la, lo in wps)
        ck = f"geom:{rt}:{start[0]:.5f},{start[1]:.5f}->{end[0]:.5f},{end[1]:.5f}:{wp_sig}"
        cached = self.cache.get("mapy", ck)
        if cached is not None:
            self.used_mapy_api = True
            return [(float(p[0]), float(p[1])) for p in cached]

        params: list[tuple[str, str]] = [
            ("apikey", key),
            ("lang", "cs"),
            ("routeType", rt),
            ("format", "geojson"),
            ("start", f"{start[1]:.6f},{start[0]:.6f}"),
            ("end", f"{end[1]:.6f},{end[0]:.6f}"),
        ]
        for la, lo in wps:
            params.append(("waypoints", f"{lo:.6f},{la:.6f}"))

        client = await self._client()
        try:
            resp = await client.get(f"{API_BASE}/routing/route", params=params)
            if resp.status_code != 200:
                log.debug("Mapy.cz routing/route vrátil HTTP %d", resp.status_code)
                return None
            data = resp.json() or {}
        except Exception as exc:  # noqa: BLE001
            log.debug("Mapy.cz routing/route selhal: %s", exc)
            return None

        pts = _extract_geojson_latlon(data.get("geometry"))
        if len(pts) < 2:
            return None
        pts = _simplify_points(pts, max_points=max_points)
        self.used_mapy_api = True
        self.cache.set("mapy", ck, [[round(la, 5), round(lo, 5)] for la, lo in pts], ttl=ROUTE_TTL)
        return pts


def _extract_geojson_latlon(geom: Any) -> list[tuple[float, float]]:
    """Vytáhne ``[(lat, lon), ...]`` z GeoJSON Feature / LineString / MultiLineString."""
    if not isinstance(geom, dict):
        return []
    gtype = geom.get("type")
    if gtype == "Feature":
        return _extract_geojson_latlon(geom.get("geometry"))
    if gtype == "FeatureCollection":
        out: list[tuple[float, float]] = []
        for feat in geom.get("features") or []:
            out.extend(_extract_geojson_latlon(feat))
        return out
    coords = geom.get("coordinates")
    if not isinstance(coords, list):
        return []
    if gtype == "LineString":
        return [(float(c[1]), float(c[0])) for c in coords if isinstance(c, (list, tuple)) and len(c) >= 2]
    if gtype == "MultiLineString":
        out = []
        for line in coords:
            if isinstance(line, list):
                out.extend((float(c[1]), float(c[0])) for c in line if isinstance(c, (list, tuple)) and len(c) >= 2)
        return out
    return []


def _simplify_points(points: list[tuple[float, float]], *, max_points: int = 180) -> list[tuple[float, float]]:
    """Zjednoduší lomenou čáru rovnoměrným / RDP vzorkováním se zachováním konců."""
    n = len(points)
    if n <= max_points:
        return points
    # Nejprve rychlé Douglas-Peucker s adaptivní tolerancí, případně rovnoměrné dočištění.
    min_lat = min(p[0] for p in points)
    max_lat = max(p[0] for p in points)
    min_lon = min(p[1] for p in points)
    max_lon = max(p[1] for p in points)
    span = max(max_lat - min_lat, max_lon - min_lon, 1e-4)

    def rdp(seq: list[tuple[float, float]], eps: float) -> list[tuple[float, float]]:
        if len(seq) <= 2:
            return seq
        x1, y1 = seq[0]
        x2, y2 = seq[-1]
        dx, dy = x2 - x1, y2 - y1
        denom = math.hypot(dx, dy)
        max_d = -1.0
        idx = 0
        for i in range(1, len(seq) - 1):
            px, py = seq[i]
            if denom == 0.0:
                d = math.hypot(px - x1, py - y1)
            else:
                d = abs(dy * px - dx * py + x2 * y1 - y2 * x1) / denom
            if d > max_d:
                max_d = d
                idx = i
        if max_d > eps:
            left = rdp(seq[: idx + 1], eps)
            right = rdp(seq[idx:], eps)
            return left[:-1] + right
        return [seq[0], seq[-1]]

    eps = span * 0.0015
    simplified = rdp(points, eps)
    while len(simplified) > max_points and eps < span * 0.1:
        eps *= 1.8
        simplified = rdp(points, eps)
    if len(simplified) > max_points:
        step = (len(simplified) - 1) / (max_points - 1)
        simplified = [simplified[round(i * step)] for i in range(max_points)]
    return simplified

