"""Kombinování síťových jízdenek: každá zaplatí kus cesty, zbytek běžné jízdné.

Regensburg → Leipzig ve dvou: Bayern-Ticket do Hofu a Sachsen-Ticket dál. Pécs →
Graz: Magyarország24 po hranici a Freizeit-Ticket Steiermark od ní. Pro každý spoj
se najdou úseky, které ručně laděné jízdenky (``geo.PASSES``) i evropský katalog
(``eu_tickets``) pokryjí, a nejlevnější cesta přes ně (Dijkstra po zastávkách).
Mezery mezi jízdenkami se nejdřív odhadnou a teprve u nadějných plánů nacení
u dopravců.
"""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
import logging
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Sequence

from . import de_regional, eu_tickets, geo
from .hacks.base import combine
from .models import ACCESS_MODES, Fare, FareStatus, Journey, Leg, SearchQuery
from .money import get_converter

log = logging.getLogger(__name__)

#: Kolik nadějných plánů s mezerou a kolik různých mezer se nacení u dopravců.
MAX_GAP_PLANS = 8
MAX_GAPS = 6
#: Odhad jízdného za minutu a osobu (Kč) – jen pro výběr plánů, do ceny nejde.
_RATE = {"DE": 4.0, "AT": 3.5, "CH": 8.0, "LI": 8.0}
_DEFAULT_RATE = 1.6
#: Za každou jízdenku navíc – při stejné ceně raději méně jízdenek.
_PER_TICKET = 5.0

Node = tuple[int, int]                    # (pořadí jízdy, pořadí zastávky)


@dataclass(eq=False)
class Ticket:
    """Společné rozhraní ručně laděné jízdenky a jízdenky z katalogu."""

    source: Any                           # geo.RegionalPass | eu_tickets.EuTicket
    amount: Decimal
    czk: Decimal
    _covers: dict[str, bool] = field(default_factory=dict)
    _outside: dict[str, bool] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return self.source.name

    def covers(self, name: str) -> bool:
        if name not in self._covers:
            test = self.source.covers if isinstance(self.source, geo.RegionalPass) else self.source.covers_place
            self._covers[name] = test(name)
        return self._covers[name]

    def outside(self, name: str) -> bool:
        if name not in self._outside:
            test = self.source.outside if isinstance(self.source, geo.RegionalPass) else self.source.outside_place
            self._outside[name] = test(name)
        return self._outside[name]

    @property
    def paying(self) -> str:
        if self.amount == 0:
            return f"{self.name} (bez doplatku)"
        price = eu_tickets._fmt_price(self.amount, self.source.currency)
        return f"{self.name} za {price}" + ("" if self.source.currency == "CZK" else f" (≈ {self.czk:.0f} Kč)")

    @property
    def warning(self) -> str:
        t = self.source
        if isinstance(t, geo.RegionalPass):
            return f"⚠️ {t.name} ({t.area_label}): {t.validity}. {t.except_}; ceny a přesahy ověřte na {t.url}."
        return f"ℹ️ {t.name} ({t.issuer}): {t.summary_note()}." + (f" Ověřte na {t.url}." if t.url else "")

    def journey(self, legs: Sequence[Leg], people: int, paid: bool = False) -> Journey:
        amount, czk = (Decimal(0), Decimal(0)) if paid else (self.amount, self.czk)
        return Journey(provider=self.name, legs=list(legs), fare_status=FareStatus.PRICED,
                       fares=[Fare(amount=amount, currency=self.source.currency, amount_czk=czk,
                                   label=self.name, tariff=f"{people} os.")],
                       deep_link=self.source.url)


