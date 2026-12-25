"""Plánovač tras po celé Evropě (Transitous) – spoj bez ceny, který ocení hack.

IDOS zná jen cesty z Česka nebo do Česka. Pro cesty jinde (Kraków → Hamar,
Stockholm → Amsterdam, Valencie → Turín) plánuje trasu Transitous
(api.transitous.org, MOTIS nad otevřenými jízdními řády celé Evropy):
vlaky, dálkové autobusy (FlixBus, BlaBlaCar) i místní dopravu, s dopravcem
každého úseku. Ceny nezná – spoje vrací bez ceny s rozpisem jízdenek
(``raw["plans"]``) a hack ``idos_complete`` je ocení u prodejců: celý kus
u dopravce, který obsluhuje obě země, jinak po kusech v přestupech a na
hranicích (PKP do Berlína, DB/DSB do Kodaně, SJ do Osla, Vy do Hamaru).

Jak se vybírá místo: zahraniční město má v databázi měst souřadnice středu –
ty dostane Transitous a nádraží si vybere podle trasy (Paříž má šest hlavních
nádraží; geokódování podle jména vracelo i zastávky z cizích dat, „Kraków“ ze
švédského feedu nebo Paříž v Brazílii). České místo hledá Transitous podle
jména (data CIS JŘ).

Městská doprava na začátku a na konci cesty (tramvaj na nádraží) se z trasy
vypustí – spoj začíná a končí na nádraží. MHD uprostřed (metro mezi nádražími)
zůstane jako úsek „MHD“ bez ceny (jízdenku koupíte na místě).

Když Transitous trasu nenajde, zkouší se postupně:

1. od zastávek místo středu města,
2. s chůzí až hodinu k první a od poslední zastávky (výchozích 15 minut ze
   středu menšího města často nestačí na nádraží),
3. z nejbližšího / do nejbližšího většího města (Pérama → Pireus) – výsledek
   nese poznámku, že kus cesty zbývá,
4. po dvou částech přes velké evropské uzly – cestu napříč Evropou (Bulle →
   Pireus) plánovač celou nevrátí, i když zná obě poloviny přes Frankfurt.

Ocení se první 3 spoje (jako u ostatních dopravců spoj po spoji).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import math
from typing import Any

from .. import buy_at, city, geo, stations, ticketplan, transitous
from ..errors import StationNotFoundError
from ..models import DEFAULT_TZ, FareStatus, Journey, Leg, Mode, SearchQuery, Stop
from ..normalize import normalize, same_place
from ..registry import PROVIDERS
from ..trace import trace
from .base import PRICE_SCOPE_COUNT, HttpProvider, scope_end

log = logging.getLogger(__name__)

PLACE_TTL = 30 * 24 * 3600
#: Záložní zastávka (z dat země města) nejdál tolik km od středu.
HOME_STOP_KM = 10.0
#: Úsek MHD: tramvaj/metro, nebo autobus kratší než tolik km.
LOCAL_KM = 20.0
MAX_RIDES = 9
#: … a když žádný spoj s tolika jízdami není (Irsko → Bosna), až tolik.
MAX_RIDES_LONG = 18
#: Nejdelší chůze k první a od poslední zastávky ve druhém pokusu (s).
FAR_WALK = {"maxPreTransitTime": 3600, "maxPostTransitTime": 3600}
#: Uzly, přes které se skládá cesta, kterou plánovač celou nenajde.
HUBS = {"Frankfurt nad Mohanem": (50.107, 8.663), "Vídeň": (48.185, 16.378), "Paříž": (48.877, 2.359),
        "Berlín": (52.525, 13.369), "Mnichov": (48.140, 11.558), "Milán": (45.485, 9.204),
        "Budapešť": (47.500, 19.084), "Záhřeb": (45.805, 15.979), "Bělehrad": (44.796, 20.438),
        "Sofie": (42.712, 23.321), "Bukurešť": (44.446, 26.074), "Istanbul": (41.040, 28.895),
        "Varšava": (52.229, 21.003), "Vilnius": (54.670, 25.285), "Kodaň": (55.673, 12.565),
        "Stockholm": (59.330, 18.058), "Brusel": (50.836, 4.336), "Londýn": (51.531, -0.126),
        "Lyon": (45.761, 4.860), "Barcelona": (41.379, 2.140), "Madrid": (40.407, -3.689)}
#: Kolik uzlů se nejvýš zkusí (každý = dva dotazy), jen s rozumnou zajížďkou
#: a ne na samém začátku nebo konci cesty.
MAX_HUBS = 3
HUB_DETOUR = 1.5
HUB_MIN_KM = 150.0
#: Rezerva na přestup mezi oběma částmi cesty.
HUB_CHANGE = dt.timedelta(minutes=60)
MODES = {"BUS": Mode.BUS, "COACH": Mode.BUS, "TRAM": Mode.TRAM, "SUBWAY": Mode.METRO, "METRO": Mode.METRO,
         "FERRY": Mode.FERRY, "WALK": Mode.WALK, "RAIL": Mode.TRAIN, "HIGHSPEED_RAIL": Mode.TRAIN,
         "LONG_DISTANCE": Mode.TRAIN, "NIGHT_RAIL": Mode.TRAIN, "REGIONAL_FAST_RAIL": Mode.TRAIN,
         "REGIONAL_RAIL": Mode.TRAIN, "SUBURBAN": Mode.TRAIN}


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


def pick_czech(name: str, results: list[dict[str, Any]]) -> str | None:
    """České místo jen z českých dat (``cz-…``) – „Olomouc“ jinak padne na
    estonskou zastávku. Přednost má vlaková stanice (CZPTT) jménem obce."""
    wanted = normalize(name)
    best, best_key = None, None
    for r in results:
        rid = str(r.get("id") or "")
        if r.get("type") != "STOP" or not rid.startswith("cz-"):
            continue
        rname = normalize(str(r.get("name") or ""))
        if not rname.startswith(wanted.split(" ")[0]):
            continue
        key = ("CZPTT" not in rid, rname != wanted and not rname.startswith(wanted + " "), len(rname))
        if best_key is None or key < best_key:
            best, best_key = rid, key
    return best or transitous.pick_place(name, [r for r in results if str(r.get("id") or "").startswith("cz-")])


def leg_mode(raw: dict[str, Any]) -> Mode:
    mode = str(raw.get("mode") or "")
    if mode in MODES:
        return MODES[mode]
    kind = transitous.kind_of(raw)
    return Mode.BUS if "autobus" in kind else Mode.TRAM if kind == "tramvaj" else \
        Mode.METRO if kind == "metro" else Mode.TRAIN


#: Krátká jízda vlakem po městě (S-Bahn Lichtenberg → Hauptbahnhof) = MHD.
LOCAL_TRAIN_KM = 12.0


def is_local(leg: Leg, length: float) -> bool:
    if leg.mode is Mode.TRAIN:
        return 0 < length < LOCAL_TRAIN_KM
    return leg.mode in (Mode.TRAM, Mode.METRO) or (leg.mode is Mode.BUS and length < LOCAL_KM
                                                     and "flix" not in leg.carrier.lower())


@PROVIDERS.register()
class PlannerProvider(HttpProvider):
    name = "Plánovač"
    label = "Plánovač tras po Evropě (Transitous) – trasu ocení dopravci po kusech"
    multi_passenger = True
    provides_prices = False         # cenu doplní hack idos_complete
    currency = "EUR"
    countries = ()
    region = "west"
    czech_names = True
    international_only = True
    hack_legs = False
    min_interval = 0.6
    max_duration = dt.timedelta(days=6)
    exact_places = True             # hledá podle souřadnic („Bus Station“ v Lichfieldu není obec Buš)

    async def places(self, name: str) -> list[str]:
        """Kde v Transitous začít/skončit: u zahraničního města souřadnice středu
        a jako záloha zastávka z dat té země nejblíž středu (ze středu Košic
        Transitous cestu nenajde, ze zastávky ŽSR ano); u českého místa zastávka."""
        key = f"planner-place5:{normalize(name)}"
        cached = self.cache.get(self.name, key)
        if cached:
            return list(cached)
        city = stations.place(name)
        headers = {"User-Agent": transitous.USER_AGENT}
        out: list[str] = []
        if city is not None and city.code and city.lat is not None:
            out.append(f"{city.lat},{city.lon}")
            found = await self.client.get_json(f"{transitous.API}/v1/geocode",
                                               params={"text": city.local or city.name, "language": "en"},
                                               headers=headers)
            home = [r for r in found or [] if r.get("type") == "STOP" and r.get("lat") is not None
                    and str(r.get("id") or "").lower().startswith(f"{city.code.lower()}-")
                    and _km(city.lat, city.lon, float(r["lat"]), float(r["lon"])) <= HOME_STOP_KM]
            if home:
                home.sort(key=lambda r: _km(city.lat, city.lon, float(r["lat"]), float(r["lon"])))
                out.append(str(home[0]["id"]))
        else:
            found = await self.client.get_json(f"{transitous.API}/v1/geocode",
                                               params={"text": name, "language": "cs"}, headers=headers)
            chosen = pick_czech(name, found or [])
            if chosen is not None:
                out.append(chosen)
        if not out:
            raise StationNotFoundError(self.name, f"místo {name!r} Transitous nezná")
        trace(f"plánovač: {name} → {' / '.join(out)}")
        self.cache.set(self.name, key, out, ttl=PLACE_TTL)
        return out

    async def search(self, query: SearchQuery) -> list[Journey]:
        if not geo.leaves_czechia(query.origin, query.destination):
            raise StationNotFoundError(self.name, "cesty po Česku plánuje IDOS")
        origins, destinations = await asyncio.gather(
            self.places(query.origin), self.places(query.destination)
        )
        tries = [(origins[0], destinations[0])]
        if (origins[-1], destinations[-1]) != tries[0]:
            tries.append((origins[-1], destinations[-1]))
        itineraries: list[dict[str, Any]] = []
        for far in (False, True):
            for origin, destination in tries:
                itineraries = await self.plan(query, origin, destination, query.departure, far=far)
                if itineraries:
                    break
                trace(f"plánovač: z {origin} do {destination} nic" + (" ani s delší chůzí" if far else ""))
            if itineraries:
                break
        if not itineraries:
            itineraries = await self.nearby(query, origins[0], destinations[0])
        journeys = self.to_journeys(itineraries, query, MAX_RIDES) or \
            self.to_journeys(itineraries, query, MAX_RIDES_LONG)
        until = scope_end(query, [j.departure for j in journeys])
        journeys.sort(key=lambda j: (j.departure, j.arrival))
        inside = [j for j in journeys if j.departure <= until]
        if journeys and not inside:
            first = journeys[0].departure.astimezone(DEFAULT_TZ)
            self.note(f"v hledaném čase nic nejede, nejbližší spoj odjíždí {first:%d.%m. v %H:%M}")
            inside = [j for j in journeys if j.departure <= until + query.window]
        journeys = inside
        return journeys if query.connections_only else journeys[:PRICE_SCOPE_COUNT]

    async def plan(self, query: SearchQuery, origin: str, destination: str, when: dt.datetime,
                   *, far: bool = False) -> list[dict[str, Any]]:
        """Jeden dotaz na plánovač – trasy od ``when``, bez letadel."""
        params: dict[str, Any] = {
            "fromPlace": origin, "toPlace": destination, "numItineraries": 10 if query.connections_only else 6,
            "time": when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            # čistě vlakové spojení, jinak vše pozemní – bez letadel
            "transitModes": "RAIL" if query.trains_only else transitous.GROUND_MODES}
        if far:
            params.update(FAR_WALK)
        data = await self.client.get_json(f"{transitous.API}/v5/plan", params=params,
                                          headers={"User-Agent": transitous.USER_AGENT}) or {}
        return [it for it in data.get("itineraries") or []
                if not any(transitous.is_air(leg) for leg in it.get("legs") or [])]

    async def nearby(self, query: SearchQuery, origin: str, destination: str) -> list[dict[str, Any]]:
        """Trasa z/do nejbližšího většího města, jinak složená přes velký uzel."""
        starts: list[tuple[str, stations.Place | None]] = [(origin, None)]
        ends: list[tuple[str, stations.Place | None]] = [(destination, None)]
        for name, options in ((query.origin, starts), (query.destination, ends)):
            here = stations.place(name)
            big = stations.bigger_nearby(here) if here is not None else None
            if big is not None:
                options.append((f"{big.lat},{big.lon}", big))
        pairs = [(a, b) for a in starts for b in ends][1:]           # bez náhrady už se zkoušelo
        answers = await asyncio.gather(*(self.plan(query, a[0], b[0], query.departure, far=True) for a, b in pairs))
        for (a, b), found in zip(pairs, answers):
            if found:
                self.replaced(query, a[1], b[1])
                return found
        return await self.via_hub(query, starts, ends)

    def replaced(self, query: SearchQuery, start: stations.Place | None, end: stations.Place | None) -> None:
        """Poznámka: spoj začíná nebo končí ve vedlejším městě."""
        for name, big, what in ((query.origin, start, "z místa"), (query.destination, end, "do místa")):
            here = stations.place(name)
            if big is None or here is None:
                continue
            away = geo.km((here.lat, here.lon), (big.lat, big.lon))
            self.note(f"Přímo {what} {name} plánovač spoj nezná – hledáno {'z' if what[0] == 'z' else 'do'} "
                      f"města {big.name} ({away:.0f} km vzdušnou čarou), zbytek cesty je potřeba zajistit zvlášť.")

    async def via_hub(self, query: SearchQuery, starts: list[tuple[str, stations.Place | None]],
                      ends: list[tuple[str, stations.Place | None]]) -> list[dict[str, Any]]:
        """Cesta složená ze dvou částí přes velký uzel; při neúspěchu vysvětlí proč."""
        a, b = ((p.lat, p.lon) if p is not None and p.lat is not None and p.lon is not None
                else geo.CZ_CENTER for p in (stations.place(query.origin), stations.place(query.destination)))
        hubs = hubs_near(a, b)
        if not hubs:
            self.note("Plánovač Transitous mezi těmito místy žádnou pozemní cestu nezná.")
            return []
        leaves = False                       # vede z výchozího místa cesta aspoň do uzlu?

        async def to_hub(hub: str) -> tuple[Any, list[dict[str, Any]]]:
            for start in starts:
                first = [it for it in await self.plan(query, start[0], "{},{}".format(*HUBS[hub]),
                                                      query.departure, far=True)
                         if transitous._time(it["startTime"]) <= query.window_end]
                if first:
                    return start, first
            return None, []

        for hub, (start, first) in zip(hubs, await asyncio.gather(*(to_hub(hub) for hub in hubs))):
            point = "{},{}".format(*HUBS[hub])
            if not first:
                trace(f"plánovač: {query.origin} → {hub}: nic")
                continue
            leaves = True
            ready = min(transitous._time(it["endTime"]) for it in first) + HUB_CHANGE
            for end in ends:
                second = await self.plan(query, point, end[0], ready, far=True)
                joined = join_halves(first, second)
                if joined:
                    trace(f"plánovač: přes uzel {hub} složeno {len(joined)} tras")
                    self.note(f"Plánovač cestu v celku nenašel, trasa je složená přes uzel {hub}.")
                    self.replaced(query, start[1], end[1])
                    return joined
            trace(f"plánovač: {hub} → {query.destination}: nic")
        what = f"spoj do místa {query.destination}" if leaves else f"odjezd z místa {query.origin}"
        self.note(f"Plánovač Transitous nenašel žádný {what} – pro tu oblast nemá jízdní řády, "
                  "nebo tam v hledaném čase pozemní doprava nejezdí.")
        return []

    def to_journeys(self, itineraries: list[dict[str, Any]], query: SearchQuery, max_rides: int) -> list[Journey]:
        journeys: list[Journey] = []
        for it in itineraries:
            journey = self.to_journey(it, query, max_rides)
            if journey is None:
                continue
            if any((journey.departure, journey.arrival) == (o.departure, o.arrival) for o in journeys):
                continue
            journeys.append(journey)
        return journeys

    def to_journey(self, it: dict[str, Any], query: SearchQuery, max_rides: int = MAX_RIDES) -> Journey | None:
        legs: list[Leg] = []
        lengths: list[float] = []
        for raw in it.get("legs") or []:
            leg = parse_leg(raw)
            if leg is None:
                return None
            a, b = raw.get("from") or {}, raw.get("to") or {}
            length = _km(a["lat"], a["lon"], b["lat"], b["lon"]) if None not in (
                a.get("lat"), a.get("lon"), b.get("lat"), b.get("lon")) else 0.0
            legs.append(leg)
            lengths.append(length)
        # MHD a chůze na začátku a na konci: spoj začíná a končí na nádraží.
        # U českého konce jen MHD po tom městě – vlak Ostrava → Bohumín (8 km)
        # je část cesty, ne městská doprava
        def local_end(leg: Leg, length: float, place: str, inner: str) -> bool:
            if leg.mode is Mode.WALK:
                return True
            if not is_local(leg, length):
                return False
            return geo.country_of(place) not in (None, "CZ") or same_place(inner, place)

        while legs and local_end(legs[0], lengths[0], query.origin, legs[0].destination):
            legs.pop(0), lengths.pop(0)
        while legs and local_end(legs[-1], lengths[-1], query.destination, legs[-1].origin):
            legs.pop(), lengths.pop()
        if not same_place(query.origin, query.destination):
            # vlak dojel do Benátek (Venezia S. Lucia) – vaporetto po městě k cestě nepatří
            start, end = city.main_part(legs, query.origin, query.destination)
            legs, lengths = legs[start:end], lengths[start:end]
        # tentýž vlak rozdělený mezi data dvou dopravců (Eurostar 9113 Brusel →
        # Lille → Londýn) je jedna jízda – a jedna jízdenka
        joined = ticketplan.join_through_legs(legs)
        if len(joined) < len(legs):
            lengths = _rejoined_lengths(legs, lengths, joined)
            legs = joined
        rides = [(leg, n) for leg, n in zip(legs, lengths) if leg.mode is not Mode.WALK]
        if not rides or len(rides) > max_rides:
            return None
        journey = Journey(provider=self.name, legs=legs, fare_status=FareStatus.UNKNOWN,
                          deep_link="https://transitous.org/")
        if query.connections_only:
            return journey
        plan: list[dict] = []
        for k, (leg, length) in enumerate(rides):
            kind = "local" if is_local(leg, length) else "buy"
            last = max(len(leg.stops), 2) - 1
            if plan and plan[-1]["kind"] == kind == "buy":
                plan[-1]["to"] = [k, last]
            else:
                plan.append({"kind": kind, "from": [k, 0], "to": [k, last], "splits": 6})
        journey.raw = {"plans": [plan]}
        journey.notes.append("Trasa z plánovače Transitous – jízdenky na jednotlivé kusy dohledá hack "
                             "„Spoje z IDOS / plánovače: úseky ocení dopravci“.")
        where = buy_at.note(legs)
        if where:
            journey.notes.append(where)
        return journey


def hubs_near(a: tuple[float, float], b: tuple[float, float]) -> list[str]:
    """Uzly na cestě z ``a`` do ``b``, od nejmenší zajížďky."""
    direct = geo.km(a, b)
    ranked = []
    for name, point in HUBS.items():
        there, on = geo.km(a, point), geo.km(point, b)
        if min(there, on) >= HUB_MIN_KM and there + on <= direct * HUB_DETOUR:
            ranked.append((there + on, name))
    return [name for _, name in sorted(ranked)[:MAX_HUBS]]


def join_halves(first: list[dict[str, Any]], second: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ke každé první části nejdřív přijíždějící druhá, která se po ní stihne."""
    out = []
    for a in first:
        ready = transitous._time(a["endTime"]) + HUB_CHANGE
        after = [b for b in second if transitous._time(b["startTime"]) >= ready]
        if after:
            b = min(after, key=lambda it: transitous._time(it["endTime"]))
            out.append({"startTime": a["startTime"], "endTime": b["endTime"], "legs": [*a["legs"], *b["legs"]]})
    return out


