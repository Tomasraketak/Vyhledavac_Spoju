"""Citylink – autobusy v Irsku (Citylink/GoBus) a ve Skotsku (Scottish Citylink, i do Anglie).

Oba weby mají stejný rezervační systém (``booking.citylink.ie`` a
``booking.citylink.co.uk``), dotazy jsou bez klíče:

* ``GET /api/Search/stops/CITYLINK`` – všechny zastávky se souřadnicemi;
* ``POST /api/Search/search`` – spoje od zadaného času do konce dne s cenami.
  ``directOnlyFlag`` musí být text („N“), jinak server vrátí 400. Když spojení
  není, je vyplněné ``searchError`` a ``outward`` je prázdné.

``priceWithoutIns`` je cena bez pojištění **za všechny cestující té kategorie**
(ověřeno: dva dospělí 36 €, jeden 18 €), za skupinu se sčítá. Slevové kategorie
s místní kartou (YAC, NEC, FTP) nenabízíme. Klienta bez hlaviček prohlížeče
(``plain_client``) web odmítá (403), proto běžný klient projektu. Časy jsou místní, bez pásma.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from decimal import Decimal
from typing import Any, ClassVar

from .. import geo, stations
from ..errors import StationNotFoundError
from ..models import FareStatus, Journey, Leg, Mode, SearchQuery
from ..normalize import normalize
from ..registry import PROVIDERS
from .base import HttpProvider
from .eurostar import LONDON_TZ as TZ      # Dublin i Londýn mají stejný čas

STOPS_TTL = 7 * 24 * 3600
#: Která zastávka zastupuje město (název začíná jménem města).
MAIN = ("city", "bus station", "coach station", "")
#: Zastávka města nesmí být dál od jeho středu.
NEAR_KM = 15.0


class _Citylink(HttpProvider):
    """Společný klient obou webů (registrují se až potomci)."""

    api: ClassVar[str] = ""
    multi_passenger = True
    region = "west"
    international_only = True
    min_interval = 0.4

    async def stops(self) -> list[dict[str, Any]]:
        cached = self.cache.get(self.name, "stops")
        if cached:
            return cached
        # část zastávek má šířku a délku prohozenou (Oxford) – šířka je tu vždy větší
        found = [{"code": s["code"], "name": s["name"].strip(),
                  "lat": max(s.get("latitude") or 0, s.get("longitude") or 0) or None,
                  "lon": min(s.get("latitude") or 0, s.get("longitude") or 0) or None}
                 for s in await self.client.get_json(f"{self.api}/api/Search/stops/CITYLINK", referer=self.referer)
                 or [] if s.get("code") and s.get("name")]
        if found:
            self.cache.set(self.name, "stops", found, ttl=STOPS_TTL)
        return found

    async def search(self, query: SearchQuery) -> list[Journey]:
        for place in (query.origin, query.destination):
            if geo.country_of(place) not in (None, *self.countries):
                raise StationNotFoundError(self.name, f"{self.name} do místa {place!r} nejezdí")
        known = await self.stops()
        ends = []
        for place in (query.origin, query.destination):
            stop = pick_stop(place, known)
            if stop is None:
                raise StationNotFoundError(self.name, f"zastávku {place!r} {self.name} nemá")
            ends.append(stop)
        journeys: list[Journey] = []
        start, last = query.departure.astimezone(TZ), query.window_end.astimezone(TZ)
        while start <= last:
            answer = await self.client.post_json(f"{self.api}/api/Search/search", {
                "originId": ends[0]["code"], "destinationId": ends[1]["code"], "journeyTypeId": "single",
                "departureDate": start.date().isoformat(), "departureTime": start.strftime("%H:%M:%S"),
                "returnDate": "", "returnTime": "09:00:00", "directOnlyFlag": "N", "ssr": [],
                "fareIds": [{"fareId": k, "count": n} for k, n in fare_classes(query).items()],
                "salesLocation": "API WB"}, referer=self.referer) or {}
            if "on sale" in str(answer.get("searchError") or ""):
                self.note(f"{self.name}: jízdenky na {start:%d.%m.%Y} ještě nejsou v prodeji.")
            for raw in answer.get("outward") or []:
                journey = self.to_journey(raw)
                if journey is not None and query.departure <= journey.departure <= query.window_end:
                    journeys.append(journey)
            start = dt.datetime.combine(start.date() + dt.timedelta(days=1), dt.time(), TZ)
        return journeys

    def to_journey(self, raw: dict[str, Any]) -> Journey | None:
        legs = []
        for part in raw.get("journeys") or []:
            departure = _time(part.get("departDate"), part.get("departTime"))
            arrival = _time(part.get("arriveDate"), part.get("arriveTime"))
            if departure is None or arrival is None:
                return None
            if arrival < departure:                 # po půlnoci web někdy nechá den odjezdu
                arrival += dt.timedelta(days=1)
            walk = part.get("walkLinkInd") == "Y" or part.get("travelMode") == "Walk"
            legs.append(Leg(origin=part.get("originDescription") or "?", destination=part.get("destDescription") or "?",
                            departure=departure, arrival=arrival, mode=Mode.WALK if walk else Mode.BUS,
                            carrier="" if walk else part.get("brandDescription") or self.name,
                            line="přesun" if walk else str(part.get("service") or self.name)))
        if not legs:
            return None
        journey = Journey(provider=self.name, legs=legs, journey_id=str(raw.get("paxJourneyId") or ""),
                          deep_link=self.referer)
        fares = raw.get("fares") or []
        if raw.get("available") is False:
            journey.fare_status = FareStatus.SOLD_OUT
        elif fares and all(f.get("priceWithoutIns") is not None and not f.get("error") for f in fares):
            total = sum((Decimal(str(f["priceWithoutIns"])) for f in fares), Decimal(0))
            if total > 0:
                journey.fares = [self.make_fare(total, fares[0].get("currency") or self.currency,
                                                label=self.name, tariff="Single")]
                journey.fare_status = FareStatus.PRICED
        return journey


@PROVIDERS.register()
class CitylinkProvider(_Citylink):
    name = "Citylink"
    label = "Citylink a GoBus – autobusy v Irsku"
    currency = "EUR"
    countries = ("IE",)
    api = "https://booking.citylink.ie"
    referer = "https://www.citylink.ie/"


@PROVIDERS.register()
class ScottishCitylinkProvider(_Citylink):
    name = "ScottishCitylink"
    label = "Scottish Citylink – autobusy ve Skotsku a do Anglie"
    currency = "GBP"
    countries = ("GB",)
    api = "https://booking.citylink.co.uk"
    referer = "https://www.citylink.co.uk/"


# ---- pomůcky ---------------------------------------------------------------------
def fare_classes(query: SearchQuery) -> Counter[str]:
    counts: Counter[str] = Counter(
        "INFANT" if p.age < 5 else "CHILD" if p.age <= 15 else "ADULT" for p in query.passengers)
    if set(counts) == {"INFANT"}:                  # samotné batole web neprodá
        return Counter({"CHILD": counts["INFANT"]})
    return counts


def pick_stop(place: str, stops: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Zastávka přesného jména, jinak hlavní zastávka města (ne letiště ani předměstí)."""
    here = stations.place(place)
    names = {normalize(place), normalize(place.split(",")[0])}
    if here is not None:
        names |= {normalize(n) for n in (here.name, here.local) if n}
    near = [s for s in stops if here is None or None in (here.lat, here.lon, s["lat"], s["lon"])
            or geo.km((here.lat, here.lon), (s["lat"], s["lon"])) <= NEAR_KM]
    for wanted in ({normalize(place)}, names):      # „Manchester Airport“ dřív než „Manchester“
        for stop in near:
            if normalize(stop["name"]) in wanted:
                return stop
    best, best_rank = None, None
    for stop in near:
        full = normalize(stop["name"])
        city = next((n for n in names if n and full.startswith(n + " ")), None)
        if city is None:
            continue
        rest = full[len(city):]
        rank = (next(i for i, word in enumerate(MAIN) if word in rest), "airport" in rest, len(full))
        if best_rank is None or rank < best_rank:
            best, best_rank = stop, rank
    return best


def _time(day: Any, clock: Any) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=TZ)
    except ValueError:
        return None
