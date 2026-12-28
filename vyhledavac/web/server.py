"""Webové rozhraní: malý HTTP server nad vyhledávacím enginem.

Bez dalších závislostí – stačí standardní knihovna:

* ``ThreadingHTTPServer`` obsluhuje stránku a JSON API,
* hledání běží v asyncio smyčce ve vlastním vlákně (``AsyncRunner``),
* průběh se do prohlížeče posílá přes Server-Sent Events: po každé změně
  (dopravce začal, poslal mezistav, skončil, selhal) celý aktuální stav.

Stejně jako tkinter GUI platí: **výpadek jednoho dopravce nesmí vypadat
jako výpadek aplikace**. Výsledky přibývají průběžně, každý dopravce má
vlastní stav a chyby se sbírají do panelu, nic nevyskakuje.

Server poslouchá jen na ``127.0.0.1``. Když se prohlížeč déle než
``IDLE_SHUTDOWN`` sekund neozve, server se sám ukončí – po spuštění přes
``pythonw`` by jinak zůstal viset bez okna.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
import mimetypes
import re
import threading
import time
import urllib.parse
import uuid
import webbrowser
from decimal import Decimal
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .. import calendar_scan, stations
from ..browser import playwright_available
from ..engine import SearchEngine, drop_priced_duplicates
from ..hacks.ids_ticket import PASS_EXAMPLES, SYSTEMS as IDS_SYSTEMS
from ..memory import MEMORY_NOTE, SHARED
from ..trace import collect as collect_trace
from ..filters.base import FilterPipeline
from ..models import (
    DEFAULT_TZ,
    DiscountCard,
    Journey,
    Mode,
    Passenger,
    ProviderResult,
    SearchQuery,
    SearchResult,
    sort_journeys,
)
from ..money import get_converter
from ..registry import HACKS, LOAD_ERRORS, PROVIDERS, load_plugins
from ..runtime import AsyncRunner, explain, short_label
from .. import version
from . import diagnostics
from .serialize import journey_key, journey_to_dict
from ._launch import log_path

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
DEFAULT_PORT = 8765
#: Hacky zapnuté při prvním spuštění.
DEFAULT_HACKS = ("split_ticket", "ids_ticket", "idos_complete", "obb_partial", "hub_transfer", "cd_europe_border",
                 "cd_europe_beyond", "regional_pass", "night_train")
#: Po kolika sekundách bez jediného dotazu z prohlížeče se server ukončí.
IDLE_SHUTDOWN = 120.0
#: Strop velikosti JSON těla HTTP požadavku (ochrana proti poškozené hlavičce).
MAX_BODY_BYTES = 1_048_576

#: Filtry na straně serveru. Řazení, druhy dopravy, přestupy, dopravce,
#: "jen se známou cenou" a "skrýt dražší i pomalejší" řeší prohlížeč sám –
#: přepnutí je pak okamžité a nevyžaduje nové hledání.
SERVER_FILTERS: list[Any] = [
    ("departure_window", {"hours": 12}),
    "drop_sold_out",
    "deduplicate",
    "price_backfill",
    "same_trip",
    "regional_only",                   # jen když hledání chce regionální vlaky
    ("limit", {"count": 120}),
]

_CACHED_PIPELINES: tuple[FilterPipeline, FilterPipeline] | None = None


def _pipelines() -> tuple[FilterPipeline, FilterPipeline]:
    """Předpřipravené filtry pro průběžné snímky – nemusí se skládat při každé události."""
    global _CACHED_PIPELINES
    if _CACHED_PIPELINES is None:
        load_plugins()
        _CACHED_PIPELINES = (
            FilterPipeline.from_spec(SERVER_FILTERS),
            FilterPipeline.from_spec(["pareto"]),
        )
    return _CACHED_PIPELINES


def _skip_detail(reason: str | None) -> str:
    """Krátký popisek přeskočeného dopravce pro čip v panelu zdrojů."""
    text = (reason or "").lower()
    if "pouze spojení" in text or "jízdní řády" in text:
        return "bez cen"
    if "mhd" in text or "městě" in text:
        return "jen MHD"
    if "po česku" in text and "zahraničí" not in text:
        return "jen Česko"
    if "mimo oblast" in text:
        return "mimo oblast"
    return "jen zahraničí"


#: Nejkratší rozestup snímků posílaných do prohlížeče (s).
PUBLISH_EVERY = 0.3


# ---------------------------------------------------------------------------
#  Jedno hledání
# ---------------------------------------------------------------------------
class SearchSession:
    """Stav jednoho hledání. Mění ho asyncio vlákno, čte HTTP vlákno."""

    def __init__(self, query: SearchQuery, providers: list[str], hacks: list[str],
                 unknown: list[str] | None = None) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.query = query
        self.providers = providers
        self.hacks = [] if query.connections_only else hacks
        self.cond = threading.Condition()
        self.version = 0
        self.snapshot = "{}"
        self.done = False
        self.future = None
        self._published = 0.0
        self._scheduled = False
        self.live: dict[str, list[Journey]] = {}
        #: Co už našly travel hacky (jméno → spoje) a které doběhly.
        self.combos: dict[str, list[Journey]] = {}
        self.hacks_done: set[str] = set()
        self.final: SearchResult | None = None
        self.status: dict[str, dict[str, Any]] = {
            name: {"name": name, "status": "running", "detail": "hledám…"} for name in providers
        }
        self.problems: list[dict[str, Any]] = []
        #: Zeptat se dopravců znovu, i když ceny z poslední hodiny známe.
        self.fresh = False
        #: úvahy hacků (``vyhledavac.trace``) – kde se zkoušely lomy, u koho, co vyšlo
        self.trace: list[str] = []
        if not query.connections_only:
            if any(p.has(DiscountCard.ISIC) and p.age >= 26 for p in query.passengers):
                self._problem("ISIC", "studentská sleva platí jen do 26 let – hledám ceny pro "
                                      "dospělého. Jste-li mladší, opravte věk.", "soft")
            if len(query.passengers) > 1:
                classes = dict(PROVIDERS.items())
                single = sorted(name for name in providers if name in classes
                                and classes[name].provides_prices
                                and not classes[name].multi_passenger)
                if single:
                    self._problem(", ".join(single),
                                  "umí cenu jen pro jednoho cestujícího – za skupinu ji dopočítávám "
                                  "(děti odhadem); u ZSSK se smíšenou skupinou cenu neukazuji.", "soft")
            if "ids_ticket" in self.hacks and "ČD" not in providers:
                self._problem("Jízdenky IDS", "hack porovnává jízdenky IDS na vlaky s cenou Českých drah – "
                                              "bez zdroje ČD je ukáže jen u spojů z IDOS (zdroj IDS).", "soft")
            if any(p.has(DiscountCard.SK_FREE) for p in query.passengers) and "ZSSK" not in providers:
                self._problem("ZSSK", "bezplatnou přepravu na Slovensku uplatní jen ZSSK, která "
                                      "není zapnutá – ceny ostatních dopravců jsou bez ní.", "soft")
        for name in unknown or ():
            self._problem(name, "tento server dopravce nezná – nejspíš běží starší verze "
                                "programu. Zavřete všechna okna aplikace a spusťte ji znovu.", "error")
        for module, error in LOAD_ERRORS.items():
            self._problem(module.rsplit(".", 1)[-1],
                          f"modul se nenačetl, v nabídce proto chybí ({error})", "soft")
        self.publish()

    # ---- události z enginu (asyncio vlákno) ----------------------------------
    def on_progress(self, result: ProviderResult) -> None:
        with self.cond:
            if self.done:
                return
            self.live[result.provider] = list(result.journeys)
            priced = sum(1 for j in result.journeys if j.price is not None)
            self.status[result.provider] = {
                "name": result.provider, "status": "running", "count": len(result.journeys),
                "detail": f"{len(result.journeys)} spojů · ceny {priced}/{len(result.journeys)}…",
            }
            self.publish()

    def on_partial(self, result: ProviderResult) -> None:
        with self.cond:
            if self.done:
                return
            name = result.provider
            # odpověď z paměti není potíž – ukazuje se u dopravce jako „z paměti“
            notes = [n for n in result.notes if not n.startswith(MEMORY_NOTE)]
            entry: dict[str, Any] = {"name": name, "elapsed": round(result.elapsed, 1), "cached": result.cached}
            if result.skipped:
                entry.update(status="empty", detail=_skip_detail(result.error))
                self.live.pop(name, None)
            elif result.not_served:
                entry.update(status="empty", detail="nejezdí tam")
                self._problem(name, result.error or "do této destinace nejezdí", "not_served")
                self.live.pop(name, None)
            elif result.error:
                entry.update(status="blocked" if result.blocked else "error",
                             detail="blokováno" if result.blocked else "chyba")
                self._problem(name, explain(result.error, result.blocked),
                              "blocked" if result.blocked else "error", raw=result.error)
                self.live.pop(name, None)
            else:
                self.live[name] = list(result.journeys)
                if result.journeys:
                    extra = " · s výhradou" if notes else ""
                    entry.update(status="ok", count=len(result.journeys),
                                 detail=f"{len(result.journeys)} spojů · "
                                        + ("z paměti" if result.cached else f"{result.elapsed:.0f} s") + extra)
                else:
                    entry.update(status="empty", detail="nic nenašel")
                for note in notes:
                    self._problem(name, note, "soft")
            self.status[name] = entry
            self.publish()

    def on_hack(self, name: str, journeys: list[Journey], done: bool) -> None:
        """Levnější kombinace ukazujeme hned, ne až doběhnou všechny hacky."""
        with self.cond:
            if self.done:
                return
            fresh = len(journeys) != len(self.combos.get(name, ()))
            self.combos[name] = list(journeys)
            if done:
                self.hacks_done.add(name)
            if fresh or done:
                self.publish()

    def on_done(self, result: SearchResult) -> None:
        with self.cond:
            if self.done:
                return
            for pr in result.provider_results:
                if pr.provider == "Mapy.cz":
                    for note in pr.notes:
                        self._problem("Mapy.cz", note, "soft")
            self.final = result
            self.finish()

    def on_fatal(self, message: str) -> None:
        with self.cond:
            if self.done:
                return
            self._problem("Vyhledávání", message, "error")
            self.finish()

    def finish(self, cancelled: bool = False) -> None:
        with self.cond:
            if self.done:
                return
            for entry in self.status.values():
                if entry["status"] == "running":
                    if cancelled:
                        entry.update(status="off", detail="zrušeno")
                    elif entry.get("count"):
                        entry.update(status="ok", detail=f"{entry['count']} spojů")
            self.done = True
            self.publish(cancelled=cancelled)

    def _problem(self, provider: str, message: str, kind: str, raw: str = "") -> None:
        if any(p["provider"] == provider and p["message"] == message for p in self.problems):
            return
        self.problems.append({"provider": provider, "message": message, "kind": kind,
                              "raw": raw, "canDisable": provider in PROVIDERS.names()
                              and kind in ("error", "blocked")})

    # ---- snímek pro prohlížeč ------------------------------------------------
    def journeys(self) -> list[Journey]:
        if self.final is not None:
            return list(self.final.journeys)
        pool = [j for name in self.providers for j in self.live.get(name, [])]
        if not pool:
            return []
        if self.combos:
            pool = drop_priced_duplicates(pool + [j for found in self.combos.values() for j in found])
        server_pipe, _ = _pipelines()
        pool = sort_journeys(pool, by="departure")
        pool = server_pipe.apply(pool, self.query)
        return sort_journeys(pool, by="departure")

    def publish(self, cancelled: bool = False) -> None:
        """Nový snímek pro prohlížeč – nejvýš jeden za ``PUBLISH_EVERY`` s.

        Snímek je celý stav (stovky spojů); když odpoví deset dopravců naráz,
        stačí ho sestavit jednou. Konec hledání se posílá hned.
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None                   # mimo asyncio vlákno (start, zrušení)
        wait = self._published + PUBLISH_EVERY - time.monotonic()
        if loop is None or self.done or wait <= 0:
            self._build(cancelled)
        elif not self._scheduled:
            self._scheduled = True
            loop.call_later(wait, self._late_publish)

    def _late_publish(self) -> None:
        with self.cond:
            self._scheduled = False
            if not self.done:             # konečný snímek už odešel
                self._build()

    def _build(self, cancelled: bool = False) -> None:
        with self.cond:
            self._published = time.monotonic()
            journeys = self.journeys()
            if journeys:
                _, pareto_pipe = _pipelines()
                keep = {id(j) for j in pareto_pipe.apply(list(journeys), self.query)}
            else:
                keep = set()
            seen: dict[str, int] = {}
            items = []
            for journey in journeys:
                key = journey_key(journey)
                seen[key] = seen.get(key, 0) + 1
                if seen[key] > 1:
                    key = f"{key}#{seen[key]}"
                items.append(journey_to_dict(journey, key, dominated=id(journey) not in keep))
            query = self.query
            if query.connections_only:
                offers: list[dict[str, Any]] = []
            elif self.final is not None:
                offers = list(self.final.offers)
            else:
                try:
                    from .. import eu_tickets

                    offers = eu_tickets.match_offers(query, journeys)
                except Exception:  # noqa: BLE001
                    offers = []
            payload = {
                "id": self.id,
                "done": self.done,
                "cancelled": cancelled,
                "query": {"from": query.origin, "to": query.destination,
                          "departure": query.departure.isoformat(timespec="minutes"),
                          "roundTrip": query.round_trip,
                          "trainsOnly": query.trains_only,
                          "connectionsOnly": query.connections_only,
                          "originAccess": query.origin_access,
                          "destinationAccess": query.destination_access},
                "providers": [self.status[name] for name in self.providers],
                "hacks": {"done": len(self.hacks_done), "total": len(self.hacks)},
                "problems": list(self.problems),
                "offers": offers,
                "journeys": items,
            }
            text = json.dumps(payload, ensure_ascii=False)
            self.snapshot = text
            self.version += 1
            self.cond.notify_all()