def _rejoined_lengths(legs: list[Leg], lengths: list[float], joined: list[Leg]) -> list[float]:
    """Délky (km vzdušnou čarou) úseků po ``join_through_legs`` – spojený úsek
    má součet délek svých částí."""
    out: list[float] = []
    i = 0
    for leg in joined:
        total = 0.0
        while i < len(legs):
            part, length = legs[i], lengths[i]
            i += 1
            if part.mode is Mode.WALK and leg.mode is not Mode.WALK:
                continue                 # vynechaný přesun uvnitř spojeného úseku
            total += length
            if part.arrival == leg.arrival and part.destination == leg.destination:
                break
        out.append(total)
    return out


def _stop(raw: dict[str, Any]) -> str:
    """Jméno zastávky; zahraniční bez města („Burgh Quay“) ho dostane podle polohy."""
    name = transitous.stop_name(raw)
    if not name or name in ("START", "END") or str(raw.get("stopId") or "").startswith("cz-"):
        return name
    return stations.with_town(name, raw.get("lat"), raw.get("lon"))


def parse_leg(raw: dict[str, Any]) -> Leg | None:
    dep, arr = transitous._time(raw.get("startTime")), transitous._time(raw.get("endTime"))
    if dep is None or arr is None:
        return None
    mode = leg_mode(raw)
    origin, destination = _stop(raw.get("from") or {}), _stop(raw.get("to") or {})
    if mode is Mode.WALK:
        return Leg(origin=origin, destination=destination, departure=dep, arrival=arr, mode=Mode.WALK,
                   line="přesun")
    stops = [Stop(origin, departure=dep)]
    for s in raw.get("intermediateStops") or []:
        stops.append(Stop(_stop(s),
                          arrival=transitous._time(s.get("arrival") or s.get("scheduledArrival")),
                          departure=transitous._time(s.get("departure") or s.get("scheduledDeparture"))))
    stops.append(Stop(destination, arrival=arr))
    kind = "vlak" if mode is Mode.TRAIN else transitous.kind_of(raw)
    return Leg(origin=origin, destination=destination, departure=dep, arrival=arr, mode=mode,
               carrier=str(raw.get("agencyName") or ""), line=transitous.line_of(raw, kind), stops=stops)