def usable_tickets(query: SearchQuery, countries: set[str]) -> list[Ticket]:
    """Jízdenky, které si tahle skupina smí koupit, v zemích cesty."""
    conv = get_converter()
    out = []
    for pass_ in geo.PASSES:
        if pass_.country not in countries and not (set(pass_.transit) & countries):
            continue
        price = None if pass_.round_trip else pass_.price(query.passengers)
        czk = None if price is None else conv.to_czk(price, pass_.currency)
        if czk is not None:
            out.append(Ticket(pass_, price, czk))
    for t in eu_tickets.load_tickets():
        if not (t.countries_covered & countries) or not t.can_auto_price(query.passengers) \
                or eu_tickets._is_duplicate_of_hand_pass(t):
            continue
        price = t.price_for(query.passengers, query.departure)
        czk = None if price is None else Decimal(0) if price == 0 else conv.to_czk(price, t.currency)
        if czk is not None:
            out.append(Ticket(t, price, czk))
    return out


class Route:
    """Spoj rozložený na zastávky, mezi kterými se dá měnit jízdenka."""

    def __init__(self, journey: Journey) -> None:
        self.journey = journey
        self.index = [i for i, leg in enumerate(journey.legs) if leg.mode not in ACCESS_MODES]
        self.rides = [journey.legs[i] for i in self.index]
        #: pro každou jízdu [(stanice, příjezd, odjezd)]
        self.stops = [_timed_stops(leg) for leg in self.rides]

    @property
    def nodes(self) -> list[Node]:
        return [(i, k) for i, stops in enumerate(self.stops) for k in range(len(stops))]

    def name(self, node: Node) -> str:
        return self.stops[node[0]][node[1]][0]

    def arrival(self, node: Node) -> dt.datetime:
        return self.stops[node[0]][node[1]][1]

    def departure(self, node: Node) -> dt.datetime:
        return self.stops[node[0]][node[1]][2]

    def is_end(self, node: Node) -> bool:
        return node[1] in (0, len(self.stops[node[0]]) - 1)

    def cut(self, start: Node, end: Node) -> list[Leg]:
        """Úseky spoje od zastávky ``start`` po ``end`` (včetně přechodů mezi nimi)."""
        legs = []
        for i in range(self.index[start[0]], self.index[end[0]] + 1):
            leg = self.journey.legs[i]
            if leg.mode in ACCESS_MODES:
                legs.append(leg)
                continue
            ride = self.index.index(i)
            stops = self.stops[ride]
            a = start[1] if ride == start[0] else 0
            b = end[1] if ride == end[0] else len(stops) - 1
            if a >= b:
                continue                  # jen přestupní stanice, nejede se
            if (a, b) != (0, len(stops) - 1):
                leg = copy.copy(leg)
                leg.origin, _, leg.departure = stops[a]
                leg.destination, leg.arrival, _ = stops[b]
                leg.stops = [s for s in leg.stops if s.time is not None][a:b + 1]
            legs.append(leg)
        while legs and legs[0].mode in ACCESS_MODES:
            legs.pop(0)
        while legs and legs[-1].mode in ACCESS_MODES:
            legs.pop()
        return legs


def _timed_stops(leg: Leg) -> list[tuple[str, dt.datetime, dt.datetime]]:
    timed = [s for s in leg.stops if s.time is not None]
    if len(timed) < 2 or any(a.time > b.time for a, b in zip(timed, timed[1:])) \
            or timed[0].time != leg.departure or timed[-1].time != leg.arrival:
        return [(leg.origin, leg.departure, leg.departure), (leg.destination, leg.arrival, leg.arrival)]
    out = [(s.name, s.arrival or s.departure, s.departure or s.arrival) for s in timed]
    out[0] = (leg.origin, leg.departure, leg.departure)
    out[-1] = (leg.destination, leg.arrival, leg.arrival)
    return out


@dataclass(frozen=True)
class Run:
    """Souvislý kus spoje, na který platí jedna jízdenka."""

    ticket: Ticket
    start: Node
    end: Node


@dataclass(frozen=True)
class Edge:
    start: Node
    end: Node
    cost: float
    ticket: Ticket | None = None          # None = mezera (běžná jízdenka)


