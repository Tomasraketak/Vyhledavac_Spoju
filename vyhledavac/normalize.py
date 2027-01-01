"""Porovnávání názvů měst a stanic.

Stanice se v každém systému jmenuje jinak: "Praha hl.n.", "Praha hl. n.",
"Prague Main Station", "Praha hlavní nádraží". Tohle je jediné místo, kde
se řeší diakritika, zkratky a aliasy – dopravci i hacky to sdílejí.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

# Slova, která na shodu stanice nemají vliv.
_NOISE = {
    "hl", "n", "hlavni", "nadrazi", "nadr", "st", "stanice", "zst", "zastavka",
    "bahnhof", "bf", "hbf", "station", "main", "central", "centrum", "aut",
    "autobusove", "autobusova", "bus", "terminal", "aс",
}

# Ekvivalence napříč jazyky. Klíč i hodnoty se normalizují stejnou funkcí.
_ALIASES: dict[str, set[str]] = {
    "praha": {"prague", "prag", "praga"},
    "brno": {"bruenn", "brunn"},
    "vieden": {"wien", "vienna", "viden", "becs"},
    "bratislava": {"pressburg", "pozsony"},
    "mnichov": {"munchen", "munich", "muenchen"},
    "drazdany": {"dresden"},
    "berlin": {"berlin"},
    "varsava": {"warszawa", "warsaw", "warschau"},
    "krakov": {"krakow", "cracow", "krakau"},
    "budapest": {"budapest", "budapest"},
    "kosice": {"kaschau", "kassa"},
    "linec": {"linz"},
    "salcburk": {"salzburg"},
    "pasov": {"passau"},
    "norimberk": {"nurnberg", "nuremberg", "nuernberg"},
    "zilina": {"sillein"},
    "kodan": {"kobenhavn", "koebenhavn", "copenhagen", "kopenhagen", "kopenhamn", "koepenhamn"},
    "hamburk": {"hamburg"},
    "lipsko": {"leipzig"},
    "goteborg": {"gothenburg", "goeteborg"},
    "malmo": {"malmoe"},
    "rim": {"roma", "rome"},
    "benatky": {"venezia", "venice", "venedig"},
    "milan": {"milano", "mailand"},
    "pariz": {"paris"},
    "brusel": {"bruxelles", "brussel", "brussels"},
    "curych": {"zurich", "zuerich"},
    "zeneva": {"geneve", "geneva", "genf"},
    "londyn": {"london", "londres", "londra"},
    "florencie": {"firenze", "florence", "florenz"},
    "lutych": {"liege", "luik", "luettich", "luttich"},
    "cachy": {"aachen", "aix la chapelle"},
}


#: Písmena, která se na „písmeno + diakritiku“ nerozloží (København, Łódź, Straße).
_LETTERS = str.maketrans({"ø": "o", "Ø": "O", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ß": "ss",
                          "ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "ı": "i", "þ": "th", "ð": "d"})


#: Cyrilice (bulharská, srbská, ruská, ukrajinská) – přepis, jak ho píší
#: dopravci a databáze měst: „Горна Оряховица“ = Gorna Oryahovitsa.
_CYRILLIC = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh", "з": "z", "и": "i", "й": "y",
    "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sht", "ъ": "a", "ь": "y", "ю": "yu",
    "я": "ya", "ђ": "dj", "ј": "j", "љ": "lj", "њ": "nj", "ћ": "c", "џ": "dz", "є": "ye", "і": "i",
    "ї": "yi", "ґ": "g", "ы": "y", "э": "e", "ё": "e",
}
#: Řečtina – Αθήνα = Athina, Θεσσαλονίκη = Thessaloniki.
_GREEK = dict(zip("αβγδεζηθικλμνξοπρσςτυφχψωάέήίόύώϊϋΐΰ",
                  ("a", "v", "g", "d", "e", "z", "i", "th", "i", "k", "l", "m", "n", "x", "o", "p", "r", "s", "s",
                   "t", "y", "f", "ch", "ps", "o", "a", "e", "i", "i", "o", "y", "o", "i", "y", "i", "y")))
_LETTERS.update(str.maketrans({**_GREEK, **{k.upper(): v.capitalize() for k, v in _GREEK.items()
                                            if len(k.upper()) == 1}}))
_LETTERS.update(str.maketrans({**_CYRILLIC, **{k.upper(): v.capitalize() for k, v in _CYRILLIC.items()}}))


_CYRILLIC_IA = re.compile(r"([иИ])([яЯ])\b")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_CARRIER_DATA = re.compile(r"\s*\((?:data from|daten von)[^)]*\)", re.I)


def _build_fast_latin() -> dict[int, str]:
    """Předpočítaná tabulka pro znaky U+0080..U+02FF (čeština i celá latinka).

    Pod U+0300 neexistují kombinující diakritické znaky ani cyrilice, takže
    jediný ``str.translate`` v C dá přesně totéž co NFD + odfiltrování ``Mn``.
    """
    table: dict[int, str] = {}
    for cp in range(0x0080, 0x0300):
        ch = chr(cp)
        decomposed = unicodedata.normalize("NFD", ch.translate(_LETTERS))
        stripped = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
        if stripped != ch:
            table[cp] = stripped
    return table


_FAST_LATIN = _build_fast_latin()


@lru_cache(maxsize=8192)
def strip_accents(text: str) -> str:
    """Odstraní diakritiku, cyrilici přepíše. 'Vídeň' -> 'Viden', 'София' -> 'Sofia'."""
    if not text:
        return ""
    if text.isascii():
        return text
    if max(text) < "\u0300":
        return text.translate(_FAST_LATIN)
    text = _CYRILLIC_IA.sub(lambda m: "ia" if m.group(1) == "и" else "IA", text)   # София → Sofia
    decomposed = unicodedata.normalize("NFD", text.translate(_LETTERS))
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn")


@lru_cache(maxsize=8192)
def normalize(text: str) -> str:
    """Kanonická podoba názvu: bez diakritiky, malými písmeny, bez interpunkce."""
    if not text:
        return ""
    cleaned = strip_accents(text).lower()
    return _NON_ALNUM.sub(" ", cleaned).strip()


@lru_cache(maxsize=8192)
def tokens(text: str) -> frozenset[str]:
    """Významová slova názvu – bez výplně typu 'hl.n.'."""
    words = [w for w in normalize(text).split() if w and w not in _NOISE]
    return frozenset(words or normalize(text).split())


@lru_cache(maxsize=4096)
def _alias_group(word: str) -> frozenset[str]:
    """Všechny podoby daného slova (např. wien/viden/vienna)."""
    for canonical, variants in _ALIASES.items():
        group = {normalize(canonical), *(normalize(v) for v in variants)}
        if word in group:
            return frozenset(group)
    return frozenset({word})


def _expand(words: frozenset[str]) -> frozenset[str]:
    out: set[str] = set()
    for word in words:
        out |= _alias_group(word)
    return frozenset(out)


def aliases(name: str) -> list[str]:
    """Jiné podoby názvu, které stojí za to zkusit v cizím našeptávači.

    'Vídeň' → ['Vieden', 'Wien', 'Vienna', 'Becs']. Pořadí sleduje
    ``_ALIASES`` (nejdřív kanonický tvar, pak varianty).
    """
    found: list[str] = []
    for word in tokens(name):
        for canonical, variants in _ALIASES.items():
            group = [canonical, *sorted(variants)]
            if word in {normalize(g) for g in group}:
                found += [g for g in group if normalize(g) != word]
    return [w.capitalize() for w in dict.fromkeys(found)]


def same_place(a: str, b: str) -> bool:
    """Jde o totéž město/stanici? Symetrické, tolerantní k aliasům."""
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    ta, tb = _expand(tokens(a)), _expand(tokens(b))
    if not ta or not tb:
        return False
    return bool(ta & tb) and (ta <= tb or tb <= ta or len(ta & tb) >= 2)


def matches_station(needle: str, haystack: str) -> bool:
    """Je ``needle`` (hledaná stanice) obsažena v názvu ``haystack``?

    Nesymetrické a záměrně velkorysé směrem dolů: "Břeclav" sedí na
    "Břeclav hl.n." i "Praha" na "Praha-Ruzyně" – to je pro hledání
    uzlů na trase správně. Porovnávají se ale celá slova, ne podřetězce,
    takže "Praha" nesedne na "Prachatice".
    """
    nt, ht = _expand(tokens(needle)), _expand(tokens(haystack))
    if not nt or not ht:
        return False
    return nt <= ht


def score_match(query: str, candidate: str) -> float:
    """Skóre 0..1 pro výběr nejlepší stanice z našeptávače."""
    nq, nc = normalize(query), normalize(candidate)
    if not nq or not nc:
        return 0.0
    if nq == nc:
        return 1.0
    tq, tc = _expand(tokens(query)), _expand(tokens(candidate))
    if not tq or not tc:
        return 0.0
    overlap = len(tq & tc)
    if not overlap:
        return 0.0
    score = overlap / len(tq | tc)
    if tq <= tc:
        score += 0.35            # dotaz je plně obsažen – silný signál
    if nc.startswith(nq):
        score += 0.15
    return min(score, 0.99)


def best_match(query: str, candidates: list[str], threshold: float = 0.3) -> int | None:
    """Index nejlepšího kandidáta, nebo ``None`` když nic nesedí."""
    best_idx, best_score = None, threshold
    for idx, cand in enumerate(candidates):
        score = score_match(query, cand)
        if score > best_score:
            best_idx, best_score = idx, score
    return best_idx


#: Jednotné jméno dopravce pro výpis a filtr: totéž ČD píše IDOS „České dráhy,
#: a.s.“, Transitous „Ceske Drahy“ a ÖBB „OEBB Personenverkehr AG Kundenservice“.
_CARRIERS: list[tuple[tuple[str, ...], str]] = [
    (("ceske drahy", "cd"), "ČD"),
    (("oebb", "obb", "osterreichische bundesbahnen"), "ÖBB"),
    (("flixbus", "flixtrain"), "FlixBus"),
    (("mav", "magyar allamvasutak"), "MÁV"),
    (("zssk", "zeleznicna spolocnost slovensko"), "ZSSK"),
    (("regiojet", "student agency"), "RegioJet"),
    (("leo express",), "Leo Express"),
    (("deutsche bahn", "db fernverkehr", "db regio", "db"), "DB"),
    (("cfr calatori", "cfr"), "CFR Călători"),
    (("arriva",), "Arriva"),
    (("pkp intercity",), "PKP Intercity"),
    (("wiener linien",), "Wiener Linien"),
    (("tcdd",), "TCDD"),
    (("nederlandse spoorwegen", "ns international", "ns"), "NS"),
    (("european sleeper",), "European Sleeper"),
]


@lru_cache(maxsize=1024)
def carrier_name(name: str) -> str:
    """Sjednocené jméno dopravce („České dráhy, a.s.“ → „ČD“); neznámé beze změny."""
    if not name:
        return name
    name = _CARRIER_DATA.sub("", name).strip() or name
    words = " " + normalize(name.replace("-", " ")) + " "
    for keys, canonical in _CARRIERS:
        if any(f" {k} " in words for k in keys):
            return canonical
    return name
