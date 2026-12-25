"""Německé zemské, relační a přeshraniční jízdenky (``passes_de``), ceny ověřené 25. 12. 2026."""

import asyncio
import datetime as dt
from decimal import Decimal as D

import pytest

from conftest import make_journey
from vyhledavac import geo, round_trip
from vyhledavac.hacks.cd_europe import RegionalPassHack
from vyhledavac.models import DEFAULT_TZ, Leg, Mode, Passenger, SearchQuery


def at(day, hour, minute=0, year=2027, month=1):   # leden 2027: 15. pátek, 16. sobota, 18. pondělí
    return dt.datetime(year, month, day, hour, minute, tzinfo=DEFAULT_TZ)


def pass_(name, when=None, start=None):
    """Jízdenka, která v den ``when`` platí (a prodává se v zemi ``start``)."""
    return next(p for p in geo.PASSES if p.name == name and p.valid_at(when or at(18, 12))
                and (start is None or p.start == (start,)))


def people(*ages):
    return tuple(Passenger(age=a) for a in ages)


def ride(a, b, line="RE 1", carrier="DB Regio AG", mode=Mode.TRAIN, dep=None, hours=1):
    dep = dep or at(18, 12)
    return [Leg(a, b, dep, dep + dt.timedelta(hours=hours), mode, carrier, line)]


async def nothing(q, allow_browser=False, only=None):
    return []


@pytest.mark.parametrize("station,land", [
    ("Berlin Hbf", "BE"), ("Potsdam Hbf", "BB"), ("Ulm Hbf", "BW"), ("Neu-Ulm", "BY"), ("Hof Hbf", "BY"),
    ("Mainz Hbf", "RP"), ("Wiesbaden Hbf", "HE"), ("Halle(Saale)Hbf", "ST"), ("Halle(Westf)", "NW"),
    ("Neustadt(Sachs)", "SN"), ("Frankfurt(Oder)", "BB"), ("Frankfurt(Main)Hbf", "HE"), ("Lübeck Hbf", "SH"),
    ("Erfurt Hbf", "TH"), ("Rostock Hbf", "MV"), ("Bremen Hbf", "HB"), ("Bitterfeld", "ST"),
    ("Praha hl.n.", None), ("Szczecin Główny", None), ("Wien Hbf", None), ("Neznámá Lhota", None)])
def test_land_of(station, land):
    assert geo.land_of(station) == land


def test_land_near_a_border_is_not_guessed():
    assert geo.land_at(53.5511, 9.9937) == "HH" and geo.land_at(50.0, 0.0) is None
    assert geo.country_of("Falkenberg(Elster)") == "DE"                    # ne švédský Falkenberg


def test_prices():
    saxony = pass_("Sachsen- / Sachsen-Anhalt- / Thüringen-Ticket")
    assert [saxony.price(n) for n in (1, 2, 5, 6)] == [37, 46, 73, None]
    assert saxony.price(people(40, 40, 12, 10, 8)) == 46                   # až 3 děti zdarma
    lower = pass_("Niedersachsen-Ticket plus Groningen")
    assert [lower.price(n) for n in (1, 2, 5)] == [38, D("49.50"), 84]
    assert pass_("Dresden-Wrocław-Spezial (zpáteční)").price(2) == 101
    assert pass_("Bodensee Ticket West").price(people(40, 40, 10)) == D("72.50")
    assert pass_("Bodensee Ticket Ost Kleingruppe").price(people(40, 40, 10, 9, 8, 7)) == 58
    assert pass_("Elbe-Labe-Ticket").price(people(40, 12, 10)) == D("28.50")
    assert pass_("Elbe-Labe-Ticket").price(people(40, 40)) is None
    assert pass_("EinzelTicket NRW").price(people(40, 10)) == D("39.20")
    assert pass_("Alsa+ Groupe Journée", at(16, 12)).price(1) is None


def test_price_changes_with_the_new_year():
    december, january = at(30, 12, year=2026, month=12), at(4, 12)
    for name, old, new in (("Brandenburg-Berlin-Ticket", "36.50", "37.90"), ("24hTicket NRW", "39.80", "41.80"),
                           ("Usedom-Ticket", 24, 25), ("Jízdenka Labe-Elbe", 420, 430)):
        for when, price in ((december, old), (january, new)):
            valid = [p for p in geo.PASSES if p.name == name and p.valid_at(when)]
            assert [p.price(1) for p in valid] == [D(price)], name
    assert not any(p.name == "Schleswig-Holstein-Ticket" and p.valid_at(december) for p in geo.PASSES)


