"""Krátkodobá paměť výsledků a šetrnější dílčí dotazy."""

from __future__ import annotations

import asyncio
import datetime as dt

from vyhledavac.memory import JourneyMemory
from vyhledavac.models import DEFAULT_TZ, LEG_RESULTS, Journey, Leg, Passenger, ProviderResult, SearchQuery

DEP = dt.datetime(2027, 1, 20, 8, tzinfo=DEFAULT_TZ)


def query(**kwargs):
    return SearchQuery(**{"origin": "Praha", "destination": "Brno", "departure": DEP, **kwargs})


def result(**kwargs):
    leg = Leg("Praha", "Brno", DEP, DEP + dt.timedelta(hours=3))
    return ProviderResult(**{"provider": "X", "journeys": [Journey(provider="X", legs=[leg])], "elapsed": 2.0, **kwargs})


def counting(answer):
    calls = []

    async def run():
        calls.append(1)
        await asyncio.sleep(0.01)
        return answer
    return run, calls


def test_same_question_is_asked_once_even_in_parallel():
    memory, (run, calls) = JourneyMemory(), counting(result())

    async def main():
        return await asyncio.gather(*(memory.ask("X", query(), run) for _ in range(5)))

    found = asyncio.run(main())
    assert len(calls) == 1 and sorted(r.cached for r in found) == [False, True, True, True, True]
    found[1].journeys[0].notes.append("jen moje")            # kopie – paměť se nesmí změnit
    again = asyncio.run(memory.ask("X", query(), run))
    assert len(calls) == 1 and again.journeys[0].notes == []


def test_different_passengers_and_leg_queries_are_different_questions():
    memory, (run, calls) = JourneyMemory(), counting(result())
    for q in (query(), query(passengers=(Passenger(age=70),)), query().leg_query("Praha", "Brno")):
        asyncio.run(memory.ask("X", q, run))
    assert len(calls) == 3
    assert query().leg_query("Praha", "Brno").price_limit == LEG_RESULTS


def test_errors_empty_and_old_answers_are_not_remembered():
    for answer in (result(error="spadlo", journeys=[]), result(journeys=[]), result(partial=True)):
        memory, (run, calls) = JourneyMemory(), counting(answer)
        asyncio.run(memory.ask("X", query(), run))
        asyncio.run(memory.ask("X", query(), run))
        assert len(calls) == 2
    memory, (run, calls) = JourneyMemory(ttl=0.0), counting(result())
    asyncio.run(memory.ask("X", query(), run))
    asyncio.run(memory.ask("X", query(), run))
    assert len(calls) == 2


def test_memory_has_a_limit():
    memory, (run, _) = JourneyMemory(max_entries=3), counting(result())
    for name in "ABCDE":
        asyncio.run(memory.ask(name, query(), run))
    assert len(memory._items) == 3


def test_answers_survive_restart_for_an_hour(tmp_path):
    from vyhledavac import memory as mem
    from vyhledavac.models import DiscountCard, Mode

    path, asked = tmp_path / "odpovedi.sqlite", query(
        modes=frozenset({Mode.BUS, Mode.TRAIN}), passengers=(Passenger(age=20, cards=(DiscountCard.ISIC,)),))
    run, calls = counting(result())
    asyncio.run(JourneyMemory(disk=mem.DiskStore(path)).ask("X", asked, run))
    # „nový proces“: prázdná paměť, stejný soubor
    again = asyncio.run(JourneyMemory(disk=mem.DiskStore(path)).ask("X", asked, run))
    assert len(calls) == 1 and again.cached and again.journeys[0].legs[0].departure == DEP
    assert mem.TTL == 3600
    asyncio.run(JourneyMemory(ttl=0.0, disk=mem.DiskStore(path)).ask("X", asked, run))
    assert len(calls) == 2                       # starší než ttl se použít nesmí


def test_fresh_search_asks_again_and_broken_file_does_not_matter(tmp_path):
    from vyhledavac.memory import DiskStore

    path = tmp_path / "odpovedi.sqlite"
    path.write_text("tohle není databáze " * 100)
    memory, (run, calls) = JourneyMemory(disk=DiskStore(path)), counting(result())
    asyncio.run(memory.ask("X", query(), run))
    asyncio.run(memory.ask("X", query(), run))
    assert len(calls) == 1
    assert not asyncio.run(memory.ask("X", query(), run, fresh=True)).cached
    assert len(calls) == 2


def test_disk_memory_refuses_foreign_objects():
    import io
    import os
    import pickle

    import pytest

    from vyhledavac.memory import _SafeUnpickler

    with pytest.raises(pickle.UnpicklingError):
        _SafeUnpickler(io.BytesIO(pickle.dumps(os.system))).load()


def test_idos_town_with_the_same_name_gets_its_district():
    from vyhledavac.idos import pick_town

    items = [{"selectedText": "Písek; okres Písek", "description": "obec, okres Písek, vlaky"},
             {"selectedText": "Písek; okres Hradec Králové", "description": "obec, okres Hradec Králové"}]
    assert pick_town(items, "Písek") == "Písek; okres Písek"
    assert pick_town([{"selectedText": "Tábor", "description": "obec, okres Tábor"}], "Tábor") is None
    assert pick_town(items, "Písek jih") is None