# ---------------------------------------------------------------------------
#  Cenový kalendář (±3 dny)
# ---------------------------------------------------------------------------
class CalendarSession:
    """Stav jednoho skenu cenového kalendáře – posílá výsledky průběžně přes SSE."""

    def __init__(self, query: SearchQuery, providers: list[str], days: int) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.query = query
        self.providers = providers
        self.days_count = days
        self.cond = threading.Condition()
        self.version = 0
        self.snapshot = "{}"
        self.done = False
        self.future = None
        self.error: str | None = None
        dates = calendar_scan.date_window(query.date, days)
        self.days: dict[dt.date, calendar_scan.DayPrice] = {
            d: calendar_scan.DayPrice(date=d, status="pending") for d in dates
        }
        self.publish()

    def on_day(self, day_price: calendar_scan.DayPrice) -> None:
        with self.cond:
            if self.done:
                return
            self.days[day_price.date] = day_price
            self.publish()

    def on_fatal(self, message: str) -> None:
        with self.cond:
            if self.done:
                return
            self.error = message
            self.finish()

    def finish(self, cancelled: bool = False) -> None:
        with self.cond:
            if self.done:
                return
            for d, entry in self.days.items():
                if entry.status in ("pending", "running"):
                    entry.status = "empty" if cancelled else entry.status
            self.done = True
            self.publish(cancelled=cancelled)

    def publish(self, cancelled: bool = False) -> None:
        with self.cond:
            ordered = [self.days[d].to_dict() for d in sorted(self.days)]
            payload = {
                "id": self.id,
                "done": self.done,
                "cancelled": cancelled,
                "query": {
                    "from": self.query.origin,
                    "to": self.query.destination,
                    "date": self.query.date.isoformat(),
                    "trainsOnly": self.query.trains_only,
                },
                "providers": self.providers,
                "days": ordered,
                "error": self.error,
            }
            self.snapshot = json.dumps(payload, ensure_ascii=False)
            self.version += 1
            self.cond.notify_all()


