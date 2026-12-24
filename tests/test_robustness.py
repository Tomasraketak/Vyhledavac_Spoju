"""Robustnost kombinování tras: tentýž vlak z dat více dopravců, jména velkých
nádraží, prohlížeč, který se nepovedlo otevřít, prodejci vlaků ČD."""

import asyncio
import datetime as dt

import pytest

from tests.conftest import at
from vyhledavac import geo, stations, ticketplan
from vyhledavac.errors import BlockedError
from vyhledavac.hacks.idos_complete import _cd_train, _query_name, sellers_for
from vyhledavac.models import Leg, Mode, Stop
from vyhledavac.registry import load_plugins

load_plugins()


def leg(origin, destination, dep, arr, line, carrier="Eurostar", mode=Mode.TRAIN):
    return Leg(origin=origin, destination=destination, departure=dep, arrival=arr, mode=mode,
               carrier=carrier, line=line,
               stops=[Stop(origin, departure=dep), Stop(destination, arrival=arr)])


def test_same_train_from_two_feeds_is_one_leg():
    """Eurostar 9113 Brusel → Lille → Londýn z plánovače jako dva úseky = jedna jízda."""
    a = leg("Bruxelles-Midi", "Lille-Europe", at(7, 57), at(8, 31), "9113")
    b = leg("Lille-Europe", "St-Pancras-International", at(8, 36), at(8, 57), "Eurostar (9113)")
    joined = ticketplan.join_through_legs([a, b])
    assert len(joined) == 1
    assert joined[0].origin == "Bruxelles-Midi" and joined[0].destination == "St-Pancras-International"
    assert [s.name for s in joined[0].stops] == ["Bruxelles-Midi", "Lille-Europe", "St-Pancras-International"]


def test_walk_inside_through_train_disappears():
    a = leg("Karlsruhe Hbf", "Strasbourg", at(7, 32), at(8, 16), "9578", carrier="SNCF")
    walk = Leg(origin="Strasbourg", destination="Strasbourg", departure=at(8, 16), arrival=at(8, 18),
               mode=Mode.WALK, line="přesun")
    b = leg("Strasbourg", "Paris Est", at(8, 22), at(10, 5), "9578", carrier="SNCF")
    joined = ticketplan.join_through_legs([a, walk, b])
    assert len(joined) == 1 and joined[0].destination == "Paris Est"


def test_unnumbered_regional_train_joined_only_with_short_stop():
    a = leg("København H", "København lufthavn stasjon", at(22, 25), at(22, 39), "vlak", carrier="Öresundståg")
    b = leg("København lufthavn stasjon", "Malmö Centralstation", at(22, 41), at(23, 5), "vlak",
            carrier="Öresundståg")
    c = leg("Malmö Centralstation", "Lund C", at(23, 40), at(23, 55), "vlak", carrier="Öresundståg")
    joined = ticketplan.join_through_legs([a, b, c])
    assert [j.destination for j in joined] == ["Malmö Centralstation", "Lund C"]


def test_different_trains_are_not_joined():
    a = leg("Köln Hbf", "Bruxelles-Midi", at(18, 44), at(20, 35), "9486")
    b = leg("Bruxelles-Midi", "London St Pancras", at(20, 56), at(21, 57), "9167")
    assert len(ticketplan.join_through_legs([a, b])) == 2


@pytest.mark.parametrize("station, city, country", [
    ("St-Pancras-International", "Londýn", "GB"),
    ("Gare de Lyon", "Paříž", "FR"),
    ("Paris (Bercy Seine)", "Paříž", "FR"),
    ("London Victoria Coach Station", "Londýn", "GB"),
])
def test_big_stations_resolve_to_their_city(station, city, country):
    """Prodejcům se dřív posílalo „Gare“ (obec ve Francii) a „St-Pancras-International“."""
    assert _query_name(station, True) == city
    assert geo.country_of(station) == country
    assert stations.station_city("Gare") is None


def test_cd_tariff_trains_include_transitous_spelling_and_zssk():
    """Vlak ČD z dat Transitous („Ceske Drahy“) a EC ZSSK po Česku prodá i ČD."""
    rj = leg("Praha-Holešovice", "Brno hl.n.", at(10, 36), at(13, 13), "RJ 251", carrier="Ceske Drahy")
    ec = leg("Praha hl.n.", "Brno hl.n.", at(11, 37), at(14, 13), "279",
             carrier="Železničná spoločnosť Slovensko, a.s.")
    assert _cd_train(rj) and _cd_train(ec)
    _, browser = sellers_for("Praha-Holešovice", "Brno hl. n.", [rj])
    assert "ČD" in browser


def test_failed_shop_page_does_not_leak_browsers(monkeypatch):
    """Nenačtená stránka shopu ÖBB dřív nechala prohlížeč běžet a další dotaz
    spustil nový (33 prohlížečů a 12 GB při jednom hledání)."""
    from vyhledavac.providers import _oebb_shop

    opened, closed = [], []

    class FakeSession:
        def __init__(self, *a, **kw):
            opened.append(self)

        async def new_page(self):
            return object()

        async def goto(self, page, url):
            raise BlockedError("ÖBB", "ochranná stránka")

        async def close(self):
            closed.append(self)

    import vyhledavac.browser as browser
    monkeypatch.setattr(browser, "BrowserSession", FakeSession)
    transport = _oebb_shop.BrowserTransport("ÖBB")

    async def run():
        for _ in range(5):
            with pytest.raises(BlockedError):
                await transport.get("https://shop.oebbtickets.at/api", {}, {})

    asyncio.run(run())
    assert len(opened) == 1 and closed == opened


