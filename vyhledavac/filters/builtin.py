"""Vestavěné filtry.

Každý je samostatný a bezstavový, takže se dají libovolně kombinovat.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import replace
from decimal import Decimal
from typing import Any

from ..models import ACCESS_MODES, FareStatus, Journey, Leg, Mode, SearchQuery
from ..normalize import same_place
from ..registry import FILTERS
from .base import Filter


@FILTERS.register()
class DepartureWindow(Filter):
    """Nechá jen spoje odjíždějící v zadaném okně od požadovaného času.

    Původní kód tohle dělal přes ``(dep - req) % 1440 <= 720``, což u spojů
    přes půlnoc propouštělo i spoje z předchozího dne. Se skutečnými
    ``datetime`` je porovnání triviální a správné.
    """

    name = "departure_window"
    label = "Časové okno odjezdu"

    def apply(self, journeys: list[Journey], query: SearchQuery) -> list[Journey]:
        hours = self.options.get("hours")
        window = dt.timedelta(hours=float(hours)) if hours is not None else query.window
        end = query.departure + window
        inside = [j for j in journeys if query.departure <= j.departure <= end]
        need_more = (not inside) if query.connections_only else (not any(j.price is not None for j in inside))
        if need_more:
            # v okně nic s cenou (Sofie → Segedín: jediný oceněný vlak jede až ve 22:00)
            # – ukážeme i další půlden, ať uživatel vidí aspoň nejbližší použitelný spoj
            end += window
            inside = [j for j in journeys if query.departure <= j.departure <= end]
        return inside


@FILTERS.register()
class MaxPrice(Filter):
    """Strop ceny. Spoje bez ceny se dají volitelně ponechat."""

    name = "max_price"
    label = "Maximální cena"

    def apply(self, journeys: list[Journey], query: SearchQuery) -> list[Journey]:
        limit = self.options.get("limit")
        if limit is None:
            return journeys
        limit = Decimal(str(limit))
        keep_unknown = bool(self.options.get("keep_unknown", True))
        out = []
        for journey in journeys:
            price = journey.price
            if price is None:
                if keep_unknown:
                    out.append(journey)
                continue
            if price <= limit:
                out.append(journey)
        return out


@FILTERS.register()
class MaxDuration(Filter):
    """Strop doby jízdy v hodinách."""

    name = "max_duration"
    label = "Maximální doba jízdy"

    def apply(self, journeys: list[Journey], query: SearchQuery) -> list[Journey]:
        hours = self.options.get("hours")
        if hours is None:
            return journeys
        limit = dt.timedelta(hours=float(hours))
        return [j for j in journeys if j.duration <= limit]


@FILTERS.register()
class MaxTransfers(Filter):
    """Nejvýše N přestupů. ``0`` znamená jen přímé spoje."""

    name = "max_transfers"
    label = "Maximální počet přestupů"

    def apply(self, journeys: list[Journey], query: SearchQuery) -> list[Journey]:
        limit = self.options.get("limit")
        if limit is None:
            return journeys
        limit = int(limit)
        return [j for j in journeys if _real_transfers(j) <= limit]


@FILTERS.register()
class MinTransferTime(Filter):
    """Zahodí spoje s nereálně krátkým přestupem.

    Jízdní řády občas nabídnou přestup na dvě minuty přes celé nádraží.
    """

    name = "min_transfer_time"
    label = "Minimální čas na přestup"

    def apply(self, journeys: list[Journey], query: SearchQuery) -> list[Journey]:
        minutes = float(self.options.get("minutes", 5))
        limit = dt.timedelta(minutes=minutes)
        out = []
        for journey in journeys:
            gaps = [
                journey.legs[i + 1].departure - journey.legs[i].arrival
                for i in range(len(journey.legs) - 1)
                if journey.legs[i].mode not in ACCESS_MODES and journey.legs[i + 1].mode not in ACCESS_MODES
            ]
            if all(gap >= limit for gap in gaps):
                out.append(journey)
        return out


@FILTERS.register()
class OnlyModes(Filter):
    """Jen vybrané druhy dopravy, např. ``modes=['train']``."""

    name = "only_modes"
    label = "Druh dopravy"

    def apply(self, journeys: list[Journey], query: SearchQuery) -> list[Journey]:
        wanted = self.options.get("modes")
        if not wanted:
            return journeys
        allowed = {Mode(m) if not isinstance(m, Mode) else m for m in wanted}
        allowed.update(ACCESS_MODES)  # pěší přesun ani dojezd na kole nevadí
        return [j for j in journeys if j.modes <= allowed]


@FILTERS.register()
class RegionalOnly(Filter):
    """Jen regionální vlaky v Německu a Rakousku (``SearchQuery.regional_only``
    nebo ``enabled=True``): spoj s ICE/IC/EC/RJ/NJ po DE/AT vypadne."""

    name = "regional_only"
    label = "Jen regionální vlaky (DE, AT)"

    def apply(self, journeys: list[Journey], query: SearchQuery) -> list[Journey]:
        if not (query.regional_only or self.options.get("enabled")):
            return journeys
        from .. import geo

        return [j for j in journeys if all(geo.is_regional_leg(leg) for leg in j.legs)]


@FILTERS.register()
class RequirePrice(Filter):
    """Jen spoje se známou cenou (pro řazení podle ceny)."""

    name = "require_price"
    label = "Pouze s cenou"

    def apply(self, journeys: list[Journey], query: SearchQuery) -> list[Journey]:
        if query.connections_only:
            return journeys
        return [j for j in journeys if j.price is not None]


@FILTERS.register()
class DropSoldOut(Filter):
    """Zahodí vyprodané spoje."""

    name = "drop_sold_out"
    label = "Skrýt vyprodané"

    def apply(self, journeys: list[Journey], query: SearchQuery) -> list[Journey]:
        return [j for j in journeys if j.fare_status is not FareStatus.SOLD_OUT]


@FILTERS.register()
class Deduplicate(Filter):
    """Sloučí tentýž spoj nalezený více dopravci.

    Za shodný považujeme spoj se stejným odjezdem i příjezdem. Ponecháme ten
    s nižší cenou, ale převezmeme podrobnosti trasy od toho, kdo je má –
    typicky ČD/ÖBB znají zastávky, ale prodejce je levnější.
    """

    name = "deduplicate"
    label = "Sloučit duplicity"

    def apply(self, journeys: list[Journey], query: SearchQuery) -> list[Journey]:
        best: dict[tuple, Journey] = {}
        for journey in journeys:
            key = (journey.departure, journey.arrival, journey.is_hack)
            current = best.get(key)
            if current is None:
                best[key] = journey
                continue
            winner, loser = _cheaper(current, journey)
            # Podrobnější trasa vyhrává nad chudší, i když přišla od dražšího.
            if _stop_count(loser) > _stop_count(winner):
                notes = list(winner.notes)
                if loser.provider != winner.provider:
                    note = f"trasa podle {loser.provider}"
                    if note not in notes:
                        notes.append(note)
                winner = replace(winner, legs=list(loser.legs), notes=notes)
            best[key] = winner
        # Spoj bez ceny, ke kterému hack našel jízdenky (tentýž odjezd i příjezd):
        # stačí ten s cenou – jinak se ve výpisu tentýž spoj ukáže dvakrát.
        priced_hacks = {(j.departure, j.arrival) for j in best.values() if j.is_hack and j.price is not None}
        return [j for j in best.values()
                if j.is_hack or j.price is not None or (j.departure, j.arrival) not in priced_hacks]


@FILTERS.register()
class SameTrip(Filter):
    """Tentýž vlakový spoj od několika zdrojů (ÖBB, NS, IDOS, Transitous…) jen jednou.

    Spoj bez ceny se schová, když jiný spoj jede stejnými vlaky (aspoň dvě
    společná čísla spojů) a odjíždí stejně nebo později a přijede stejně nebo
    dřív – nejlépe s cenou. Vídeň → Rotterdam: ICE 1214 + ICE 912 + ICE 120
    + IC 2880 vrátilo pět zdrojů, s cenou jen ČD; ve výpisu zůstane ten s cenou.
    """

    name = "same_trip"
    label = "Sloučit tentýž spoj z více zdrojů"

    def apply(self, journeys: list[Journey], query: SearchQuery) -> list[Journey]:
        cores = [_train_numbers(j) for j in journeys]
        drop: set[int] = set()
        for i, x in enumerate(journeys):
            if x.price is not None or x.fare_status is FareStatus.SOLD_OUT or len(cores[i]) < 1:
                continue
            for k, y in enumerate(journeys):
                if k == i or k in drop:
                    continue
                shared = cores[i] & cores[k]
                if len(shared) < min(2, len(cores[i])):
                    continue
                if not (y.departure >= x.departure and y.arrival <= x.arrival):
                    # tytéž vlaky, stejný odjezd – zdroje se liší jen v cílové
                    # stanici ve městě (ÖBB LEO 411 do 14:18, Leo Express 14:25)
                    if not (y.price is not None and cores[i] == cores[k]
                            and abs(y.departure - x.departure) <= dt.timedelta(minutes=2)
                            and abs(y.arrival - x.arrival) <= dt.timedelta(minutes=15)):
                        continue
                same_times = y.departure == x.departure and y.arrival == x.arrival
                if y.price is None and same_times and (_stop_count(y), -k) <= (_stop_count(x), -i):
                    continue          # rovnocenná dvojice bez ceny: nechá se ta podrobnější
                drop.add(i)
                break
        # tentýž dálkový autobus: plánovač ho vede na letiště, dopravce na
        # autobusové nádraží (FlixBus Ostrava 8:15 → Kraków Balice / MDA)
        for i, x in enumerate(journeys):
            if i in drop or x.price is not None or x.fare_status is FareStatus.SOLD_OUT:
                continue
            bus = _single_coach(x)
            if bus is None:
                continue
            for k, y in enumerate(journeys):
                if k == i or k in drop or y.price is None:
                    continue
                other = _single_coach(y)
                if other is not None and _same_coach(bus, other):
                    drop.add(i)
                    break
        return [j for n, j in enumerate(journeys) if n not in drop]


#: Dálkoví autobusoví dopravci – podle části jména dopravce nebo linky.
_COACH_BRANDS = ("flix", "regiojet")


def _single_coach(journey: Journey) -> tuple[str, Leg] | None:
    """(značka, úsek) u spoje jedním dálkovým autobusem, jinak ``None``."""
    rides = [leg for leg in journey.legs if leg.mode not in ACCESS_MODES]
    if len(rides) != 1 or rides[0].mode is not Mode.BUS:
        return None
    text = f"{journey.provider} {rides[0].carrier} {rides[0].line}".lower()
    brand = next((b for b in _COACH_BRANDS if b in text), None)
    return (brand, rides[0]) if brand else None


def _same_coach(a: tuple[str, Leg], b: tuple[str, Leg]) -> bool:
    from ..city import city_of

    (brand_a, x), (brand_b, y) = a, b
    if brand_a != brand_b or abs(x.departure - y.departure) > dt.timedelta(minutes=3) \
            or abs(x.arrival - y.arrival) > dt.timedelta(minutes=60):
        return False
    here, there = city_of(x.origin), city_of(x.destination)
    return here is not None and there is not None and here == city_of(y.origin) and there == city_of(y.destination)


@FILTERS.register()
class ParetoOptimal(Filter):
    """Nechá jen nedominované spoje.

    Spoj je dominovaný, když existuje jiný, který

    * odjíždí stejně nebo později, přijíždí stejně nebo dřív a není dražší
      (při stejné ceně musí být v něčem lepší a nemít víc přestupů) – např.
      ze dvou cest za 124 Kč s příjezdem 12:07 zbude ta s pozdějším odjezdem;
    * nebo odjíždí nejvýš ``earlier_minutes`` (výchozí 30) minut dřív,
      přesto přijede dřív, jede kratší dobu, je levnější, nemá víc přestupů
      a nepoužívá jiný druh dopravy (vlak nevytlačí autobus a naopak).

    Takový spoj nemá smysl nabízet.
    """

    name = "pareto"
    label = "Jen rozumné kompromisy"

    def apply(self, journeys: list[Journey], query: SearchQuery) -> list[Journey]:
        window = dt.timedelta(minutes=float(self.options.get("earlier_minutes", 30)))
        priced = [j for j in journeys if j.price is not None]
        others = [j for j in journeys if j.price is None]
        keep: list[Journey] = []
        for candidate in priced:
            dominated = False
            for other in priced:
                if other is candidate:
                    continue
                if _dominates(other, candidate, window):
                    dominated = True
                    break
            if not dominated:
                keep.append(candidate)
        return keep + others


@FILTERS.register()
class PriceBackfill(Filter):
    """Doplní cenu spojům, u kterých ji dopravce nevrací.

    Některé zdroje znají jízdní řád, ale ne ceny – typicky ÖBB přes HAFAS.
    Jiný dopravce přitom může **ten samý vlak** prodávat. Tenhle filtr
    takové dvojice spáruje podle čísla spoje a času odjezdu a cenu převezme.

    Párujeme opatrně: musí sedět číslo spoje (např. "RJ 55") **a** odjezd
    se nesmí lišit o víc než pár minut. Převzatá cena se vždy označí
    poznámkou, aby bylo jasné, že ji prodává někdo jiný – uživatel pak ví,
    kde jízdenku hledat.
    """

    name = "price_backfill"
    label = "Doplnit ceny od jiných dopravců"

    def apply(self, journeys: list[Journey], query: SearchQuery) -> list[Journey]:
        if query.connections_only:
            return journeys
        tolerance = dt.timedelta(minutes=float(self.options.get("tolerance_minutes", 5)))
        donors = [(j, _train_numbers(j)) for j in journeys if j.price is not None and not j.is_hack]
        donors = [(j, nums) for j, nums in donors if nums]
        if not donors:
            return journeys

        out: list[Journey] = []
        for journey in journeys:
            if journey.price is not None or journey.is_hack:
                out.append(journey)
                continue
            donor = _matching_donor(journey, donors, tolerance)
            if donor is None or donor.cheapest_fare is None:
                out.append(journey)
                continue
            fare = donor.cheapest_fare
            note = f"💰 Cenu prodává {donor.provider} – jízdenku kupte tam."
            notes = list(journey.notes)
            if note not in notes:
                notes.append(note)
            if abs(donor.departure - journey.departure) > tolerance:
                notes.append(f"🎫 Jízdenka je na tentýž vlak už z {donor.origin} – nastoupíte až "
                             f"v {journey.origin}.")
            out.append(replace(
                journey,
                fares=[replace(fare, label=f"prodává {donor.provider}")],
                fare_status=FareStatus.PRICED,
                notes=notes,
                deep_link=journey.deep_link or donor.deep_link,
            ))
        return out


@FILTERS.register()
class Limit(Filter):
    """Ořízne počet výsledků."""

    name = "limit"
    label = "Počet výsledků"

    def apply(self, journeys: list[Journey], query: SearchQuery) -> list[Journey]:
        count = int(self.options.get("count", query.max_results))
        return journeys[:count]


# ---- pomocné funkce ---------------------------------------------------------
_TRAIN_NUM_RE = re.compile(r"\d{2,6}")


def _real_transfers(journey: Journey) -> int:
    """Přestupy bez pěších přesunů a dojezdu na kole (nejsou přestup na jiný spoj)."""
    return max(0, sum(1 for leg in journey.legs if leg.mode not in ACCESS_MODES) - 1)


def _stop_count(journey: Journey) -> int:
    return sum(len(leg.stops) for leg in journey.legs)


def _cheaper(a: Journey, b: Journey) -> tuple[Journey, Journey]:
    """Vrátí (levnější, dražší). Spoj bez ceny prohrává."""
    pa, pb = a.price, b.price
    if pa is None:
        return (b, a) if pb is not None else (a, b)
    if pb is None:
        return a, b
    if pa == pb and a.provider == "IDS" and b.provider != "IDS":
        return b, a               # stejná cena: radši přímo u dopravce než přes IDOS
    return (a, b) if pa <= pb else (b, a)


def _train_numbers(journey: Journey) -> set[str]:
    """Čísla spojů na trase – to je nejspolehlivější identifikátor vlaku."""
    numbers: set[str] = set()
    for leg in journey.legs:
        if leg.mode in ACCESS_MODES:
            continue
        if leg.line:
            # „000382“ (Transitous) = „RJ 382“ (ČD)
            numbers.update(n.lstrip("0") or "0" for n in _TRAIN_NUM_RE.findall(leg.line))
    return numbers


def _matching_donor(
    journey: Journey, donors: list[tuple[Journey, set[str]]], tolerance: dt.timedelta
) -> Journey | None:
    """Najde nejlevnějšího dopravce prodávajícího tentýž vlak."""
    wanted = _train_numbers(journey)
    if not wanted:
        return None

    best: Journey | None = None
    for donor, donor_nums in donors:
        if not (wanted & donor_nums):
            continue
        # Samotné číslo nestačí: "RJ" znamená u ÖBB Railjet a u RegioJetu
        # RegioJet, takže by se daly spárovat dva různé vlaky se stejným
        # číslem. Musí proto sedět odjezd i příjezd.
        if abs(donor.arrival - journey.arrival) > tolerance:
            continue
        if abs(donor.departure - journey.departure) > tolerance and not _boards_later(journey, donor):
            continue
        if best is None or (donor.price is not None and donor.price < best.price):
            best = donor
    return best


#: Nejvýš o tolik později smí spoj nastoupit do téhož vlaku v jiném nádraží téhož města.
BOARD_LATER = dt.timedelta(minutes=30)


def _boards_later(journey: Journey, donor: Journey) -> bool:
    """Nastoupí ``journey`` do téhož přímého vlaku jako ``donor`` později, v jiném
    nádraží téhož města (RJ 382 z Praha-Holešovice 10:41, jízdenka ČD je z Praha
    hl.n. 10:31)? Jízdenka na delší trasu týmž vlakem platí i od pozdější stanice."""
    from ..normalize import same_place

    rides = [leg for leg in journey.legs if leg.mode not in ACCESS_MODES]
    others = [leg for leg in donor.legs if leg.mode not in ACCESS_MODES]
    if len(rides) != 1 or len(others) != 1:
        return False
    return (dt.timedelta(0) < journey.departure - donor.departure <= BOARD_LATER
            and same_place(rides[0].origin, others[0].origin))


def _modes(journey: Journey) -> set[Mode]:
    return {leg.mode for leg in journey.legs if leg.mode not in ACCESS_MODES}


def _dominates(better: Journey, worse: Journey,
               earlier_window: dt.timedelta = dt.timedelta(minutes=30)) -> bool:
    pb, pw = better.price, worse.price
    if pb is None or pw is None or pb > pw:
        return False
    cheaper = pb < pw
    # Odjíždí stejně nebo později a přijede stejně nebo dřív.
    if better.departure >= worse.departure and better.arrival <= worse.arrival:
        if cheaper:
            return True
        # Stejná cena: musí být v něčem lepší a nesmí mít víc přestupů.
        # Úplně shodné spoje (od dvou dopravců) se tu navzájem nevyřadí.
        if _real_transfers(better) > _real_transfers(worse):
            return False
        return (better.departure > worse.departure or better.arrival < worse.arrival
                or _real_transfers(better) < _real_transfers(worse))
    # Odjede o chvilku dřív, ale přijede dřív, jede kratší dobu a je levnější
    # (06:18–08:02 za 206 Kč proti 06:36–09:10 za 754 Kč).
    return (cheaper
            and worse.departure - earlier_window <= better.departure < worse.departure
            and better.arrival < worse.arrival
            and better.duration < worse.duration
            and _real_transfers(better) <= _real_transfers(worse)
            and _modes(better) <= _modes(worse))