def runs(route: Route, tickets: Sequence[Ticket]) -> list[Run]:
    """Kde která jízdenka platí – nejdelší souvislé kusy."""
    out = []
    for ticket in tickets:
        block: list[Node] = []
        for i, leg in enumerate(route.rides):
            if not ticket.source.vehicle_ok(leg):
                out += _trimmed(route, ticket, block)
                block = []
                continue
            for k in range(len(route.stops[i])):
                if ticket.outside(route.name((i, k))):
                    out += _trimmed(route, ticket, block)
                    block = []
                else:
                    block.append((i, k))
        out += _trimmed(route, ticket, block)
    return out


def _trimmed(route: Route, ticket: Ticket, block: list[Node]) -> list[Run]:
    """Ořízne kus na stanice v oblasti a na dobu platnosti (od 9:00, 24 hodin…)."""
    t = ticket.source
    start = next((n for n in block if ticket.covers(route.name(n)) and t.valid_at(route.departure(n))), None)
    if start is None:
        return []
    end = next((n for n in reversed(block) if n > start and ticket.covers(route.name(n))
                and t.valid_until(route.departure(start), route.arrival(n))), None)
    if end is None or not any(route.departure(a) < route.arrival(b)
                              for a, b in zip([start], [end])):
        return []
    return [Run(ticket, start, end)]


def _gap_cost(route: Route, a: Node, b: Node, payers: int) -> float:
    minutes = sum(
        max(0.0, (route.arrival((i, b[1] if i == b[0] else len(route.stops[i]) - 1))
                  - route.departure((i, a[1] if i == a[0] else 0))).total_seconds() / 60)
        for i in range(a[0], b[0] + 1))
    rate = max(_RATE.get(geo.country_of(route.name(n)) or "", _DEFAULT_RATE) for n in (a, b))
    return (20.0 + minutes * rate) * max(1, payers)


def _inner_ends(route: Route, run: Run, sold: set[Node]) -> list[Node]:
    """První a poslední skutečná stanice kusu – odtud a sem jde koupit běžná jízdenka."""
    inside = [n for n in route.nodes if run.start <= n <= run.end and n in sold
              and run.ticket.covers(route.name(n))]
    return [inside[0], inside[-1]] if inside else []


def best_plan(route: Route, found: Sequence[Run], payers: int, *, gaps: bool) -> list[Edge] | None:
    """Nejlevnější pokrytí celého spoje jízdenkami (``gaps``: i s kusy za běžné jízdné)."""
    from .hacks.split_ticket import is_ticketable

    first: Node = (0, 0)
    last: Node = (len(route.rides) - 1, len(route.stops[-1]) - 1)
    sold = {n for n in route.nodes if is_ticketable(route.name(n))}     # státní hranice není stanice
    keys = sorted({first, last, *(n for n in route.nodes if route.is_end(n)),
                   *(n for r in found for n in (r.start, r.end)),
                   *(n for r in found for n in _inner_ends(route, r, sold))})
    banned: set[tuple[int, Node, Node]] = set()
    for _ in range(25):
        best: dict[Node, tuple[float, Edge | None, Node | None]] = {first: (0.0, None, None)}

        def relax(a: Node, b: Node, cost: float, edge: Edge | None) -> None:
            total = best[a][0] + cost
            if b not in best or total < best[b][0] - 1e-9:
                best[b] = (total, edge, a)

        for a in keys:                    # uzly jdou v pořadí jízdy – stačí jeden průchod
            if a not in best:
                continue
            if a[1] == len(route.stops[a[0]]) - 1 and a != last:
                relax(a, (a[0] + 1, 0), 0.0, None)            # přestup
                continue
            for r in found:
                if not r.start <= a < r.end or not r.ticket.covers(route.name(a)):
                    continue
                for b in keys:
                    if a < b <= r.end and r.ticket.covers(route.name(b)) \
                            and (id(r.ticket), a, b) not in banned:
                        relax(a, b, float(r.ticket.czk) + _PER_TICKET, Edge(a, b, float(r.ticket.czk), r.ticket))
            if gaps and a in sold:
                for b in keys:
                    if a < b and b[1] > 0 and b in sold:
                        cost = _gap_cost(route, a, b, payers)
                        relax(a, b, cost, Edge(a, b, cost))
        if last not in best:
            return None
        plan: list[Edge] = []
        node: Node | None = last
        while node is not None:
            _, edge, node = best[node]
            if edge is not None:
                plan.append(edge)
        plan.reverse()
        bad = [e for e in plan if e.ticket is not None and not _valid(route, e)]
        if not bad:
            return plan
        banned |= {(id(e.ticket), e.start, e.end) for e in bad}
    return None


