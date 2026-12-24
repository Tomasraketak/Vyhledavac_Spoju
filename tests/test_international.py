"""Mezinárodní trasy z benchmarku: špatná místa od dopravců se zahazují."""

import pytest

from vyhledavac.errors import StationNotFoundError
from vyhledavac.models import SearchQuery
from vyhledavac.providers.base import _right_place
from vyhledavac.providers.cd import _plausible
from vyhledavac.providers.oneticket import OneTicketProvider

from conftest import at, make_journey


def test_cd_result_from_remembered_origin_is_dropped():
    assert not _plausible("Praha hl.n.", "Ostrava")
    assert _plausible("Č. Budějovice", "České Budějovice")
    assert _plausible("Ústí n.L. hl.n.", "Ústí nad Labem")
    assert _plausible("Krakow Glowny", "Krakov")


@pytest.mark.asyncio
async def test_oneticket_does_not_turn_munich_into_mnichovice():
    query = SearchQuery(origin="Praha", destination="Mnichov", departure=at(8))
    with pytest.raises(StationNotFoundError):
        await OneTicketProvider().search(query)


def test_vaporetto_after_train_reached_venice_is_trimmed():
    from vyhledavac.city import main_part
    from vyhledavac.models import Leg, Mode

    legs = [Leg("Praha hl.n.", "Brno hl.n.", at(6), at(8, 30), Mode.TRAIN, "ČD", "RJ 1"),
            Leg("Brno hl.n.", "Venezia Santa Lucia", at(9, 18), at(20, 3), Mode.TRAIN, "ÖBB", "RJX 135"),
            Leg("Venezia Santa Lucia", 'Ferrovia "D"', at(20, 3), at(20, 8), Mode.WALK),
            Leg('Ferrovia "D"', 'Riva de Biasio "A"', at(20, 10), at(20, 13), Mode.FERRY, "ACTV", "5.2")]
    assert main_part(legs, "Praha", "Benátky") == (0, 2)
    assert main_part(legs[1:], "Brno", "Benátky") == (0, 1)
    # konkrétní zastávka v cíli se neořezává; Bohumín není Ostrava
    assert main_part(legs, "Praha", 'Benátky, Riva de Biasio "A"')[1] == 4
    short = [Leg("Ostrava-Svinov", "Bohumín", at(8), at(8, 10), Mode.TRAIN, "ČD", "Os 1"),
             Leg("Bohumín", "Kraków Główny", at(8, 20), at(10, 30), Mode.TRAIN, "PKP", "EC 1"),
             Leg("Kraków Główny", "Kraków Grzegórzki", at(10, 40), at(10, 45), Mode.TRAIN, "KS", "S1")]
    assert main_part(short, "Ostrava", "Krakov") == (0, 2)


def test_foreign_city_far_away_is_wrong_place():
    query = SearchQuery(origin="Praha", destination="Mnichov", departure=at(8))
    assert not _right_place(make_journey(origin="Praha hl.n.", destination="Mnichovice"), query)
    assert _right_place(make_journey(origin="Praha hl.n.", destination="München Hbf"), query)


def test_gap_between_idos_ticket_and_next_piece_is_bought():
    from vyhledavac.hacks.idos_complete import _cover_plan
    from vyhledavac.models import Leg, Mode, Stop

    re2 = [Stop("Schwandorf", departure=at(12, 10)), Stop("Regensburg Hbf", arrival=at(12, 40)),
           Stop("Landshut", arrival=at(13, 30)), Stop("München Hbf", arrival=at(14, 16))]
    legs = [Leg("Plzen hl.n.", "Schwandorf", at(9, 7), at(10, 57), Mode.BUS, "ČD", "RE25"),
            Leg("Schwandorf", "München Hbf", at(12, 10), at(14, 16), Mode.TRAIN, "DB Regio", "RE2", stops=re2),
            Leg("München Hbf", "Zürich HB", at(14, 31), at(18, 28), Mode.TRAIN, "DB", "EC 190")]
    plan = [{"kind": "offer", "from": [0, 0], "to": [1, 1], "price": "463", "system": "IDOS", "name": "x"},
            {"kind": "buy", "from": [2, 0], "to": [2, 1]}]
    assert _cover_plan(plan, legs)[1] == {"kind": "buy", "from": [1, 1], "to": [1, 3]}
    # navazující kusy se nemění
    whole = [{"kind": "offer", "from": [0, 0], "to": [1, 3], "price": "1", "system": "IDOS", "name": "x"},
             {"kind": "buy", "from": [2, 0], "to": [2, 1]}]
    assert len(_cover_plan(whole, legs)) == 2