# ---------------------------------------------------------------------------
#  Aplikace
# ---------------------------------------------------------------------------
class WebApp:
    def __init__(self) -> None:
        load_plugins()
        self.runner = AsyncRunner()
        self.sessions: dict[str, SearchSession] = {}
        self.calendars: dict[str, CalendarSession] = {}
        self.lock = threading.Lock()
        self.last_seen = time.monotonic()
        self.converter = get_converter()
        self.shutdown: Any = lambda: None     # nastaví ``main``
        version.fingerprint()                 # otisk kódu, se kterým server startuje
        try:
            self.runner.submit(self.converter.load()).result(timeout=15)
        except Exception:
            log.info("kurzy měn se nenačetly, použije se záložní kurz")

    def touch(self) -> None:
        self.last_seen = time.monotonic()

    def meta(self) -> dict[str, Any]:
        from .. import mapy

        rate = self.converter.to_czk(Decimal(1), "EUR")
        return {
            "providers": [{
                "name": name,
                "label": getattr(cls, "label", name),
                "browser": bool(getattr(cls, "needs_browser", False)),
                "prices": bool(getattr(cls, "provides_prices", True)),
                "default": not getattr(cls, "needs_browser", False),
                "countries": list(getattr(cls, "countries", ())),
                "region": provider_region(cls),
            } for name, cls in PROVIDERS.items()],
            "regions": [{"key": key, "label": label} for key, label in REGIONS],
            "hacks": [{"name": name, "label": short_label(getattr(cls, "label", name)),
                       "default": name in DEFAULT_HACKS} for name, cls in HACKS.items()],
            "idsSystems": [{"name": name, "example": PASS_EXAMPLES.get(name, "")}
                           for name in IDS_SYSTEMS if name in PASS_EXAMPLES],   # ODIS: km, ne zóny
            "playwright": playwright_available(),
            "eurRate": float(rate) if rate else 25.0,
            "mapy": mapy.key_status(),
            "loadErrors": {k: str(v) for k, v in LOAD_ERRORS.items()},
            "euTickets": self._eu_tickets_summary(),
            "version": {**version.describe(), "log": str(log_path())},
        }

    @staticmethod
    def _eu_tickets_summary() -> dict[str, Any]:
        try:
            from .. import eu_tickets

            return eu_tickets.catalog_summary()
        except Exception:  # noqa: BLE001
            return {"total": 0, "countries": [], "types": []}

    def suggest_places(self, q: str, limit: int = 10, *, include_addresses: bool = False) -> list[dict[str, Any]]:
        """Našeptávač zastávek a obcí + volitelně adres z Mapy.cz REST API."""
        local = stations.suggest(q, limit)
        if not include_addresses or len(q.strip()) < 3:
            return local
        runner = getattr(self, "runner", None)
        if runner is None:
            return local
        from .. import mapy

        if not mapy.get_api_key():
            return local

        async def _fetch() -> list[dict[str, Any]]:
            async with mapy.MapyClient(timeout=3.0) as client:
                pts = await client.suggest(q, limit=min(6, limit))
                return [p.to_suggest_dict() for p in pts]

        try:
            addr_items = runner.submit(_fetch()).result(timeout=3.5)
        except Exception:
            return local
        if not addr_items:
            return local
        # Dotaz s číslem domu (např. „Domanín 87“) nebo když lokální databáze nic nenašla:
        # adresy z Mapy.cz patří nahoru.
        has_digits = any(ch.isdigit() for ch in q)
        merged = (addr_items + local) if (has_digits or not local) else (local[: max(4, limit - len(addr_items))] + addr_items)
        return merged[:limit]

    def build_route_map(self, legs: list[dict[str, Any]]) -> dict[str, Any]:
        """Sestaví mapová data (polylines, zastávky, přestupy) pro rozkliknutý spoj."""
        from .. import route_map

        if not isinstance(legs, list) or not legs:
            return {"bounds": None, "legs": [], "markers": [], "tileMode": "osm", "exactGeometry": False}
        clean_legs = [item for item in legs[:20] if isinstance(item, dict)]
        return self.runner.submit(route_map.build_route_map(clean_legs)).result(timeout=18)

    def fetch_map_tile(self, z: int, x: int, y: int) -> tuple[bytes, str] | None:
        """Proxy pro mapové dlaždice (Mapy.cz s lokálním klíčem, jinak OpenStreetMap)."""
        from collections import OrderedDict
        import httpx
        from .. import mapy

        if not (0 <= z <= 18):
            return None
        limit = 1 << z
        if not (0 <= x < limit and 0 <= y < limit):
            return None

        key = mapy.get_api_key()
        source = "mapy" if key else "osm"
        ck = (source, z, x, y)
        tile_cache = getattr(self, "_tile_cache", None)
        if tile_cache is None:
            tile_cache = OrderedDict()
            self._tile_cache = tile_cache
        with self.lock:
            hit = tile_cache.get(ck)
            if hit is not None:
                tile_cache.move_to_end(ck)
                return hit

        async def _get() -> tuple[bytes, str] | None:
            headers = {"User-Agent": mapy.USER_AGENT}
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=True, headers=headers) as client:
                if key:
                    try:
                        r = await client.get(
                            f"{mapy.API_BASE}/maptiles/basic/256/{z}/{x}/{y}",
                            params={"apikey": key, "lang": "cs"},
                        )
                        if r.status_code == 200 and r.content:
                            return r.content, r.headers.get("Content-Type", "image/png")
                    except Exception:
                        pass
                try:
                    r = await client.get(f"https://tile.openstreetmap.org/{z}/{x}/{y}.png")
                    if r.status_code == 200 and r.content:
                        return r.content, r.headers.get("Content-Type", "image/png")
                except Exception:
                    pass
            return None

        try:
            tile = self.runner.submit(_get()).result(timeout=10)
        except Exception:
            return None
        if tile is not None:
            with self.lock:
                tile_cache[ck] = tile
                while len(tile_cache) > 256:
                    tile_cache.popitem(last=False)
        return tile

    def start_search(self, body: dict[str, Any]) -> SearchSession:
        query = parse_query(body)
        requested = [str(p) for p in body.get("providers") or []]
        providers = [p for p in requested if p in PROVIDERS.names()]
        unknown = [p for p in requested if p not in PROVIDERS.names()]
        log.info("hledání %s → %s, %s, dopravci %s, hacky %s%s", query.origin, query.destination,
                 query.departure.isoformat(timespec="minutes"), ", ".join(providers),
                 ", ".join(map(str, body.get("hacks") or [])) or "–",
                 f", NEZNÁMÍ dopravci {', '.join(unknown)}" if unknown else "")
        if not providers:
            raise ValueError("Vyberte alespoň jeden zdroj dat.")
        hacks = [] if query.connections_only else [h for h in body.get("hacks") or [] if h in HACKS.names()]

        # Aplikace má jednoho uživatele: nové hledání ruší to předchozí,
        # ať zbytečně neběží prohlížeče na pozadí.
        with self.lock:
            for old in list(self.sessions.values()):
                if not old.done:
                    self.cancel(old)
            session = SearchSession(query, providers, hacks, unknown)
            session.fresh = bool(body.get("fresh"))
            self.sessions[session.id] = session
            for stale in list(self.sessions)[:-6]:
                self.sessions.pop(stale, None)
        session.future = self.runner.submit(self._run(session))
        return session

    def start_calendar(self, body: dict[str, Any]) -> CalendarSession:
        query = parse_query(body)
        requested = [str(p) for p in body.get("providers") or []]
        fast = calendar_scan.select_fast_providers(requested or PROVIDERS.names())
        if not fast:
            raise ValueError("Pro cenový kalendář zapněte alespoň jeden rychlý zdroj s cenami (např. RegioJet, FlixBus, ÖBB).")
        try:
            days = max(3, min(calendar_scan.MAX_DAYS, int(body.get("days") or calendar_scan.DEFAULT_DAYS)))
        except (TypeError, ValueError):
            days = calendar_scan.DEFAULT_DAYS
        with self.lock:
            for old in list(self.calendars.values()):
                if not old.done:
                    self.cancel(old)
            session = CalendarSession(query, fast, days)
            self.calendars[session.id] = session
            for stale in list(self.calendars)[:-4]:
                self.calendars.pop(stale, None)
        session.future = self.runner.submit(self._run_calendar(session))
        return session

    async def _run(self, session: SearchSession) -> None:
        filters = list(SERVER_FILTERS)
        if session.query.trains_only:
            filters.insert(1, ("only_modes", {"modes": [Mode.TRAIN.value]}))
        engine = SearchEngine.build(session.providers, filter_spec=filters,
                                    hack_names=session.hacks, memory=SHARED)
        try:
            with collect_trace(session.trace):
                result = await engine.search(
                    session.query, on_partial=session.on_partial, on_progress=session.on_progress,
                    on_hack=session.on_hack,
                    sort_by="departure", enable_hacks=bool(session.hacks), fresh=session.fresh)
            session.on_done(result)
        except Exception as exc:  # noqa: BLE001 - i tohle musí skončit v UI
            log.exception("hledání selhalo")
            session.on_fatal(str(exc))
        finally:
            await engine.aclose()

    async def _run_calendar(self, session: CalendarSession) -> None:
        try:
            await calendar_scan.scan_calendar(
                session.query,
                session.providers,
                days=session.days_count,
                on_day=session.on_day,
            )
            session.finish()
        except Exception as exc:  # noqa: BLE001
            log.exception("cenový kalendář selhal")
            session.on_fatal(str(exc))

    def cancel(self, session: Any) -> None:
        if session.done:
            return
        if session.future is not None:
            session.future.cancel()
        session.finish(cancelled=True)