def _valid(route: Route, edge: Edge) -> bool:
    legs = route.cut(edge.start, edge.end)
    t = edge.ticket.source
    return bool(legs) and t.covers_legs(legs) and t.valid_at(legs[0].departure) \
        and t.valid_until(legs[0].departure, legs[-1].arrival)


def _fits(before: Journey | None, gap: Journey, after: Journey | None) -> bool:
    from .hacks.cd_europe import continues

    return (before is None or continues(before, gap)) and (after is None or continues(gap, after))


async def find(query: SearchQuery, journeys: Sequence[Journey], candidates: Sequence[Journey],
               search, accept, publish=None) -> list[Journey]:
    """Kombinace síťových jízdenek pro ``candidates``.

    ``accept(total, journey)`` rozhoduje, jestli se cena vyplatí; ``journeys`` jsou
    běžně nalezené spoje (pro porovnání doby jízdy)."""
    rides = [j for j in candidates if j.legs and not j.is_hack]
    if not rides:
        return []
    fastest = min(j.arrival - j.departure for j in [*rides, *(j for j in journeys if j.legs)])
    limit = fastest * 2.5 + dt.timedelta(hours=2)
    routes, seen = [], set()
    for j in sorted(rides, key=lambda j: j.arrival - j.departure):
        key = (j.departure, j.arrival, tuple(leg.departure for leg in j.legs if leg.mode not in ACCESS_MODES))
        if key in seen or j.arrival - j.departure > limit:
            continue
        seen.add(key)
        route = Route(j)
        if route.rides:
            routes.append(route)
    countries = {c for r in routes for n in r.nodes if (c := geo.country_of(r.name(n)))}
    tickets = usable_tickets(query, countries)
    payers = sum(1 for p in query.passengers if p.age >= 6)
    whole, partial = [], []
    for route in routes:
        found = runs(route, tickets)
        if not found:
            continue
        only_passes = best_plan(route, found, payers, gaps=False)
        if only_passes:
            whole.append((route, only_passes))
        mixed = best_plan(route, found, payers, gaps=True)
        if mixed and any(e.ticket for e in mixed) and any(e.ticket is None for e in mixed):
            cost = sum(e.cost for e in mixed)
            if accept(Decimal(round(cost * 0.6)), route.journey):   # odhad může být i o dost vedle
                partial.append((cost, route, mixed))

    out = []
    for route, plan in whole:
        out.append(_build(query, route, plan, {}, accept))
    if publish is not None:
        publish([j for j in out if j is not None])
    # přednost mají spoje v den hledání před těmi, co odjíždějí až zítra
    partial.sort(key=lambda p: p[0])
    today = [p for p in partial if p[1].journey.departure - query.departure <= dt.timedelta(hours=20)]
    partial = (today or partial)[:MAX_GAP_PLANS]
    gaps = {_gap_key(route, edge): (route, edge) for _, route, plan in partial for edge in plan if edge.ticket is None}

    async def price(n: int, route: Route, edge: Edge) -> list[Journey]:
        estimate = await de_regional.regional_journey(
            route.cut(edge.start, edge.end), query.passengers, get_converter())
        found = [estimate] if estimate is not None and estimate.price is not None else []
        return found + (await _ask(query, route, edge, search) if n < MAX_GAPS else [])

    tasks = {key: asyncio.create_task(price(n, *gap)) for n, (key, gap) in enumerate(gaps.items())}
    try:
        for _, route, plan in partial:
            keys = [_gap_key(route, edge) for edge in plan if edge.ticket is None]
            offers = {key: await tasks[key] for key in keys}
            out.append(_build(query, route, plan, offers, accept))
            if out[-1] is not None and publish is not None:    # hotové ukázat hned, čas může vypršet
                publish([j for j in out if j is not None])
    finally:
        for task in tasks.values():
            task.cancel()
    return [j for j in out if j is not None]


