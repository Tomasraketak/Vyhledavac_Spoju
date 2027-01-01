"""Sestaví data pro určení kraje stanice mimo Česko, Německo a Rakousko
(``vyhledavac/data/eu_regions.json.gz``) – maďarské župy, polská vojvodství,
slovenské kraje, švýcarské kantony, severské kraje…

Spouští se ručně (kraje se nemění)::

    python tools/build_regions.py --csv rg_cities1000.csv

Zdroj: GeoNames (CC BY 4.0) ve výtahu ``rg_cities1000.csv`` z balíčku
``reverse_geocoder`` (PyPI) – sídla nad 1000 obyvatel s názvem kraje. Ukládají se
jen souřadnice zaokrouhlené na 0,01° (asi 1 km); kraj stanice pak určí nejbližší
sídla (``geo.region_of``).
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "vyhledavac" / "data" / "eu_regions.json.gz"

#: Země -> název kraje v GeoNames -> ISO 3166-2 (Francie podle departementů).
REGIONS: dict[str, dict[str, str]] = {
    "HU": {"Szabolcs-Szatmar-Bereg": "SZ", "Jasz-Nagykun-Szolnok": "JN", "Bekes": "BE", "Heves": "HE",
           "Hajdu-Bihar": "HB", "Csongrad": "CS", "Borsod-Abauj-Zemplen": "BZ", "Bacs-Kiskun": "BK",
           "Pest": "PE", "Tolna": "TO", "Veszprem": "VE", "Fejer": "FE", "Somogy": "SO", "Zala": "ZA",
           "Baranya": "BA", "Komarom-Esztergom": "KE", "Vas": "VA", "Gyor-Moson-Sopron": "GS",
           "Nograd": "NO", "Budapest": "BU"},
    "PL": {"Lower Silesian Voivodeship": "02", "Kujawsko-Pomorskie": "04", "Lublin Voivodeship": "06",
           "Lubusz": "08", "Lodz Voivodeship": "10", "Lesser Poland Voivodeship": "12",
           "Masovian Voivodeship": "14", "Opole Voivodeship": "16", "Subcarpathian Voivodeship": "18",
           "Podlasie": "20", "Pomeranian Voivodeship": "22", "Silesian Voivodeship": "24",
           "Swietokrzyskie": "26", "Warmian-Masurian Voivodeship": "28", "Greater Poland Voivodeship": "30",
           "West Pomeranian Voivodeship": "32"},
    "SK": {"Presovsky": "PV", "Kosicky": "KI", "Banskobystricky": "BC", "Nitriansky": "NI", "Zilinsky": "ZI",
           "Trnavsky": "TA", "Trenciansky": "TC", "Bratislavsky": "BL"},
    "CH": {"Basel-Landschaft": "BL", "Bern": "BE", "Saint Gallen": "SG", "Aargau": "AG", "Zurich": "ZH",
           "Grisons": "GR", "Zug": "ZG", "Solothurn": "SO", "Valais": "VS", "Lucerne": "LU", "Vaud": "VD",
           "Schwyz": "SZ", "Nidwalden": "NW", "Schaffhausen": "SH", "Thurgau": "TG",
           "Appenzell Ausserrhoden": "AR", "Fribourg": "FR", "Ticino": "TI", "Jura": "JU", "Geneva": "GE",
           "Neuchatel": "NE", "Uri": "UR", "Glarus": "GL", "Obwalden": "OW", "Appenzell Innerrhoden": "AI",
           "Basel-City": "BS"},
    "SE": {"Vaesterbotten": "AC", "Norrbotten": "BD", "Uppsala": "C", "Gaevleborg": "X", "Skane": "M",
           "Joenkoeping": "F", "Kronoberg": "G", "Vaestra Goetaland": "O", "Gotland": "I", "Kalmar": "H",
           "OErebro": "T", "Soedermanland": "D", "OEstergoetland": "E", "Dalarna": "W", "Vaesternorrland": "Y",
           "Halland": "N", "Stockholm": "AB", "Vaestmanland": "U", "Jaemtland": "Z", "Vaermland": "S",
           "Blekinge": "K"},
    "NO": {"Finnmark Fylke": "56", "Troms": "55", "Vest-Agder": "42", "Aust-Agder": "42", "Hordaland": "46",
           "Sogn og Fjordane": "46", "More og Romsdal": "15", "Oppland": "34", "Hedmark": "34",
           "Rogaland": "11", "Buskerud": "33", "Nordland": "18", "Akershus": "32", "Nord-Trondelag": "50",
           "Sor-Trondelag": "50", "Telemark": "40", "Vestfold": "39", "Ostfold": "31", "Oslo": "03"},
    "DK": {"North Denmark": "81", "Central Jutland": "82", "South Denmark": "83", "Capital Region": "84",
           "Zealand": "85"},
    "GB": {"Wales": "WLS", "England": "ENG", "Scotland": "SCT", "Northern Ireland": "NIR"},
}
FR_DEPARTMENTS = {"Departement du Bas-Rhin": "67", "Departement du Haut-Rhin": "68"}


def build(rows) -> dict:
    points: dict[str, set] = {}
    for row in rows:
        cc, name = row["cc"], row["admin1"]
        code = REGIONS.get(cc, {}).get(name)
        if cc == "FR":
            code = FR_DEPARTMENTS.get(row["admin2"]) or "X"     # zbytek Francie jen jako „jinde“
            if code == "X" and name not in ("Alsace", "Lorraine", "Franche-Comte"):
                continue
        if code:
            points.setdefault(f"{cc}-{code}", set()).add(
                (round(float(row["lat"]) * 100), round(float(row["lon"]) * 100)))
    return {"meta": {"source": "GeoNames (CC BY 4.0) přes reverse_geocoder"},
            "points": {code: [n for p in sorted(found) for n in p] for code, found in sorted(points.items())}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, required=True, help="rg_cities1000.csv")
    args = parser.parse_args()
    with args.csv.open(encoding="utf-8") as fh:
        data = build(csv.DictReader(fh))
    raw = json.dumps(data, separators=(",", ":")).encode()
    TARGET.write_bytes(gzip.compress(raw, 9, mtime=0))
    print(f"{TARGET}: {len(data['points'])} krajů, {TARGET.stat().st_size} B")


if __name__ == "__main__":
    main()