#: Skupiny dopravců ve webovém rozhraní, v tomto pořadí.
REGIONS = [("cz", "Česko"), ("central", "Střední Evropa"), ("east", "Východní Evropa"),
           ("west", "Západní Evropa"), ("north", "Severní Evropa")]
_REGION_OF_COUNTRY = {
    "CZ": "cz", "DE": "central", "AT": "central", "SK": "central", "PL": "central",
    "HU": "east", "RO": "east", "BG": "east", "RS": "east", "HR": "east", "SI": "east", "UA": "east",
    "BA": "east", "ME": "east", "MK": "east", "AL": "east", "MD": "east", "GR": "east",
    "FR": "west", "BE": "west", "NL": "west", "LU": "west", "CH": "west", "IT": "west", "ES": "west",
    "PT": "west", "GB": "west", "IE": "west",
    "TR": "east", "EE": "north", "LV": "north", "LT": "north",
    "NO": "north", "SE": "north", "DK": "north", "FI": "north", "IS": "north",
}


def provider_region(cls: Any) -> str:
    """Oblast dopravce: výslovná ``region``, jinak podle jeho domovské (první) země."""
    region = getattr(cls, "region", "")
    if region:
        return region
    countries = getattr(cls, "countries", ()) or ("CZ",)
    return _REGION_OF_COUNTRY.get(countries[0], "west")


