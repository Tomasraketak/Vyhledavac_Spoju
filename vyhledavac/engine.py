"""Vyhledávací engine.

Orchestruje dopravce, filtry a travel hacky. Klíčové vlastnosti:

* **asyncio místo procesů.** Původní kód spouštěl ``ProcessPoolExecutor``
  se šesti procesy, z nichž každý startoval vlastní prohlížeč. Scraping je
  ale čekání na síť, ne výpočet – async zvládne totéž v jednom procesu,
  bez nutnosti picklovat data a bez rizika, že se GUI rozsype.
* **Izolace chyb.** Každý dopravce běží ve vlastní úloze a jeho selhání se
  zaznamená do ``ProviderResult``. Jeden rozbitý dopravce nikdy neshodí
  hledání ani nezmizí bez upozornění.
* **Průběžné výsledky.** Přes ``on_partial`` dostane UI výsledky hned,
  jak dorazí první dopravce. Pomalý dopravce navíc může přes
  ``on_progress`` posílat mezistavy (jízdní řád hned, ceny postupně).
* **Sdílená cache dotazů** – travel hacky se hodně doptávají na dílčí
  úseky a bez toho by se stejný dotaz posílal opakovaně.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from decimal import Decimal
from typing import Any, Awaitable, Callable, Iterable, Sequence

from .cache import Cache, get_cache
from .filters.base import Filter, FilterPipeline
from .hacks.base import TravelHack
from .memory import JourneyMemory
from .models import Journey, ProviderResult, SearchQuery, SearchResult, sort_journeys
from .money import CurrencyConverter, get_converter
from .providers.base import Provider, build_providers
from .registry import HACKS, PROVIDERS, load_plugins

log = logging.getLogger(__name__)

PartialCallback = Callable[[ProviderResult], None]
#: Jméno hacku, co zatím našel a jestli už doběhl.
HackCallback = Callable[[str, list[Journey], bool], None]
#: Po tolika odpovědích se spoji, ale bez jediné ceny, se prodejce na dílčí
#: úseky dál neptáme – pro výpočet úspory jsou k ničemu (ÖBB bez cen).
UNPRICED_LIMIT = 3


#: Zdroje, kterých se engine ptá u cesty po jednom městě (MHD).
CITY_SOURCES = {"IDS", "MHD", "Transitous"}
#: Rychlé zdroje jízdních řádů – v režimu ``connections_only`` (bez cen)
#: stačí tyhle; e-shopy prodejců a prohlížečové scrapery se přeskočí.
TIMETABLE_SOURCES = {"IDS", "Plánovač", "Transitous", "MHD", "ÖBB", "TCDD"}
#: Celé hledání (dopravci + hacky) by mělo skončit do tolika sekund…
SEARCH_BUDGET = 175.0
#: … u dlouhé cesty přes několik zemí (Třeboň → Londýn, Oslo) víc: jízdenky se
#: skládají z mnoha kusů a s krátkým limitem zůstávala většina spojů bez ceny.
SEARCH_BUDGET_LONG = 270.0
LONG_TRIP_KM = 900.0
#: … ale hacky mají po doběhnutí dopravců vždy aspoň tolik času na nové dotazy;
#: po vypršení už odpovídají jen z paměti (dotazy, které už přišly).
HACK_MIN_TIME = 45.0
#: Hack, který ani pak neskončí (čeká na dlouhý dotaz), se po téhle rezervě ukončí.
HACK_GRACE = 25.0
#: Pořadí hacků (viz ``SearchEngine.build``) – běží souběžně, podle něj se řadí výsledky.
HACK_ORDER = ("idos_complete", "ids_ticket", "obb_partial", "split_ticket", "hub_transfer", "hidden_city",
              "cd_europe_beyond", "cd_europe_border", "regional_pass", "night_train")


class SearchEngine:
    """Spojuje dopravce, filtry a hacky do jednoho hledání."""

    def __init__(
        self,
        providers: Sequence[Provider] | None = None,
        *,
        filters: FilterPipeline | Sequence[Filter] | None = None,
        hacks: Sequence[TravelHack] = (),
        cache: Cache | None = None,
        converter: CurrencyConverter | None = None,
        concurrency: int = 16,
        provider_timeout: float = 90.0,
        skip_browser_in_hacks: bool = True,
        memory: JourneyMemory | None = None,
    ) -> None:
        load_plugins()
        self.cache = cache or get_cache()
        self.converter = converter or get_converter()
        self.providers = list(providers) if providers is not None else []
        if isinstance(filters, FilterPipeline):
            self.pipeline = filters
        else:
            self.pipeline = FilterPipeline(filters or [])
        self.hacks = list(hacks)
        self.concurrency = concurrency
        #: Krátkodobá paměť výsledků (``None`` = vždy se ptát dopravce).
        self.memory = memory
        self.provider_timeout = provider_timeout
        self.skip_browser_in_hacks = skip_browser_in_hacks
        self._semaphore = asyncio.Semaphore(concurrency)
        self._leg_cache: dict[tuple, list[Journey]] = {}
        self._leg_locks: dict[tuple, asyncio.Lock] = {}
        #: Dopravci, kteří při hledání úseků hlásili blokaci – dál se jich neptáme.
        self._leg_blocked: set[str] = set()
        #: Kolik odpovědí se spoji, ale bez ceny, prodejce dal (``-1`` = ceny umí).
        self._leg_unpriced: dict[str, int] = {}
        #: Prodejci, které hack výslovně chce (``only``), i když je uživatel nezapnul
        #: (ZSSK ve výchozím výběru není) – jen pro dotazy hacků.
        self._helpers: dict[str, Provider] = {}
        self._skipped: set[str] = set()
        #: Do kdy (``time.monotonic``) smějí hacky klást nové dotazy.
        self._hack_deadline: float | None = None

    # ---- tovární metody ------------------------------------------------------
    @classmethod
    def build(
        cls,
        provider_names: Sequence[str],
        *,
        filter_spec: Sequence[Any] = (),
        hack_names: Sequence[str] = (),
        provider_options: dict[str, dict[str, Any]] | None = None,
        cache: Cache | None = None,
        **kwargs: Any,
    ) -> "SearchEngine":
        load_plugins()
        cache = cache or get_cache()
        converter = get_converter()
        providers = build_providers(
            provider_names, options=provider_options, cache=cache, converter=converter
        )
        pipeline = FilterPipeline.from_spec(list(filter_spec))
        hacks: list[TravelHack] = []
        # Hacky běží souběžně a dílčí dotazy sdílí přes cache; pořadí určuje
        # jen pořadí jejich výsledků.
        hack_names = sorted(dict.fromkeys(hack_names),
                            key=lambda n: HACK_ORDER.index(n) if n in HACK_ORDER else len(HACK_ORDER))
        for name in hack_names:
            hack_cls = HACKS.try_get(name)
            if hack_cls is None:
                log.error("neznámý hack %r (dostupné: %s)", name, ", ".join(HACKS.names()))
                continue
            hacks.append(hack_cls())
        return cls(providers, filters=pipeline, hacks=hacks,
                   cache=cache, converter=converter, **kwargs)

    # ---- hlavní běh ----------------------------------------------------------
    async def search(
        self,
        query: SearchQuery,
        *,
        on_partial: PartialCallback | None = None,
        on_progress: PartialCallback | None = None,
        on_hack: HackCallback | None = None,
        sort_by: str = "departure",
        enable_hacks: bool = True,
        fresh: bool = False,
        budget: float | None = None,
    ) -> SearchResult:
        """``fresh``: přímé spoje zjistit znovu, i když je paměť zná.
        ``budget``: skončit nejpozději za tolik sekund s tím, co je (MCP klienti
        delší volání utnou); co se nestihlo, je v ``result.unfinished``."""
        if query.has_access:
            from . import door_to_door

            return await door_to_door.search_door_to_door(
                self,
                query,
                on_partial=on_partial,
                on_progress=on_progress,
                sort_by=sort_by,
                enable_hacks=enable_hacks,
            )
        started = time.monotonic()
        if not query.connections_only:
            await self.converter.load()

        result = SearchResult(query=query)
        from . import city

        city_trip = city.trip(query.origin, query.destination)
        skipped_reasons: dict[str, str] = {}
        if city_trip is not None:
            # cesta MHD po jednom městě: dálkoví dopravci by vrátili „Praha → Praha“ nesmysly
            self._skipped = {p.name for p in self.providers if p.name not in CITY_SOURCES}
            reason = f"cesta po městě ({city_trip.city}) – ptáme se jen zdrojů MHD"
            skipped_reasons = {name: reason for name in self._skipped}
        else:
            self._skipped = self._domestic_skips(query)
            reason = "cesta je jen po Česku – tento zdroj se ptá jen na zahraničí"
            skipped_reasons = {name: reason for name in self._skipped}
            for name, why in self._route_skips(query).items():
                skipped_reasons.setdefault(name, why)
        if query.connections_only:
            # Pokud má výběr alespoň jeden rychlý zdroj jízdních řádů (IDOS,
            # Plánovač, Transitous, ÖBB HAFAS…), přeskočíme e-shopy prodejců –
            # hledání pak trvá sekundy místo minut. Když uživatel zvolil jen
            # konkrétního dopravce mimo jízdní řády, necháme ho doběhnout (bez cen).
            candidates = [p for p in self.providers if p.name not in skipped_reasons]
            if any(p.name in TIMETABLE_SOURCES for p in candidates):
                tt_reason = "režim pouze spojení (bez cen) – stačí jízdní řády"
                for p in candidates:
                    if p.name not in TIMETABLE_SOURCES:
                        skipped_reasons[p.name] = tt_reason
                        self._skipped.add(p.name)
        for name in sorted(skipped_reasons):
            skipped = ProviderResult(provider=name, skipped=True, error=skipped_reasons[name])
            if on_partial is not None:
                try:
                    on_partial(skipped)
                except Exception:
                    log.exception("callback on_partial selhal")
        active = [p for p in self.providers if p.name not in skipped_reasons]

        def timely(tell: PartialCallback | None) -> PartialCallback | None:
            return None if tell is None else lambda answer: tell(on_time(answer, query))

        direct = await self._run_providers(query, on_partial=timely(on_partial),
                                           on_progress=timely(on_progress), providers=active,
                                           cap=None if budget is None else budget * 0.55, fresh=fresh)
        direct = [on_time(answer, query) for answer in direct]
        result.extend(direct)
        for answer in direct:
            self._note_prices(answer)
        from .trace import trace

        slowest = sorted((r for r in direct if r.elapsed), key=lambda r: -r.elapsed)[:4]
        trace(f"⏱ dopravci: {time.monotonic() - started:.0f} s (nejdéle "
              + ", ".join(f"{r.provider} {r.elapsed:.0f} s" for r in slowest) + ")")

        if enable_hacks and self.hacks and city_trip is None and not query.connections_only:
            base = [j for r in direct for j in r.journeys]
            deadline = max(started + search_budget(query) - HACK_GRACE, time.monotonic() + HACK_MIN_TIME)
            grace = HACK_GRACE
            if budget is not None:
                grace = budget * 0.12
                deadline = min(deadline, started + budget - grace)
            hacked = await self._run_hacks(query, base, deadline, on_hack, grace, result.unfinished)
            if hacked:
                result.journeys.extend(hacked)
                result.journeys = drop_priced_duplicates(result.journeys)

        # Řadíme *před* filtry: jinak by filtr ``limit`` uřízl náhodnou
        # pětici a teprve ji seřadil – "5 nejlevnějších" by nebylo nejlevnějších.
        effective_sort = "departure" if query.connections_only and sort_by == "price" else sort_by
        result.journeys = sort_journeys(result.journeys, by=effective_sort)
        result.journeys = self.pipeline.apply(result.journeys, query)
        # Deduplikace pracuje přes slovník a pořadí nezachovává, proto znovu.
        result.journeys = sort_journeys(result.journeys, by=effective_sort)
        if query.round_trip and not query.connections_only:
            from . import round_trip

            round_trip.annotate(result.journeys, query)

        if not query.connections_only:
            try:
                from . import eu_tickets

                result.offers = eu_tickets.match_offers(query, result.journeys)
            except Exception:  # noqa: BLE001 - katalog slev nesmí shodit hledání
                log.debug("katalog evropských slev selhal", exc_info=True)

        log.info(
            "hledání hotovo za %.1fs: %d spojů, %d dopravců selhalo",
            time.monotonic() - started,
            len(result.journeys),
            len(result.failed_providers),
        )
        return result

    def _domestic_skips(self, query: SearchQuery) -> set[str]:
        """Dopravci, na které se u vnitrostátní cesty po Česku nemá cenu ptát."""
        international = {p.name for p in self.providers if getattr(p, "international_only", False)}
        if not international:
            return set()
        from . import stations          # databáze zastávek se načítá líně

        return international if stations.is_domestic(query.origin, query.destination) else set()

    def _route_skips(self, query: SearchQuery) -> dict[str, str]:
        """Dopravci, kteří prokazatelně neobsluhují přímou trasu ``origin → destination``.

        Na rozdíl od ``_skipped`` se týká jen přímého hledání – travel hacky se
        těchto dopravců dál mohou zeptat na dílčí úseky (např. SŽ po Slovinsku
        u cesty Praha → Lublaň).
        """
        from . import geo, stations

        out: dict[str, str] = {}
        origin_c, dest_c = geo.country_of(query.origin), geo.country_of(query.destination)
        leaves_cz = geo.leaves_czechia(query.origin, query.destination)
        origin_cs = (stations.countries_for(query.origin) or {origin_c}) if origin_c else set()
        dest_cs = (stations.countries_for(query.destination) or {dest_c}) if dest_c else set()
        both_known = bool(origin_cs and dest_cs)
        both_cs = origin_cs | dest_cs

        for p in self.providers:
            if p.name in self._skipped:
                continue
            if p.name == "MHD":
                out[p.name] = "jen MHD po jednom městě"
                continue
            if leaves_cz and p.name in ("Bileto", "Arriva", "OneTicket"):
                out[p.name] = "jen cesty po Česku"
                continue
            if not both_known:
                continue
            if p.name == "ZSSK":
                if "SK" not in both_cs:
                    out[p.name] = "mimo oblast dopravce"
                continue
            served = set(getattr(p, "countries", ()) or ())
            if not getattr(p, "international_only", False) or not served:
                continue
            home = set(getattr(p, "home", ()) or ())
            if home and not (both_cs & home):
                out[p.name] = "mimo oblast dopravce"
            elif not (origin_cs & served) or not (dest_cs & served):
                out[p.name] = "mimo oblast dopravce"
        return out

    async def _run_providers(
        self,
        query: SearchQuery,
        *,
        on_partial: PartialCallback | None = None,
        on_progress: PartialCallback | None = None,
        providers: Sequence[Provider] | None = None,
        cap: float | None = None,
        fresh: bool = False,
    ) -> list[ProviderResult]:
        providers = self.providers if providers is None else providers
        if not providers:
            log.warning("není vybrán žádný dopravce")
            return []

        async def one(provider: Provider) -> ProviderResult:
            # Dopravce, který ceny prokliká přes nákupní formulář (ZSSK),
            # potřebuje víc času než API – limit si může zvýšit sám.
            limit = max(self.provider_timeout, getattr(provider, "min_timeout", 0.0))
            if cap is not None:          # dotaz hacku nesmí přetáhnout jeho čas
                limit = min(limit, cap)
            latest: list[ProviderResult] = []

            def progress(partial: ProviderResult) -> None:
                latest[:] = [partial]
                if on_progress is not None:
                    try:
                        on_progress(partial)
                    except Exception:
                        log.exception("callback on_progress selhal")

            async with self._semaphore:
                try:
                    asked = query if getattr(provider, "czech_names", False) else local_query(query)
                    run = lambda: provider.run(asked, progress)      # noqa: E731
                    answer = run() if self.memory is None else self.memory.ask(provider.name, asked, run, fresh)
                    return await asyncio.wait_for(answer, timeout=limit)
                except asyncio.TimeoutError:
                    log.warning("%s: překročen časový limit %.0fs", provider.name, limit)
                    if latest and latest[0].journeys:
                        # Co už dopravce průběžně poslal, nezahodíme.
                        kept = latest[0]
                        return ProviderResult(
                            provider=provider.name, journeys=kept.journeys,
                            elapsed=limit,
                            notes=kept.notes + [f"časový limit {limit:.0f}s vypršel – "
                                                "výsledek není úplný"],
                        )
                    return ProviderResult(
                        provider=provider.name,
                        error=f"časový limit {limit:.0f}s vypršel",
                    )

        results: list[ProviderResult] = []
        tasks = [asyncio.create_task(one(p)) for p in providers]
        try:
            for finished in asyncio.as_completed(tasks):
                provider_result = await finished
                results.append(provider_result)
                if on_partial is not None:
                    try:
                        on_partial(provider_result)
                    except Exception:
                        log.exception("callback on_partial selhal")
        finally:
            # zrušené hledání se dopravců dál neptá (dřív dotazy dobíhaly na pozadí,
            # zdržovaly další hledání a padaly na už zavřeném spojení)
            await _stop(tasks)
        return results

    # ---- travel hacky --------------------------------------------------------
    async def _run_hacks(self, query: SearchQuery, base: list[Journey],
                         deadline: float | None = None,
                         on_hack: HackCallback | None = None, grace: float | None = None,
                         unfinished: list[str] | None = None) -> list[Journey]:
        """Hacky běží souběžně (dílčí dotazy sdílí přes ``_leg_search``).

        Do ``deadline`` smějí klást nové dotazy, pak dostávají jen odpovědi,
        které už engine zná – dopočítají, co jde, a skončí. Hack, který ani
        potom nedoběhne do ``HACK_GRACE`` sekund, se ukončí bez výsledku.
        """
        if not base:
            return []

        from .trace import trace

        self._hack_deadline = deadline

        so_far: dict[str, list[Journey]] = {}

        def tell(hack: TravelHack, journeys: list[Journey], done: bool) -> None:
            journeys = [j for j in journeys if j.departure >= query.departure]
            so_far[hack.name] = list(journeys)
            if on_hack is not None:
                try:
                    on_hack(hack.name, journeys, done)
                except Exception:
                    log.exception("callback on_hack selhal")

        async def one(hack: TravelHack) -> list[Journey]:
            started = time.monotonic()
            hack.publish = lambda journeys: tell(hack, journeys, False)
            try:
                found = [j for j in await hack.find(query, base, self._leg_search) or []
                         if j.departure >= query.departure]
                tell(hack, found, True)
                return found
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("hack %s selhal", hack.name)
                return []
            finally:
                trace(f"⏱ hack {hack.name}: {time.monotonic() - started:.0f} s")

        tasks = {asyncio.create_task(one(hack)): hack for hack in self.hacks}
        limit = None if deadline is None else max(1.0, deadline - time.monotonic()) + (HACK_GRACE if grace is None else grace)
        try:
            done, pending = await asyncio.wait(tasks, timeout=limit)
            for task in pending:
                trace(f"⚠ hack {tasks[task].name} nestihl doběhnout – ukončen")
        finally:
            await _stop(tasks)          # i při zrušeném hledání – ať nejdou další dotazy
        found: list[Journey] = []
        for task, hack in tasks.items():          # pořadí podle HACK_ORDER, ne podle doběhnutí
            if task in done and not task.cancelled() and task.exception() is None:
                produced = task.result()
                if produced:
                    log.info("hack %s našel %d variant", hack.name, len(produced))
                    found.extend(produced)
            elif task in pending:
                # nestihl to, ale co už průběžně ocenil, platí
                found.extend(so_far.get(hack.name, ()))
                if unfinished is not None:
                    unfinished.append(hack.name)
        self._hack_deadline = None
        return found

    def hack_time_left(self) -> float | None:
        """Kolik sekund ještě smějí hacky klást nové dotazy (``None`` = bez limitu)."""
        if self._hack_deadline is None:
            return None
        return self._hack_deadline - time.monotonic()

    async def _leg_search(self, query: SearchQuery, *, allow_browser: bool = False,
                          only: Sequence[str] | None = None) -> list[Journey]:
        """Hledání dílčího úseku pro hacky – s deduplikací souběžných dotazů.

        ``only`` omezí dotaz na vybrané dopravce (např. jen ČD kvůli Včasné
        jízdence Evropa) – šetří dotazy a riziko zablokování.
        """
        key = (query.origin.lower(), query.destination.lower(),
               query.departure.isoformat(), query.passengers, query.modes,
               query.regional_only, allow_browser, tuple(sorted(only or ())))
        if key in self._leg_cache:
            return self._leg_cache[key]

        lock = self._leg_locks.setdefault(key, asyncio.Lock())
        async with lock:
            if key in self._leg_cache:
                return self._leg_cache[key]
            left = self.hack_time_left()
            if left is not None and left <= 0:
                if not getattr(self, "_time_out_noted", False):
                    from .trace import trace

                    self._time_out_noted = True
                    trace("⌛ čas na nové dotazy vypršel – dál jen z odpovědí, které už přišly")
                return []            # čas hacků vypršel – jen odpovědi, které už přišly
            # Na dílčí úseky pouštíme jen dopravce, kteří vracejí ceny –
            # jízdní řád bez ceny je pro výpočet úspory k ničemu. Zároveň
            # vynecháme ty, co potřebují prohlížeč: hacků je hodně a každý
            # start prohlížeče by trval déle než celé hledání.
            skipped = self._skipped | self._leg_blocked
            if not query.regional_only:      # u regionálních tras jde o spoje, ceny dodá síťová jízdenka
                skipped |= {n for n, count in self._leg_unpriced.items() if count >= UNPRICED_LIMIT}
            sellers = [
                p for p in [*self.providers, *self._helpers_for(only, allow_browser)]
                if p.provides_prices and p.name not in skipped
                and (allow_browser or not (p.needs_browser and self.skip_browser_in_hacks))
                and (p.name in (only or ()) or (not only and getattr(p, "hack_legs", True)))
            ]
            if not sellers:
                self._leg_cache[key] = []
                return []
            cap = None if left is None else max(15.0, left + HACK_GRACE / 2)
            results = await self._run_providers(query, providers=sellers, cap=cap)
            from .trace import trace

            for r in results:
                if r.error and not r.not_served:
                    trace(f"! {r.provider}: {r.error}"
                          + (" – na další úseky se ho už neptám" if r.blocked else ""))
                if r.blocked:
                    self._leg_blocked.add(r.provider)
                if not query.regional_only:
                    self._note_prices(r)
            journeys = [j for r in results for j in r.journeys]
            self._leg_cache[key] = journeys
            return journeys

    def _note_prices(self, result: ProviderResult) -> None:
        if not result.journeys or self._leg_unpriced.get(result.provider) == -1:
            return
        if any(j.price is not None for j in result.journeys):
            self._leg_unpriced[result.provider] = -1
        else:
            self._leg_unpriced[result.provider] = self._leg_unpriced.get(result.provider, 0) + 1

    def _helpers_for(self, only: Sequence[str] | None, allow_browser: bool) -> list[Provider]:
        """Pomocní prodejci pro hack: ti z ``only``, kteří v hledání chybí."""
        have = {p.name for p in self.providers}
        missing = [n for n in only or () if n not in have and n in PROVIDERS]
        out = []
        for name in missing:
            if name not in self._helpers:
                if PROVIDERS.get(name).needs_browser and not allow_browser:
                    continue
                self._helpers[name] = build_providers([name], cache=self.cache, converter=self.converter)[0]
            out.append(self._helpers[name])
        return out

    async def aclose(self) -> None:
        await asyncio.gather(
            *(p.aclose() for p in [*self.providers, *self._helpers.values()]), return_exceptions=True
        )

    async def __aenter__(self) -> "SearchEngine":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()


async def _stop(tasks: Iterable[asyncio.Task]) -> None:
    """Zruší nedoběhlé úlohy a počká, až opravdu skončí."""
    pending = [t for t in tasks if not t.done()]
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


def search_budget(query: SearchQuery) -> float:
    """Časový rozpočet hledání – u dlouhých mezinárodních cest delší."""
    from . import geo

    try:
        distance = geo.trip_km(query.origin, query.destination)
    except Exception:  # noqa: BLE001 - odhad vzdálenosti nesmí shodit hledání
        distance = None
    return SEARCH_BUDGET_LONG if distance is not None and distance >= LONG_TRIP_KM else SEARCH_BUDGET


def local_query(query: SearchQuery) -> SearchQuery:
    """Dotaz s místními jmény zahraničních měst („Lublaň“ → „Ljubljana“)."""
    from . import stations

    origin, destination = stations.provider_name(query.origin), stations.provider_name(query.destination)
    if (origin, destination) == (query.origin, query.destination):
        return query
    return dataclasses.replace(query, origin=origin, destination=destination)


def on_time(answer: ProviderResult, query: SearchQuery) -> ProviderResult:
    """Bez spojů, které odjíždějí dřív, než uživatel chce. FlixBus vrací celý den
    a „nejlevnější“ by jel ve 4:15 při hledání od 8:00. Dopravce sám je nevyhazuje:
    hackům se hodí spoj o pár minut dřív, než jede plánovaný úsek."""
    kept = [j for j in answer.journeys if j.departure >= query.departure]
    return answer if len(kept) == len(answer.journeys) else dataclasses.replace(answer, journeys=kept)


def drop_priced_duplicates(journeys: list[Journey]) -> list[Journey]:
    """Spoj z IDOS schová, když ho hack ocenil (stejné časy i úseky) – bez ceny
    vždy, s cenou IDS jen tehdy, když hack našel levnější jízdenky."""
    def key(j: Journey) -> tuple:
        return (j.departure, j.arrival, tuple(leg.line for leg in j.legs))

    priced: dict[tuple, Decimal] = {}
    for j in journeys:
        if j.is_hack and j.price is not None:
            priced[key(j)] = min(j.price, priced.get(key(j), j.price))
    return [j for j in journeys
            if not (j.provider == "IDS" and key(j) in priced
                    and (j.price is None or priced[key(j)] < j.price))]


def available_providers() -> list[str]:
    load_plugins()
    return PROVIDERS.names()
