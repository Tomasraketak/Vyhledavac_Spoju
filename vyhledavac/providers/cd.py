"""České dráhy – přímo přes JSON, bez prohlížeče.

Web cd.cz si výsledky vykresluje na serveru, ale formulář i ceny posílá
obyčejnými dotazy, které zvládne každý HTTP klient. Postup je stejný jako
u návštěvníka webu:

1. ``GET  DataWS/ACEConnection`` – našeptávač stanic (JSONP);
2. ``GET  /spojeni-a-jizdenka/`` – založí relaci (cookies) a vrátí token
   formuláře ``__RequestVerificationToken``;
3. ``POST /spojeni-a-jizdenka/`` – JSON s trasou, časem a cestujícími, token
   v hlavičce ``X-RequestToken-CD`` → ``guid`` hledání;
4. ``GET  /spojeni-tam/{guid}`` – stránka nese ``var model = {…}`` se spoji;
5. ``POST /GetConnListPrice/`` – cena spoje. Na dávku odpoví jen prvním
   spojem, proto jeden dotaz na spoj;
6. ``POST /getconnectionlist`` – pozdější spoje.

Celé hledání i s cenami trvá asi 4 s; dřívější verze klikala do formuláře
v prohlížeči 20–60 s a při každé změně stránky přestala fungovat.

Souběžná hledání mají každé **svou relaci** (server si k ní pamatuje poslední
dotaz a přepsala by si ho). Volná relace se použije pro další hledání, takže
úvodní stránka (180 kB) se nestahuje pokaždé. Limit požadavků je společný.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
import time
from collections import Counter
from decimal import Decimal
from typing import Any

from .. import railnet, stations
from ..errors import ProviderError, StationNotFoundError, TransientProviderError
from ..models import (
    DEFAULT_TZ,
    DiscountCard,
    FareCategory,
    FareStatus,
    Journey,
    Leg,
    Mode,
    Passenger,
    SearchQuery,
    Stop,
)
from ..normalize import normalize, strip_accents
from ..registry import PROVIDERS
from .base import HttpProvider

log = logging.getLogger(__name__)

SEARCH_URL = "https://www.cd.cz/spojeni-a-jizdenka/"
STATIONS_URL = "https://ip4azak-prod.cdis.cz/DataWS/ACEConnection"
#: Číselník „obec“ – hledá ze všech nádraží města.
TOWN = "1"
STATION_TTL = 30 * 24 * 3600
#: Ceny spojů se zjišťují jednotlivě; víc spojů by dopravce zbytečně zatížilo.
MAX_CONNECTIONS = 8
#: Kolik stránek spojů nejvýš (po pěti).
MAX_PAGES = 3
#: Jak dlouho se smí relace znovu použít (web ji drží asi 20 minut).
SESSION_TTL = 10 * 60
NEXT_PAGE = 2

_TOKEN = re.compile(r'name="__RequestVerificationToken"[^>]*value="([^"]+)"'
                    r'|__RequestVerificationToken" type="hidden" value="([^"]+)"')


def station_variants(name: str) -> list[str]:
    """Podoby jména pro našeptávač ČD: jak přišlo, česky, bez diakritiky."""
    out = [name]
    place = stations.place(name)
    if place is not None and place.code:
        out.append(place.name)                       # Gdańsk → Gdaňsk
    out.append(strip_accents(name))                  # Kraków → Krakow
    return list(dict.fromkeys(n for n in out if n))


def without_rail(name: str) -> bool:
    """Známé místo v Česku, kde žádný vlak nestaví (zastávka nebo obec bez nádraží)?"""
    place = stations.place(name)
    if place is None or place.country or "t" in place.kind or railnet._graph() is None:
        return False
    return railnet.station_for(name) is None


@PROVIDERS.register()
class CdProvider(HttpProvider):
    name = "ČD"
    multi_passenger = True
    label = "České dráhy – e-shop cd.cz (Česko i do zahraničí)"
    currency = "CZK"
    provides_prices = True
    provides_stops = True
    countries = ("CZ",)
    referer = SEARCH_URL
    min_interval = 0.12
    concurrency = 4
    # zahraniční stanice zná cd.cz pod místními jmény („Salzburg Hbf“, ne „Salcburk“)

    #: ČD prodá cestu z/do Česka a vlaky, které Českem projíždějí – aspoň jeden
    #: konec musí ležet v Česku nebo v sousední zemi.
    area = frozenset({"CZ", "SK", "AT", "DE", "PL", "HU"})

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._idle: list[_Session] = []

    async def aclose(self) -> None:
        while self._idle:
            await self._idle.pop().client.close()
        await super().aclose()

    async def search(self, query: SearchQuery) -> list[Journey]:
        from .. import geo

        ends = {geo.country_of(query.origin), geo.country_of(query.destination)}
        if None not in ends and not ends & self.area:
            raise StationNotFoundError(self.name, "ČD prodávají jen cesty z/do Česka a přes Česko")
        for name in (query.origin, query.destination):
            if without_rail(name):
                raise StationNotFoundError(self.name, f"'{name}' nemá nádraží – ČD hledá jen vlaky "
                                                      "(autobusy IDS najde zdroj IDS)")
        origin, destination = await asyncio.gather(self.resolve(query.origin),
                                                   self.resolve(query.destination))
        session = await self._session()
        try:
            found = await self._search(session, origin, destination, query)
        except BaseException:
            await session.client.close()         # rozbitou relaci už nepoužívat
            raise
        self._idle.append(session)
        return found

    async def _session(self) -> "_Session":
        while self._idle:
            session = self._idle.pop()
            if time.monotonic() - session.started < SESSION_TTL:
                return session
            await session.client.close()
        return _Session(self, self.new_client())

    async def _search(self, session: "_Session", origin: dict[str, Any], destination: dict[str, Any],
                      query: SearchQuery) -> list[Journey]:
        items = await session.open(search_body(origin, destination, query))
        found: dict[Any, tuple[Journey, dict[str, Any]]] = {}
        limit = int(self.options.get("max_connections", MAX_CONNECTIONS))
        limit = max(1, min(limit, query.price_limit or limit))
        for page in range(MAX_PAGES):
            for item in items:
                journey = to_journey(item)
                # nabídka začíná i pár minut před zadaným časem
                if journey is not None and query.departure <= journey.departure <= query.window_end:
                    journey.deep_link = SEARCH_URL
                    found.setdefault(item.get("id"), (journey, item))
            last = max((j.departure for j in map(to_journey, items) if j is not None), default=None)
            if len(found) >= limit or last is None or last >= query.window_end \
                    or not session.more or page + 1 == MAX_PAGES:
                break
            self.publish([j for j, _ in found.values()])
            try:
                items = await session.next_page()
            except ProviderError as exc:
                log.info("%s: další stránka: %s", self.name, exc.message)
                break
        pairs = sorted(found.values(), key=lambda pair: (pair[0].departure, pair[0].arrival))[:limit]
        # Server si drží trasu v relaci – pojistka, že neodpověděl na jinou.
        right = [(j, i) for j, i in pairs if _plausible(j.origin, query.origin)
                 and _plausible(j.destination, query.destination)]
        if pairs and not right:
            first = pairs[0][0]
            raise ProviderError(self.name, f"web ČD hledal jinou trasu ({first.origin} → {first.destination}) "
                                           "– výsledky zahozeny")
        sample = int(self.options.get("sample", 0))
        if sample and len(right) > sample:
            # cenový kalendář: pár spojů rozložených po dni stačí na nejnižší cenu
            step = (len(right) - 1) / (sample - 1) if sample > 1 else 1
            right = [right[round(i * step)] for i in range(sample)]
        journeys = [j for j, _ in right]
        if journeys and not query.connections_only:
            self.publish(journeys)
            await self._prices(session, right, journeys, query)
        return journeys

    async def _prices(self, session: "_Session", pairs: list[tuple[Journey, dict[str, Any]]],
                      journeys: list[Journey], query: SearchQuery) -> None:
        tariff = _group_label(query.passengers)
        failed = 0

        async def one(journey: Journey, item: dict[str, Any]) -> None:
            nonlocal failed
            try:
                price = await session.price(item)
            except ProviderError as exc:
                failed += 1
                log.info("%s: cena spoje %s: %s", self.name, journey.journey_id, exc.message)
                return
            amount, journey.fare_status = parse_price(price)
            if amount is not None:
                journey.fares = [self.make_fare(amount, "CZK", label="ČD e-shop",
                                                tariff=("od – " if price.get("priceFrom") else "") + tariff)]
            self.publish(journeys)

        await asyncio.gather(*(one(j, i) for j, i in pairs))
        if failed:
            self.note(f"cenu {failed} z {len(pairs)} spojů se u ČD nepodařilo zjistit")

    # ---- stanice ---------------------------------------------------------------
    async def resolve(self, name: str) -> dict[str, Any]:
        """Stanice nebo obec v číselníku ČD: ``{"listID", "name"}``."""
        key = f"station:{normalize(name)}"
        cached = self.cache.get(self.name, key)
        if cached:
            return cached
        for text in station_variants(name):
            raw = await self.client.get_text(STATIONS_URL, referer=SEARCH_URL, params={
                "callback": "cb", "count": 0, "prefixText": text, "lang": "cs",
                "combination": "CDvyhledavacWeb", "searchDate": "", "isNoNad": "false", "format": "json"})
            chosen = pick_station(text, parse_jsonp(raw))
            if chosen is not None:
                result = {"listID": int(chosen["value"]), "name": chosen["selectedText"]}
                self.cache.set(self.name, key, result, ttl=STATION_TTL)
                return result
        raise StationNotFoundError(self.name, f"stanici {name!r} web ČD nezná")


class _Session:
    """Jedno hledání na cd.cz: relace, token a stránkování."""

    def __init__(self, provider: CdProvider, client) -> None:
        self.provider = provider
        self.client = client
        self.started = time.monotonic()
        self.form_token = ""        # token vyhledávacího formuláře (platí pro celou relaci)
        self.guid = ""
        self.token = ""             # token stránky výsledků
        self.model: dict[str, Any] = {}
        self.items: list[dict[str, Any]] = []

    @property
    def more(self) -> bool:
        return bool(self.model.get("allowNext")) and bool(self.items)

    async def open(self, body: dict[str, Any]) -> list[dict[str, Any]]:
        name = self.provider.name
        answer: dict[str, Any] = {}
        for fresh in ((False, True) if self.form_token else (True,)):
            if fresh:
                self.client.new_session()
                self.form_token = find_token(await self.client.get_text(SEARCH_URL))
                if not self.form_token:
                    raise TransientProviderError(name, "stránka ČD nemá token formuláře (změna webu?)")
            answer = await self.client.post_json(SEARCH_URL, body, referer=SEARCH_URL, headers={
                "X-RequestToken-CD": self.form_token, "X-Requested-With": "XMLHttpRequest"}) or {}
            if answer.get("guid"):
                break                            # stará relace vypršela → jednou znovu s novou
        token = self.form_token
        self.guid = str(answer.get("guid") or "")
        if not self.guid:
            reason = "relace vypršela" if answer.get("antiForgeryException") else "hledání nepřijato"
            raise TransientProviderError(name, f"ČD: {reason}")
        page = await self.client.get_text(f"{SEARCH_URL}spojeni-tam/{self.guid}", referer=SEARCH_URL)
        self.token = find_token(page) or token
        self.model = parse_model(page)
        if not self.model:
            raise TransientProviderError(name, "ČD nevrátily seznam spojů (nebo se změnila stránka)")
        self.items = list(self.model.get("list") or [])
        return self.items

    async def _post(self, action: str, model: dict[str, Any]) -> dict[str, Any]:
        paging = {"refreshID": self.items[0].get("id"),
                  "prevID": self.items[min(1, len(self.items) - 1)].get("id"),
                  "nextID": self.items[max(0, len(self.items) - 2)].get("id")}
        form = {"__RequestVerificationToken": self.token, **flatten({
            "guid": self.guid, "SearchType": 0, "pageType": 0, **paging, "priceType": 0, "sortType": 0,
            "connParams": self.model.get("connectionParamsModel"),
            "connServices": self.model.get("connectionServicesModel"),
            "onlyReservation": False, **model}, "model")}
        response = await self.client.request(
            "POST", f"{SEARCH_URL}{action}", data=form, referer=f"{SEARCH_URL}spojeni-tam/{self.guid}",
            headers={"X-Requested-With": "XMLHttpRequest"})
        try:
            data = response.json()
        except ValueError as exc:
            raise TransientProviderError(self.provider.name, "ČD vrátily nečitelnou odpověď") from exc
        return data if isinstance(data, dict) else {}

    async def next_page(self) -> list[dict[str, Any]]:
        data = await self._post("getconnectionlist", {"SearchType": NEXT_PAGE})
        fresh = list(data.get("list") or [])
        self.model["allowNext"] = bool(data.get("allowNext")) and bool(fresh)
        self.items = fresh or self.items
        return fresh

    async def price(self, item: dict[str, Any]) -> dict[str, Any]:
        data = await self._post("GetConnListPrice/", {
            "loadPrices": [{"connID": item.get("id"), "handle": item.get("handle"),
                            "auxDesc": item.get("auxDesc")}],
            "trainIndex": 0, "noCachePrices": True})
        for answer in data.get("list") or []:
            if answer.get("id") == item.get("id"):
                return answer.get("price") or {}
        return {}


# ---- dotaz ------------------------------------------------------------------------
def search_body(origin: dict[str, Any], destination: dict[str, Any], query: SearchQuery) -> dict[str, Any]:
    """Tělo formuláře tak, jak ho posílá web (chybějící pole server odmítne)."""
    local = query.departure.astimezone(DEFAULT_TZ)
    return {
        "ttCombination": 25, "formType": 1, "isReturnOnly": False, "isLoggedUser": False,
        "stations": {"from": {**origin, "errorName": "From"}, "to": {**destination, "errorName": "To"},
                     "vias": []},
        "services": {**dict.fromkeys(("bike", "children", "wheelChair", "refreshment", "carTrain",
                                      "silentComp", "ladiesComp", "powerSupply", "wiFi", "beds"), False),
                     "serviceClass": "Class2"},
        "dateTime": {"isReturn": False, "date": f"{local:%d.%m.%Y}", "time": f"{local:%H:%M}",
                     "isDeparture": True},
        "params": {"onlyDirectConnections": False, "onlyConnWithoutRes": False, "useBed": "NoLimit",
                   "deltaPMax": "-1", "maxChanges": "4", "minChangeTime": "-1", "maxChangeTime": "240",
                   "onlyCD": False, "onlyCDPartners": False, "cdNonCom": True, "trainTypes": [],
                   "historyTrain": True, "addServiceReservation": False, "addServiceDog": False,
                   "addServiceBike": False, "addServiceSMS": False, "showParams": False},
        "passengers": {"passengers": passenger_list(query.passengers)},
        "corporateEdit": {"visible": False, "discount": -1, "ic": "", "sap": 0, "company": "",
                          "sideBuy": None, "specialTrains": None, "paymentInternal": False,
                          "internalPaymentData": None},
        "motoEdit": {"visible": False, "selectedType": 0, "czsOnly": False},
    }


#: Průkazy v číselníku ČD.
IN_25, IN_50, STUDENT_PASS = 1, 2, 9
_CARD_NAMES = {IN_25: "In Karta 25", IN_50: "In Karta 50", STUDENT_PASS: "Žákovský průkaz ČR"}
_TYPE_NAMES = {1: "Dítě 0—5 let", 2: "Dítě 6—9 let", 3: "Dítě 10—14 let", 7: "Junior 15—17 let",
               4: "Junior 18—25 let", 5: "Dospělý 26—64 let", 6: "Dospělý 65 let a starší"}


def cd_tariff(passenger: Passenger) -> tuple[int, tuple[int, ...]]:
    """Druh cestujícího a jeho průkazy v číselníku ČD.

    ISIC v nabídce není – studenta 18–25 let zastupuje Junior se žákovským
    průkazem (ISIC s potvrzením o studiu ho u českých dopravců nahrazuje).
    In Karta platí komukoli; děti a senioři mají zákonnou slevu tak jako tak.
    """
    age, category = passenger.age, passenger.category
    card = (IN_50,) if passenger.has(DiscountCard.CZ_IN_50) else \
        (IN_25,) if passenger.has(DiscountCard.CZ_IN_25) else ()
    if category is FareCategory.INFANT:
        return 1, ()
    if category is FareCategory.CHILD:
        return (2 if age < 10 else 3), card
    if category is FareCategory.YOUTH:
        return 7, card
    if category is FareCategory.SENIOR:
        return 6, card
    if age < 26:
        return 4, ((STUDENT_PASS,) if category is FareCategory.STUDENT else ()) + card
    return 5, card


def passenger_list(passengers: tuple[Passenger, ...]) -> list[dict[str, Any]]:
    counts = Counter(cd_tariff(p) for p in passengers)
    return [{"id": n, "typeID": kind, "count": count, "age": -1, "ageState": 0,
             "cardIDs": list(cards) or None, "isFavourite": False, "isPredefined": True,
             "isSelected": True, "nickname": "", "phone": None, "cardTypeID": 0, "fullname": None,
             "cardNumber": None, "birthdate": None, "avatar": None, "image": None, "companyName": None,
             "order": n, "isDefault": False}
            for n, ((kind, cards), count) in enumerate(counts.items(), 1)]


def _tariff_label(passenger: Passenger) -> str:
    kind, cards = cd_tariff(passenger)
    return ", ".join([_TYPE_NAMES[kind], *(_CARD_NAMES[c] for c in cards)])


def _group_label(passengers: tuple[Passenger, ...]) -> str:
    """Popis tarifu pro skupinu („Dospělý 26—64 let + Dítě 6—9 let“)."""
    counts = Counter(_tariff_label(p) for p in passengers)
    return " + ".join(f"{n}× {k}" if n > 1 else k for k, n in counts.items())


def flatten(value: Any, prefix: str, out: dict[str, str] | None = None) -> dict[str, str]:
    """Vnořená data jako pole formuláře: ``model[loadPrices][0][connID]``."""
    out = {} if out is None else out
    if isinstance(value, dict):
        for key, inner in value.items():
            flatten(inner, f"{prefix}[{key}]", out)
    elif isinstance(value, (list, tuple)):
        for index, inner in enumerate(value):
            flatten(inner, f"{prefix}[{index}]", out)
    else:
        out[prefix] = "" if value is None else str(value).lower() if isinstance(value, bool) else str(value)
    return out


# ---- odpovědi -----------------------------------------------------------------------
def find_token(page: str) -> str:
    match = _TOKEN.search(page or "")
    return (match.group(1) or match.group(2)) if match else ""


def parse_jsonp(text: str) -> list[dict[str, Any]]:
    """``cb([...])`` → seznam nabídek našeptávače."""
    start, end = text.find("("), text.rfind(")")
    try:
        data = json.loads(text[start + 1:end])
    except ValueError:
        return []
    return [d for d in data if isinstance(d, dict) and d.get("selectedText")] if isinstance(data, list) else []


def pick_station(name: str, items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Přesná shoda (obec před stanicí – hledá ze všech nádraží), jinak první
    nabídka, která hledané místo opravdu obsahuje. Jen místa s vlaky."""
    rail = [i for i in items if "vlak" in str(i.get("description") or "vlak").lower()]
    wanted = normalize(name)
    exact = [i for i in rail if normalize(str(i["selectedText"])) == wanted]
    if exact:
        return min(exact, key=lambda i: str(i.get("value")) != TOWN)
    head = wanted.split(" ")[0] if wanted else ""
    return next((i for i in rail if head and head in normalize(str(i["selectedText"]))), None)