def parse_query(body: dict[str, Any]) -> SearchQuery:
    origin = str(body.get("from") or "").strip()
    destination = str(body.get("to") or "").strip()
    if not origin or not destination:
        raise ValueError("Vyplňte odkud a kam.")
    try:
        day = dt.date.fromisoformat(str(body.get("date") or dt.date.today().isoformat()))
        parts = str(body.get("time") or "00:00").split(":")
        if len(parts) < 2:
            raise ValueError("chybí minuty")
        hour, minute = int(parts[0]), int(parts[1])
        when = dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=DEFAULT_TZ)
    except ValueError as exc:
        raise ValueError("Neplatné datum nebo čas.") from exc
    raw = body.get("passengers")
    if not isinstance(raw, list) or not raw:
        raw = [body]                       # starší klient: jeden cestující v kořeni
    if len(raw) > MAX_PASSENGERS:
        raise ValueError(f"Nejvýš {MAX_PASSENGERS} cestujících.")
    passengers = tuple(_passenger(item if isinstance(item, dict) else {}) for item in raw)
    back = str(body.get("roundTrip") or "")
    modes = frozenset({Mode.TRAIN}) if body.get("trainsOnly") else None
    connections_only = bool(body.get("connectionsOnly"))
    origin_access = str(body.get("originAccess") or "none").lower()
    if origin_access not in ("none", "walk", "bike"):
        raise ValueError("Neplatný režim přístupu na zastávku (none / walk / bike).")
    destination_access = str(body.get("destinationAccess") or "none").lower()
    if destination_access not in ("none", "walk", "bike"):
        raise ValueError("Neplatný režim přístupu ze zastávky (none / walk / bike).")
    origin_coords = _parse_coords(body.get("originCoords"))
    destination_coords = _parse_coords(body.get("destinationCoords"))
    max_origin_min = _parse_pos_int(body.get("maxOriginMinutes"), 180)
    max_dest_min = _parse_pos_int(body.get("maxDestinationMinutes"), 180)
    return SearchQuery(origin=origin, destination=destination, departure=when,
                       passengers=passengers, modes=modes,
                       round_trip=None if connections_only else (back if back in ("day", "24h") else None),
                       regional_only=bool(body.get("regional")),
                       connections_only=connections_only,
                       origin_access=origin_access,
                       destination_access=destination_access,
                       origin_coords=origin_coords,
                       destination_coords=destination_coords,
                       max_origin_minutes=max_origin_min,
                       max_destination_minutes=max_dest_min)


