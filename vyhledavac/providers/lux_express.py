"""Lux Express – autobusy v Pobaltí, do Varšavy, Helsinek a na Ukrajinu.

Web luxexpress.eu používá GraphQL (``POST /graphql``), obyčejný dotaz bez
přihlášení:

* ``cities(cityName, lang)`` – města a jejich zastávky (``BusStopId``). Rozumí
  i místním jménům („Rīga“, „Varšava“, „Prague“);
* ``search(departureDate, originBusStopId, destinationBusStopId, currency:
  "CURRENCY.EUR", fareClasses: [{Id, Count}])`` – spoje jednoho dne s cenami.
  ``RegularPrice`` a ``CampaignPrice`` jsou **za celou skupinu** (ověřeno:
  dospělý 18 €, dva 36 €, dospělý + dítě 25,20 €).

Na co si dát pozor: bez ``fareClasses`` nebo s měnou „EUR“ místo
„CURRENCY.EUR“ server odpoví nesrozumitelnou chybou ``'ErrorResponse' object
has no attribute 'journeys'``. Časy jsou místní, pásmo je v odpovědi zvlášť.

Kategorie podle obchodních podmínek: děti do 16 let, mládež do 26, senioři
nad 60 let.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections import Counter
from typing import Any
from zoneinfo import ZoneInfo

from .. import geo
from ..errors import StationNotFoundError, TransientProviderError
from ..models import DEFAULT_TZ, FareStatus, Journey, Leg, Mode, SearchQuery
from ..normalize import normalize
from ..registry import PROVIDERS
from .base import HttpProvider

log = logging.getLogger(__name__)

WEB = "https://luxexpress.eu"
API = f"{WEB}/graphql"
CITY_TTL = 7 * 24 * 3600
GROUP = "BONUS_SCHEME_GROUP."
CITIES = ("query ($name: String, $lang: String) { cities(cityName: $name, lang: $lang) "
          "{ CityId CityName BusStops { BusStopId BusStopName CountryName } } }")
SEARCH = """query ($departureDate: Date!, $originBusStopId: Int, $destinationBusStopId: Int, $lang: String,
 $currency: String, $fareClasses: [SearchFareClassInput], $onlyActive: Boolean) {
 search(departureDate: $departureDate, originBusStopId: $originBusStopId, destinationBusStopId: $destinationBusStopId,
  lang: $lang, currency: $currency, fareClasses: $fareClasses, onlyActive: $onlyActive) {
  JourneyId DepartureDateTimeTimeZone ArrivalDateTimeTimeZone DepartureDateTime ArrivalDateTime
  OriginStopName DestinationStopName Currency AvailableRegularSeats RegularPrice AvailableCampaignSeats CampaignPrice
  IsForSale IsChangeable IsRefundable Legs { OrderNumber BusCompanyName BrandName } } }"""
COUNTRIES = {"Lithuania": "LT", "Czech": "CZ", "Ukraine": "UA", "Finland": "FI", "Poland": "PL",
             "Russia": "RU", "Latvia": "LV", "Estonia": "EE"}
#: Jména, která našeptávač nezná.
EXONYMS = {"helsinky": "Helsinki", "talin": "Tallinn", "tallin": "Tallinn", "lvov": "Lviv", "petrohrad": "Saint-Petersburg"}
#: Hlavní nádraží přednostně – město má v našeptávači i desítky zastávek MHD.
MAIN = ("coach station", "bus station", "main station", "train station", "centralny", "harbour")


@PROVIDERS.register()
class LuxExpressProvider(HttpProvider):
    name = "LuxExpress"
    label = "Lux Express – autobusy v Pobaltí, Varšava, Helsinky"
    currency = "EUR"
    multi_passenger = True
    countries = ("EE", "LV", "LT", "FI", "PL", "UA", "CZ")
    home = ("EE", "LV", "LT")
    region = "north"
    international_only = True
    referer = f"{WEB}/en/"
    plain_client = True
    min_interval = 0.3
    concurrency = 3

    async def _ask(self, query: str, variables: dict[str, Any], field: str) -> list[dict[str, Any]]:
        answer = await self.client.post_json(API, {"query": query, "variables": variables}, referer=self.referer)
        found = ((answer or {}).get("data") or {}).get(field)
        if found is None:
            errors = (answer or {}).get("errors") or [{}]
            raise TransientProviderError(self.name, f"web odmítl dotaz: {str(errors[0].get('message', ''))[:120]}")
        return found

    async def stop(self, place: str) -> dict[str, Any]:
        key = f"stop:{normalize(place)}"
        cached = self.cache.get(self.name, key)
        if cached:
            return cached
        city = normalize(place).split(",")[0]
        cities = await self._ask(CITIES, {"name": EXONYMS.get(city, place.split(",")[0].strip()), "lang": "en"}, "cities")
        found = pick_stop(place, cities)
        if found is None:
            raise StationNotFoundError(self.name, f"Lux Express do {city!r} nejezdí")
        self.cache.set(self.name, key, found, ttl=CITY_TTL)
        return found

    async def search(self, query: SearchQuery) -> list[Journey]:
        ends = {geo.country_of(query.origin), geo.country_of(query.destination)}
        if None not in ends and (not ends & set(self.home) or ends - set(self.countries)):
            raise StationNotFoundError(self.name, "ptáme se jen na cesty z a do Pobaltí")
        origin = await self.stop(query.origin)
        destination = await self.stop(query.destination)
        classes = [{"Id": GROUP + key, "Count": count} for key, count in fare_classes(query).items()]
        journeys: list[Journey] = []
        day, last = query.departure.date(), query.window_end.date()
        while day <= last:
            for raw in await self._ask(SEARCH, {
                "departureDate": day.isoformat(), "originBusStopId": origin["id"],
                "destinationBusStopId": destination["id"], "lang": "en", "currency": "CURRENCY.EUR",
                "fareClasses": classes, "onlyActive": False,
            }, "search"):
                journey = self.to_journey(raw)
                if journey is not None and query.departure <= journey.departure <= query.window_end:
                    journeys.append(journey)
            day += dt.timedelta(days=1)
        return journeys

    def to_journey(self, raw: dict[str, Any]) -> Journey | None:
        departure = _time(raw.get("DepartureDateTime"), raw.get("DepartureDateTimeTimeZone"))
        arrival = _time(raw.get("ArrivalDateTime"), raw.get("ArrivalDateTimeTimeZone"))
        if departure is None or arrival is None:
            return None
        parts = raw.get("Legs") or [{}]
        carrier = parts[0].get("BrandName") or parts[0].get("BusCompanyName") or "Lux Express"
        journey = Journey(
            provider=self.name, journey_id=str(raw.get("JourneyId") or ""), deep_link=self.referer,
            legs=[Leg(origin=raw.get("OriginStopName") or "?", destination=raw.get("DestinationStopName") or "?",
                      departure=departure, arrival=arrival, mode=Mode.BUS, carrier=carrier, line=carrier)])
        if len(parts) > 1:
            journey.notes.append(f"spoj má {len(parts) - 1}× přestup – místo web v seznamu neuvádí")
        if raw.get("IsForSale"):
            for tariff, price, seats in (("Campaign", raw.get("CampaignPrice"), raw.get("AvailableCampaignSeats")),
                                         ("Regular", raw.get("RegularPrice"), raw.get("AvailableRegularSeats"))):
                if price and seats:
                    journey.fares.append(self.make_fare(price, "EUR", label="Lux Express", tariff=tariff,
                                                        seats_left=int(seats)))
        journey.fare_status = FareStatus.PRICED if journey.fares else FareStatus.SOLD_OUT
        return journey


# ---- pomůcky ---------------------------------------------------------------------
def fare_classes(query: SearchQuery) -> Counter[str]:
    counts: Counter[str] = Counter()
    for p in query.passengers:
        counts["CHILDREN" if p.age <= 16 else "STUDENTS" if p.is_student else "THE_YOUNG" if p.age < 26
               else "THE_ELDERLY" if p.age > 60 else "ADULT"] += 1
    return counts


def pick_stop(place: str, cities: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Zastávka: přesný název, jinak hlavní nádraží města.

    Našeptávač hledá i podle zastávek („Rīga“ → Riga i Liepaja), proto má
    přednost město s největší shodou – web ho dává první.
    """
    wanted, country = normalize(place), geo.country_of(place)
    known = [c for c in cities if any(
        country is None or COUNTRIES.get(s.get("CountryName")) in (None, country) for s in c.get("BusStops") or [])]
    if not known:
        return None
    stops = known[0].get("BusStops") or []
    exact = [s for s in stops if normalize(s["BusStopName"]) == wanted]
    ranked = exact or sorted(stops, key=lambda s: next(
        (i for i, word in enumerate(MAIN) if word in normalize(s["BusStopName"])), len(MAIN)))
    return {"id": ranked[0]["BusStopId"], "name": ranked[0]["BusStopName"]} if ranked else None


def _time(text: Any, zone: Any) -> dt.datetime | None:
    try:
        moment = dt.datetime.fromisoformat(str(text))
    except ValueError:
        return None
    try:
        return moment.replace(tzinfo=ZoneInfo(str(zone)))
    except Exception:  # noqa: BLE001 - Windows bez tzdata
        return moment.replace(tzinfo=DEFAULT_TZ)
