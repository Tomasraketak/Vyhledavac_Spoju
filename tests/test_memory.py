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
