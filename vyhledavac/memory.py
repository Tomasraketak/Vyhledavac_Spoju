"""Hodinová paměť výsledků dopravců – společná pro web, MCP, příkazovou řádku i okno.

Lidé hledají totéž opakovaně: přepnou řazení, přidají dopravce, vrátí se
zpátky, zapnou hack. Bez paměti by každé takové hledání znovu obešlo všechny
dopravce. ``JourneyMemory``:

* odpověď mladší než ``ttl`` (hodina) vrátí hned, bez jediného dotazu,
  a výsledek nese poznámku o stáří; kdo chce cenu právě teď, hledá s ``fresh``;
* odpovědi leží i na disku (``DiskStore``), takže přežijí vypnutí programu
  a co našel web, nemusí Claude přes MCP hledat znovu;
* dva stejné dotazy naráz (dvě karty prohlížeče) pošle jen jednou, druhý
  počká na výsledek prvního;
* chyby a prázdné odpovědi si **nepamatuje** – příští hledání to zkusí znovu
  (kromě „nejezdí tam“, to za hodinu platí pořád).

Uložené spoje se vydávají jako kopie: engine i hacky si je smějí měnit.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import enum
import hashlib
import io
import logging
import pickle
import sqlite3
import threading
import time
import zlib
from collections import OrderedDict
from pathlib import Path
from typing import Any, Awaitable, Callable, Hashable

from . import cache
from .models import ProviderResult, SearchQuery

log = logging.getLogger(__name__)

TTL = 60 * 60.0
MAX_ENTRIES = 400
#: Kolik odpovědí nejvýš drží soubor na disku (jedno hledání jich má do pár set).
MAX_STORED = 5000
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


def _stable(value: Any) -> str:
    """Zápis klíče stejný ve všech procesech (pořadí v množině se jinak liší)."""
    if isinstance(value, (set, frozenset)):
        return "{" + ",".join(sorted(map(_stable, value))) + "}"
    if isinstance(value, (tuple, list)):
        return "(" + ",".join(map(_stable, value)) + ")"
    if dataclasses.is_dataclass(value):
        return _stable([getattr(value, f.name) for f in dataclasses.fields(value)])
    return repr(value)


def _safe_getattr(cls: Any, name: str) -> Any:
    """Náhrada ``getattr`` při čtení – potřebuje ho enum a časové pásmo, nic jiného."""
    if isinstance(cls, enum.EnumMeta):
        return cls[name]
    if name == "_unpickle" and getattr(cls, "__module__", "") == "zoneinfo":
        return cls._unpickle
    raise pickle.UnpicklingError("getattr smí číst jen enum a časové pásmo")


class _SafeUnpickler(pickle.Unpickler):
    """Z disku smí vzniknout jen naše datové třídy a běžné hodnoty."""

    _MODULES = {"datetime", "decimal", "zoneinfo", "vyhledavac.models"}
    _BUILTINS = {"set", "frozenset", "complex", "bytearray"}

    def find_class(self, module: str, name: str) -> Any:
        if (module, name) == ("builtins", "getattr"):
            return _safe_getattr
        if module in self._MODULES and "." not in name or module == "builtins" and name in self._BUILTINS:
            return super().find_class(module, name)
        raise pickle.UnpicklingError(f"nepovolený typ {module}.{name}")


class DiskStore:
    """Odpovědi dopravců v SQLite vedle cache. Chyba disku hledání nikdy neshodí.

    Klíč obsahuje otisk zdrojových souborů: po aktualizaci programu se staré
    odpovědi (třeba s už opravenou chybou) nepoužijí.
    """

    def __init__(self, path: Path | str | None = None) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._broken = False

    def _open(self) -> sqlite3.Connection | None:
        if self._conn is None and not self._broken:
            try:
                path = Path(self._path or cache.DEFAULT_PATH.with_name("odpovedi.sqlite"))
                path.parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(path, check_same_thread=False, timeout=2.0)
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=OFF")
                conn.execute("CREATE TABLE IF NOT EXISTS answers "
                             "(key TEXT PRIMARY KEY, stored REAL NOT NULL, value BLOB NOT NULL)")
                conn.execute("DELETE FROM answers WHERE stored < ?", (time.time() - TTL,))
                conn.execute("DELETE FROM answers WHERE key NOT IN "
                             "(SELECT key FROM answers ORDER BY stored DESC LIMIT ?)", (MAX_STORED,))
                conn.commit()
                self._conn = conn
            except (sqlite3.Error, OSError) as exc:
                log.info("paměť odpovědí na disku nejde použít: %s", exc)
                self._broken = True
        return self._conn

    @staticmethod
    def _key(key: Hashable) -> str:
        from .version import fingerprint

        return hashlib.sha256(f"{fingerprint()}|{_stable(key)}".encode()).hexdigest()

    def get(self, key: Hashable) -> tuple[float, ProviderResult] | None:
        """(stáří v sekundách, odpověď), nebo ``None``."""
        with self._lock:
            conn = self._open()
            if conn is None:
                return None
            try:
                row = conn.execute("SELECT stored, value FROM answers WHERE key=?", (self._key(key),)).fetchone()
                if row is None:
                    return None
                return max(0.0, time.time() - row[0]), _SafeUnpickler(io.BytesIO(zlib.decompress(row[1]))).load()
            except Exception as exc:  # noqa: BLE001 - poškozený záznam = jako by nebyl
                log.info("uloženou odpověď nejde přečíst: %s", exc)
                return None

    def put(self, key: Hashable, result: ProviderResult) -> None:
        with self._lock:
            conn = self._open()
            if conn is None:
                return
            try:
                blob = zlib.compress(pickle.dumps(result, protocol=5), 3)
                conn.execute("INSERT OR REPLACE INTO answers VALUES (?,?,?)", (self._key(key), time.time(), blob))
                conn.commit()
            except Exception as exc:  # noqa: BLE001
                log.info("odpověď nejde uložit: %s", exc)


class JourneyMemory:
    def __init__(self, ttl: float = TTL, max_entries: int = MAX_ENTRIES, disk: DiskStore | None = None) -> None:
        self.disk = disk
        self.ttl = ttl
        self.max_entries = max_entries
        self._items: OrderedDict[Hashable, tuple[float, ProviderResult]] = OrderedDict()
        self._running: dict[tuple[int, Hashable], asyncio.Lock] = {}

    def get(self, key: Hashable) -> ProviderResult | None:
        found = self._items.get(key)
        if found is None or time.monotonic() - found[0] > self.ttl:
            stored = self.disk.get(key) if self.disk is not None else None
            if stored is not None and stored[0] <= self.ttl:
                found = self._items[key] = (time.monotonic() - stored[0], stored[1])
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
        if result.partial or result.skipped:
            return
        # „nejezdí tam“ je odpověď jako každá jiná; výpadek a prázdno zkusíme příště znovu
        if not result.not_served and (result.error or not result.journeys):
            return
        self._items[key] = (time.monotonic(), _copy(result))
        self._items.move_to_end(key)
        if self.disk is not None:
            self.disk.put(key, self._items[key][1])
        while len(self._items) > self.max_entries:
            self._items.popitem(last=False)

    def clear(self) -> None:
        self._items.clear()

    async def ask(self, provider: str, query: SearchQuery,
                  run: Callable[[], Awaitable[ProviderResult]], fresh: bool = False) -> ProviderResult:
        """Výsledek z paměti, nebo z ``run()`` – souběžně nejvýš jednou.

        ``fresh`` se dopravce zeptá vždy a novou odpověď si zapamatuje."""
        key = query_key(provider, query)
        if fresh:
            result = await run()
            self.put(key, result)
            return result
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


#: Společná paměť všech rozhraní; na disku ji sdílí i mezi procesy.
SHARED = JourneyMemory(disk=DiskStore())
