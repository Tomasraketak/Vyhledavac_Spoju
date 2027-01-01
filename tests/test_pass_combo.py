"""Kombinace síťových jízdenek, kraje mimo ČR/DE/AT a regionální trasy."""

import datetime as dt
from decimal import Decimal

import pytest

from vyhledavac import eu_tickets, geo, pass_combo
from vyhledavac.hacks.cd_europe import RegionalPassHack
from vyhledavac.models import (DEFAULT_TZ, Fare, FareStatus, Journey, Leg, Mode, Passenger,
                               SearchQuery, Stop)

SAT = dt.date(2027, 1, 9)
TUE = dt.date(2027, 1, 12)


def at(h, m=0, day=SAT):
    return dt.datetime.combine(day, dt.time(h, m), tzinfo=DEFAULT_TZ)


def adults(n):
    return tuple(Passenger(age=30) for _ in range(n))


def train(a, b, dep, arr, line, carrier, stops=()):
    names = [Stop(a, None, dep), *(Stop(n, t, t) for n, t in stops), Stop(b, arr, None)]
    return Leg(a, b, dep, arr, Mode.TRAIN, carrier, line, names if stops else [])


def priced(provider, legs, czk):
    return Journey(provider=provider, legs=legs, fare_status=FareStatus.PRICED,
                   fares=[Fare(amount=Decimal(czk), currency="CZK", amount_czk=Decimal(czk))])


def ticket(tid):
    return next(t for t in eu_tickets.load_tickets() if t.id == tid)


def test_regions_outside_czechia_germany_austria():
    assert geo.region_of("Zakopane") == "PL-12"
    assert geo.region_of("Poprad-Tatry") == "SK-PV"
    assert geo.region_of("Pécs") == "HU-BA"
    assert geo.region_of("Strasbourg") == "FR-67"


def test_long_distance_train_in_brackets_is_rejected():
    hesse = next(t for t in eu_tickets.load_tickets() if t.name == "Hessenticket")
    assert hesse.train_ok("RE 30")
    assert not hesse.train_ok("12 (ICE 279)")


def test_greek_names():
    from vyhledavac.normalize import normalize

    assert normalize("Αθήνα") == "athina"
    assert normalize("ΘΕΣΣΑΛΟΝΙΚΗ") == "thessaloniki"
    assert ticket("gr-oasa-24h").covers_place("Αθήνα")
    assert ticket("gr-oasa-24h").covers_place("Atény")


def test_free_only_for_listed_ages():
    brno = ticket("cz-idsjmk-free-brno-70plus")
    assert brno.price_for(adults(1)) is None                  # dospělý v Brně zdarma nejezdí
    assert brno.price_for((Passenger(age=72),)) == 0


def test_hopper_ticket_only_to_50_km():
    hopper = ticket("de-st-th-hopper-ow")
    assert hopper.covers_legs([train("Erfurt Hbf", "Weimar", at(9), at(9, 20), "RE 1", "DB Regio")])
    assert not hopper.covers_legs([train("Erfurt Hbf", "Halle(Saale)Hbf", at(9), at(10, 20), "RE 1", "DB Regio")])


def test_add_on_is_not_a_ticket():
    assert not ticket("gb-nr-plusbus").can_auto_price(adults(1))


def test_route_cut_keeps_times():
    j = Journey(provider="x", legs=[train("A", "D", at(10), at(13), "RE 1", "DB Regio",
                                          [("B", at(11)), ("C", at(12))])])
    legs = pass_combo.Route(j).cut((0, 1), (0, 2))
    assert [(x.origin, x.destination, x.departure, x.arrival) for x in legs] == [("B", "C", at(11), at(12))]
    assert j.legs[0].origin == "A"                            # původní spoj beze změny


@pytest.mark.asyncio
async def test_pass_covers_inland_part_and_gap_is_bought():
    """Salzburg → München → Praha… tady: Bayern-Ticket do Furthu, dál běžná jízdenka."""
    query = SearchQuery("München Hbf", "Plzeň hl.n.", at(8), passengers=adults(4))
    legs = [train("München Hbf", "Schwandorf", at(9), at(11), "RE 25", "DB Regio"),
            train("Schwandorf", "Furth im Wald", at(11, 10), at(12), "RB 27", "DB Regio"),
            train("Furth im Wald", "Plzeň hl.n.", at(12, 10), at(13, 20), "Os 7420", "ČD")]
    whole = priced("ČD", legs, 4000)
    asked = []

    async def search(q, allow_browser=False, only=None):
        asked.append((q.origin, q.destination, q.regional_only))
        if q.origin == "Furth im Wald":
            return [priced("ČD", legs[2:], 400)]
        return []

    found = await RegionalPassHack().find(query, [whole], search)
    best = min(found, key=lambda j: j.price)
    assert [s.provider for s in best.segments] == ["Bayern-Ticket", "ČD"] or "Turista" in best.provider
    assert best.price < 4000 and best.legs[-1].destination == "Plzeň hl.n."
    assert ("München Hbf", "Plzeň hl.n.", True) in asked       # zeptal se i na čistě regionální trasy


