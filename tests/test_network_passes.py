"""Síťové jízdenky ověřené na webech dopravců 25. 12. 2026 (ČD, DB, POLREGIO, MÁV, IDESKA)."""

import datetime as dt
from decimal import Decimal

import pytest

from conftest import make_journey
from vyhledavac import geo, round_trip
from vyhledavac.hacks.cd_europe import RegionalPassHack
from vyhledavac.ids import ideska
from vyhledavac.models import DEFAULT_TZ, DiscountCard, Leg, Mode, Passenger, SearchQuery


def at(day, hour, minute=0):                      # leden 2027: 15. pátek, 16. sobota, 18. pondělí
    return dt.datetime(2027, 1, day, hour, minute, tzinfo=DEFAULT_TZ)


def pass_(name):
    return next(p for p in geo.PASSES if p.name == name)


def people(*ages, card=None):
    return tuple(Passenger(age=a, cards=(card,) if card else ()) for a in ages)


def train(a, b, dep, arr, carrier, line, mode=Mode.TRAIN):
    return Leg(a, b, dep, arr, mode, carrier, line)


async def nothing(q, allow_browser=False, only=None):
    return []


def test_prices_for_groups_and_children():
    bayern, night, qdl = pass_("Bayern-Ticket"), pass_("Bayern-Ticket Nacht"), pass_("Quer-durchs-Land-Ticket")
    assert [bayern.price(n) for n in (1, 2, 5, 6)] == [35, 47, 83, None]
    assert [night.price(n) for n in (1, 5)] == [33, 69] and [qdl.price(n) for n in (1, 5)] == [53, 109]
    assert bayern.price(people(40, 40, 12, 10, 8)) == 47                  # až 3 děti zdarma
    assert bayern.price(people(40, 12, 10, 8, 7)) == 47                   # čtvrté dítě platí
    assert bayern.price(people(12)) == 35                                 # dítě samo platí
    group = pass_("Skupinová víkendová jízdenka ČD")
    assert group.price(people(40, 40, 12, 10, 8)) == group.price(people(40, 12, 10, 8, 7)) == 999
    assert group.price(people(40, 40, 16)) is None                        # nejvýš 2 starší 15 let
    assert group.price(people(40, 40, 14, 12, 10, 8)) is None             # nejvýš 5 osob
    assert pass_("Celodenní jízdenka ČD").price(people(40, 40)) == 1598


def test_weekend_and_night_validity():
    polish, night = pass_("Mini bilet turystyczny"), pass_("Bayern-Ticket Nacht")
    assert not polish.valid_at(at(15, 17, 59)) and polish.valid_at(at(15, 18))
    assert polish.valid_at(at(18, 5, 30)) and not polish.valid_at(at(18, 6))
    assert polish.valid_until(at(15, 18), at(18, 6)) and not polish.valid_until(at(15, 18), at(18, 6, 1))
    assert polish.valid_until(at(18, 5), at(18, 6)) and not polish.valid_until(at(18, 5), at(18, 7))
    assert not night.valid_at(at(16, 12)) and night.valid_at(at(19, 18))
    assert night.valid_until(at(15, 19), at(16, 7)) and not night.valid_until(at(17, 19), at(18, 6, 30))


def test_holidays():
    epiphany = dt.date(2027, 1, 6)                                        # svátek jen v části Německa
    assert geo.is_day_off(epiphany, "DE") and not geo.is_day_off(epiphany, "DE*")
    assert not pass_("Quer-durchs-Land-Ticket").valid_at(at(6, 8)) and pass_("Bayern-Ticket").valid_at(at(6, 8))
    assert geo.is_day_off(dt.date(2026, 12, 24), "DE") and geo.is_day_off(dt.date(2027, 10, 28), "CZ")
    assert geo.is_day_off(dt.date(2027, 11, 11), "PL") and not geo.is_day_off(epiphany, "CZ")


def test_only_the_right_carrier_and_train():
    cd, mini = pass_("Celodenní jízdenka ČD"), pass_("Mini bilet turystyczny")
    ride = ("Plzeň hl.n.", "Brno hl.n.", at(16, 8), at(16, 13))
    assert cd.covers_legs([train(*ride, "ČD", "R 661 Rožmberk (R11)")])
    assert cd.covers_legs([train(*ride, "Ceske Drahy", "EC 281")])
    assert not cd.covers_legs([train(*ride, "RegioJet", "RJ 1012")])
    assert not cd.covers_legs([train(*ride, "ČD", "Bus 1", Mode.BUS)])
    assert cd.covers("Zliv") and cd.covers("Břest") and not cd.covers("Wien Hbf") and not cd.covers("Žilina")
    pl = ("Poznań Główny", "Szczecin Główny", at(16, 8), at(16, 11))
    assert mini.covers_legs([train(*pl, "REG", "78341")])
    assert not mini.covers_legs([train(*pl, "IC", "38120 BARBAKAN")])
    assert not mini.covers_legs([train(*pl, "KW", "77001")])
    assert pass_("Bilet turystyczny").covers_legs([train(*pl, "KW", "77001")])
    lower = pass_("Dolnośląski Bilet Weekendowy")
    assert lower.covers_legs([train("Wrocław Główny", "Jelenia Góra", at(16, 8), at(16, 10), "KD", "69263")])
    assert not lower.covers_legs([train("Wrocław Główny", "Poznań Główny", at(16, 8), at(16, 10), "REG", "1")])
    hu = pass_("Magyarország24")
    ride = ("Budapest-Nyugati", "Szeged", at(16, 8), at(16, 11))
    assert hu.covers_legs([train(*ride, "MÁV", "Gyv 706")]) and not hu.covers_legs([train(*ride, "MÁV", "IC 722")])
    bus = ("München ZOB", "Nürnberg ZOB", at(16, 8), at(16, 11))
    assert not pass_("Bayern-Ticket").covers_legs([train(*bus, "FlixBus", "FlixBus", Mode.BUS)])
    vorarlberg = [train("Bregenz", "Feldkirch", at(16, 8), at(16, 9), "ÖBB", "REX 1")]
    assert not pass_("Einfach-Raus-Ticket").covers_legs(vorarlberg)


