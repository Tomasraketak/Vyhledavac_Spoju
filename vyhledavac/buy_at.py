"""Kde koupit jízdenku dopravce, jehož cenu program zjistit neumí.

Weby těchto dopravců chrání ceny proti robotům (podrobnosti v
docs/DOPRAVCI.md, „Nezapojení dopravci“). Spoje ukáže Plánovač, cenu ne –
místo ní aspoň řekneme, kde se jízdenka prodává.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from .models import Leg, Mode

_BRITISH = (
    "avanti|lner|london north eastern|great western|gwr|crosscountry|cross country|scotrail|northern|"
    "transpennine|tpexpress|tpe|east midlands|emr|swr|greater anglia|southeastern|southern|south western|thameslink|"
    "great northern|gatwick express|heathrow express|stansted express|c2c|chiltern|"
    "west midlands trains|west midlands railway|london northwestern|merseyrail|transport for wales|trafnidiaeth|"
    "tfw|hull trains|grand central|lumo|caledonian sleeper|island line|elizabeth line|london overground")

#: (dopravci, jen tento druh dopravy, jak je nazvat, kde koupit)
SHOPS: tuple[tuple[re.Pattern[str], Mode | None, str, str], ...] = tuple(
    (re.compile(rf"^(?:{pattern})\b", re.IGNORECASE), mode, name, shop) for pattern, mode, name, shop in (
        (_BRITISH, Mode.TRAIN, "britských vlaků", "nationalrail.co.uk"),
        (r"vr|vr[- ]yhtymä", Mode.TRAIN, "vlaků VR", "vr.fi"),
        ("alsa", None, "autobusů ALSA", "alsa.com"),
        (r"national express", Mode.BUS, "autobusů National Express", "nationalexpress.com"),
        (r"bus [ée]ireann|expressway", Mode.BUS, "autobusů Bus Éireann / Expressway", "expressway.ie"),
    ))


def shops(legs: Iterable[Leg]) -> dict[str, str]:
    """Dopravci bez zjistitelné ceny v úsecích: {název ve 2. pádě: web}."""
    found: dict[str, str] = {}
    for leg in legs:
        for pattern, mode, name, shop in SHOPS:
            if (mode is None or leg.mode is mode) and pattern.match(leg.carrier or ""):
                found[name] = shop
                break
    return found


def note(legs: Iterable[Leg]) -> str | None:
    """Poznámka ke spoji, nebo ``None``."""
    found = shops(legs)
    if not found:
        return None
    return "Cenu " + ", ".join(f"{name} (prodává {shop})" for name, shop in found.items()) + \
        " program zjistit neumí – web dopravce ji automatům nedá."
