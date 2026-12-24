"""WESTbahn – rakouský soukromý dopravce (westbahn.at).

Vlaky Vídeň – Linz – Salzburg a dál do Mnichova, Stuttgartu, Innsbrucku,
Bregenze a na jih do Grazu, Klagenfurtu a Villachu. Často levnější než ÖBB.

* **Stanice** jsou v úvodní stránce webu jako JSON (``id``, ``name``,
  ``searchTerms``). „Wien“ (-1) a „München“ (-2) jsou celá města, na která
  API odpoví 400 – ptáme se na skutečná nádraží (``CITY_STATIONS``).
* **Spoje** ``GET /api/v2/itineraries?stid1=1&stid2=8&date=2027-01-20&…``
  vrátí celý den najednou i s cenami v centech: ``lowest_prices`` podle třídy
  a ``legs[].prices`` podle tarifu (WESTSuperpreis = na jeden vlak,
  WESTFlexpreis = plně vratná). Jediný dotaz na hledání.

Cena je **za jednoho dospělého** bez ohledu na počet cestujících v dotazu
(ověřeno: 1 dospělý, 2 dospělí i 2 + dítě vrací totéž). Je-li v dotazu dítě,
přibude tarif „Kind in Begleitung“ (3 € za dítě do 15 let, nejvýš čtyři).
Děti do 6 let jezdí s platícím dospělým zdarma.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
from decimal import Decimal
from typing import Any

from ..errors import StationNotFoundError, TransientProviderError
from ..models import DEFAULT_TZ, FareStatus, Journey, Leg, Mode, Passenger, SearchQuery, Stop
from ..normalize import normalize
from ..registry import PROVIDERS
from .base import HttpProvider

log = logging.getLogger(__name__)

WEB = "https://westbahn.at"
HOME = f"{WEB}/en/"
API = f"{WEB}/api/v2/itineraries"
STATIONS_TTL = 7 * 24 * 3600
#: Kolik dětí smí jet na tarif „Kind in Begleitung“.
FAMILY_LIMIT = 4
#: Celé město → jeho nádraží (na Západ se jezdí z Westbahnhofu, na jih z Hbf).
CITY_STATIONS = {-1: (1, 14), -2: (36,)}
#: Jména, která web nezná (česky a anglicky) → jeho název.
EXONYMS = {"viden": "Wien", "vienna": "Wien", "salcburk": "Salzburg Hbf", "salzburg": "Salzburg Hbf",
           "linec": "Linz", "mnichov": "München", "munich": "München", "inomosti": "Innsbruck Hbf",
           "innsbruck": "Innsbruck Hbf", "bregenz": "Bregenz Hbf", "styrsky hradec": "Graz",
           "lindau": "Lindau-Insel", "celovec": "Klagenfurt", "pasov": "Passau"}


@PROVIDERS.register()
class WestbahnProvider(HttpProvider):
    name = "WESTbahn"
    label = "WESTbahn – soukromé vlaky Vídeň–Salzburg–Mnichov/Innsbruck"
    currency = "EUR"
    provides_stops = True
    multi_passenger = True
    countries = ("AT", "DE")
    home = ("AT",)
    international_only = True
    referer = HOME
    plain_client = True
    min_interval = 0.3
    concurrency = 3

    async def stations(self) -> list[dict[str, Any]]:
        cached = self.cache.get(self.name, "stations")
        if cached:
            return cached
        found = parse_stations(await self.client.get_text(HOME))
        if not found:
            raise TransientProviderError(self.name, "na webu není seznam stanic (změna webu?)")
        self.cache.set(self.name, "stations", found, ttl=STATIONS_TTL)
        return found

    async def search(self, query: SearchQuery) -> list[Journey]:
        stations = await self.stations()
        origin = pick_station(query.origin, stations)
        destination = pick_station(query.destination, stations)
        for place, found in ((query.origin, origin), (query.destination, destination)):
            if found is None:
                raise StationNotFoundError(self.name, f"WESTbahn v místě {place!r} nestaví")
        adults = sum(p.age >= 15 for p in query.passengers)
        names = {s["id"]: s["name"] for s in stations}
        pairs = [(a, b) for a in CITY_STATIONS.get(origin["id"], (origin["id"],))
                 for b in CITY_STATIONS.get(destination["id"], (destination["id"],))]
        days = [query.departure.date() + dt.timedelta(days=n)
                for n in range((query.window_end.date() - query.departure.date()).days + 1)]
        answers = await asyncio.gather(*(self.client.get_json(API, params={
            "stid1": a, "stid2": b, "date": day.isoformat(), "adults": max(adults, 1),
            "children": len(query.passengers) - adults, "type": "booking",
        }, referer=HOME) for a, b in pairs for day in days))
        journeys: dict[str, Journey] = {}
        for raw in (item for data in answers for item in (data or {}).get("data") or []):
            journey = self.to_journey(raw, names, query)
            if journey is not None and query.departure <= journey.departure <= query.window_end:
                journeys.setdefault(journey.legs[0].line + journey.departure.isoformat(), journey)
        return sorted(journeys.values(), key=lambda j: j.departure)

    def to_journey(self, raw: dict[str, Any], names: dict[int, str], query: SearchQuery) -> Journey | None:
        legs = [leg for leg in (to_leg(item, names) for item in raw.get("legs") or []) if leg]
        if not legs or len(legs) != len(raw.get("legs") or []):
            return None
        journey = Journey(provider=self.name, legs=legs, journey_id=f"{raw.get('id')}:{legs[0].departure:%Y%m%d}",
                          deep_link=shop_link(raw, legs[0].departure, query))
        tariffs = cheapest(raw)
        child = next((amount for name, amount in tariffs if _child(name)), None)
        for name, amount in ((n, a) for n, a in tariffs if not _child(n)):
            total, note = group_price(amount, child, query.passengers)
            journey.fares.append(self.make_fare(total, "EUR", label="WESTbahn", tariff=name,
                                                flexible="flex" in name.lower(), deep_link=journey.deep_link))
            if note and note not in journey.notes:
                journey.notes.append(note)
        journey.fare_status = FareStatus.PRICED if journey.fares else FareStatus.SOLD_OUT
        return journey


# ---- pomůcky ---------------------------------------------------------------------
def parse_stations(page: str) -> list[dict[str, Any]]:
    """Seznam stanic zapsaný v JSONu úvodní stránky."""
    for match in re.finditer(r'\[\{"id":\s*-?\d+,\s*"name":', page):
        try:
            items = json.JSONDecoder().raw_decode(page, match.start())[0]
        except ValueError:
            continue
        found = [{"id": s["id"], "name": s["name"], "city": s.get("city") or "",
                  "terms": [s.get("shortname") or "", *(s.get("searchTerms") or [])]}
                 for s in items if isinstance(s, dict) and "searchTerms" in s]
        if len(found) > 10:
            return found
    return []


def pick_station(place: str, stations: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Stanice podle jména: přesná shoda, pak město, pak začátek názvu."""
    wanted = _plain(place)
    wanted = _plain(EXONYMS.get(wanted, place))
    if not wanted:
        return None
    for key in (lambda s: [s["name"], *s["terms"]], lambda s: [s["city"]]):
        for station in stations:
            if wanted in {_plain(text) for text in key(station) if text}:
                return station
    for station in stations:
        name = _plain(station["name"])
        if name.startswith(wanted + " ") or wanted.startswith(name + " "):
            return station
    return None