def test_vy_is_asked_only_for_norway():
    """Kodaň → Göteborg prodá SJ/DSB; dotazy na Vy navíc spouštěly AWS WAF."""
    run = [leg("København H", "Göteborg Centralstation", at(8), at(12), "1012", carrier="Öresundståg")]
    plain, _ = sellers_for("Kodaň", "Göteborg", run, {"DK", "SE"})
    assert "Vy" not in plain and "SJ" in plain
    run = [leg("Göteborg Centralstation", "Oslo S", at(8), at(12), "395", carrier="SJ")]
    plain, _ = sellers_for("Göteborg", "Oslo", run, {"SE", "NO"})
    assert "Vy" in plain


def test_short_city_ride_between_long_legs_is_local():
    """S-tog z terminálu Dybbølsbro na hlavní nádraží v Kodani mezi FlixBusem
    a vlakem do Švédska: jízdenka MHD na místě, ne dotaz na prodejce."""
    from vyhledavac.hacks.idos_complete import _plans
    from vyhledavac.models import FareStatus, Journey

    bus = leg("Praha (ÚAN Florenc)", "Köpenhamn Dybbölsbro busterm", at(7), at(21, 0), "Bus FlixBus N84",
              carrier="FlixBus-eu", mode=Mode.BUS)
    stog = leg("Dybbølsbro St.", "København H", at(21, 20), at(21, 24), "B", carrier="DSB S-tog")
    train = leg("København H", "Malmö Centralstation", at(21, 44), at(22, 25), "1076", carrier="Öresundståg")
    journey = Journey(provider="Transitous", legs=[bus, stog, train], fare_status=FareStatus.UNKNOWN)
    plan = _plans(journey)[0]
    assert [seg["kind"] for seg in plan] == ["buy", "local", "buy"]


def test_long_browser_queue_is_skipped():
    """Deset spojů čekalo na dopravce přes prohlížeč (102 s) a mezitím vypršel čas –
    PKP pak už nedostal šanci. Při dlouhé frontě se prohlížeč přeskočí."""
    import time

    from vyhledavac.hacks.idos_complete import BROWSER_QUEUE_MAX, IdosCompleteHack

    hack = IdosCompleteHack()
    hack._hard_stop = time.monotonic() + 600
    hack._browser_queue = {"ZSSK": 0}
    assert hack._browser_wait(["ZSSK"]) is None
    hack._browser_queue = {"ZSSK": 1}
    assert hack._browser_wait(["ZSSK"]) is None            # krátká fronta – počkat
    hack._browser_queue = {"ZSSK": BROWSER_QUEUE_MAX}
    assert hack._browser_wait(["ZSSK"]) is not None
    hack._browser_queue = {"ZSSK": 1}
    hack._hard_stop = time.monotonic() + 20                # nestihlo by se
    assert hack._browser_wait(["ZSSK"]) is not None


def test_cd_eshop_queue_is_fast():
    """E-shop ČD bez prohlížeče: pět čekajících dotazů není důvod ho přeskočit."""
    import time

    from vyhledavac.hacks.idos_complete import BROWSER_QUEUE_MAX, FAST_PARALLEL, IdosCompleteHack

    hack = IdosCompleteHack()
    hack._hard_stop = time.monotonic() + 600
    hack._browser_queue = {"ČD": BROWSER_QUEUE_MAX}
    assert hack._browser_wait(["ČD"]) is None
    hack._browser_queue = {"ČD": BROWSER_QUEUE_MAX * FAST_PARALLEL}
    assert hack._browser_wait(["ČD"]) is not None


def test_db_long_distance_trains_detected():
    """Když DB odmítá dotazy, trasy s ICE/IC DB jdou při oceňování dozadu."""
    from vyhledavac.hacks.idos_complete import _needs_db
    from vyhledavac.models import FareStatus, Journey

    ice = leg("Dresden Hbf", "Frankfurt (Main) Hbf", at(12), at(16), "ICE 1558", carrier="DB Fernverkehr AG")
    flix = leg("Praha", "Brusel", at(16), at(7, day=2), "FlixBus N84", carrier="FlixBus-eu", mode=Mode.BUS)
    assert _needs_db(Journey(provider="Transitous", legs=[ice], fare_status=FareStatus.UNKNOWN))
    assert not _needs_db(Journey(provider="Transitous", legs=[flix], fare_status=FareStatus.UNKNOWN))


def test_backfill_price_for_same_train_boarded_later_in_same_city():
    """RJ 382 z Praha-Holešovice (10:41) bez ceny – ČD ho prodává z Praha hl.n. (10:31)."""
    from decimal import Decimal

    from vyhledavac.filters.base import FilterPipeline
    from vyhledavac.models import Fare, FareStatus, Journey, SearchQuery

    donor = Journey(provider="ČD", legs=[leg("Praha hl.n.", "København H", at(10, 31), at(21, 38), "RJ 382",
                                             carrier="ČD")],
                    fares=[Fare(amount=Decimal(2282), currency="CZK", amount_czk=Decimal(2282))],
                    fare_status=FareStatus.PRICED)
    bare = Journey(provider="Transitous", legs=[leg("Praha-Holešovice", "København H", at(10, 41), at(21, 38),
                                                    "000382", carrier="DSB")], fare_status=FareStatus.UNKNOWN)
    other = Journey(provider="Transitous", legs=[leg("Brno hl.n.", "København H", at(10, 41), at(21, 38),
                                                     "000382", carrier="DSB")], fare_status=FareStatus.UNKNOWN)
    out = FilterPipeline.from_spec(["price_backfill"]).apply([donor, bare, other],
                                                             SearchQuery("Praha", "Kodaň", at(8)))
    by_origin = {j.origin: j for j in out}
    assert by_origin["Praha-Holešovice"].price == Decimal(2282)
    assert by_origin["Brno hl.n."].price is None             # jiné město – jiná jízdenka