@pytest.mark.asyncio
async def test_family_across_czechia_gets_the_weekend_group_ticket():
    query = SearchQuery("Plzeň", "Brno", at(16, 7), passengers=people(40, 38, 12, 9))
    r = make_journey(provider="ČD", origin="Plzeň hl.n.", destination="Brno hl.n.", dep=at(16, 8),
                     arr=at(16, 13), price=1500, line="R 661")
    found = await RegionalPassHack().find(query, [r], nothing)
    assert [(j.provider, j.price) for j in found] == [("Skupinová víkendová jízdenka ČD", Decimal(999))]
    assert "RegioJet" in found[0].notes[1] and "€" not in found[0].notes[0]
    monday = make_journey(provider="ČD", origin="Plzeň hl.n.", destination="Brno hl.n.", dep=at(18, 8),
                          arr=at(18, 13), price=1500, line="R 661")
    assert await RegionalPassHack().find(query, [monday], nothing) == []


@pytest.mark.asyncio
async def test_cheap_coach_does_not_hide_a_cheaper_train_ticket():
    query = SearchQuery("Plzeň", "Brno", at(16, 7), passengers=people(40, 38, 12, 9))
    ride = dict(origin="Plzeň hl.n.", destination="Brno hl.n.")
    r = make_journey(provider="ČD", dep=at(16, 8), arr=at(16, 13), price=1500, line="R 661", **ride)
    bus = make_journey(provider="FlixBus", dep=at(16, 9), arr=at(16, 14), price=400, line="FlixBus", **ride)
    found = await RegionalPassHack().find(query, [r, bus], nothing)
    assert [(j.departure, j.price) for j in found] == [(r.departure, Decimal(999))]


@pytest.mark.asyncio
@pytest.mark.parametrize("card, legs, name", [
    (DiscountCard.AT_KLIMATICKET, ("Wien Hbf", "Salzburg Hbf", "ÖBB", "RJX 760"), "KlimaTicket Ö"),
    (DiscountCard.CZ_IN_100, ("Praha hl.n.", "Ostrava hl.n.", "ČD", "Ex 151"), "In Karta IN 100")])
async def test_subscriptions_travel_free(card, legs, name):
    a, b, carrier, line = legs
    j = make_journey(provider=carrier, origin=a, destination=b, dep=at(19, 7), arr=at(19, 10), price=900, line=line)
    query = SearchQuery(a, b, at(19, 6), passengers=people(30, card=card))
    found = await RegionalPassHack().find(query, [j], nothing)
    assert [(f.provider, f.price) for f in found] == [(name, Decimal(0))]
    plain = SearchQuery(a, b, at(19, 6), passengers=people(30))
    assert all(f.provider != name for f in await RegionalPassHack().find(plain, [j], nothing))


def test_return_trip_uses_one_day_ticket():
    query = SearchQuery("Ostrava", "Plzeň", at(19, 5), round_trip="day")
    j = make_journey(provider="ČD", origin="Ostrava hl.n.", destination="Plzeň hl.n.", dep=at(19, 6),
                     arr=at(19, 11), price=600, line="Ex 150")
    info = round_trip.compute(j, query)
    assert info["price"] == 799 and "Celodenní jízdenka ČD" in info["how"][0]
    whole_day = SearchQuery("Ostrava", "Plzeň", at(19, 5), round_trip="24h")
    assert round_trip.compute(j, whole_day)["price"] == 1200              # platí jen do půlnoci


def test_ideska_group_ticket():
    zones = ideska._data()["zoneCountries"]
    german = next(z for z, c in zones.items() if c == "DE")
    home = next(z for z, c in zones.items() if c == "CZ" and ideska.fares(z, german, people(40)[0]))
    czech = (home, "100")
    family = people(40, 38, 12, 9, 7)
    assert ideska.group_ticket(*czech, family, 300).price == 345
    assert ideska.group_ticket(czech[0], german, family, 300).price == 495
    alone = ideska.fares(czech[0], german, people(40)[0])                 # dřív se kvůli kódu „D“ nenabídla
    assert any(f.name.startswith("Jihočeská 24 + Bavorsko") and f.price == 295 for f in alone)
    assert ideska.group_ticket(*czech, people(40, 38, 20), 300) is None    # nejvýš 2 starší 18 let
    assert ideska.group_ticket(*czech, family, 2000) is None and ideska.group_ticket(*czech, people(40), 60) is None


def test_german_regional_trains_as_other_carriers_write_them():
    bayern = pass_("Bayern-Ticket")
    ride = ("München Hbf", "Nürnberg Hbf", at(19, 9), at(19, 11))
    for line in ("RE1 (Zug-Nr. 4008)", "R 4008", "Zug RE1", "DPN RB16"):
        assert bayern.covers_legs([train(*ride, "ČD", line)]), line
    for line in ("ICE 800", "25 (ICE 682)", "Zug ICE 5", "IC 2060", "vlak"):
        assert not bayern.covers_legs([train(*ride, "DB", line)]), line
    assert geo.country_of("Weißenburg(Bay)") == "DE" and geo.country_of("Rybnik(PL)") == "PL"