def test_days_and_hours():
    names = [p for p in geo.PASSES if p.name.startswith("Mecklenburg-Vorpommern-Ticket")]
    assert [[p.price(1) for p in names if p.valid_at(at(d, 12))] for d in (15, 16, 18, 21)] == [[28], [28], [26], [26]]
    assert not any(p.valid_at(at(18, 8)) for p in names)
    lower = pass_("Niedersachsen-Ticket")
    assert lower.valid_at(at(18, 6)) and lower.valid_until(at(18, 6), at(19, 3))
    assert not lower.valid_until(at(18, 6), at(19, 3, 1))
    nrw = pass_("24hTicket NRW")
    assert nrw.valid_until(at(18, 20), at(19, 20)) and not nrw.valid_until(at(18, 20), at(19, 20, 1))


def test_area_of_state_tickets():
    saxony = pass_("Sachsen- / Sachsen-Anhalt- / Thüringen-Ticket")
    assert saxony.covers_legs(ride("Leipzig Hbf", "Erfurt Hbf"))
    assert not saxony.covers_legs(ride("Leipzig Hbf", "Erfurt Hbf", "ICE 1501", "DB Fernverkehr AG"))
    assert not saxony.covers_legs(ride("Leipzig Hbf", "Hof Hbf"))
    berlin = pass_("Brandenburg-Berlin-Ticket")
    assert berlin.covers_legs(ride("Berlin Hbf", "Szczecin Główny"))
    assert berlin.covers_legs(ride("Berlin Hbf", "Potsdam Hbf", "Bus 638", "ViP", Mode.BUS))
    assert not berlin.covers_legs(ride("Berlin Hbf", "Potsdam Hbf", "FlixBus 1", "FlixBus", Mode.BUS))
    lower = pass_("Niedersachsen-Ticket")
    assert lower.covers_legs(ride("Hannover Hbf", "Münster(Westf)Hbf"))
    assert lower.covers_legs(ride("Hannover Hbf", "Hamburg Hbf"))
    bus = ("Osnabrück Hbf", "Münster(Westf)Hbf", "Bus X1", "VOS", Mode.BUS)
    assert not lower.covers_legs(ride(*bus))                               # za hranicí jen vlaky


def test_distance_limits():
    hopper, regio, plus = (pass_(n) for n in ("Hopper-Ticket Thüringen", "Regio120-Ticket", "Regio120plus-Ticket"))
    assert hopper.covers_legs(ride("Erfurt Hbf", "Weimar")) and not hopper.covers_legs(ride("Erfurt Hbf", "Eisenach"))
    assert regio.covers_legs(ride("Leipzig Hbf", "Zwickau(Sachs)Hbf"))
    assert not regio.covers_legs(ride("Leipzig Hbf", "Görlitz")) and plus.covers_legs(ride("Leipzig Hbf", "Görlitz"))
    assert not plus.covers_legs(ride("Leipzig Hbf", "Görlitz", carrier="ODEG Ostdeutsche Eisenbahn GmbH"))


def test_tickets_between_two_areas():
    sea = pass_("Stadt-Land-Meer-Ticket")
    assert sea.covers_legs(ride("Berlin Hbf", "Rostock Hbf")) and sea.covers_legs(ride("Stralsund Hbf", "Berlin Hbf"))
    assert not sea.covers_legs(ride("Rostock Hbf", "Stralsund Hbf"))       # jen přes hranici země
    assert not sea.covers_legs(ride("Berlin Hbf", "Ostseebad Binz"))
    assert pass_("Stadt-Land-Meer-Ticket PLUS").covers_legs(ride("Berlin Hbf", "Ostseebad Binz"))
    tour = pass_("Touren-Ticket (vogtlandbahn)")
    assert tour.covers_legs(ride("Plauen(Vogtl) ob Bf", "Zwickau(Sachs)Hbf", "RB 2", "vogtlandbahn"))
    assert not tour.covers_legs(ride("Plauen(Vogtl) ob Bf", "Adorf(Vogtl)", "RB 2", "vogtlandbahn"))