@pytest.mark.asyncio
async def test_journeys_over_limit_are_priced_from_known_answers(monkeypatch):
    import vyhledavac.hacks.idos_complete as ic
    from vyhledavac.registry import load_plugins

    load_plugins()                                    # registr prodejců (FlixBus …)
    from vyhledavac.models import Journey, Leg, Mode

    monkeypatch.setattr(ic, "MAX_JOURNEYS", 1)

    def route(hour):
        leg = Leg("Olomouc", "Katowice", at(hour), at(hour + 2, 20), Mode.BUS, "FlixBus-eu", f"N{hour}")
        return Journey(provider="Plánovač", legs=[leg],
                       raw={"plans": [[{"kind": "buy", "from": [0, 0], "to": [0, 1]}]]})

    flix = [make_journey(provider="FlixBus", origin="Olomouc", destination="Katowice", dep=at(h),
                         arr=at(h + 2, 20), price=300 + h, line=f"N{h}", mode=Mode.BUS) for h in (9, 12)]
    asked = []

    async def search(q, allow_browser=False, only=None):
        asked.append(q.departure)
        return flix

    query = SearchQuery(origin="Olomouc", destination="Varšava", departure=at(8))
    found = await ic.IdosCompleteHack().find(query, [route(9), route(12)], search)
    assert {j.departure.hour: j.price for j in found if j.departure.hour == 12} == {12: 312}
    assert all(d.hour < 12 for d in asked)          # druhý spoj bez dotazu, z paměti


def test_same_flixbus_from_planner_and_from_seller_shown_once():
    from vyhledavac.filters.builtin import SameTrip
    from vyhledavac.models import Mode

    query = SearchQuery(origin="Ostrava", destination="Krakov", departure=at(8))
    planner = make_journey(provider="Plánovač", origin="Ostrava (Nám. Republiky, ÚAN)",
                           destination="Krakow, Krakow-Balice Airport", dep=at(8, 15), arr=at(10, 35),
                           line="Bus FlixBus N899", mode=Mode.BUS)
    seller = make_journey(provider="FlixBus", origin="Ostrava (Nám. Republiky)", destination="Krakov Czyzyny",
                          dep=at(8, 15), arr=at(11, 25), price=308, line="FlixBus", mode=Mode.BUS)
    later = make_journey(provider="Plánovač", origin="Ostrava (Nám. Republiky, ÚAN)",
                         destination="Krakow, MDA Bus Station", dep=at(13, 25), arr=at(16), line="Bus FlixBus N3271A",
                         mode=Mode.BUS)
    assert SameTrip().apply([planner, seller, later], query) == [seller, later]


def test_rer_from_airport_into_paris_is_city_transport():
    from vyhledavac.city import main_part
    from vyhledavac.models import Leg, Mode

    legs = [Leg("Prague (Central Bus Station Florenc)", "Paris Charles de Gaulle Airport (Central Bus Station)",
                at(10), at(20, 15), Mode.BUS, "FlixBus-eu", "Bus FlixBus N367"),
            Leg("Aéroport CDG 1 (Terminal 3)", "Saint-Michel Notre-Dame", at(20, 20), at(20, 58), Mode.TRAIN,
                "RER", "B (KOKO32)")]
    assert main_part(legs, "Praha", "Paříž") == (0, 1)


@pytest.mark.asyncio
async def test_czech_train_piece_priced_by_idos_eshop_before_browser():
    import vyhledavac.hacks.idos_complete as ic
    from vyhledavac.models import Journey, Leg, Mode
    from vyhledavac.registry import load_plugins

    load_plugins()
    rj = Leg("Praha hl.n.", "Děčín hl.n.", at(10, 31), at(11, 58), Mode.TRAIN, "České dráhy, a.s.", "rj 382")
    ec = Leg("Děčín hl.n.", "Dresden Hbf", at(12, 2), at(12, 48), Mode.TRAIN, "DSB", "EC 382")
    route = Journey(provider="Plánovač", legs=[rj, ec],
                    raw={"plans": [[{"kind": "buy", "from": [0, 0], "to": [0, 1]},
                                    {"kind": "buy", "from": [1, 0], "to": [1, 1]}]]})
    idos = make_journey(provider="IDS", origin="Praha hl.n.", destination="Děčín hl.n.", dep=at(10, 31),
                        arr=at(11, 58), price=249, line="rj 382")
    obb = make_journey(provider="ÖBB", origin="Děčín hl.n.", destination="Dresden Hbf", dep=at(12, 2),
                       arr=at(12, 48), price=300, line="EC 382")
    browser = []

    async def search(q, allow_browser=False, only=None):
        if allow_browser:
            browser.append(q)
        if only == ["IDS"]:
            return [idos]
        return [obb] if q.origin.startswith("Děčín") else []

    query = SearchQuery(origin="Praha", destination="Drážďany", departure=at(10))
    hack = ic.IdosCompleteHack()
    hack._browser_locks = {}
    found = await hack.find(query, [route], search)
    assert found and found[0].price == 549 and not browser