def parse_model(page: str) -> dict[str, Any]:
    """Objekt ``var model = {…}`` ze stránky výsledků."""
    start = page.find("var model = ")
    if start < 0:
        return {}
    try:
        model, _ = json.JSONDecoder().raw_decode(page[start + len("var model = "):])
    except ValueError:
        return {}
    return model if isinstance(model, dict) else {}


def parse_price(price: dict[str, Any]) -> tuple[Decimal | None, FareStatus]:
    """Cena je v haléřích; bez ceny říká, jestli je vyprodáno, nebo se neprodává."""
    if price.get("soldOut"):
        return None, FareStatus.SOLD_OUT
    amount = price.get("price")
    if isinstance(amount, (int, float)) and amount > 0 and not price.get("noPrice"):
        return Decimal(str(amount)) / 100, FareStatus.PRICED
    if price and not price.get("canProceed") and not price.get("errMessage"):
        return None, FareStatus.NOT_BOOKABLE
    return None, FareStatus.UNKNOWN


def _when(date: Any, time: Any) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(f"{date} {time}", "%d.%m.%Y %H:%M").replace(tzinfo=DEFAULT_TZ)
    except ValueError:
        return None


def _titles(value: Any) -> str:
    """Texty z popisků (seznam objektů s ``title``/``text`` nebo prostý text)."""
    if isinstance(value, dict):
        return " ".join(_titles(value.get(k)) for k in ("title", "text", "desc"))
    if isinstance(value, list):
        return " ".join(_titles(v) for v in value)
    return str(value or "")


