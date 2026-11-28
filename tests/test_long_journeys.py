"""Spoje delší než den (Třeboň → Oslo): příjezd o den i víc později."""

import datetime as dt

from vyhledavac import idos
from vyhledavac.models import DEFAULT_TZ
from vyhledavac.normalize import same_place
from vyhledavac.providers.cd import _shift_by_duration


def _leg(line, dep, origin, arr, destination):
    return f'''<div class="outside-of-popup">
<h3 title="dálkový autobus (FlixBus)">{line}</h3>
<span class="owner">FlixBus CZ s.r.o.</span></span>
<p class="reset time" >{dep}</p>
<p class="station">
<strong class="name">{origin}</strong>
<p class="reset time" >{arr}</p>
<p class="station">
<strong class="name">{destination}</strong>
'''


def _box(total, *legs):
    return (f'<div id="connectionBox-1" class="box connection detail-box">'
            f'<div class="date-total"><h2 class="reset date">4:43<span class="date-after">10.12. čt</span></h2>'
            f'<p class="reset total">Celkový čas <strong>{total}</strong></p></div>' + "".join(legs))


def at(day, hour, minute):
    return dt.datetime(2026, 12, day, hour, minute, tzinfo=DEFAULT_TZ)


def test_idos_bus_almost_a_day_arrives_next_day():
    page = _box("25 hod 22 min",
                _leg("Os 8702", "4:43", "Třeboň", "5:07", "Veselí n.Lužnicí"),
                _leg("IC 544", "5:22", "Veselí n.Lužnicí", "6:41", "Praha hl.n."),
                _leg("Bus N132", "7:00", "Praha, ÚAN Florenc", "6:05", "Oslo"))
    [conn] = idos.parse_results(page, dt.date(2026, 12, 10))
    assert conn.legs[-1].departure == at(10, 7, 0)
    assert conn.legs[-1].arrival == at(11, 6, 5)
    assert conn.arrival - conn.departure == dt.timedelta(hours=25, minutes=22)


def test_idos_leg_longer_than_a_day_fixed_by_total_time():
    page = _box("1 den 2 hod 0 min", _leg("Bus 1", "8:00", "Praha", "10:00", "Oslo"))
    [conn] = idos.parse_results(page, dt.date(2026, 12, 10))
    assert conn.arrival == at(11, 10, 0)


def test_idos_overnight_transfer_rolls_departure():
    page = _box("21 hod 0 min",
                _leg("R 1", "18:00", "Praha", "23:30", "Hamburg"),
                _leg("NZ 2", "0:10", "Hamburg", "6:00", "Stockholm"),
                _leg("IC 3", "9:00", "Stockholm", "15:00", "Oslo"))
    [conn] = idos.parse_results(page, dt.date(2026, 12, 10))
    assert [l.departure.day for l in conn.legs] == [10, 11, 11]
    assert conn.arrival == at(11, 15, 0)


def test_idos_small_overlap_is_not_a_new_day():
    page = _box("1 hod 0 min",
                _leg("R 1", "8:00", "A", "8:42", "Praha hl.n."),
                _leg("Metro C", "8:40", "Praha hl.n.", "9:00", "Florenc"))
    [conn] = idos.parse_results(page, dt.date(2026, 12, 10))
    assert conn.legs[1].departure == at(10, 8, 40)


def test_cd_duration_adds_days():
    dep = at(10, 8, 7)
    assert _shift_by_duration(dep, at(10, 13, 23), "29:16 hod.") == at(11, 13, 23)
    assert _shift_by_duration(dep, at(10, 13, 23), "5:16 hod.") == at(10, 13, 23)
    assert _shift_by_duration(dep, at(10, 13, 23), "1 d 5:16") == at(11, 13, 23)


def test_scandinavian_city_names():
    assert same_place("Koebenhavn H", "Kodaň")
    assert same_place("Köpenhamn H", "Kodaň")
    assert same_place("Hamburg Hbf", "Hamburk")
    assert not same_place("Praha", "Paříž")