def test_flixbus_stop_at_station_is_same_station():
    from vyhledavac import transfer

    assert transfer.same_station("Regensburg central train station", "Regensburg Hbf")
    assert not transfer.same_station("Berlin Südkreuz", "Berlin Hauptbahnhof")


def test_same_train_with_other_arrival_station_is_merged_and_not_bookable_ec_is_priced():
    from vyhledavac.filters.builtin import SameTrip
    from vyhledavac.hacks.idos_complete import _bare_route
    from vyhledavac.models import FareStatus

    query = SearchQuery(origin="Ostrava", destination="Krakov", departure=at(8))
    obb = make_journey(provider="ÖBB", origin="Ostrava hl.n.", destination="Krakow Glowny", dep=at(11, 59),
                       arr=at(14, 18), line="LEO 411")
    leo = make_journey(provider="LeoExpress", origin="Ostrava hl.n.", destination="Krakov Główny",
                       dep=at(11, 59), arr=at(14, 25), price=139, line="LE 411")
    assert SameTrip().apply([obb, leo], query) == [leo]
    ec = make_journey(provider="ÖBB", origin="Ostrava hl.n.", destination="Krakow Glowny", line="EC 117")
    ec.fare_status = FareStatus.NOT_BOOKABLE
    assert _bare_route(ec)


def test_airport_train_into_krakow_is_city_transport():
    from vyhledavac.city import main_part
    from vyhledavac.models import Leg, Mode

    legs = [Leg("Ostrava (Nám. Republiky, ÚAN)", "Krakow, Krakow-Balice Airport", at(16), at(18, 45), Mode.BUS,
                "FlixBus-eu", "Bus FlixBus N1309"),
            Leg("Kraków Lotnisko", "Kraków Główny", at(18, 47), at(19, 4), Mode.TRAIN, "Koleje Małopolskie",
                "33254/5")]
    assert main_part(legs, "Ostrava", "Krakov") == (0, 1)


def test_rail_replacement_bus_counts_as_german_regional():
    from vyhledavac.de_regional import is_regional
    from vyhledavac.models import Leg, Mode

    alex = Leg("Furth im Wald", "Schwandorf", at(10, 45), at(12, 5), Mode.BUS, "alex - Die Länderbahn GmbH DLB",
               "Bus 061360")
    flix = Leg("München", "Zürich", at(14, 30), at(18, 20), Mode.BUS, "FlixBus-eu", "Bus FlixBus X06")
    assert is_regional(alex) and not is_regional(flix)


@pytest.mark.asyncio
async def test_cd_train_asks_idos_eshop_even_when_arriva_sells_sjt():
    import vyhledavac.hacks.idos_complete as ic
    from vyhledavac.models import Fare, Journey, Leg, Mode
    from vyhledavac.registry import load_plugins

    load_plugins()
    bus = Leg("Třeboň, aut.nádr.", "České Budějovice, aut.nádr.", at(13, 5), at(13, 45), Mode.BUS,
              "ČSAD AUTOBUSY České Budějovice a.s.", "Bus 300")
    ec = Leg("České Budějovice", "Praha hl.n.", at(13, 58), at(15, 39), Mode.TRAIN, "České dráhy, a.s.",
             "EC 334 Jižní expres")
    route = Journey(provider="Plánovač", legs=[bus, ec],
                    raw={"plans": [[{"kind": "buy", "from": [0, 0], "to": [0, 1]},
                                    {"kind": "buy", "from": [1, 0], "to": [1, 1]}]]})
    flix = make_journey(provider="FlixBus", origin="Třeboň, aut.nádr.", destination="České Budějovice, aut.nádr.",
                        dep=at(13, 5), arr=at(13, 45), price=24, line="Bus 300", mode=Mode.BUS)
    arriva = make_journey(provider="Arriva", origin="České Budějovice", destination="Praha hl.n.",
                          dep=at(13, 58), arr=at(15, 39), price=176, line="EC 334")
    cd = make_journey(provider="IDS", origin="České Budějovice", destination="Praha hl.n.",
                      dep=at(13, 58), arr=at(15, 39), price=176, line="EC 334")
    cd.fares = [Fare(amount=176, currency="CZK", amount_czk=176, label="IDOS")]
    asked = []

    async def search(q, allow_browser=False, only=None):
        asked.append((only, allow_browser))
        if q.origin.startswith("Třeboň"):
            return [flix]
        return [cd] if only == ["IDS"] else [arriva]

    query = SearchQuery(origin="Třeboň", destination="Praha", departure=at(13))
    hack = ic.IdosCompleteHack()
    hack._browser_locks = {}
    found = await hack.find(query, [route], search)
    assert found and found[0].price == 200
    assert [s.provider for s in found[0].segments] == ["FlixBus", "ČD"]
    assert not any(browser for _, browser in asked)
    # student s ISIC: IDOS cenu ČD nedá – zbytečně se neptat; Arriva (SJT) s vysvětlením
    from vyhledavac.models import Passenger

    arriva.fares = [Fare(amount=176, currency="CZK", amount_czk=176, label="Arriva",
                         tariff="SJT (Systém jednotného tarifu)")]
    asked.clear()
    student = SearchQuery(origin="Třeboň", destination="Praha", departure=at(13),
                          passengers=(Passenger(age=19, cards=["isic"]),))
    hack = ic.IdosCompleteHack()
    hack._browser_locks = {}
    found = await hack.find(student, [route], search)
    assert [s.provider for s in found[0].segments] == ["FlixBus", "Arriva"]
    assert ["IDS"] not in [only for only, _ in asked]
    assert any("SJT – platí i ve vlaku ČD" in n for n in found[0].notes)