def _plain(name: str) -> str:
    text = " ".join(normalize(name).replace("-", " ").replace("/", " ").split())
    text = re.sub(r"\b(hauptbahnhof|hl n|hlavni nadrazi|hln)\b", "hbf", text)
    return re.sub(r"\bwestbf\b", "westbahnhof", text)


def to_leg(raw: dict[str, Any], names: dict[int, str]) -> Leg | None:
    start, end = _time(raw.get("departure")), _time(raw.get("arrival"))
    if start is None or end is None:
        return None
    stops: list[Stop] = []
    segments = raw.get("segments") or []
    for index, segment in enumerate(segments):
        stops.append(Stop(name=names.get(segment.get("stid1"), "?"), departure=_time(segment.get("departure")),
                          arrival=_time(segments[index - 1].get("arrival")) if index else None))
    if segments:
        stops.append(Stop(name=names.get(segments[-1].get("stid2"), "?"), arrival=_time(segments[-1].get("arrival"))))
    number = (raw.get("train") or {}).get("number") or ""
    return Leg(origin=names.get(raw.get("stid1"), "?"), destination=names.get(raw.get("stid2"), "?"),
               departure=start, arrival=end, mode=Mode.BUS if raw.get("sev") else Mode.TRAIN,
               carrier="WESTbahn", line=f"WB {number}".strip(), stops=stops)


def _time(raw: dict[str, Any] | None) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(str((raw or {})["scheduled"])).astimezone(DEFAULT_TZ)
    except (KeyError, ValueError):
        return None


def cheapest(raw: dict[str, Any]) -> list[tuple[str, Decimal]]:
    """Ceny ve třídě Standard za dospělého: každý tarif jednou, od nejlevnějšího.

    U spoje s přestupem se tarify úseků sčítají jen tehdy, když je mají všechny;
    jinak zbude souhrn ``lowest_prices``.
    """
    sums: list[dict[str, int]] = []
    for leg in raw.get("legs") or []:
        tariffs: dict[str, int] = {}
        for price in leg.get("prices") or []:
            if price.get("class") == "standard" and price.get("available") and price.get("price") \
                    and not price.get("login_required"):
                name = price.get("name") or "WESTbahn"
                tariffs[name] = min(price["price"], tariffs.get(name, price["price"]))
        sums.append(tariffs)
    common = set.intersection(*(set(t) for t in sums)) if sums else set()
    found = {name: sum(t[name] for t in sums) for name in common}
    if not found:
        found = {"WESTbahn": p["price"] for p in raw.get("lowest_prices") or []
                 if p.get("class") == "standard" and p.get("available") and p.get("price")
                 and not p.get("login_required")}
    return [(name, Decimal(cents) / 100) for name, cents in sorted(found.items(), key=lambda x: x[1])]


def _child(tariff: str) -> bool:
    return tariff.lower().startswith("kind")


def group_price(adult: Decimal, child: Decimal | None, passengers: tuple[Passenger, ...]) -> tuple[Decimal, str]:
    """Cena za celou skupinu; ``child`` = tarif „Kind in Begleitung“, když ho spoj má."""
    adults = sum(p.age >= 15 for p in passengers)
    if not adults:
        return adult * len(passengers), "WESTbahn: dítě bez dospělého počítáno za plnou cenu (horní odhad)"
    children = sum(6 <= p.age < 15 for p in passengers)
    if children and child is None:
        return adult * (adults + children), "WESTbahn: spoj nemá dětskou cenu, děti počítány jako dospělí"
    family = min(children, FAMILY_LIMIT)
    return adult * (adults + children - family) + (child or Decimal(0)) * family, ""


def shop_link(raw: dict[str, Any], departure: dt.datetime, query: SearchQuery) -> str:
    adults = sum(p.age >= 15 for p in query.passengers)
    who = "a" * max(adults, 1) + "c" * (len(query.passengers) - adults)
    return (f"{WEB}/en/ticket-shop/buy-tickets/?from={raw.get('stid1')}&to={raw.get('stid2')}"
            f"&tv={who}&do={departure:%Y-%m-%d}")