def _parse_coords(raw: Any) -> tuple[float, float] | None:
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        try:
            lat, lon = float(raw[0]), float(raw[1])
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                return (lat, lon)
        except (TypeError, ValueError):
            return None
    if isinstance(raw, dict) and "lat" in raw and "lon" in raw:
        try:
            lat, lon = float(raw["lat"]), float(raw["lon"])
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                return (lat, lon)
        except (TypeError, ValueError):
            return None
    return None


def _parse_pos_int(raw: Any, maximum: int) -> int | None:
    if raw is None or raw == "":
        return None
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return None
    return max(5, min(maximum, val)) if val > 0 else None


MAX_PASSENGERS = 9


def _passenger(item: dict[str, Any]) -> Passenger:
    try:
        age = int(item.get("age", 26))
    except (TypeError, ValueError) as exc:
        raise ValueError("Věk musí být číslo.") from exc
    if not 0 <= age <= 120:
        raise ValueError("Věk musí být mezi 0 a 120.")
    cards = tuple(card for card, on in ((DiscountCard.ISIC, item.get("isic")),
                                        (DiscountCard.SK_FREE, item.get("skFree")),
                                        (DiscountCard.CZ_IN_25, str(item.get("inKarta")) == "25"),
                                        (DiscountCard.CZ_IN_50, str(item.get("inKarta")) == "50"),
                                        (DiscountCard.CZ_IN_100, str(item.get("inKarta")) == "100"),
                                        (DiscountCard.AT_KLIMATICKET, item.get("klima")),
                                        (DiscountCard.DE_DEUTSCHLANDTICKET, item.get("dTicket"))) if on)
    return Passenger(age=age, cards=cards, passes=_passes(item.get("passes")))