def _platform(value: Any) -> str | None:
    """„Nástupiště 5S“ → ``5S``, „Kolej 8“ → ``kolej 8`` (vedle jsou i poznámky k vlaku)."""
    for mark in value if isinstance(value, list) else []:
        text = str((mark or {}).get("text") or "").strip()
        if text and mark.get("css") == "platform":
            return re.sub(r"^nástupiště\s+", "", text, flags=re.IGNORECASE).replace("Kolej", "kolej")
    return None


#: Zkratky dopravců, které web ČD píše místo jména.
_CARRIERS = {"RJET": "RegioJet", "LEO": "Leo Express", "ARR": "Arriva", "ARRV": "Arriva", "GWTR": "GW Train"}
_BRAND = re.compile(r"\b(RegioJet|Leo Express|LEO Express|Arriva|GW Train|AŽD|Die Länderbahn)\b", re.IGNORECASE)


def to_journey(item: dict[str, Any]) -> Journey | None:
    legs: list[Leg] = []
    for train in item.get("trains") or []:
        departure = _when(train.get("depDate"), train.get("depTime"))
        arrival = _when(train.get("arrDate"), train.get("arrTime"))
        origin, destination = str(train.get("from") or ""), str(train.get("to") or "")
        if departure is None or arrival is None or not origin or not destination:
            return None
        line = re.sub(r"\s*/+\s*$", "", str(train.get("trainTypeAndNum") or train.get("trainName") or "vlak")).strip()
        brand = _BRAND.search(line)
        bus = bool(re.match(r"(bus|nad)\b", line, re.IGNORECASE)) or \
            bool(train.get("isFromNAD") and train.get("isToNAD"))
        legs.append(Leg(
            origin=origin, destination=destination, departure=departure, arrival=arrival,
            mode=Mode.BUS if bus else Mode.TRAIN,
            carrier=brand.group(1) if brand else _CARRIERS.get(str(train.get("carrier") or ""),
                                                              str(train.get("carrier") or "ČD")), line=line,
            reservation_required=bool(train.get("mandatoryRes"))
            or "povinná rezervace" in _titles(train.get("trainFx")).lower(),
            stops=[Stop(name=origin, departure=departure, platform=_platform(train.get("fromStandFx"))),
                   Stop(name=destination, arrival=arrival, platform=_platform(train.get("toStandFx")))]))
    if not legs:
        return None
    return Journey(provider="ČD", legs=legs, fare_status=FareStatus.UNKNOWN,
                   journey_id=str(item.get("id") or ""))


def _plausible(station: str, asked: str) -> bool:
    """Může stanice ``station`` (jak ji píše ČD) ležet v místě ``asked``?
    Shoda místa, nebo aspoň společné delší slovo („Č. Budějovice“ × „České
    Budějovice“). Praha hl.n. × Ostrava ne."""
    from ..normalize import same_place

    if same_place(station, asked):
        return True
    words = lambda text: {w for w in normalize(text).split() if len(w) >= 4}
    return bool(words(station) & words(asked)) or not words(asked)
