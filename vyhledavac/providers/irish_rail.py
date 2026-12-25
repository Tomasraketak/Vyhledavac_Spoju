"""Irish Rail (Iarnród Éireann) – vlaky v Irsku a Enterprise do Belfastu.

Plánovač ``journeyplanner.irishrail.ie`` je HAFAS (``_hafas``) a s hledáním
spojů vrací i ceny: ``trfRes.fareSetL[].fareL[]`` má kód tarifu ``dtl``:

* ``NF`` / ``MF`` / ``FF`` – 2. třída bez výměny / s částečnou / s plnou flexibilitou;
* ``1C`` – 1. třída (City Gold, First Plus) – tu nebereme;
* bez ``dtl`` jsou nejnižší ceny okolních dnů (jméno je datum) – ty taky ne.

Cena je v centech **za celou skupinu** (ověřeno: dospělý 21,49 €, dva 42,98 €,
dospělý + dítě 33,88 €). Typy cestujících: ``E`` dospělý, ``K`` dítě 5–15 let,
``S`` student. Studentskou cenu dává jen irská karta, proto se student ptá
jako dospělý. Děti do 5 let jezdí zdarma.

Odkaz na nákup je v ``extCont`` – základ u spoje a zbytek u tarifu (base64).
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Any
from zoneinfo import ZoneInfo

from .. import geo, stations
from ..errors import StationNotFoundError
from ..models import DEFAULT_TZ, FareStatus, Journey, Passenger, SearchQuery
from ..normalize import normalize
from ..registry import PROVIDERS
from ._hafas import HafasClient, HafasProfile, NoConnectionError, parse_connections
from .base import HttpProvider

WEB = "https://journeyplanner.irishrail.ie/"
PER_PAGE = 6
MAX_PAGES = 3
#: Nejvýš tak daleko od města je jeho nádraží: Naas má Sallins (4 km), ale
#: „Navan“ našeptávač doplní na dublinské Navan Road Parkway (40 km).
STATION_KM = 15.0
#: Města, která naše data vedou irsky.
ENGLISH = {"droichead nua": "Newbridge"}
TARIFFS = {"NF", "MF", "FF"}
#: Do Severního Irska jede jen Enterprise – jinam po Británii se neptáme.
NORTHERN_IRELAND = (53.9, 55.4, -8.3, -5.3)


def _dublin() -> Any:
    try:
        return ZoneInfo("Europe/Dublin")
    except Exception:  # noqa: BLE001 - Windows bez tzdata
        from .eurostar import LONDON_TZ

        return LONDON_TZ


TZ = _dublin()
PROFILE = HafasProfile(
    endpoint="https://irishrail.hafas.cloud/gate",
    client={"id": "IRISHRAIL", "type": "WEB", "name": "webapp", "l": "vs_webapp"},
    auth={"type": "AID", "aid": "320rteiJasdnj7H9"},     # veřejné označení webové aplikace
    version="1.39", ext="IR.1", language="eng", timezone=TZ, user_agent="Mozilla/5.0")


@PROVIDERS.register()
class IrishRailProvider(HttpProvider):
    name = "IrishRail"
    label = "Irish Rail – vlaky v Irsku a do Belfastu"
    currency = "EUR"
    provides_stops = True
    multi_passenger = True
    countries = ("IE", "GB")
    home = ("IE",)
    region = "west"
    international_only = True
    referer = WEB
    plain_client = True
    min_interval = 0.4

    async def search(self, query: SearchQuery) -> list[Journey]:
        for place in (query.origin, query.destination):
            if not on_network(place):
                raise StationNotFoundError(self.name, f"do místa {place!r} irské vlaky nejezdí")
        hafas = HafasClient(self.name, PROFILE, self.client, self.cache)
        origin, destination = [await hafas.find_location(ENGLISH.get(normalize(place), place), STATION_KM, place)
                               for place in (query.origin, query.destination)]
        request: dict[str, Any] = {
            "depLocL": [{"type": "S", "lid": origin["lid"]}], "arrLocL": [{"type": "S", "lid": destination["lid"]}],
            "outFrwd": True, "numF": PER_PAGE, "getPasslist": True,
            "trfReq": {"jnyCl": 2, "cType": "PK", "tvlrProf": travellers(query.passengers)}}
        start = query.departure.astimezone(TZ)
        request.update(outDate=start.strftime("%Y%m%d"), outTime=start.strftime("%H%M%S"))
        found: dict[tuple, Journey] = {}
        for _ in range(MAX_PAGES):
            try:
                res = await hafas.call("TripSearch", request)
            except NoConnectionError:
                break
            page = parse_connections(res, self.name, TZ)
            for journey in page:
                self.price(journey)
                if query.departure <= journey.departure <= query.window_end:
                    found.setdefault((journey.departure, journey.arrival, journey.transfers), journey)
            scroll = res.get("outCtxScrF")
            if not page or not scroll or max(j.departure for j in page) >= query.window_end:
                break
            for key in ("outDate", "outTime"):
                request.pop(key, None)
            request["ctxScr"] = scroll
        return list(found.values())

    def price(self, journey: Journey) -> None:
        conn = journey.raw.get("conn") or {}
        tariffs = conn.get("trfRes") or {}
        end = len(conn.get("secL") or []) - 1
        base = _decode(tariffs)
        cheapest = None
        for fare in (f for group in tariffs.get("fareSetL") or []
                     if group.get("fSecRefX", 0) == 0 and group.get("tSecRefX", end) == end    # celá cesta
                     for f in group.get("fareL") or []):
            price = fare.get("price") or {}
            if fare.get("dtl") not in TARIFFS or not price.get("amount"):
                continue
            journey.fares.append(self.make_fare(price["amount"] / 100, price.get("currency") or "EUR",
                                                label="Irish Rail", tariff=fare.get("name") or fare["dtl"],
                                                seats_left=seats_left(fare)))
            if cheapest is None or price["amount"] < cheapest[0]:
                cheapest = (price["amount"], _decode(fare))
        journey.fare_status = FareStatus.PRICED if journey.fares else FareStatus.UNKNOWN
        journey.deep_link = base + cheapest[1] if cheapest and base.startswith("https://") else WEB


# ---- pomůcky ---------------------------------------------------------------------
def on_network(place: str) -> bool:
    """Leží místo v Irsku nebo Severním Irsku? (Neznámé místo ano – rozhodne našeptávač.)"""
    country = geo.country_of(place)
    if country in (None, "IE"):
        return True
    here = stations.place(place)
    if country != "GB" or here is None or here.lat is None or here.lon is None:
        return False
    south, north, west, east = NORTHERN_IRELAND
    return south <= here.lat <= north and west <= here.lon <= east


def travellers(group: tuple[Passenger, ...]) -> list[dict[str, str]]:
    out = [{"type": "K" if p.age <= 15 else "E"} for p in group if p.age >= 5]
    return out or [{"type": "K"}]


def _decode(item: dict[str, Any]) -> str:
    content = ((item.get("extCont") or {}).get("content") or {}).get("content") or ""
    try:
        return base64.b64decode(content).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return ""


def seats_left(fare: dict[str, Any]) -> int | None:
    """„7 seats available“ v ``addData`` (base64 JSON)."""
    try:
        text = json.loads(base64.b64decode(fare.get("addData") or "")).get("seatsLeftIndication")
    except (binascii.Error, UnicodeDecodeError, ValueError, AttributeError):
        return None
    number = re.match(r"\d+", str(text or ""))
    return int(number.group()) if number else None