def _passes(raw: Any) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Předplatné IDS: ``{"PID": ["P", "0", "B"], "IDS JMK": ["*"]}``."""
    if not isinstance(raw, dict):
        return ()
    out = []
    for system, zones in raw.items():
        if not isinstance(zones, (list, str)):
            continue
        if isinstance(zones, str):
            zones = re.split(r"[,;\s]+", zones)
        clean = tuple(dict.fromkeys(str(z).strip().upper() for z in zones if str(z).strip()))[:60]
        if clean:
            out.append((str(system)[:20], clean))
    return tuple(out[:20])


# ---------------------------------------------------------------------------
#  HTTP
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    app: WebApp  # nastaví ``make_server``
    server_version = "Vyhledavac/2"

    def log_message(self, fmt: str, *args: Any) -> None:  # tichý log
        log.debug("%s - %s", self.address_string(), fmt % args)

    # ---- pomůcky -------------------------------------------------------------
    def _json(self, payload: Any, status: int = 200) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _download(self, text: str, name: str) -> None:
        data = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if length <= 0 or length > MAX_BODY_BYTES:
            return {}
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _session(self, sid: str) -> SearchSession | None:
        return self.app.sessions.get(sid)

    def _calendar(self, cid: str) -> CalendarSession | None:
        return getattr(self.app, "calendars", {}).get(cid)

    # ---- GET -----------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 - jméno dané http.server
        self.app.touch()
        path = self.path.split("?", 1)[0]
        if path == "/api/meta":
            return self._json(self.app.meta())
        if path == "/api/mcp-config":
            from .. import mcp

            return self._json(mcp.build_client_configs())
        if path == "/api/ping":
            return self._json({"ok": True, "version": version.fingerprint()})
        if path == "/api/stations":
            params = urllib.parse.parse_qs(self.path.partition("?")[2])
            q = (params.get("q") or [""])[0][:80]
            try:
                limit = max(1, min(30, int((params.get("limit") or ["10"])[0])))
            except ValueError:
                limit = 10
            want_addr = (params.get("addresses") or ["0"])[0] in ("1", "true", "yes")
            places = (self.app.suggest_places(q, limit, include_addresses=want_addr)
                      if hasattr(self.app, "suggest_places") else stations.suggest(q, limit))
            return self._json({"q": q, "places": places})
        if path == "/api/offers":
            from .. import eu_tickets

            params = urllib.parse.parse_qs(self.path.partition("?")[2])
            country = (params.get("country") or [""])[0][:4] or None
            ticket_type = (params.get("type") or [""])[0][:30] or None
            q = (params.get("q") or [""])[0][:100] or None
            origin = (params.get("from") or [""])[0][:100] or None
            destination = (params.get("to") or [""])[0][:100] or None
            age_raw = (params.get("age") or [""])[0]
            try:
                age = max(0, min(120, int(age_raw))) if age_raw != "" else None
            except ValueError:
                age = None
            try:
                pax_n = max(1, min(9, int((params.get("passengers") or ["1"])[0])))
            except ValueError:
                pax_n = 1
            try:
                limit = max(1, min(200, int((params.get("limit") or ["60"])[0])))
            except ValueError:
                limit = 60
            date_raw = (params.get("date") or [""])[0]
            when = None
            if date_raw:
                try:
                    when = dt.datetime.combine(dt.date.fromisoformat(date_raw[:10]), dt.time(12, 0), tzinfo=DEFAULT_TZ)
                except ValueError:
                    when = None
            items = eu_tickets.search_catalog(
                country=country,
                ticket_type=ticket_type,
                query_text=q,
                origin=origin,
                destination=destination,
                age=age,
                passengers_count=pax_n,
                when=when,
                limit=limit,
            )
            return self._json({"offers": items, "summary": eu_tickets.catalog_summary()})
        if path.startswith("/api/map-tile/"):
            parts = path.strip("/").split("/")
            if len(parts) == 5:
                try:
                    z, x, y = int(parts[2]), int(parts[3]), int(parts[4].removesuffix(".png"))
                except ValueError:
                    return self._json({"error": "neplatné souřadnice dlaždice"}, 400)
                tile = self.app.fetch_map_tile(z, x, y) if hasattr(self.app, "fetch_map_tile") else None
                if tile is None:
                    self.send_response(HTTPStatus.NO_CONTENT)
                    self.end_headers()
                    return None
                data, ctype = tile
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                self.wfile.write(data)
                return None
            return self._json({"error": "neplatná cesta dlaždice"}, 400)
        if path.startswith("/api/search/") and path.endswith("/diagnostics.txt"):
            session = self._session(path.split("/")[3])
            if session is None:
                return self._json({"error": "neznámé hledání (server mezitím restartoval?)"}, 404)
            params = urllib.parse.parse_qs(self.path.partition("?")[2])
            ui = (params.get("ui") or [""])[0][:20000]
            text = diagnostics.report(session, version.describe(), ui, str(log_path()))
            return self._download(text, diagnostics.filename(session.query))
        if path.startswith("/api/search/") and path.endswith("/trace"):
            session = self._session(path.split("/")[3])
            if session is None:
                return self._json({"error": "neznámé hledání"}, 404)
            return self._json({"trace": list(session.trace)[-3000:]})
        if path.startswith("/api/search/") and path.endswith("/events"):
            session = self._session(path.split("/")[3])
            if session is None:
                return self._json({"error": "neznámé hledání"}, 404)
            return self._stream(session)
        if path.startswith("/api/calendar/") and path.endswith("/events"):
            cal = self._calendar(path.split("/")[3])
            if cal is None:
                return self._json({"error": "neznámý cenový kalendář"}, 404)
            return self._stream(cal)
        return self._static(path)

    def _static(self, path: str) -> None:
        name = "index.html" if path in ("", "/") else path.lstrip("/")
        target = (STATIC / name).resolve()
        if STATIC.resolve() not in target.parents or not target.is_file():
            return self._json({"error": "nenalezeno"}, 404)
        data = target.read_bytes()
        kind = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if kind.startswith("text/") or kind in ("application/javascript",):
            kind += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _stream(self, session: Any) -> None:
        """Server-Sent Events: po každé změně celý stav hledání / kalendáře."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        # Proud nemá délku – jeho konec ohlásí až zavření spojení.
        self.close_connection = True
        sent = 0
        try:
            while True:
                with session.cond:
                    session.cond.wait_for(lambda: session.version > sent, timeout=15)
                    version, snapshot, done = session.version, session.snapshot, session.done
                self.app.touch()
                if version > sent:
                    self.wfile.write(f"data: {snapshot}\n\n".encode("utf-8"))
                    sent = version
                    if done:
                        break
                else:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    # ---- POST ----------------------------------------------------------------
    def do_POST(self) -> None:  # noqa: N802
        self.app.touch()
        path = self.path.split("?", 1)[0]
        if path == "/api/search":
            try:
                session = self.app.start_search(self._body())
            except ValueError as exc:
                return self._json({"error": str(exc)}, 400)
            return self._json({"id": session.id})
        if path.startswith("/api/search/") and path.endswith("/cancel"):
            session = self._session(path.split("/")[3])
            if session is not None:
                self.app.cancel(session)
            return self._json({"ok": True})
        if path == "/api/calendar":
            try:
                cal = self.app.start_calendar(self._body())
            except ValueError as exc:
                return self._json({"error": str(exc)}, 400)
            return self._json({"id": cal.id})
        if path.startswith("/api/calendar/") and path.endswith("/cancel"):
            cal = self._calendar(path.split("/")[3])
            if cal is not None:
                self.app.cancel(cal)
            return self._json({"ok": True})
        if path == "/api/route-map":
            body = self._body()
            legs = body.get("legs")
            if not isinstance(legs, list) or not legs:
                return self._json({"error": "Chybí úseky trasy."}, 400)
            try:
                data = self.app.build_route_map(legs)
            except Exception as exc:  # noqa: BLE001
                log.warning("sestavení mapy trasy selhalo: %s", exc)
                return self._json({"error": f"Mapu trasy se nepodařilo načíst: {exc}"}, 502)
            return self._json(data)
        if path == "/api/settings/mapy-key":
            from .. import mapy

            body = self._body()
            key = str(body.get("apiKey") or "").strip()
            mapy.save_api_key(key or None)
            return self._json({"ok": True, "mapy": mapy.key_status()})
        if path == "/api/shutdown" and self.headers.get("X-Vyhledavac") == "restart":
            # Spouštěč nové verze žádá starý server, ať uvolní port.
            log.info("ukončuji se kvůli nové verzi programu")
            self._json({"ok": True})
            threading.Thread(target=self.app.shutdown, daemon=True).start()
            return None
        return self._json({"error": "nenalezeno"}, HTTPStatus.NOT_FOUND)