@pytest.mark.asyncio
async def test_two_passes_without_any_gap():
    """Passau → Zittau → Liberec: dvě síťové jízdenky za sebou bez dalšího jízdného."""
    query = SearchQuery("Passau Hbf", "Liberec", at(8), passengers=adults(1))
    legs = [train("Passau Hbf", "Zittau", at(9), at(17), "RE 50", "DB Regio"),
            train("Zittau", "Liberec", at(17, 15), at(18), "RB 20", "Die Länderbahn")]
    found = await pass_combo.find(query, [], [Journey(provider="ÖBB", legs=legs)], None,
                                  lambda total, journey: True)
    assert found and len(found[0].segments) == 2
    assert found[0].price == sum(s.price for s in found[0].segments)


@pytest.mark.asyncio
async def test_regional_route_beats_expensive_fast_train():
    """Dresden → Erfurt ve čtyřech: Sachsen-Ticket platí jen v regionálních vlacích,
    které běžné hledání nevrátí. Levný autobus ho nesmí schovat."""
    query = SearchQuery("Dresden Hbf", "Erfurt Hbf", at(9), passengers=adults(4))
    ice = priced("ÖBB", [train("Dresden Hbf", "Erfurt Hbf", at(12, 13), at(14, 7), "ICE 1650", "DB")], 2841)
    bus = priced("FlixBus", [Leg("Dresden", "Erfurt", at(18), at(21), Mode.BUS, "FlixBus", "N1")], 1294)
    regional = Journey(provider="ÖBB", legs=[
        train("Dresden Hbf", "Leipzig Hbf", at(10), at(11, 40), "RE 50", "DB Regio"),
        train("Leipzig Hbf", "Erfurt Hbf", at(11, 50), at(13, 10), "RE 16", "Abellio")])

    async def search(q, allow_browser=False, only=None):
        return [regional] if q.regional_only else []

    found = await RegionalPassHack().find(query, [ice, bus], search)
    assert any(j.provider.startswith("Sachsen-") and j.departure == at(10) for j in found)


# ---- chyby, které odhalilo 20 náhodných tras ---------------------------------------------
class _NoCache:
    def get(self, *a): return None
    def set(self, *a, **k): pass


@pytest.mark.asyncio
async def test_regiojet_detail_price_for_all_passengers():
    """Detail spoje bez tarifů vrací cenu jednoho dospělého (4 osoby za 249 Kč)."""
    from vyhledavac.providers.regiojet import RegioJetProvider

    asked = []

    class Client:
        async def get_json(self, url, params=None, **kw):
            asked.append(list(params))
            return {"priceClasses": []}

    provider = RegioJetProvider.__new__(RegioJetProvider)
    provider._client, provider.cache = Client(), _NoCache()
    provider._headers = lambda: {}
    await provider._fetch_details([{"id": 1, "departureStationId": 2, "arrivalStationId": 3}], ["REGULAR"] * 4)
    assert asked[0].count(("tariffs", "REGULAR")) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("name, found, expected", [
    ("Wiener Neustadt", [("Wr.Neustadt", 21032), ("Wr.Neustadt Wiener Straße/Stadionstraße", 30)], "Wr.Neustadt"),
    ("Klagenfurt am Wörthersee", [("Klagenfurt", 17000), ("Klagenfurt Hbf", 16000)], "Klagenfurt"),
])
async def test_hafas_prefers_main_station(name, found, expected):
    from vyhledavac.providers._hafas import HafasClient

    client = HafasClient.__new__(HafasClient)
    client.cache, client.provider = None, "ÖBB"

    async def call(method, body):
        assert body["input"]["loc"]["name"] in ("Wiener Neustadt?", "Klagenfurt?")
        return {"match": {"locL": [{"name": n, "wt": w} for n, w in found]}}

    client.call = call
    assert (await client.find_location(name))["name"] == expected