def test_ideska_valid_on_jizni_expres_ec_only_tabor_to_horni_dvoriste():
    from vyhledavac.hacks.idos_complete import ids_fare
    from vyhledavac.hacks.ids_ticket import train_systems
    from vyhledavac.models import Leg, Mode, Stop

    assert train_systems("EC 334 Jižní expres") == {"IDESKA"} == train_systems("EC 332")
    assert train_systems("EC 172") == set()
    query = SearchQuery(origin="Třeboň", destination="Praha", departure=at(13))

    def ec(to, arrival):
        stops = [Stop("České Budějovice", departure=at(13, 58)), Stop("Veselí nad Lužnicí", arrival=at(14, 20)),
                 Stop("Tábor", arrival=at(14, 37))]
        if to != "Tábor":
            stops.append(Stop(to, arrival=arrival))
        return Leg("České Budějovice", to, at(13, 58), arrival, Mode.TRAIN, "České dráhy, a.s.",
                   "EC 334 Jižní expres", stops=stops)

    fare = ids_fare(query, [ec("Tábor", at(14, 37))])
    assert fare is not None and fare.provider == "IDESKA"
    assert ids_fare(query, [ec("Benešov u Prahy", at(15, 10))]) is None


def _czech_train_route():
    from vyhledavac.models import Journey, Leg, Mode
    from vyhledavac.registry import load_plugins

    load_plugins()
    leg = Leg("Praha hl.n.", "Plzeň hl.n.", at(10, 31), at(11, 58), Mode.TRAIN, "České dráhy, a.s.", "R 768")
    return Journey(provider="Plánovač", legs=[leg],
                   raw={"plans": [[{"kind": "buy", "from": [0, 0], "to": [0, 1]}]]})


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_real_browser_opens_only_for_enabled_sellers(enabled):
    """Vypnutý OneTicket nesmí hack oslovit (a otevřít kvůli němu Chromium)."""
    import vyhledavac.hacks.idos_complete as ic

    class Engine:
        providers = [type("P", (), {"name": n}) for n in ["ČD", *(["OneTicket"] if enabled else [])]]
        asked = []

        async def search(self, q, allow_browser=False, only=None):
            Engine.asked += only or []
            return []

    Engine.asked = []
    query = SearchQuery(origin="Praha", destination="Plzeň", departure=at(10))
    await ic.IdosCompleteHack().find(query, [_czech_train_route()], Engine().search)
    assert "ČD" in Engine.asked
    assert ("OneTicket" in Engine.asked) is enabled


@pytest.mark.asyncio
async def test_trip_already_sold_with_price_is_not_priced_again():
    import vyhledavac.hacks.idos_complete as ic

    asked = []

    async def search(q, allow_browser=False, only=None):
        asked.append(only)
        return []

    sold = make_journey(provider="ČD", origin="Praha hl.n.", destination="Plzeň hl.n.", dep=at(10, 31),
                        arr=at(11, 58), price=150, line="R 768")
    query = SearchQuery(origin="Praha", destination="Plzeň", departure=at(10))
    await ic.IdosCompleteHack().find(query, [_czech_train_route(), sold], search)
    assert asked == []