def make_server(app: WebApp, port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app})
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    except OSError:
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)   # port je obsazený
    server.daemon_threads = True
    return server


def _running_version(port: int) -> str | None:
    """Otisk kódu serveru, který už běží na portu (druhé spuštění); ``None`` = neběží.

    Starší server bez otisku vrací ``""``.
    """
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1.5) as r:
            data = json.loads(r.read())
    except Exception:
        return None
    return str(data.get("version") or "") if data.get("ok") is True else None


def _stop_old(port: int) -> bool:
    """Požádá starý server o ukončení a počká, až uvolní port."""
    import urllib.request

    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/shutdown", data=b"{}", method="POST",
                                     headers={"X-Vyhledavac": "restart", "Content-Type": "application/json"})
    try:
        urllib.request.urlopen(request, timeout=3).close()
    except Exception:
        pass
    for _ in range(40):
        if _running_version(port) is None:
            return True
        time.sleep(0.25)
    return False


def _watchdog(app: WebApp, server: ThreadingHTTPServer, idle: float) -> None:
    while True:
        time.sleep(5)
        with app.lock:
            busy = (any(not s.done for s in app.sessions.values())
                    or any(not c.done for c in getattr(app, "calendars", {}).values()))
        if not busy and time.monotonic() - app.last_seen > idle:
            log.info("prohlížeč se %.0f s neozval, končím", idle)
            server.shutdown()
            return


def _warm_stations() -> None:
    db = stations.database()
    if db is not None:
        db._prefix_index()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m vyhledavac.web",
                                     description="Webové rozhraní vyhledávače spojů.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true", help="neotvírat prohlížeč")
    parser.add_argument("--idle", type=float, default=IDLE_SHUTDOWN,
                        help="ukončit po N s bez prohlížeče (0 = nikdy)")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    running = _running_version(args.port)
    if running is not None:
        url = f"http://127.0.0.1:{args.port}/"
        if running == version.fingerprint():
            log.info("server už běží – otevírám %s", url)
            if not args.no_browser:
                webbrowser.open(url)
            return
        # Na portu běží server se starým kódem (třeba z doby před ``git pull``)
        # – ukončit ho, jinak by prohlížeč dál ukazoval starou verzi.
        log.info("na portu běží starší verze programu – vyměňuji ji za novou")
        if not _stop_old(args.port):
            log.warning("starý server se neukončil, nová verze poběží na jiném portu")

    # Databázi zastávek i index našeptávače načíst hned – první písmeno pak nečeká.
    threading.Thread(target=_warm_stations, daemon=True).start()
    app = WebApp()
    server = make_server(app, args.port)
    app.shutdown = server.shutdown
    info = version.describe()
    log.info("verze: větev %s, commit %s, otisk %s", info.get("branch", "?"), info.get("commit", "?"),
             info["fingerprint"])
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    log.info("Vyhledávač spojů běží na %s", url)
    if args.idle > 0:
        threading.Thread(target=_watchdog, args=(app, server, args.idle), daemon=True).start()
    if not args.no_browser:
        threading.Timer(0.4, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        app.runner.stop()


if __name__ == "__main__":
    main()
