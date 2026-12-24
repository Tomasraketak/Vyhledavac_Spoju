"""Krátkodobá paměť výsledků dopravců – sdílená všemi hledáními v procesu.

Lidé hledají totéž opakovaně: přepnou řazení, přidají dopravce, vrátí se
zpátky, zapnou hack. Bez paměti by každé takové hledání znovu obešlo všechny
dopravce. ``JourneyMemory``:

* odpověď mladší než ``ttl`` (5 minut) vrátí hned, bez jediného dotazu –
  cena se za tu dobu prakticky nemění a výsledek nese poznámku o stáří;
* dva stejné dotazy naráz (dvě karty prohlížeče) pošle jen jednou, druhý
  počká na výsledek prvního;
* chyby a prázdné odpovědi si **nepamatuje** – příští hledání to zkusí znovu.

Uložené spoje se vydávají jako kopie: engine i hacky si je smějí měnit.
"""

from __future__ import annotations

import asyncio
import copy
import time
from collections import OrderedDict
from typing import Any, Awaitable, Callable, Hashable

from .models import ProviderResult, SearchQuery

TTL = 5 * 60.0
MAX_ENTRIES = 400
#: Od jakého stáří na něj upozornit (o pár vteřin starý výsledek je čerstvý).
MENTION_AFTER = 45.0
#: Začátek poznámky u odpovědi z paměti.
MEMORY_NOTE = "výsledek z paměti programu"


def query_key(provider: str, query: SearchQuery) -> Hashable:
    return (provider, query.origin.strip().lower(), query.destination.strip().lower(),
            query.departure.isoformat(), query.window, query.passengers, query.currency,
            query.modes, query.regional_only, query.connections_only, query.price_limit)


def _copy(result: ProviderResult) -> ProviderResult:
    clone = copy.copy(result)
    clone.notes = list(result.notes)
    clone.journeys = []
    for journey in result.journeys:
        item = copy.copy(journey)
        item.legs = [copy.copy(leg) for leg in journey.legs]
        for leg in item.legs:
            leg.stops = list(leg.stops)
        item.fares, item.notes = list(journey.fares), list(journey.notes)
        item.segments, item.raw = list(journey.segments), dict(journey.raw)
        clone.journeys.append(item)
    return clone


class JourneyMemory:
    def __init__(self, ttl: float = TTL, max_entries: int = MAX_ENTRIES) -> None:
        self.ttl = ttl
        self.max_entries = max_entries
        self._items: OrderedDict[Hashable, tuple[float, ProviderResult]] = OrderedDict()
        self._running: dict[tuple[int, Hashable], asyncio.Lock] = {}

    def get(self, key: Hashable) -> ProviderResult | None:
        found = self._items.get(key)
        if found is None:
            return None
        age = time.monotonic() - found[0]
        if age > self.ttl:
            del self._items[key]
            return None
        self._items.move_to_end(key)
        result = _copy(found[1])
        result.elapsed = 0.0
        result.cached = True
        if age >= MENTION_AFTER:
            result.notes.append(f"{MEMORY_NOTE} (před {max(1, round(age / 60))} min)")
        return result

    def put(self, key: Hashable, result: ProviderResult) -> None:
        if result.error or result.partial or result.skipped or not result.journeys:
            return
        self._items[key] = (time.monotonic(), _copy(result))
        self._items.move_to_end(key)
        while len(self._items) > self.max_entries:
            self._items.popitem(last=False)

    def clear(self) -> None:
        self._items.clear()

    async def ask(self, provider: str, query: SearchQuery,
                  run: Callable[[], Awaitable[ProviderResult]]) -> ProviderResult:
        """Výsledek z paměti, nebo z ``run()`` – souběžně nejvýš jednou."""
        key = query_key(provider, query)
        known = self.get(key)
        if known is not None:
            return known
        slot: Any = (id(asyncio.get_running_loop()), key)
        lock = self._running.setdefault(slot, asyncio.Lock())
        try:
            async with lock:
                known = self.get(key)
                if known is not None:
                    return known
                result = await run()
                self.put(key, result)
                return result
        finally:
            if not lock.locked():
                self._running.pop(slot, None)


#: Společná paměť webu, MCP i okenní aplikace.
SHARED = JourneyMemory()