def _gap_key(route: Route, edge: Edge) -> tuple:
    return route.name(edge.start), route.name(edge.end), route.departure(edge.start), route.arrival(edge.end)


async def _ask(query: SearchQuery, route: Route, edge: Edge, search) -> list[Journey]:
    from .hacks.split_ticket import clean_station_name

    a, b = route.name(edge.start), route.name(edge.end)
    when = route.departure(edge.start) - dt.timedelta(minutes=2)
    czech = [geo.country_of(n) == "CZ" for n in (a, b)]
    try:
        if edge.start == (0, 0) and czech[0]:                 # začátek v Česku prodává ČD
            soon = when - query.departure <= dt.timedelta(hours=2)
            found = await search(query.leg_query(query.origin, clean_station_name(b), None if soon else when),
                                 allow_browser=True, only=["ČD"])
        else:
            found = await search(query.leg_query(clean_station_name(a), clean_station_name(b), when),
                                 allow_browser=any(czech))
    except Exception as exc:                                  # jeden úsek nesmí shodit ostatní
        log.debug("mezera %s – %s: %s", a, b, exc)
        return []
    return [j for j in found if j.price is not None and j.legs and not j.is_hack]


def _build(query: SearchQuery, route: Route, plan: Sequence[Edge], offers: dict, accept) -> Journey | None:
    parts: list[Journey | None] = []
    bought: dict[int, dt.datetime] = {}                       # jízdenka -> odkdy platí
    used: list[Ticket] = []
    for edge in plan:
        if edge.ticket is None:
            parts.append(None)
            continue
        legs = route.cut(edge.start, edge.end)
        since = bought.get(id(edge.ticket))
        t = edge.ticket.source
        paid = (since is not None and not getattr(t, "single", False)
                and getattr(t, "validity_kind", "") != "single_journey"
                and t.valid_until(since, legs[-1].arrival))
        if not paid:
            bought[id(edge.ticket)] = legs[0].departure
            used.append(edge.ticket)
        parts.append(edge.ticket.journey(legs, len(query.passengers), paid))
    for i, edge in enumerate(plan):
        if edge.ticket is not None:
            continue
        before = parts[i - 1] if i else None
        after = parts[i + 1] if i + 1 < len(parts) else None
        fitting = [j for j in offers.get(_gap_key(route, edge), ())
                   if j.departure >= query.departure and _fits(before, j, after)]
        if not fitting:
            return None
        parts[i] = min(fitting, key=lambda j: (j.price, j.arrival))
    if not used:
        return None
    total = sum((p.price for p in parts), Decimal(0))
    if not accept(total, route.journey):
        return None
    lines = "; ".join(f"{p.origin} → {p.destination}: {p.provider} {p.price:.0f} Kč" for p in parts)
    note = (f"🎟️ Kombinace jízdenek, celkem {total:.0f} Kč: {lines}. "
            f"Síťové jízdenky: {', '.join(t.paying for t in dict.fromkeys(used))}."
            if len(parts) > 1 else f"🎟️ {used[0].paying} platí v celém spoji.")
    merged = combine(" + ".join(dict.fromkeys(p.provider for p in parts)), parts,
                     notes=[note, *(t.warning for t in dict.fromkeys(used))])
    return merged