def test_czech_border():
    trip = ("Děčín hl.n.", "Bad Schandau", "U28", "DB Regio AG")
    czk, eur = pass_("Jízdenka Labe-Elbe", start="CZ"), pass_("Elbe-Labe-Ticket", start="DE")
    assert czk.covers_legs(ride(*trip)) and not eur.covers_legs(ride(*trip))
    assert eur.covers_legs(ride("Dresden Hbf", "Ústí nad Labem hl.n."))
    assert not eur.covers_legs(ride("Dresden Hbf", "Ústí nad Labem hl.n.", "EC 179", "ČD"))
    assert not czk.covers_legs(ride("Děčín hl.n.", "Dresden Hbf", "27 (ICE 178)", "DB Fernverkehr AG"))
    assert not czk.covers_legs(ride("Děčín hl.n.", "Dresden Hbf", "27 (ICE 178)", "ČD"))
    assert not czk.covers_legs(ride("Děčín hl.n.", "Dresden Hbf", "27", "DB Fernverkehr AG"))
    assert not eur.covers_legs(ride("Dresden Hbf", "Praha hl.n."))
    trilex = pass_("trilex-Tagesticket")
    assert trilex.covers_legs(ride("Liberec", "Dresden Hbf", "RE 2", "Die Länderbahn GmbH (trilex)"))
    assert trilex.covers_legs(ride("Liberec", "Zittau", "L7 (Zug-Nr. 20918)", "trilex - Die Länderbahn GmbH"))
    assert not trilex.covers_legs(ride("Leipzig Hbf", "Dresden Hbf", "RE 50", "DB Regio AG"))
    prague = pass_("Prag-Spezial Mnichov")
    assert prague.covers_legs(ride("München Hbf", "Praha hl.n.", "EX 351", "ČD"))
    assert not prague.covers_legs(ride("München Hbf", "Plzeň hl.n.", "EX 351", "ČD"))
    bohemia = pass_("Bayern-Böhmen-Ticket")
    assert bohemia.covers_legs(ride("Plzeň hl.n.", "Furth im Wald", "RB 5", "Leo Express Bohemia")
                               + ride("Furth im Wald", "Regensburg Hbf", "RE 25", "alex - Die Länderbahn"))
    assert not bohemia.covers_legs(ride("Regensburg Hbf", "Nürnberg Hbf", "RE 50", "DB Regio AG"))


def test_basel_strasbourg_and_luxembourg():
    assert pass_("Ticket triregio mini", start="DE").covers_legs(ride("Lörrach Hbf", "Basel SBB", "S6", "SBB"))
    chf = next(p for p in geo.PASSES if p.name == "Ticket triregio" and p.currency == "CHF")
    assert chf.covers_legs(ride("Basel SBB", "Mulhouse", "TER 96220", "SNCF"))
    assert not chf.covers_legs(ride("Basel SBB", "Mulhouse", "TGV 9206", "SNCF"))
    assert pass_("Europass").covers_legs(ride("Offenburg", "Strasbourg", "RB 25", "SWEG"))
    free = pass_("Veřejná doprava v Lucembursku")
    assert free.price(4) == 0 and free.covers_legs(ride("Luxembourg", "Ettelbruck", "RB 10", "CFL"))
    assert not free.covers_legs(ride("Luxembourg", "Trier Hbf", "RE 11", "CFL"))


def test_offered_instead_of_the_single_fare():
    legs = ride("Leipzig Hbf", "Erfurt Hbf", hours=2)
    journey = make_journey("ÖBB", at(18, 12), at(18, 14), 2600)
    journey.legs = legs
    query = SearchQuery("Leipzig Hbf", "Erfurt Hbf", at(18, 12), passengers=people(40, 40))
    found = asyncio.run(RegionalPassHack().find(query, [journey], nothing))
    assert found and "Sachsen" in found[0].provider and found[0].price < 2600
    assert "46" in " ".join(found[0].notes)
    assert not any("zpáteční" in j.provider for j in found)


def test_return_only_and_single_tickets_in_round_trips():
    legs = ride("Erfurt Hbf", "Weimar")
    query = SearchQuery("Erfurt Hbf", "Weimar", at(18, 12), passengers=people(40), round_trip="day")
    ticket = round_trip.day_ticket(query, legs, 11 * 60)
    assert ticket.fares[0].label == "Hopper-Ticket Thüringen (zpáteční)" and ticket.fares[0].amount == D("13.80")
    singles = [p for p in geo.PASSES if p.single]
    assert singles and not any(p.round_trip for p in singles)


def test_every_pass_is_complete():
    for p in geo.PASSES:
        assert p.url.startswith("https://") and p.validity and p.area_label, p.name
        assert p.currency in {"EUR", "CZK", "PLN", "HUF", "CHF"}, p.name
        assert not (p.since and p.to and p.since > p.to), p.name
        for words in (p.area, p.beyond, *p.between):
            assert all(w == geo.normalize(w) for w in words), p.name       # jinak by slovo nikdy nesedělo
