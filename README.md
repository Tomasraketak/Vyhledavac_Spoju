# Vyhledávač spojů

Metavyhledávač vlaků a autobusů v Evropě – „Skyscanner pro pozemní dopravu“.
Hledá napříč dopravci, porovnává ceny a umí najít levnější varianty pomocí
tzv. travel hacků (lomené jízdenky, skryté město).

Verze 2 je přepsaná od základu: původní scrapery se nahradily tam, kde to
šlo, přímým voláním API, a všechno je rozdělené do zásuvných modulů.

---

## Ikonka na plochu (Windows) – aktualizace a spuštění jedním klikem

Otevřete **Příkazový řádek (`cmd`)** (třeba přes *Win + R* → `cmd`) a vložte tento jeden příkaz:

```bat
powershell -NoProfile -Command "$u = Join-Path $env:USERPROFILE 'Vyhledavac_Spoju'; if (Test-Path 'Vyhledavac.bat') { $d = (Get-Location).Path } elseif (Test-Path 'Vyhledavac_Spoju\Vyhledavac.bat') { $d = (Resolve-Path 'Vyhledavac_Spoju').Path } elseif (Test-Path (Join-Path $u 'Vyhledavac.bat')) { $d = $u } else { git clone https://github.com/Tomasraketak/Vyhledavac_Spoju.git $u; $d = $u }; if ((Test-Path (Join-Path $d '.git')) -and (Get-Command git -ErrorAction SilentlyContinue)) { git -C $d pull --ff-only --quiet }; if (-not (Test-Path (Join-Path $d 'Vyhledavac.bat'))) { throw 'Vyhledavac.bat nenalezen.' }; $s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Vyhledavac spoju.lnk')); $s.TargetPath = Join-Path $d 'Vyhledavac.bat'; $s.WorkingDirectory = $d; $s.Description = 'Aktualizuje a spusti Vyhledavac spoju'; $ico = Join-Path $d 'Vyhledavac.ico'; if (Test-Path $ico) { $s.IconLocation = $ico } else { $s.IconLocation = 'shell32.dll,13' }; $s.Save(); Write-Host ('Zastupce vytvoren: ' + $s.FullName)"
```

Co příkaz udělá:
- najde vaši složku `Vyhledavac_Spoju` (v aktuální složce nebo v `%USERPROFILE%\Vyhledavac_Spoju`; pokud ji ještě nemáte, rovnou ji stáhne přes `git clone`),
- vytvoří na ploše zástupce **Vyhledavac spoju** s ikonkou `Vyhledavac.ico` (funguje i při ploše přesměrované do OneDrive),
- **každé rozkliknutí ikonky** spustí `Vyhledavac.bat`, který nejdřív stáhne nejnovější verzi z GitHubu (`git pull`), případně doinstaluje nové knihovny, ukončí starší běžící verzi a rovnou otevře vyhledávač v prohlížeči.

*(Pokud máte projekt uložený v jiné vlastní složce, spusťte příkaz přímo z ní. K chodu stačí [Python 3.10+](https://www.python.org/downloads/) a pro automatické aktualizace [Git](https://git-scm.com/downloads/win).)*

---

## Proč přepis

Původní kód padal na třech věcech:

| Problém | Příčina | Řešení ve verzi 2 |
|---|---|---|
| Antibot ochrana blokovala scrapery | Vše jelo přes prohlížeč na veřejném webu | 3 ze 4 dopravců volají přímo JSON API, které používá jejich vlastní web – žádný prohlížeč |
| Scrapery se rozbíjely | Natvrdo zadané CSS selektory | API místo DOMu; kde prohlížeč zbyl, jsou selektory vrstvené a selhání je hlášené |
| Špatné časy u nočních spojů | Čas jako `"HH:MM"` a počítání `% 1440` | Všude skutečné `datetime` s časovou zónou |
| Chyby mizely beze stopy | `except Exception: pass` | Každý dopravce vrací `ProviderResult` s chybou; UI ji ukáže |
| Přidat dopravce znamenalo zásah na 5 místech | `ADAPTERS` slovník + `if/elif` větve | Registr pluginů – nový dopravce je jeden soubor |

---

## Instalace, aktualizace a spuštění

**Nepotřebujete žádný API klíč ani registraci.** Viz [Bez API klíčů](#bez-api-klíčů).

Potřebujete jen Python 3.10 nebo novější z
[python.org](https://www.python.org/downloads/). Při instalaci na Windows
zaškrtněte *Add python.exe to PATH*. Verze z Microsoft Storu nestačí.
(*tcl/tk and IDLE* je potřeba jen pro starší okenní rozhraní.)

### Nejjednodušší: dvojklik na `Vyhledavac.bat` (Windows)

Stáhněte projekt (přes `git clone` níže, nebo na GitHubu *Code → Download
ZIP* a rozbalte) a dvakrát klikněte na **`Vyhledavac.bat`**. Při prvním
spuštění si sám připraví prostředí, pak už jen otevírá program – webové
rozhraní ve vašem prohlížeči. **Při každém spuštění se sám aktualizuje**
(je-li stažený přes `git clone`: stáhne nejnovější verzi, doinstaluje, co
přibylo, a spustí ji). Nechcete-li to, vytvořte vedle něj prázdný soubor
`bez-aktualizace.txt`.

### Příkazy pro Windows (cmd)

**Instalace** – jednou:

```bat
git clone https://github.com/Tomasraketak/Vyhledavac_Spoju.git
cd Vyhledavac_Spoju
py -3 -m venv .venv
.venv\Scripts\python -m pip install --upgrade pip
.venv\Scripts\python -m pip install -r requirements.txt
```

Volitelně prohlížeč pro ZSSK a OneTicket (~150 MB). Všichni ostatní dopravci
včetně Českých drah fungují bez něj:

```bat
.venv\Scripts\python -m pip install playwright
.venv\Scripts\python -m playwright install chromium
```

**Spuštění** webového rozhraní (otevře se v prohlížeči):

```bat
cd Vyhledavac_Spoju
.venv\Scripts\pythonw -m vyhledavac.web
```

(`pythonw` neotevře černou konzoli a příkazový řádek se hned vrátí –
program běží na pozadí a za chvíli otevře prohlížeč. Když se spuštění
nepovede, ukáže okno s chybou a celý výpis zapíše do
`vyhledavac-web.log` ve složce programu. Starší okenní rozhraní:
`.venv\Scripts\pythonw -m vyhledavac.gui`.)

Neděje se vůbec nic, ani okno s chybou? Pak Python nenašel modul
`vyhledavac.web` – máte starou verzi programu. Aktualizujte ji (níže)
a pro kontrolu spusťte `.venv\Scripts\python -m vyhledavac.web`
(s konzolí, chybu uvidíte rovnou).

**Aktualizace a rovnou spuštění** – jeden příkaz (stáhne nejnovější verzi,
doinstaluje, co přibylo, a otevře program v prohlížeči):

```bat
cd Vyhledavac_Spoju && git pull && .venv\Scripts\python -m pip install -q --upgrade -r requirements.txt && .venv\Scripts\pythonw -m vyhledavac.web
```

(V příkazovém řádku `cmd`. V PowerShellu 5 nahraďte `&&` středníkem `;`.
Běží-li program se starší verzí, nové spuštění ji samo ukončí a otevře novou.)

Máte-li prohlížeč pro ZSSK a OneTicket, občas aktualizujte i ten:

```bat
.venv\Scripts\python -m pip install --upgrade playwright
.venv\Scripts\python -m playwright install chromium
```

Stáhli jste ZIP místo `git clone`? Aktualizace = stáhnout nový ZIP
a rozbalit přes starou složku (`.venv` se tím nepřepíše), pak dvojklik
na `Vyhledavac.bat`.

### Příkazy pro Linux a macOS

```bash
# instalace
git clone https://github.com/Tomasraketak/Vyhledavac_Spoju.git
cd Vyhledavac_Spoju
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip install playwright && .venv/bin/python -m playwright install chromium  # volitelně

# spuštění (webové rozhraní v prohlížeči)
.venv/bin/python -m vyhledavac.web

# aktualizace a rovnou spuštění
git pull && .venv/bin/python -m pip install -q --upgrade -r requirements.txt && .venv/bin/python -m vyhledavac.web
```

Starší okenní rozhraní (`python -m vyhledavac.gui`) potřebuje tkinter,
na Linuxu bývá samostatný balíček: `sudo apt install python3-tk`.

### Bez API klíčů

Oficiální API s klíčem dopravci dávají firmám a prodejcům jízdenek, ne
jednotlivcům. Program je proto postavený tak, aby žádný klíč nepotřeboval
– dívá se na data stejně jako váš prohlížeč, když jste na webu dopravce:

| Dopravce | Jak získává data | Ceny | Potřebuje |
|---|---|---|---|
| RegioJet | veřejné rozhraní, které volá jejich vlastní web | ano | nic |
| FlixBus | veřejné rozhraní, které volá jejich vlastní web | ano | nic |
| ÖBB | veřejný jízdní řád + e-shop s anonymním tokenem (jako návštěvník webu) | ano¹ | nic |
| České dráhy | stejné dotazy jako web cd.cz | ano | nic |
| ZSSK | web predaj.zssk.sk v prohlížeči na pozadí | ano | Playwright |
| OneTicket | web oneticket.cz v prohlížeči na pozadí | ano | Playwright |

¹ E-shop ÖBB občas dotazy odmítne (hlavně z VPN a serveroven). Pak zůstane
jízdní řád a ceny se doplní od ostatních dopravců, kteří stejný vlak
prodávají – viz [ÖBB a ceny](docs/DOPRAVCI.md#öbb).

Výchozí výběr funguje hned po instalaci a nepotřebuje prohlížeč. ZSSK
a OneTicket si zapnete v panelu *Dopravci*, až budete mít Playwright.

## Použití

```bash
# příkazová řádka
python -m vyhledavac Praha Brno
python -m vyhledavac Praha Vídeň --date 01.10.2026 --time 08:00 --isic --sort price
python -m vyhledavac Praha Vídeň --hacks split_ticket --max-price 800 --pareto
python -m vyhledavac --list-providers
python -m vyhledavac Praha Brno --only-priced  # jen spoje se známou cenou
python -m vyhledavac Bratislava Košice --providers ZSSK --card sk_free
python -m vyhledavac Praha Brno --json        # strojově čitelný výstup
python -m vyhledavac Třeboň Lublaň --hacks idos_complete --trace   # vypisuje, jak hledá lomy jízdenek
python -m vyhledavac Rijeka Olomouc --trains --hacks idos_complete  # jen vlaky (IDOS „vlaky“, plánovač RAIL)
python -m vyhledavac Praha Mnichov --dticket --regional   # mám Deutschlandticket, v DE/AT jen regionální vlaky
python -m vyhledavac Praha Vídeň --bez-cen                # pouze spojení (jízdní řád) bez vyhledávání cen – rychlé
python -m vyhledavac "Domanín 87" "Telč, náměstí" --na-zastavku bike --ze-zastavky walk  # adresa → adresa (Mapy.cz)

# webové rozhraní (otevře prohlížeč)
python -m vyhledavac.web
python -m vyhledavac.web --port 8080 --no-browser

# MCP server pro Claude Desktop / Claude Code / Antigravity
python -m vyhledavac.mcp                  # stdio transport (výchozí)
python -m vyhledavac.mcp --print-config   # vypíše hotovou konfiguraci k vložení
python -m vyhledavac.mcp --http           # volitelně Streamable HTTP na http://127.0.0.1:8766/mcp

# starší okenní rozhraní (tkinter)
python -m vyhledavac.gui
```

### Cesta z adresy na adresu – pěšky / na kole a Mapy.cz API

Pro každou cestu lze zvlášť nastavit, jak se dostanete **na zastávku** a jak **ze zastávky** (`Zastávka` / `Pěšky` / `Na kole`):

- **Ve webovém rozhraní:** přímo pod vyhledávacím formulářem přepínače **Na zastávku** a **Ze zastávky** + tlačítko **Mapy.cz API** pro uložení klíče a časových limitů. Po rozkliknutí detailu libovolného spoje se zobrazí **interaktivní mapa celé trasy** (cesta na zastávku, všechny úseky vlakem/busem/MHD s nácestnými zastávkami, vyznačené přestupy i závěrečný úsek do cíle).
- **V CLI:** `--na-zastavku walk|bike` a `--ze-zastavky walk|bike` (případně `--max-pristup MIN` a `--mapy-key KLÍČ`).
- **V MCP serveru:** parametry `origin_access` a `destination_access` (`none` | `walk` | `bike`) u nástrojů `search_connections` a `search_timetable`.

**Automatické zvážení blízkých přestupních uzlů:** Když zadáte např. *Domanín 87* → *Telč, náměstí* (na zastávku na kole, ze zastávky pěšky), vyhledávač zkusí nejen nejbližší vesnickou zastávku *Domanín, Vrchy*, ale automaticky také silnější uzly v dojezdové vzdálenosti (např. *Třeboň* ~4,6 km na kole). Všechny výsledky s úvodním a závěrečným úsekem (čas, vzdálenost, přímý odkaz na trasu v Mapy.com) ukáže vedle sebe, takže hned porovnáte cenu i celkovou dobu cesty.

**Nastavení Mapy.cz REST API klíče (volitelné):**
- Bezplatný klíč získáte na [developer.mapy.com](https://developer.mapy.com/) (250 000 kreditů měsíčně zdarma) – přidá přesné pěší/cyklo časy, vzdálenosti a našeptávač adres.
- Nastavení přes proměnnou prostředí `MAPY_CZ_API_KEY`, parametrem `--mapy-key`, nebo přímo v prohlížeči v panelu **Mapy.cz API** (ukládá se jen lokálně do `~/.cache/vyhledavac/config.json`).
- **Funguje i bez klíče:** při absenci klíče se použije záložní geokodér (OSM Nominatim / Transitous) + odhad délky a času chůze/jízdy na kole a ke každému úseku se i tak vygeneruje funkční odkaz do Mapy.com.

### MCP server (Claude Desktop, Claude Code, Antigravity)

Po připojení se Clauda jen zeptáte („Najdi mi nejlevnější spojení z Prahy do
Vídně zítra ráno“) a odpověď s cenami a odkazy ke koupi vypíše přímo do chatu.

**Připojení na Windows:** dvojklik na `Pripojit-Claude.bat`. Jinde:

```bash
.venv/bin/python -m vyhledavac.mcp --install
```

Doplní nastavení Claude Desktop (původní soubor uloží jako `.zaloha`)
a přidá server do Claude Code, když je nainstalovaný. Claude Desktop pak
úplně ukončete a znovu spusťte. Funguje to v aplikaci na počítači, kde je
vyhledávač; web claude.ai a mobil se k programu na vašem počítači nedostanou.

Ruční nastavení (Antigravity a další klienti) vypíše
`python -m vyhledavac.mcp --print-config`:

```json
{
  "mcpServers": {
    "vyhledavac-spoju": {
      "command": "/cesta/k/Vyhledavac_Spoju/.venv/bin/python",
      "args": ["-m", "vyhledavac.mcp"],
      "env": {"PYTHONPATH": "/cesta/k/Vyhledavac_Spoju", "PYTHONUTF8": "1"}
    }
  }
}
```

Hledání odpoví nejpozději za 50 sekund (`max_seconds`), protože klienti delší
volání utnou. Co se nestihlo, označí `complete: false`; další stejné volání
naváže na to, co už program zjistil.

**Volitelně Streamable HTTP** (pokud preferujete připojení přes lokální URL):

```bash
.venv/bin/python -m vyhledavac.mcp --http --port 8766
# koncový bod: http://127.0.0.1:8766/mcp (healthcheck: /health)
```

Dostupné MCP nástroje:
- `search_connections` – plné vyhledání spojení s cenami, slevami, skupinami, předplatným IDS, travel hacky i trasami z adresy na adresu (`origin_access`, `destination_access`),
- `search_timetable` – rychlé vyhledání **pouze spojení (jízdního řádu) bez cen** (obvykle 1–3 s),
- `search_stations` – našeptávač stanic, zastávek, měst, adres (`include_addresses: true`) a tarifních zón IDS,
- `price_calendar` – cenový kalendář (±3 až ±7 dní),
- `list_providers` – přehled dopravců, travel hacků, slevových karet a systémů IDS.

### Jak program přemýšlí (`--trace`)

S přepínačem `--trace` vypisuje do terminálu (stderr) průběžně úvahy hacku,
který skládá jízdenky na spoj z IDOS / plánovače – kde zkouší lomy, u kterých
dopravců se ptá, co odpověděli a co vybral:

```
· #1 ▶ spoj z Plánovač 07:00–10:46 Krakow, MDA Bus Station → Hamar stasjon: Bus FlixBus 1377 [FlixBus-eu] ➔ 28 (ICE 508) [DB Fernverkehr AG] ➔ Bus FlixBus N613 [FlixBus-eu] ➔ RE10 [Vy]
· #1   rozpis 1: koupit Krakow, MDA Bus Station → Hamar stasjon
· #1     kus Krakow, MDA Bus Station → Hamar stasjon (4 úsek/ů, NO, PL)
· #1       – Krakov → Hamar (DE, NO, PL): nikdo neprodává tuhle kombinaci zemí, neptám se
· #1       možné lomy: Oslo S, Hamburg central bus station, S Südkreuz Bhf (Berlin)
· #1       ✂ lom v S Südkreuz Bhf (Berlin): Krakow, MDA Bus Station → Berlin Südkreuz train station + S Südkreuz Bhf (Berlin) → Hamar stasjon
· #1         ? Krakov → Berlín 07:00–15:00 (DE, PL): ptám se DB, FlixBus, PKP, RegioJet
· #1           odpovědi z místa do místa: FlixBus 27 (s cenou 27)
· #1           ✓ tentýž spoj: FlixBus 848 Kč
· #1       kus S Südkreuz Bhf (Berlin) → Hamar stasjon (3 úsek/ů, DE, NO)
· #1         ✂ lom v Hamburg central bus station: …
· #1             ? Hamburk → Oslo 18:00–08:55 (DE, NO): ptám se DSB, FlixBus, SJ
· #1               ✓ tentýž spoj: FlixBus 1908 Kč
· #1             ? Oslo → Hamar 09:34–10:46 (NO): ptám se DSB, SJ, Vy
· #1               ✓ tentýž spoj: Vy 568 Kč
```

(`#1` = první spoj – spoje se oceňují souběžně.)

**Přestupy mezi jízdenkami se počítají se skutečným časem** (`transfer.py`).
Když jízdenka od jiného prodejce přijede jinam, než odkud jede další kus
(FlixBus na Berlin Südkreuz, vlak z Berlin Hbf), program se zeptá
Transitous na cestu mezi nádražími v tu hodinu (MHD i pěšky) a přičte
3 min rezervy – Südkreuz → Hbf vyšlo 22 min, Praha hl.n. → Holešovice
20 min, Budapest-Keleti → Nyugati 26 min. V Praze a Brně platí tabulka
přestupů MHD, ve stejné stanici (jen jinak zapsané: „Linz/Donau Hbf“ =
„Linz Hbf“, „S+U Berlin Hauptbahnhof“ = „Berlin Hbf“) přestup podle
jízdního řádu, a když cestu zjistit nejde, počítá se opatrně 40 min.
V trasování je to řádek `⇄`.

Značky: `▶` spoj, `?` dotaz na prodejce, `✓` nalezená jízdenka, `✗` nic,
`✂` zkoušený lom, `⚖` porovnání, `–` kus, který nikdo neprodává (bez dotazu),
`⚡` jízdenky po dopravcích, `⚙` levnější skladba jízdenek (`ticketplan`),
`!` chyba dopravce, `◐` spoj jen s částí cen. Ve webovém rozhraní je totéž
v panelu *Diagnostika* (pod výsledky) po skončení hledání.

Z Pythonu:

```python
import asyncio, datetime as dt
from vyhledavac import SearchQuery, Passenger, DiscountCard
from vyhledavac.engine import SearchEngine

async def main():
    engine = SearchEngine.build(
        ["RegioJet", "FlixBus", "ÖBB"],
        filter_spec=[("departure_window", {"hours": 8}), "deduplicate", "pareto"],
        hack_names=["split_ticket"],
    )
    query = SearchQuery(
        origin="Praha", destination="Vídeň",
        departure=dt.datetime(2026, 10, 1, 8, 0),
        passengers=(Passenger(age=20, cards=(DiscountCard.ISIC,)),),
    )
    result = await engine.search(query, sort_by="price")
    for journey in result.journeys:
        print(journey.departure, journey.price_label, journey.provider)
    await engine.aclose()

asyncio.run(main())
```

---

## Dopravci

### Přehled

**Podrobně ke každému dopravci** (adresy API, postup, cestující, ceny, kdy
se ptá a na co si dát pozor): **[docs/DOPRAVCI.md](docs/DOPRAVCI.md)**.

| Dopravce | Soubor | Jak získává data | Ceny | Mezizastávky | Kdy se ptá | Stav (říjen 2026) |
|---|---|---|---|---|---|---|
| **RegioJet** | `providers/regiojet.py` | JSON API jejich webu | ✅ skupina | ✅ | vždy | ověřeno živě, vč. slev |
| **FlixBus** | `providers/flixbus.py` | JSON API jejich webu | ✅ skupina | ne | vždy | ověřeno živě, vč. slev |
| **ÖBB** | `providers/obb.py` + `_hafas.py` + `_oebb_shop.py` | jízdní řád HAFAS + JSON API e-shopu | ✅¹ | ✅ všechny | ne po Česku | jízdní řád ověřen; ceny¹ |
| **ČD** | `providers/cd.py` | dotazy webu cd.cz | ✅ skupina | částečně | ne na zastávky bez nádraží | ověřeno živě, vč. slev |
| **ZSSK** | `providers/zssk.py` | web predaj.zssk.sk v prohlížeči | ✅ | ne | ne po Česku | ověřeno živě, vč. slev |
| **OneTicket** | `providers/oneticket.py` | web oneticket.cz v prohlížeči | ✅ skupina | ne | jen Česko | ověřeno živě, vč. slev |
| **Bileto** | `providers/bileto.py` | JSON API portálu bileto.cz | ✅ skupina | ne | jen po ČR | ověřeno živě |
| **Arriva** | `providers/arriva.py` | JSON API e-shopu shop.arriva.cz | ✅ skupina | ✅ | jen po ČR | ověřeno živě |
| **Leo Express** | `providers/leo.py` | GraphQL API leoexpress.com | ✅ skupina | ✅ | jen jeho stanice | ověřeno živě |
| **IDS** | `providers/ids_idos.py` + `idos.py` | spoje z IDOS, cena z tarifu IDS | ✅² | ✅ | jeden IDS nebo zastávka bez nádraží | ověřeno živě |
| **Transitous** | `providers/transitous_jr.py` + `transitous.py` | otevřená data CIS JŘ (záloha za IDOS) | ne | ✅ | jen na přání | ověřeno živě |
| **PKP** | `providers/pkp.py` | JSON API Koleo (koleo.pl) | ✅ 1 dospělý | ✅ | konec v Polsku | ověřeno živě |
| **MÁV** | `providers/mav.py` | JSON API e-shopu jegy.mav.hu | ✅ skupina | ne | konec v Maďarsku | ověřeno živě |
| **DB** | `providers/db.py` | JSON API int.bahn.de (+ prohlížeč) | ✅ skupina³ | ✅ | konec v DE/NL/BE/FR/CH/DK/LU | stanice ověřeny, spoje³ |
| **NS** | `providers/ns.py` | JSON API plánovače ns.nl | ✅ jen po NL | ✅ | konec v Nizozemsku | ověřeno živě |
| **Trenitalia** | `providers/trenitalia.py` | JSON API lefrecce.it | ✅ jen po Itálii⁴ | ne | konec v Itálii | ověřeno živě |
| **OUIGO** | `providers/ouigo.py` | JSON API (Francie i Španělsko) | ✅ skupina | ne | konec ve FR/BE nebo ES | ověřeno živě |
| **Renfe** | `providers/renfe.py` | formulář + DWR venta.renfe.com | ✅⁵ | ne | konec ve Španělsku | ověřeno živě |
| **Eurostar** | `providers/eurostar.py` | GraphQL site-api.eurostar.com | ✅ skupina | ne | oba konce v síti Eurostaru | ověřeno živě |
| **European Sleeper** | `providers/european_sleeper.py` | JSON API e-shopu | ✅ skupina | ne | obě stanice na jeho trase | ověřeno živě |
| **CFR** | `providers/cfr.py` | HTML formuláře bilete.cfrcalatori.ro | ✅⁵ | ✅ | konec v Rumunsku, jen vnitrostátně | ověřeno živě |
| **TCDD** | `providers/tcdd.py` | jízdní řád z IDOS (cenu chrání captcha) | ne | ne | z/do Turecka | ověřeno živě |
| **SŽ** | `providers/sz.py` | HTML e-shopu eshop.sz.si | ✅ skupina | ✅ | jen po Slovinsku | ověřeno živě |
| **HŽPP** | `providers/hzpp.py` | JSON API prodaja.hzpp.hr | ✅⁶ | ne | jen po Chorvatsku | ověřeno živě |
| **Vy** | `providers/vy.py` | JSON API vy.no (plánovač Entur) | ✅ skupina | ✅ | Norsko, Švédsko, Dánsko i mezi nimi | ověřeno živě |
| **DSB** | `providers/dsb.py` | JSON API e-shopu dsb.dk | ✅ skupina | ne | Dánsko/Švédsko a sousední země | ověřeno živě |
| **SJ** | `providers/sj.py` | JSON API sj.se | ✅ skupina | ✅ | Švédsko, Norsko, Dánsko a sousední země | ověřeno živě |
| **BDŽ** | `providers/bdz.py` | jízdní řád razpisanie.bdz.bg s ceníkem | ✅ skupina | ✅ | jen po Bulharsku | ověřeno živě |
| **CP** | `providers/cp.py` | JSON API api-gateway.cp.pt | ✅⁵ | ✅ | jen po Portugalsku | ověřeno živě |
| **Srbijavoz** | `providers/srbijavoz.py` | JSON API eKarta | ✅ skupina | ✅ | jen po Srbsku | ověřeno živě |
| **SBB** | `providers/sbb.py` | opendata.ch + ceny ze starého jízdního řádu sbb.ch | ✅ skupina (z ceny s Halbtaxem) | ✅ | konec ve Švýcarsku | ověřeno živě |
| **SNCF** | `providers/sncf.py` | JSON API prodejce Kombo | ✅⁷ skupina | ne | konec ve Francii | ověřeno živě |
| **WESTbahn** | `providers/westbahn.py` | JSON API westbahn.at | ✅ skupina | ne | Rakousko a Mnichov | ověřeno živě |
| **Lux Express** | `providers/lux_express.py` | GraphQL API luxexpress.eu | ✅ skupina | ne | z a do Pobaltí | ověřeno živě |
| **Irish Rail** | `providers/irish_rail.py` | HAFAS irishrail.ie | ✅ skupina | ✅ | po Irsku a do Belfastu | ověřeno živě |
| **Citylink** | `providers/citylink.py` | JSON API citylink.ie | ✅ skupina | ne | autobusy po Irsku | ověřeno živě |
| **Scottish Citylink** | `providers/citylink.py` | JSON API citylink.co.uk | ✅ skupina | ne | autobusy po Skotsku a do Anglie | ověřeno živě |
| Italo | – | – | – | – | – | nezapojeno: přihlášení chrání Akamai |

¹ E-shop ÖBB blokuje IP adresy serveroven, takže ceny ÖBB šlo při vývoji
otestovat jen proti nahraným odpovědím. Z domácího připojení by měly
fungovat.
² Cena spočítaná z tarifu integrovaného systému, ne od prodejce.
³ int.bahn.de chrání Akamai: z datacentra prošlo vyhledání stanic, dotaz na
spoje ne (ani v prohlížeči). Z domácího připojení by měl projít; zpracování
odpovědi je podle formátu db-vendo-client.
⁴ U mezinárodních spojů vrací Trenitalia jen orientační cenu nebo cenu za
italskou část trasy – ta se jako cena spoje nebere.
⁵ Dopravce vrací cenu za jednoho cestujícího; cena skupiny se dopočítává
podle jeho pravidel (děti, mládež).
⁶ Dětské jízdné online není – děti 6–11 let se počítají jako dospělí (horní
odhad, spoj nese poznámku).
⁷ Přímo SNCF i Trainline chrání captcha DataDome, proto přes oficiálního
prodejce Kombo. Cena je cena dopravce (u Komba navíc jeho poplatek).

Ve výchozím nastavení běží všichni dopravci bez prohlížeče: RegioJet,
FlixBus, ÖBB, Bileto, Arriva, PKP, MÁV, DB, NS, Trenitalia, OUIGO, SNCF, Renfe,
Eurostar, European Sleeper, CFR, SŽ, HŽPP, Vy, DSB, SJ, BDŽ, CP, Srbijavoz, SBB, TCDD, WESTbahn, Lux Express, Irish Rail, Citylink, Scottish Citylink, ČD, Leo Express a IDS. Zahraniční se ale ptají jen na cesty do své země, takže hledání po
Česku nezdržují. Bileto a Arriva se naopak ptají jen na cesty po Česku. ZSSK a OneTicket (prohlížeč) zapnete v panelu
*Dopravci* nebo přes `--providers`.

### Společné pro všechny

Každý dopravce je jeden soubor v `vyhledavac/providers/` s třídou
označenou `@PROVIDERS.register()`. Program ho najde sám. Každý dělá
totéž: dostane `SearchQuery` (odkud, kam, kdy, cestující) a vrátí seznam
`Journey` (úseky, časy, ceny). Liší se jen tím, **odkud** data bere:

- **API dopravci** (`HttpProvider`) volají stejná JSON rozhraní, která
  volá web dopravce. Jsou rychlé a antibot ochrana na ně skoro neplatí –
  posíláme stejné dotazy jako prohlížeč. Obranu (hlavičky jako skutečný
  prohlížeč, cookies, rozestupy mezi dotazy, opakování s čekáním) řeší
  společný `http.py`.
- **Prohlížečoví dopravci** (`BrowserProvider`) ovládají skutečný
  prohlížeč přes Playwright, protože dopravce žádné použitelné API nemá.
  Jsou pomalejší a náchylnější na změny webu. Společný `browser.py`
  maskuje automatizaci, blokuje reklamy a obrázky a pozná ochrannou
  stránku.

Když se modul dopravce vůbec nenačte (chybí knihovna apod.), v nabídce
chybí – GUI ale v panelu vpravo napíše proč. Takhle se našla chyba, kvůli
které na Windows chybělo ÖBB: časové pásmo „Europe/Vienna“ vyžaduje
balíček `tzdata`, který Windows nemá. Teď je v `requirements.txt`
a program má i vlastní záložní pásmo s letním časem.

**Pěší přesuny** dopravci označují různě – ÖBB jako „autobus W“, jinde
„Fußweg“, „přesun“, „gyalog“. Program je po každém dopravci převede na
úsek *pěšky* (`models.mark_walks`), takže se nepočítají jako přestup na
další spoj a ve výsledcích jsou vidět jako přesun.

**Zahraniční názvy:** zahraniční dopravci (i FlixBus a ČD) dostanou místní
jméno města (Lublaň → Ljubljana, Curych → Zürich), čeští dopravci a IDOS
české.

**Špatně vyložené místo:** spoj, který podle dopravce začíná nebo končí
v jiné zemi, než jste zadali (ÖBB umí z „Trhových Svinů“ udělat zastávku
v Bratislavě), se zahodí s poznámkou.

Chyba jednoho dopravce nikdy neshodí ostatní: engine každého spouští
zvlášť s časovým limitem a chybu ukáže u jeho řádku v GUI. Když dopravce
data dodá jen zčásti (např. jízdní řád bez cen), ukáže se žluté
upozornění místo chyby.

### Cestující a slevy

Z věku a zaškrtnutého ISIC se nejdřív určí **jedna společná kategorie**
(`Passenger.category` v `models.py`) a každý dopravce ji jen přeloží na
svůj kód. Dřív si to každý modul počítal po svém a výsledky se rozcházely.

| Kategorie | Kdo | ČD | RegioJet | FlixBus | OneTicket | ZSSK | ÖBB |
|---|---|---|---|---|---|---|---|
| dítě do 6 | 0–5 let | Dítě 0–5 | `ATTENDED_CHILD` | `children_0_5` | plné | do 15 | dospělý² |
| dítě | 6–14 let | Dítě 6–9 / 10–14 | `CHILD_UNDER_12` / `CZECH_STUDENT_PASS_15` | `children_6_17` | plné | do 15 | dospělý² |
| mládež | 15–17 let | Junior 15–17 | `CZECH_STUDENT_PASS_15` | `children_6_17` | Junior 15–18 | mladý 16–25 | dospělý |
| student | ISIC a věk do 26 | Junior 18–25 + Žákovský průkaz ČR | `CZECH_STUDENT_PASS_26` | `student` | Student 18–26 | mladý + karta ISIC | dospělý |
| dospělý | ostatní (i 18–25 bez ISIC) | Junior 18–25 / Dospělý 26–64 | `REGULAR` | `adult` | Plné jízdné | dospelý | dospělý |
| senior | 65+ | Dospělý 65+ | `ISIC` (sic!) | `senior` | Senior 65+ | senior 62+ | dospělý |

**Studentská sleva** platí se zaškrtnutým ISIC a jen do 26 let – tak to
mají všichni dopravci. ČD tlačítko „ISIC“ nemají; studenta zastupuje
tarif *Junior 18–25 let, Žákovský průkaz ČR* (ISIC s potvrzením o studiu
žákovský průkaz nahrazuje). Bez průkazu stojí Junior 18–25 stejně jako
dospělý – ověřeno na cd.cz. Když zaškrtnete ISIC s věkem 26+, GUI na to
upozorní.

Příklad (Praha → Brno, září 2026): ČD 305 Kč → 152 Kč, RegioJet 199 → 99 Kč,
FlixBus 238 → 123 Kč, OneTicket 537 → 268 Kč, ZSSK Bratislava → Košice
486 → 243 Kč.

Když se slevu u prohlížečového dopravce nepodaří nastavit, program to
napíše žlutě u dopravce – nikdy tiše neukáže cenu za dospělého.

² ÖBB počítá slevy (Vorteilscard, děti) až v košíku; e-shop vrací cenu
za jednoho dospělého. Pro skupinu ji program dopočítá: dospělí, senioři
i studenti platí u ÖBB bez karty plnou cenu, děti 6–14 let polovic, do 6 let
zdarma (odhad – přesně až v košíku). Stejně Koleo (PKP, děti do 4 let zdarma).
ZSSK umí cenu jen za prvního cestujícího – u skupiny různých lidí ji program
raději neukáže, než aby byla nízká. SBB počítá skupinu správně samo.

**Skupina a různé slevy:** každá jízdenka se počítá za všechny cestující
(senioři 65+, studenti s ISIC a děti mají v IDS i ve vlacích ČD/SJT 50 %).
Rozdělení cesty mezi jízdenky (kde končí IDS, kde začíná prodejce) se volí
pro celou skupinu dohromady – u slev ve stejném poměru vyjde pro všechny
stejně.

---

### Jednotliví dopravci

Postup u každého dopravce (RegioJet, FlixBus, ÖBB, ČD, ZSSK, OneTicket,
Bileto, Arriva, Leo Express, IDS, PKP, MÁV, DB, NS, Trenitalia, OUIGO, SNCF, Renfe,
Eurostar, European Sleeper, CFR, SŽ, HŽPP, Vy, DSB, SJ, BDŽ, CP, Srbijavoz, SBB), včetně
chyb, na které jsme narazili, je v **[docs/DOPRAVCI.md](docs/DOPRAVCI.md)**.

---

## Jak je to poskládané

```
vyhledavac/
├── models.py        datový model (datetime, Decimal – žádné "HH:MM" a inf)
├── http.py          odolný async HTTP klient (retry, detekce blokace, limity)
├── browser.py       stealth Playwright – jen pro dopravce bez API
├── cache.py         SQLite cache s TTL (nahradila CSV soubory)
├── money.py         kurzy ČNB
├── normalize.py     porovnávání názvů stanic (diakritika, aliasy)
├── stations.py      databáze zastávek: našeptávač, kraj, IDS, tarifní zóna
├── data/            stations.json.gz – sestavuje tools/build_stations.py,
│                    cities.json.gz (evropská města) – tools/build_cities.py
├── registry.py      registr pluginů
├── engine.py        orchestrace, izolace chyb, průběžné výsledky
├── providers/       dopravci      (22 – viz docs/DOPRAVCI.md)
├── filters/         filtry        (11 vestavěných)
└── hacks/           travel hacky  (split_ticket, hidden_city)
```

### Jak se bráníme blokaci

1. **Nejlepší obrana je nescrapovat.** Weby dopravců samy volají JSON API –
   voláme ho taky. Na API se antibot ochrana typicky nevztahuje.
2. **Konzistentní otisk.** Hlavičky se posílají jako celá sada
   (`User-Agent` + `sec-ch-ua` + `Sec-Fetch-*`), ne jen `User-Agent`.
   Nesourodá kombinace je snadno odhalitelná.
3. **Slušné tempo.** Rozestupy mezi požadavky na stejný host a strop souběhu.
4. **Rozpoznání blokace.** Cloudflare/captcha stránka se pozná, i když přijde
   s HTTP 200; dotaz se neopakuje a dopravce dostane pauzu.
5. **Backoff s jitterem** a respektování `Retry-After`.
6. Kde prohlížeč zbyl, maskuje `navigator.webdriver`, pluginy, WebGL i
   viditelnost karty a neblokuje se na uspávání záložek na pozadí.

---

## Webové rozhraní

```bash
python -m vyhledavac.web          # otevře http://127.0.0.1:8765/ v prohlížeči
```

Na Windows stačí dvakrát kliknout na `Vyhledavac.bat` – viz [Instalace](#nejjednodušší-dvojklik-na-vyhledavacbat-windows).

Malý server ze standardní knihovny (`vyhledavac/web/`), poslouchá jen na
`127.0.0.1`. Stránka je čisté HTML/CSS/JS bez knihoven; ikony i písmo Sofia
Sans jsou přibalené, takže se sama nic odjinud nenačítá. Průběh hledání
posílá server přes Server-Sent Events (nejvýš třikrát za sekundu).

- **Našeptávač** u polí Odkud/Kam: všechny vlakové stanice a autobusové
  zastávky v ČR (~43 tisíc míst) plus hlavní zahraniční cíle, seřazené
  podle důležitosti (obyvatelé obce + počet spojů) – „Pra“ nabídne Prahu,
  ne zastávku Pražák. Hledá bez diakritiky, v libovolném pořadí slov
  („hl brno“) i podle plných názvů místo zkratek CIS („Královo Pole“ →
  *Brno-Kr. Pole*). U každého místa ukáže kraj, integrovaný systém (PID,
  IDS JMK, IDESKA, IDOL, ODIS…) a tarifní zónu. Ovládá se i šipkami a Enterem.
- **Výsledky na časové ose:** všechny spoje leží na jedné ose podle
  skutečného odjezdu a příjezdu, úseky mají barvu podle dopravy (vlak
  zelená, autobus žlutá, MHD modrá). Je hned vidět, co jede kdy, jak dlouho
  a kde se čeká. Když jeden spoj jede výrazně déle než ostatní, osa ho na
  konci uřízne a označí šipkou.
- **Filtry** vedle výsledků fungují hned, bez nového hledání: druh dopravy,
  počet přestupů, nejkratší čas na přestup, spoje bez ceny, dražší
  a zároveň pomalejší spoje, horší spoje ze stejného odjezdu a dopravci
  s nejnižší cenou každého z nich.
- **Jen jízdní řád** hledá rychle a bez cen. Šipkami u data se hledá o den
  dřív nebo později, *Ceny v okolních dnech* porovnají sedm dní.
- **Jak ušetřit** (tlačítko *Úspory*): které levnější kombinace zkoušet
  a jestli brát v Německu a Rakousku jen regionální vlaky. Nalezené
  kombinace se ukazují průběžně, ne až na konci.
- **Kdo jede** (tlačítko pod hledáním): libovolná skupina až 9 cestujících –
  každý má svůj věk, In Kartu 25 nebo 50, ISIC, Deutschlandticket a slovenskou
  bezplatnou přepravu (100% zľava). Každý dopravce podle toho zvolí tarif –
  RegioJet Student 18–25, ČD Junior / Dítě / Dospělý 65+ (ČD dostanou
  celou skupinu najednou), FlixBus/OneTicket student, ZSSK kategorii,
  kartu ISIC i bezplatnou jízdenku. Cena je za celou skupinu; jízdenky IDS
  se počítají pro každého zvlášť a sečtou (dítě do 6 let zdarma, děti
  a senioři v Praze v PID zdarma…). ZSSK a ÖBB umějí cenu jen pro jednoho
  cestujícího – stránka na to upozorní. Nastavení si stránka pamatuje.
- **Předplatné jízdenky IDS** (v panelu *Kdo jede*): komu, jaký
  systém a které zóny má předplacené (časový kupón; `*` = celá síť),
  třeba „PID · P, 0, B“ nebo „IDS JMK · 100, 101“. Jízdenky IDS pak uvnitř
  předplatného nic nestojí a mimo něj se kupuje jen doplatek za zóny za
  hranicí předplatného (i ty, kterými vlak jen projede): Praha → Beroun
  s kupónem na Prahu = jízdenka na pásma 1–4 za 48 Kč místo 84 Kč. Kódy zón
  ukazuje našeptávač u zastávek.
- **Dopravci:** panel se seznamem podle oblastí (*Česko*, *Střední*,
  *Východní*, *Západní* a *Severní Evropa*) a s tím, jak kdo odpověděl:
  počet spojů a čas, nejezdí tam, chyba, blokováno, z paměti. Během hledání
  je nad výsledky vidět, kolik dopravců odpovědělo a na koho se čeká.
- **Našeptávač** zná všechny zastávky v Česku a všechna evropská města nad
  1 000 obyvatel – česky (Mnichov, Lublaň, Kodaň), ale najde je i místním
  nebo anglickým jménem („munchen“, „copenhagen“). Zahraničním dopravcům
  program posílá místní jméno (Lublaň → Ljubljana), českým to české.
- **Výsledky** přibývají průběžně, ceny pomalých dopravců (ZSSK) se
  doplňují do už zobrazených karet. Řazení (nejrychlejší, nejméně přestupů,
  nejlevnější, nejdřívější) a filtry podle dopravců se přepnou okamžitě,
  bez nového hledání.
- **Podrobnosti spoje** (klik na řádek): itinerář se zastávkami cestou,
  nástupiště, kraj, IDS a zóna, přestupy (kratší než 3 min označené jako
  riziko), tarify a třídy, jednotlivé jízdenky ke koupi, kopírování
  a uložení do kalendáře (.ics).
- **Potíže** jsou na jednom řádku pod průběhem; po rozkliknutí je vidět proč
  a jde říct *Příště se neptat*.
- **Nastavení:** vzhled podle systému / světlý / tmavý, diagnostika
  (verze, zapnuté zdroje, průběh posledního hledání) a připojení jako MCP
  server.
- **Diagnostický soubor:** po každém hledání (i během něj) je v *Nastavení*
  tlačítko *Stáhnout diagnostiku* – stáhne textový soubor
  `diagnostika_Odkud-Kam_datum_čas.txt` se vším o hledání: dotaz a verze
  programu, stav a chyby každého dopravce, výsledné spoje se všemi úseky,
  cenami, jízdenkami a poznámkami, co který dopravce vrátil před sloučením,
  úvahy hacků (lomy jízdenek, dotazy, výsledky), nastavení filtrů na
  stránce a konec záznamu serveru. Ten stačí poslat místo snímků obrazovky
  (server: `GET /api/search/<id>/diagnostics.txt`).
- Ceny v korunách nebo eurech, funguje i na mobilu a jen z klávesnice
  (Ctrl+Enter spustí hledání).

Server se sám ukončí, když se stránka 2 minuty neozve (`--idle 0` vypne).
Druhé spuštění otevře už běžící instanci – pokud ta ale běží se starším
kódem (třeba z doby před `git pull`), spouštěč ji ukončí a pustí novou;
otevřená stránka se pak sama obnoví.

### Proč hledání trvá a co ho zkracuje

Přímé dotazy na dopravce trvají 5–30 s (nejpomalejší bývá ÖBB a DB). Většinu
času zabere dopočet cen spojů z IDOS a plánovače (hack `idos_complete`):
každý spoj se zkouší celý i rozdělený v přestupech a na hranicích a každý
dotaz na dopravce trvá 3–20 s. Proto:

* **všechny hacky běží souběžně** (dílčí dotazy sdílí – tentýž dotaz se
  položí jen jednou) se společným rozpočtem: celé hledání má skončit do
  ~3 minut (`SEARCH_BUDGET` v `engine.py`), hacky mají po dopravcích vždy
  aspoň 45 s; po vypršení dostávají už jen odpovědi, které přišly, a hack,
  který ani pak do 25 s nedoběhne, se ukončí (`⚠ hack … nestihl doběhnout`);
* na jeden spoj z IDOS/plánovače nejvýš **100 s nových dotazů** a 40 dotazů,
  přes frontu (ČD, ZSSK) nejvýš 6;
* nejdřív rychlý pokus **po dopravcích** (ZSSK | RegioJet | European Sleeper
  | NS – každý svůj kus), teprve pak lomy od nejdelšího začátku;
* prohlížeč (ČD, ZSSK) se ptá, jen když tentýž vlak nikdo jiný neprodá –
  dřív se čekalo i 90 s ve frontě kvůli úseku, který ÖBB už ocenilo;
  ZSSK jen po Slovensku a do sousedních zemí (Trnava → Rotterdam jeho
  e-shop neprodá, zjištění trvalo přes minutu);
* začátky několika lomů se ptají **najednou**, ne po jednom;
* engine pouští až 16 dotazů souběžně (na jeden web nejvýš 4; na Vy a DB
  jen po jednom – jejich ochrany AWS WAF a Akamai reagují na dávky dotazů
  blokací a Vy se ptáme jen na cesty z/do Norska);
* zablokovaná DB (403 i v prohlížeči) se 30 minut neptá – dřív každé hledání
  čekalo ~25 s;
* když na prohlížeč (ČD) čeká už 5 dotazů nebo by dotaz nestihl časový
  limit, kus se ocení u rychlých prodejců (PKP, RegioJet, IDOS…) – dřív deset
  spojů čekalo ve frontě (Ostrava → Krakov 102 s) a na PKP pak nezbyl čas;
* cesty nad 900 km (Třeboň → Londýn, Oslo) mají místo ~3 minut ~4,5 minuty
  (`SEARCH_BUDGET_LONG`) – skládají se z mnoha jízdenek;
* prohlížeč, jehož stránka se nenačetla (shop ÖBB, DB), se hned zavře a pro
  další dotazy už nový nevzniká – dřív jedno hledání nechalo běžet desítky
  Chromií a zabralo přes 10 GB paměti;
* `--trace` i diagnostický soubor ukazují čas dopravců i každého hacku
  (`⏱ hack idos_complete: 127 s`).

Trnava → Rotterdam: 8,3 min → 2,2–2,6 min.

### Šetrnost k dopravcům

* **Paměť výsledků** (`memory.py`): tentýž dotaz se hodinu znovu neposílá
  a dva stejné dotazy naráz jdou ven jednou. Leží na disku
  (`~/.cache/vyhledavac/odpovedi.sqlite`), takže přežije vypnutí programu
  a sdílí ji web, MCP server, příkazová řádka i okenní aplikace. Chyby
  a prázdné odpovědi se nepamatují. Aktuální cenu zjistí ve webu odkaz
  *Zjistit ceny znovu*, v MCP parametr `refresh`.
* **Společný limit na dopravce** pro celý program – kalendář a hledání
  dohromady nepřekročí rozestup dotazů ani počet souběžných spojení.
* **Odmítnutý dotaz se neopakuje.** Po druhém odmítnutí v řadě má dopravce
  minutu klid, s každým dalším dvakrát déle (nejvýš 15 minut).
* **Zrušené hledání** přestane posílat dotazy hned.
* Dílčí dotazy hacků zjišťují cenu jen u tří nejbližších spojů a prodejce,
  který třikrát vrátil spoje bez ceny, se na další úseky neptají.
* Spoj, který už někdo prodává s cenou, se znovu po kusech neoceňuje.
* Captcha ani jiné ochrany webů se neobcházejí – program jen ohlásí, že
  dopravce dotaz odmítl.

### Zpáteční cesta (tentýž den / do 24 hodin)

Ve formuláři „Zpáteční“ (v příkazové řádce `--zpet day|24h`). Ke každému spoji
se spočítá cena **tam i zpět** stejnou trasou – každá jízdenka spoje dvakrát,
nebo místo ní celodenní / 24hodinová jízdenka IDS na tutéž část, když vyjde
levněji, případně jedna taková jízdenka na celou cestu. Řazení „nejlevnější“
pak bere cenu tam i zpět. Celodenní jízdenky:

* IDESKA – Jihočeská 24 (195 Kč, celá síť; varianty s Bavorskem/Rakouskem jen
  na cesty tam), 24 h ve městech;
* PID (od 1. 1. 2026, elektronicky) – Praha 24 h 140 Kč, 4 vnější pásma 96 Kč,
  Krajská 168 Kč, Celosíťová 288 Kč (zlevněné polovic);
* VDV – 24hodinová celosíťová.

Třeboň → Strakonice: vlak ČD 262 Kč jedním směrem, tam i zpět s Jihočeskou 24
za 195 Kč. Návrat se počítá stejnou trasou a za stejnou cenu jako cesta tam.

### Kolik spojů má cenu

Přes Německo prodává většinu vlaků jen DB a ta z některých IP adres (i domácích)
odmítá dotazy (Akamai „OPS_BLOCKED“) – to program neobchází. Ceny se proto
skládají z jiných prodejců:

* tentýž vlakový spoj od několika zdrojů (ÖBB, NS, IDOS, Transitous, plánovač)
  se ukáže jen jednou – přednostně ten s cenou (filtr `same_trip`);
* hack `idos_complete` oceňuje až 10 různých tras (každou trasu jen jednou)
  i ze spojů ÖBB/NS/ČD a z Transitous, které cenu nemají: ÖBB do Ústí, European
  Sleeper do Amersfoortu, NS do Rotterdamu;
* spoje nad tento limit (až dalších 25) se ocení **z už známých odpovědí** –
  bez nových dotazů, takže hledání neprodlouží (FlixBus Olomouc → Katovice
  a IC Katovice → Varšava už program zná z dřívějších kusů);
* kus z Česka do ciziny (nebo opačně) ocení i **e-shop IDOS (ČD)** bez
  prohlížeče: Plzeň → Schwandorf 296 Kč, Plzeň → München 463 Kč – i když DB
  nejde a fronta prohlížeče ČD je plná;
* když IDOS prodá jen část cesty (Plzeň → Regensburg) a další kus začíná až
  dál (München), mezera se dokoupí – cena tak není podhodnocená;
* MHD na koncích cesty se ořízne, jakmile vlak dojel do hledaného města
  (vaporetto v Benátkách, tramvaj v Plzni, RER z letiště CDG, S-tog v Kodani),
  a tentýž dálkový autobus z plánovače a od dopravce se ukáže jen jednou;
* `obb_partial` doplní částečné jízdenky ÖBB (do Utrechtu, Berlína…), začátek
  či konec v Česku i přes e-shop IDOS;
* tentýž vlak, který plánovač poskládal z dat dvou dopravců (Eurostar 9113
  Brusel → Lille → Londýn, Öresundståg po stanicích, TGV 9578 Karlsruhe →
  Štrasburk → Paříž), se před oceněním spojí do jednoho úseku – po kouscích
  ho nikdo neprodává;
* krátká jízda MHD mezi dálkovými spoji (S-tog z autobusového terminálu
  Dybbølsbro na hlavní nádraží v Kodani, metro v Praze) je jízdenka na místě,
  ne dotaz na prodejce;
* velká nádraží bez jména města (St Pancras, Gare de Lyon, Bercy, Termini…)
  se prodejcům posílají jako město – dřív Eurostar dostal „St-Pancras-
  International“ a „Gare“ a nenašel nic;
* přímý vlak, který zdroj vrátil bez ceny (EC Brno → Budapešť od ÖBB), ocení
  jiný prodejce (MÁV, ČD) – nejvýš 4 takové na hledání; vlaky ČD z dat
  Transitous („Ceske Drahy“) a EC ZSSK po Česku nabídne i ČD;
* spoj, u kterého je známá cena jen části jízdenek, ukazuje „od X Kč + ?“;
* **německé regionální vlaky** (RE, RB, S-Bahn), které prodává jen DB, se ocení
  odhadem podle pevného ceníku (`de_regional.py`): Deutschlandtarif – oficiální
  Preisliste (Teil J, stav 14. 12. 2025), cena pro každý km 1–2000 km, 2. třída
  (`data/de_nahverkehr.json.gz`); vzdálenost ze zastávek vzdušnou čarou + 10 %.
  V NRW se bere i levnější NRW-Tarif 2026 (eezy.nrw 1,88 € + ~0,28 €/km vzdušnou
  čarou, EinzelTicket NRW 25,80 €). Děti 6–14 polovic, do 6 let zdarma. Úsek
  je v rozpisu „DB regionální (odhad)“ s odkazem na bahn.de a cena kombinace
  „součet dílčích jízdenek (část odhadem)“. Dálkové vlaky (ICE, IC, EC) se
  neodhadují – ceny mají podle poptávky; prodává je i ÖBB.

Vídeň → Rotterdam: s cenou 38 % → 66 % spojů, Trnava → Rotterdam 17 % → 56 %
(Duisburg → Venlo regionálními vlaky ≈ 22,90 €, dál NS).
Amsterdam → Bratislava vlakem: 7,8 min → 3,7 min.

Test 12 tras z Česka (odjezd 27. 10. 2026 od 8:00, dospělý 26 let, všichni
dopravci a výchozí hacky, přes webové rozhraní) – podíl spojů s celkovou cenou
a doba hledání, před úpravami v říjnu 2026 a po nich:

| Trasa | Předtím | Teď |
|---|---|---|
| Praha → Berlín | 82 %, 137 s | 97 %, 91 s |
| Brno → Vídeň | 86 %, 153 s | 94 %, 104 s |
| Praha → Mnichov | 70 %, 175 s (a chybná „cena“ 76 Kč za Mnichovice) | 88 %, 67 s |
| Praha → Budapešť | 81 %, 159 s | 92 %, 129 s |
| Ostrava → Krakov | 59 %, 153 s | 84 %, 83 s |
| Praha → Amsterdam | 74 %, 162 s | 76 %, 138 s |
| Brno → Benátky | 72 %, 163 s | 96 %, 163 s |
| Praha → Paříž | 69 %, 164 s | 76 %, 144 s |
| Plzeň → Curych | 22 %, 163 s (a podhodnocená cena bez Regensburg → München) | 50 %, 164 s |
| Olomouc → Varšava | 44 %, 163 s | 61 %, 153 s |
| České Budějovice → Linec | 82 %, 134 s | 92 %, 157 s |
| Praha → Kodaň | 50 %, 164 s | 81 %, 163 s |

Co zůstává bez ceny: vlaky, které online prodává jen DB (ICE 224 Mnichov →
Amsterdam – ÖBB ho vrací bez ceny), osobní vlaky Kolejí Śląskich Bohumín →
Katovice (přes hranici je neprodá Koleo ani e-shop IDOS) a dlouhé kombinace
FlixBus + DB + SNCF, na které v limitu 3 minut nezbude čas.

Test 30 tras s různými cestujícími (listopad 2026, odjezd 10.–12. 12. 2026,
všichni dopravci a výchozí hacky). Testováno ze serveru v datacentru, kde
**DB a e-shop ÖBB ceny nevracejí** (blokují IP adresy datacenter) – úseky
přes Německo a Rakousko proto zůstávaly bez ceny častěji než z domácího
připojení. Podíl zobrazených spojů s celkovou cenou:

| Trasa | Cestující | S cenou | Nejlevnější |
|---|---|---|---|
| Třeboň → Londýn | 28 let | 41 % (dřív 33 %) | 2 675 Kč |
| Třeboň → Oslo | 28 let | 75 % | 2 635 Kč |
| Třeboň → Hamar | 28 let | 1 z 8 (dřív žádný) | 4 063 Kč |
| Praha → Brno | 30 let | 89 % | 168 Kč |
| Brno → Ostrava | 19 let, ISIC | 86 % | 89 Kč |
| Praha → Berlín | 16 let | 80 % (17 let před opravou FlixBusu 23 %) | 449 Kč |
| České Budějovice → Linec | 66 let | 100 % | 161 Kč |
| Liberec → Drážďany | 30 let | 89 % | 168 Kč |
| Brno → Budapešť | 24 let | 88 % | 498 Kč |
| Praha → Stockholm | 30 let | 77 % | 1 878 Kč |
| Ostrava → Varšava | 30 let | 73 % | 249 Kč |
| Praha → Lublaň | 30 let | 64 % | 997 Kč |
| Praha → Norimberk | 72 let | 70 % | 459 Kč |
| Praha → Hamburk | 30 let, BahnCard 25 | 62 % | 658 Kč |
| Ostrava → Krakov | 67 let | 60 % | 243 Kč |
| Praha → Barcelona | 30 let | 59 % | 1 837 Kč |
| Praha → Kodaň | 30 let | 58 % | 1 218 Kč |
| Praha → Paříž | 30 let | 57 % | 1 487 Kč |
| Praha → Bratislava | 8 let (samo) | 56 % | 295 Kč |
| Brno → Řím | 45 let | 55 % | 1 856 Kč |
| Třeboň → Vídeň | 28 let | 53 % | 242 Kč |
| Plzeň → Mnichov | 30 let | 53 % | 362 Kč |
| Olomouc → Bratislava | 70 let | 50 % | 91 Kč |
| Pardubice → Katovice | 30 let | 44 % | 467 Kč |
| Praha → Curych | 30 let | 43 % | 757 Kč |
| Praha → Amsterdam | 22 let | 39 % | 1 178 Kč |
| Brno → Záhřeb | 25 let | 33 % | 856 Kč |
| České Budějovice → Salcburk | 35 let, Vorteilscard | 32 % | 388 Kč |
| Olomouc → Žilina | 16 let | 29 % (web ČD v testu nestihl odpovědět) | 82 Kč |

Bez ceny zůstávají hlavně úseky, které online prodává jen DB nebo ÖBB
(z domova obvykle jdou), noční vlaky soukromých dopravců (Snälltåget, BTE),
FlixBus pro děti do 15 let bez doprovodu (FlixBus je samotné neveze)
a trasy plánovače, které neodpovídají skutečnému jízdnímu řádu (výluka
Ängelholm – Laholm: SJ jede s náhradním autobusem o hodinu déle).

### Nejlevnější skladba jízdenek (`ticketplan.py`)

Hacky skládají cenu spoje po kusech a o každém kusu rozhodují zvlášť. Celek
pak nemusel být nejlevnější: Třeboň → Mariánské Lázně (skupina dvou seniorů,
dvou dospělých a studenta) vyšla IDESKA do Strakonic 345 Kč + IDPK do Plzně
294 Kč + SJT z Plzně 602 Kč = 1241 Kč. Když se v Plzni přesedne na spěšný vlak
místo IC, platí v něm IDPK – a síťová jízdenka IDPK ze Strakonic (240 minut)
pokryje celý zbytek cesty: **639 Kč**.

Nakonec se proto každé spojení rozloží na uzly (zastávky; přestup je jeden
uzel) a dynamickým programováním se vybere **nejlevnější pokrytí celé cesty**
ze všech kandidátů:

* jízdenky, které hack už našel (prodejci, e-shop IDOS, tarif IDS),
* jízdenky IDS podle tarifu na **libovolný souvislý kus**, kde systém platí –
  po jízdách: vlak ČD či SJT kategorie, ve které IDS platí (osobní, spěšný,
  rychlík; IC/Ex jen IDESKA; EC Jižní expres jen v jižních Čechách),
  autobus linky systému, MHD; jízda se musí vejít do platnosti jízdenky
  a lom smí být jen v zastávce, kde vůz staví,
* **odpovědi prodejců, které už přišly**, přesně na kus mezi dvěma uzly
  (tentýž odjezd i příjezd a **tytéž vlaky**) – i jízdenky e-shopu IDOS (ČD)
  na část jiné trasy (Praha → Offenburg nočním vlakem 1394 Kč místo 7212 Kč
  u ÖBB) a částečné jízdenky ÖBB (jen München → Zürich),
* **jízdenka do jiného nádraží cílového města**, kam tentýž vlak jede dál –
  vystoupit se smí dřív: ÖBB do Venezia S. Lucia platí i pro spoj, který
  končí v Mestre (v rozpisu „jízdenka až do …, vystoupíte dřív“).

Žádné nové dotazy na dopravce – jen ceny online tarifů IDS (VDV, IREDO, IDOL,
DÚK, IDZK), které ještě nejsou v paměti. Jízdenka e-shopu na víc oddělených
úseků (cena jen u prvního) se nikdy nerozdělí.

Samotné časy nestačí: Arriva Třeboň → Plzeň přes Veselí a Budějovice
(18:04–21:55, 1458 Kč) dojede do Plzně ve stejnou minutu jako spoj přes Prahu
(R 324 + IC 554), jenže tam by jízdenka neplatila. Odpověď prodejce se proto
přiřadí na úseky jen tehdy, když sedí i čísla vlaků – všechna v označení
(„50 (ICE 1558)“, „RJ 1005/1028“, „000358“ = 358); úsek trasy bez čísla
(ÖBB píše „EX RE25“, e-shop IDOS tentýž vlak „Ex 358“) nebo náhradní autobus
ve stejnou dobu nevadí. Jinak se nabídne jako jiný spoj s vlastní trasou od
prodejce. Bez čísel u prodejce (autobusy) rozhodují časy.

Kde se to projeví:

* **varianty se zbytkem cesty** (`idos_complete`): každý navazující spoj se
  ocení nejlevnější skladbou – spěšný vlak s IDS vyhraje nad dražším IC,
* **spoje s přestupy od ČD, OneTicketu a Arrivy** (`ids_ticket`): řetěz
  systémů IDS po jízdách (IDESKA do Strakonic, IDPK do Plzně) a zbytek
  u prodejce (SJT na IC z Plzně) – dřív jen jeden systém a zbytek u ČD,
* **kus, který žádný e-shop neprodá** (regionální autobus z plánovače),
  doplní tarif IDS – spoj má celou cenu místo „cenu zná jen část jízdenek“,
* **spoje, které cenu od dopravce už mají** (na konci `idos_complete`):
  tytéž vlaky po částech z odpovědí, které během hledání přišly – ČD Praha →
  Amsterdam 7111 Kč → ČD do Norimberka + ÖBB dál 4834 Kč, ČD Ostrava →
  Mnichov 4285 Kč → ÖBB po částech 1072 Kč; ČD do Roma Tiburtina 1816 Kč →
  ÖBB týmiž vlaky až do Roma Termini 1628 Kč. Nabídne se jako další výsledek
  („🧩 Tytéž vlaky jako u ČD (7111 Kč) levněji po částech“), jen když ušetří
  aspoň 3 %, a bez odkazu na celou dražší jízdenku – kupuje se po částech.

Dělení „po dopravcích“ (když celý kus nikdo neprodá) nejdřív zkusí jednou
jízdenkou **průběžný vlak**, který za hranicí jede pod jiným dopravcem se
stejným číslem (EC 352 ČD do Plzně, náhradní autobus, alex 352 do Mnichova;
i když celou českou část jede náhradní autobus „Bus 060352“): ČD Praha →
München 463 Kč místo ČD do Schwandorfu 396 Kč + ÖBB 1216 Kč – Praha → Řím
s FlixBusem z Mnichova tak vyjde 1841 Kč místo 2990 Kč. Rozdělení po
dopravcích se pak porovná z odpovědí, které už přišly (bez nových dotazů).

Lomená jízdenka (`split_ticket`) na dlouhé cestě zkouší z každého města jen
jednu stanici (Děčín hl. n. místo tří děčínských zastávek), stanice na hranici
i **velká města na trase** (Drážďany, Frankfurt, Kolín) a nabídne kombinaci
i tehdy, když je levnější jen autobus v jiný čas – stačí, že ji žádný nalezený
spoj nepřekoná zároveň cenou i časem. Do ciziny se e-shopu IDOS (ČD) ptá
souběžně s ostatními prodejci i tehdy, když tentýž vlak prodá ÖBB.

Test přes webové rozhraní (všichni dopravci a výchozí hacky; skupina dva
senioři 76 a 78 let, dva dospělí a student 20 let s ISIC odjezd 27. 10. 2026
od 8:00, ostatní trasy dospělý 30 let odjezd 3. 11. 2026 od 8:00) – před
úpravami (ráno 26. 10.) a po nich:

| Trasa | Spojů s cenou | Tytéž spoje levněji (příklady) |
|---|---|---|
| Třeboň → Mariánské Lázně, skupina | 20/24 → 34/37 | nejlevnější 1241 → **639 Kč**; spoje s přestupy od ČD a Arrivy 2002–2172 → 1241 Kč |
| Praha → Paříž | 14/28 → 18/30 | noční vlak v 18:31: 9195 → **3377 Kč**, 10379 → 4561 Kč |
| Praha → Amsterdam | 30/40 → 32/43 | 9:35: 7111 → **4834 Kč** |
| Plzeň → Curych | 8/25 → 14/29 | 9:10: 4241 → **2508 Kč**; 9:07: 4741 → 3958 Kč; 11:07: 4465 → 3542 Kč |
| Ostrava → Mnichov | 36/47 → 47/57 | 13:51: 4285 → **1072 Kč**; 10:05: 2892 → 1173 Kč; 12:51: 4285 → 3243 Kč |
| Olomouc → Varšava | 27/44 → 34/51 | 10:44: 710 → 649 Kč |
| Brno → Benátky | 16/20 → 27/31 | 10:18: 1311 → 1221 Kč; 15:18: 1814 → 1794 Kč |

Co zůstává: „nejlevnější“ znamená nejlevnější z nabídek, které se během
hledání podařilo získat – co žádný prodejce online nenabídne (osobní vlaky
Kolejí Śląskich přes hranici, večerní Eurostar), to program nevymyslí, a DB
z některých IP adres odmítá dotazy (program to neobchází). Ceny se mezi běhy
mění (FlixBus, noční vlaky ÖBB, kurz eura) a Koleo občas nevrátí vlak, který
jindy prodá – pak zbude dražší ÖBB (Katovice → Varšava 1435 Kč místo
245–376 Kč). Různé jízdenky pro různé cestující téže skupiny (senioři jinak
než dospělí) program nezkouší – na trase Třeboň → Mariánské Lázně by to nic
neušetřilo, slevy seniorů a studentů jsou v IDS i SJT poměrné (50 %).

### MHD po městě

Cesta po jednom městě („Praha, Anděl“ → „Praha, Letňany“, „Wien
Stephansplatz“ → „Wien Schönbrunn“) se pozná automaticky (`city.py`): obě
místa leží ve stejném městě a aspoň jedno je konkrétní zastávka. Pak se
engine ptá jen zdrojů MHD (dálkoví dopravci by vrátili nesmysly typu
„Praha → Praha za 22 h“) a hacky se nespouští:

* **česká města** – IDOS (zastávka přesně podle našeptávače, i nejednoznačná
  „Anděl“), cena podle tarifu IDS: Praha PID 36 Kč (30 min) / 46 Kč (90 min),
  Brno IDS JMK, České Budějovice IDESKA, Olomouc MHD 25 Kč …; Ostrava zatím
  bez ceny (ceník MHD ODIS neznáme);
* **zahraniční města** – zdroj `MHD` (Transitous): Vídeň 3,20 €, Bratislava
  1,20 € / 1,80 € (30 / 60 min), Budapešť 500 Ft na jednu linku, s přestupem
  600 / 850 Ft (30 / 90 min). Jiná města najde bez ceny.

```bash
python -m vyhledavac "Praha, Anděl" "Praha, Letňany"          # metro, 36 Kč, ~6 s
python -m vyhledavac "Wien Stephansplatz" "Wien Schönbrunn"     # U1 + U4, 3,20 €
```

### Databáze zastávek

`vyhledavac/data/stations.json.gz` (~0,6 MB) je součástí repozitáře, za
běhu se nic nestahuje. Obnovit ji (třeba s novým jízdním řádem v prosinci)
jde jedním příkazem – stáhne ~150 MB zdrojů do `.cache/stations/`:

```bash
python tools/build_stations.py            # --refresh = stáhnout zdroje znovu
```

| Údaj | Zdroj |
|---|---|
| evropská sídla nad 1 000 obyvatel, česká a místní jména (`data/cities.json.gz`, `python tools/build_cities.py`) | [GeoNames](https://www.geonames.org/) (CC BY 4.0) |
| spolkové země německých sídel (`data/de_laender.json.gz`, `python tools/build_laender.py`) | [GeoNames](https://www.geonames.org/) (CC BY 4.0) |
| autobusové zastávky, okres, počet spojů | CIS JŘ – JDF, [portal.cisjr.cz](https://portal.cisjr.cz/pub/jdf/) |
| vlakové stanice a zastávky, počet vlaků | CIS JŘ – CZPTT, [portal.cisjr.cz](https://portal.cisjr.cz/pub/draha/celostatni/szdc/) |
| kraj stanic, plné názvy a počty obyvatel obcí | © přispěvatelé [OpenStreetMap](https://www.openstreetmap.org/copyright) (ODbL), Overpass API |
| pásma PID | [data.pid.cz](https://pid.cz/o-systemu/opendata/) (CC BY 4.0) |
| zóny IDS JMK | GTFS [KORDIS JMK](https://kordis-jmk.cz/gtfs/gtfs.zip) |
| zóny IDESKA (IDS JK) | oficiální [mapa zón](https://kalkulacka.ideska.info/view.html?view) – mnohoúhelníky; zastávka podle polohy v OSM, jinak středu obce |
| tarif IDESKA, zastávky přesahů | [kalkulačka IDESKA](https://kalkulacka.ideska.info/) (`jikord.json`) → `data/ids_ideska.json.gz` |
| železniční síť (kudy vlaky jezdí) | CIS JŘ – CZPTT → `data/rail.json.gz` |

Kraj → systém: Praha a Středočeský PID, Jihočeský IDESKA (IDS JK), Plzeňský IDPK,
Karlovarský IDS KK, Ústecký DÚK, Liberecký IDOL, Královéhradecký
a Pardubický IREDO, Vysočina VDV, Jihomoravský IDS JMK, Olomoucký IDSOK,
Zlínský IDZK, Moravskoslezský ODIS. Zóny volně zveřejňují PID, IDS JMK
a IDESKA; u ostatních systémů se ukáže kraj a systém bez zóny.

## Okenní rozhraní (tkinter)

```bash
python -m vyhledavac.gui
```

Původní rozhraní zůstává. Stejně jako webové je postavené na jednom pravidle: **výpadek jednoho dopravce nesmí
vypadat jako výpadek aplikace.**

- **Výsledky přibývají průběžně**, jak dorazí jednotlivé zdroje – nečeká se
  na nejpomalejšího. FlixBus dodá za 2 s, ÖBB za 3 s, prohlížečový dopravce
  klidně za minutu, a tabulka se plní postupně.
- **Každý zdroj má vlastní kontrolku**: čeká / hledám / hotovo (+ počet
  spojů a čas) / nic nenašel / chyba / blokováno. Je tak vidět, čí data
  v tabulce jsou a čí chybí.
- **Chyby jdou do postranního panelu**, ne do modálního okna. Nic
  nevyskakuje a nic nebrání práci s tím, co už se našlo. U každé chyby je
  věta, se kterou se dá něco dělat („Dopravce vyhodnotil dotaz jako robota“,
  „Chybí prohlížeč – nainstalujte…“), a tlačítko **vypnout** pro ten zdroj.
- **Když selžou všichni**, okno zůstane ovladatelné a vysvětlí proč.
- Zrušení hledání nechá na obrazovce to, co už dorazilo; výsledky
  zrušeného hledání se do tabulky nikdy nedostanou.
- Spoje bez ceny jsou zašedlé, lomené jízdenky žluté, dvojklik otevře trasu
  se všemi zastávkami a rozpisem dílčích jízdenek.

Odolnost je otestovaná – `tests/test_gui.py` ověřuje mimo jiné, že padlý
dopravce nesebere výsledky ostatním a že okno po selhání všech zdrojů
zůstane použitelné. Testy se přeskočí tam, kde není tkinter nebo displej;
pod Xvfb se spustí takto:

```bash
xvfb-run -a python -m pytest tests/test_gui.py
```

## Optimalizace podle ceny

Hledání spojů je jen půlka věci – smysl je vybrat, **čím se vyplatí jet**.

Po každém hledání se vypíše cenový přehled:

```
CENOVÝ PŘEHLED
  nejlevnější  16:01–20:18  4h17m      240 Kč  RegioJet
  nejrychlejší 14:05–18:00  3h55m      459 Kč  FlixBus
  → nejlevnějším spojem ušetříte 219 Kč oproti nejrychlejšímu
  Nejnižší cena podle dopravce: RegioJet od 240 Kč, FlixBus od 339 Kč
  ⚠️ U 5 z 40 spojů cenu neznáme (pokrytí 88%) – podle ceny je neporovnáváte.
```

Co k tomu patří:

- **Nejlepší poměr** (`best_value`) – spoj, který není ani nejdražší, ani
  nejpomalejší. Cena i doba jízdy se normalizují na rozsah nabídky a sečtou.
- **Doplňování cen napříč dopravci** (filtr `price_backfill`). Když jeden
  zdroj zná vlak, ale ne cenu (ÖBB), a jiný ten samý vlak prodává
  (RegioJet), cena se převezme a spoj se označí poznámkou, kde jízdenku
  koupit. Páruje se podle čísla spoje **a** shody odjezdu i příjezdu –
  samotné číslo nestačí, protože „RJ“ znamená u ÖBB Railjet a u RegioJetu
  RegioJet.
- **Pokrytí cenami** – pokud u části spojů cenu neznáme, je to vidět.
  Tiché vydávání neúplné nabídky za úplnou je horší než varování.
- `--only-priced` skryje spoje bez ceny, `--max-price` nasadí strop,
  `--pareto` schová spoje, které jsou zároveň dražší i pomalejší.

Cena `0 Kč` (slovenská 100% sleva) je plnohodnotná cena, ne chybějící údaj.

## Rozšiřování

### Nový dopravce

Jeden soubor ve `vyhledavac/providers/`:

```python
@PROVIDERS.register()
class MujDopravce(HttpProvider):
    name = "MujDopravce"

    async def search(self, query):
        data = await self.client.get_json("https://api.../spojeni", params={...})
        return [Journey(provider=self.name, legs=[...], fares=[...])]
```

Registr ho najde sám. Kompletní ukázka: `examples/novy_dopravce.py`.
Externí plugin mimo balíček jde načíst přes `VYHLEDAVAC_PLUGINS`:

```bash
VYHLEDAVAC_PLUGINS=muj_modul python -m vyhledavac Praha Brno
```

### Nový filtr

```python
@FILTERS.register()
class PouzeDenniSpoje(Filter):
    name = "pouze_denni"

    def apply(self, journeys, query):
        return [j for j in journeys if 6 <= j.departure.hour < 22]
```

Viz `examples/vlastni_filtr.py`.

### Nový travel hack

```python
@HACKS.register()
class MujHack(TravelHack):
    name = "muj_hack"

    async def find(self, query, journeys, search):
        dilci = await search(query.leg_query("Praha", "Břeclav"))
        ...
```

`search` je funkce, kterou si hack doptá libovolný dílčí úsek; engine
výsledky cachuje, takže se stejný dotaz neposílá dvakrát.

---

## Travel hacky

**`split_ticket` – lomená jízdenka.** Zůstanete v jednom vlaku, ale koupíte
dvě jízdenky (A→X a X→B). U přeshraničních cest to často vyjde levněji.
Body lomu se hledají ve **skutečné trase vlaku** (ze seznamu zastávek), ne
jen v pevném seznamu – hraniční stanice mají jen přednost. Body, na které se
nedá koupit jízdenka (státní hranice), se přeskakují.

**`hidden_city` – skryté město.** Jízdenka do vzdálenější stanice může být
levnější; vystoupíte dřív. Nabízí se jen když vlak ve vašem cíli skutečně
staví a nejde o spoj s povinnou místenkou. Výsledek vždy nese varování –
zbytek jízdenky propadá a někteří dopravci to v podmínkách zakazují.

**`ids_ticket` – jízdenky integrovaných systémů místo ČD.** Na regionálních
vlacích ČD (Os, Sp, R) platí i jízdenky IDS a bývají výrazně levnější. Jízdenka
IDESKA platí ve 2. třídě i na dálkových vlacích ČD Ex/IC (Jižní expres) na
tratích 190/191, 194, 196, 220 (až do Benešova u Prahy), 225 a 226. Na EC
a railjety jízdenky IDS neplatí. ČD je
prodávají jen v aplikaci Můj vlak – webový e-shop je nenabízí (ověřeno), proto
se ceny IDS počítají z tarifů systémů offline. Hack u každého vlaku ČD zjistí
skutečnou trasu (zastávky a časy z detailu vlaku na cd.cz, jinak ze sítě
sestavené z celostátního jízdního řádu) a vybere nejlevnější z variant:

1. celá cesta na jízdenku jednoho systému;
2. řetěz systémů s lomem ve stanicích, které patří do dvou systémů
   (České Budějovice → Plzeň: IDESKA do Horažďovic, dál IDPK; Žďár nad
   Sázavou → Brno: VDV do Křižanova, dál IDS JMK); nejlevnější řetěz hledá
   dynamické programování;
3. systém + ČD s lomem v **poslední stanici, kde systém ještě platí**
   (přesahy jsou v datech: IDESKA do Počátek-Žirovnice, Benešova u Prahy,
   Nepomuku, Horažďovic…), zbytek ocení ČD; nebo obráceně.

Výsledek vypíše, že se nepřestupuje, jen kupují dvě jízdenky – odkud kam,
u koho, za kolik, a o kolik je to levnější než jedna jízdenka ČD.

| Systém | Tarif | Zóny stanic |
|---|---|---|
| IDESKA (Jihočeský kraj) | celý tarif z [kalkulačky IDESKA](https://kalkulacka.ideska.info/) | seznam zastávek kalkulačky + mapa zón |
| PID (Praha, Středočeský) | ceník podle počtu pásem z [pid.cz](https://pid.cz/jizdne-a-tarif/) ([Tarif 2026](https://pid.cz/neplatvicnezmusis/): P, 0, B, 1–13 navazují; Praha se pro cestu do regionu počítá jako 3 pásma). Jen po Praze: děti 6–15 a senioři 65+ zdarma, sleva jen senioři 60–65, junioři a studenti platí plné; v regionu sleva pro děti, juniory, studenty a seniory 65+ | data PID |
| VDV (Vysočina) | za běhu z [tarifního počítadla kraje](https://www.kr-vysocina.cz/spocitat-jizdne/ms-122447) (cena podle výchozí a cílové zóny, pamatuje se) | zastávky a nádraží z mapy počítadla, i přesahy (Počátky-Žirovnice) |
| IREDO (Královéhradecký, Pardubický) | za běhu z [tarifního kalkulátoru IREDO](https://iredo.info/tarifni-kalkulator/) (stejné počítadlo jako VDV) | zastávky a nádraží z mapy kalkulátoru |
| IDS JMK (Jihomoravský) | [Tarif IDS JMK od 1. 10. 2026](https://content.idsjmk.cz/cenik/261001/Tarif.pdf): cena podle počtu projetých zón, ceny aplikace POSEIDON (2 zóny 22 Kč … všechny 102 Kč), zlevněná A polovina, senior 70+ 24 h za 40 Kč | zóny z GTFS IDS JMK, nádraží podle nejbližší zastávky |
| IDSOK (Olomoucký) | Tarif IDSOK od 1. 10. 2026, Ceník A a B (elektronické ceny): podle počtu projetých zón; přes Olomouc vlakem stačí regionální zóna 710 (Ceník A), s MHD Olomouc Ceník B | zóny linek IDSOK z jízdních řádů CIS JŘ (JDF, „I71“), nádraží podle zastávky u nádraží |
| DÚK (Ústecký) | za běhu z API [kalkulačky DÚK](https://kalkulator.dopravauk.cz/) (cena podle zón, nejlevnější z hotovost / karta / aplikace) | zastávky a nádraží (kódy SR70) z kalkulačky, i přesahy (Česká Lípa, Mělník, Kralupy) |
| IDZK (Zlínský) | za běhu z [kalkulačky IDZK](https://idzk.info/kalkulator-ng/) („tarif nové generace“ – pevná cena mezi tarifními body, zlevněné polovina) | tarifní body kalkulačky, i přesahy (Kojetín, Veselí nad Moravou) |
| IDOL (Liberecký) | za běhu z [tarifního počítadla IDOL](https://www.iidol.cz/jizdne-a-tarify/tarifni-pocitadlo/) (cena při platbě kartou) | seznam zastávek počítadla, nádraží podle obce / názvu zóny |
| IDPK (Plzeňský kraj) | vzorec z Tarifu IDPK (příl. 4 Smlouvy PET IDPK, 1. 7. 2026): 14/12/10 Kč za zónu, Plzeň 18 Kč, síťová 84 Kč | pásma linek IDPK z jízdních řádů CIS JŘ; počítají se **všechny projeté** zóny, i kde vlak nestaví |

Příklady (12. 10. 2026, ověřeno proti ČD): Třeboň → Havlíčkův Brod R 653
ČD 269 Kč, IDESKA do Počátek-Žirovnice 81 Kč + VDV 94 Kč = **175 Kč**;
České Budějovice → Plzeň R 638 (student s ISIC) ČD 102 Kč, IDESKA do
Horažďovic 49 Kč + IDPK (6 zón do Plzně) 40 Kč = **89 Kč**.

**Lom jen tam, kde vlak staví.** Podle SPPO ČD musí mít cestující jízdenku
aspoň do nejbližší stanice, kde jeho vlak zastavuje – jízdenka končící ve
stanici, kterou vlak projíždí (např. Kralice nad Oslavou u rychlíku Náměšť
n. O. – Brno), nestačí. Hack proto lomí jen ve stanicích, kde zastavení
potvrdil jízdní řád: trasa vlaku z cd.cz, zastávky spoje ČD, tentýž vlak
u jiného dopravce (Arriva vrací celou trasu i přes změnu čísla vlaku).
Trasa ze železniční sítě (když vlak cestou mění číslo) slouží jen
k výpočtu projetých zón.

Potřebuje zapnutý zdroj ČD (cena k porovnání a případně cena úseku u ČD).
**ODIS** má kilometrický tarif (REGION: 10 Kč + 1,50 Kč/km, zvýhodněné
5 Kč + 0,75 Kč/km). Kilometry zná jen spoj z IDOS (detail spoje), proto
ODIS počítá dopravce *IDS*; hack nad spoji ČD úseky v ODIS ocení ČD.
IDS KK (Karlovarský kraj) se záměrně nepočítá – úseky tam ocení ČD. Každý cestující skupiny dostane svou jízdenku
(dítě do 6 let zdarma, děti / studenti / senioři zvýhodněné podle pravidel
systému) a ceny se sečtou. Počítadla VDV, IREDO, IDOL, DÚK a IDZK se volají za běhu (z vašeho počítače),
proto u nich ceny chybí, když je počítadlo nedostupné.

Strategie nabídnou variantu jen při úspoře nad nastavený práh
(výchozí 3 %, u skrytého města 8 %).

### ÖBB jen na část trasy (`obb_partial`)

Shop ÖBB u některých spojů prodá jízdenku jen na úsek („Ticket nur für
Teilstrecke“, např. Třeboň → Marchegg 14,90 € Sparschiene, ale ne do
Bratislavy). Taková cena se u celého spoje nezobrazí – byla by nesmyslně nízká;
spoj má poznámku „ÖBB prodá jízdenku jen na úsek …“. Hack pak dokoupí zbytek
samostatnou jízdenkou (i ÖBB) a kombinaci nabídne vždy – jinak by vlak zůstal
úplně bez ceny, i když je dražší než autobus:

* úsek jízdenky může končit i uprostřed vlaku (ICE do Düsseldorfu, jízdenka
  jen do Kölnu);
* zbytek může být zase jen částečná jízdenka ÖBB (Köln → Arnhem) – dohledá
  se i její zbytek (Arnhem → Rotterdam u NS);
* navazuje-li zbytek přestupem, počítá se skutečný čas přesunu (nádraží →
  autobusové nádraží);
* úsek ÖBB se nahradí levnějším, pokud se vejde mezi sousední jízdenky:
  Trnava → Rotterdam – ÖBB chce za Bratislava → Praha 89 €, RegioJet o půl
  hodiny později 399 Kč, dál FlixBus z Prahy: celkem 1 948 Kč místo 3 723 Kč.

### Přestup v Praze / Brně mezi dopravci (`hub_transfer`)

Vede-li spoj přes Prahu nebo Brno, zkusí hack úseky *odkud → město*
a *město → kam* u všech dopravců a spáruje je přes přejezd po městě
(`citytransfer.py`): Plzeň → Liberec = FlixBus/ČD do Prahy, metro na Černý
Most, RegioJet do Liberce. Přejezdy (odhad ode dveří ke dveřím + 5 min
rezerva): Praha – metro B a C podle jízdních dob (Zličín, Černý Most,
Florenc, Ládví, Kobylisy, Roztyly, hl. n., Holešovice, Smíchov, Masarykovo;
Libeň a Zahradní Město bez metra), jízdenka PID 30/90 min (děti a senioři
v Praze zdarma), hl. n. – Florenc pěšky. Brno – Grand – hl. n. – Dolní
nádraží pěšky, Zvonařka, Židenice, Královo Pole tramvají (IDS JMK).
Nabídne se jen kombinace dvou různých dopravců, která je levnější než
nejlevnější přímý spoj, nebo rychlejší než nejrychlejší a ne dražší.

### Včasná jízdenka Evropa ČD (`cd_europe_border`, `cd_europe_beyond`)

Akční jízdenka ČD je levná jen z Česka do jedné (akční) země. Proto:

* **cesta do třetí země** (Třeboň → Bratislava přes Vídeň): jízdenka ČD
  jen na poslední stanici tranzitní země (Marchegg/Kittsee, Nickelsdorf,
  Štúrovo …), dál ÖBB; případně ještě lom na první stanici cílové země (ÖBB
  přes hranici, ZSSK po Slovensku). Ověřeno: Třeboň → Marchegg 349 Kč +
  Marchegg → Bratislava 109 Kč.
* **trať Salzburg – Linz – Wien**: jízdenka ČD až do Horního Dvořiště (přes
  Linz) nebo Břeclavi (přes Vídeň), vystoupíte dřív. Ověřeno: Wien → Linz
  s jízdenkou do Horního Dvořiště 411 Kč.

Podmínky ČD: jízdenka je vázaná na vytištěný vlak mezi ČR a sousední zemí
(musí se použít v celé jeho trase), platí 2 dny, kontingent je omezený –
hack na to upozorní; vystoupení dřív je na riziko cestujícího.

### Regionální síťové jízdenky (`regional_pass`)

**Z Česka:** jízdenka ČD na první stanici za hranicí a dál síťová jízdenka –
**Einfach-Raus-Ticket** (celé Rakousko, 2–5 osob 39/43/47/51 €, jen
R/REX/S/CJX), **Bayern-Ticket** (35 € + 12 € za další osobu, až 3 děti 6–14 let zdarma, RB/RE/S/ALX…),
**VOR Freizeitticket** (Dolní Rakousko a Burgenland 19,90 €, s Vídní 29,60 €
za osobu, jen o víkendu a svátcích; vstup Gmünd, Hohenau, Bernhardsthal,
Retz, Laa) nebo **Freizeit-Ticket OÖ** (Horní Rakousko přes Summerau).
Nabídne se jen, když zbytek nalezeného spoje jede výhradně spoji, ve kterých
síťová jízdenka platí (ne RJ/IC/EC/ICE – např. EC Praha – Mnichov ne).

**Cesta celá v Rakousku** (Graz → Leoben v sobotu): místo jízdenky ÖBB
zemská jízdenka na den, když spoj jede jen regionálními vlaky/autobusy
a nevyjede z oblasti (podle spolkových zemí stanic, `geo.AT_STATES`):

| Jízdenka | Cena | Kdy | Oblast |
|---|---|---|---|
| Freizeit-Ticket Steiermark | 15 € / os. | So, Ne, svátky 0–24 h | Štýrsko; S, R, REX, IR, bus |
| Freizeit-Ticket Kärnten | 14,90 € (dítě 7,90 €) | So, Ne, svátky do 3:00 | Korutany; S, REX, R, IR, Kärntner Linien |
| VOR Freizeitticket (Plus) | 19,90 € (29,60 € s Vídní) / os. | So, Ne, svátky | Dolní Rakousko, Burgenland (+ Vídeň) |
| Freizeit-Ticket OÖ | 26,50 € / 2 dosp. + 4 děti | všední dny od 9:00, víkend celý | Horní Rakousko |
| Freizeit-Ticket Salzburg | 25 € / 2 dosp. + 4 děti | celý den do 3:00 | Salcbursko |
| Tagesticket Tirol 2Plus | 42,60 € / 2 dosp. + 3 děti | celý den | Tyrolsko (VVT) |
| VMOBIL MAXIMO | 18,40 € / os. | 24 h | celé Vorarlbersko |
| Einfach-Raus-Ticket | 39–51 € / 2–5 os. | všední dny od 9:00, víkend celý | celé Rakousko, jen vlaky |

Státní svátky se počítají jako víkend (rakouské, u Bayern-Ticketu bavorské;
Velikonoce se dopočítají). Děti do 6 let jezdí zdarma, rodinné jízdenky
hlídají počet dospělých a dětí do 15 let. Ceny zemských jízdenek jsou z října 2026 – přesahy
do sousedních zemí („vybrané přesahy“) hack nezná, ověřte je u svazu.

**Další jízdenky** (ceny a podmínky ověřené 25. 12. 2026 na webu dopravce):

| Jízdenka | Cena | Kdy | Kde |
|---|---|---|---|
| Celodenní jízdenka ČD | 799 Kč / os. | kterýkoli den do půlnoci | všechny vlaky ČD v ČR |
| Skupinová víkendová jízdenka ČD | 999 Kč / až 5 osob, z toho 2 starší 15 let | So, Ne, svátky do půlnoci | všechny vlaky ČD v ČR |
| Jihočeská 24 pro skupinu (IDESKA) | 345 Kč / až 5 osob, z toho 2 starší 18 let (+ Bavorsko 495, + Rakousko 383, obojí 533) | 24 h | celá síť IDESKA (počítá hack `ids_ticket`) |
| Bayern-Ticket Nacht | 33 € + 9 € za další | 18:00–6:00 (Pá, So, před svátkem do 7:00) | Bavorsko |
| Quer-durchs-Land-Ticket | 53 € + 14 € za další | všední dny od 9:00, víkend celý, do 3:00 | regionální vlaky v celém Německu |
| Mini bilet turystyczny / Bilet turystyczny | 48 zł / 59 zł za os. | 18:00 před víkendem – 6:00 po něm | REGIO / + Arriva RP, KW, KMŁ, ŁKA |
| Dolnośląski Bilet Weekendowy | 59 zł / os. | jako výše | REGIO a KD v Dolním Slezsku |
| Magyarország24 | 4 999 Ft / os. | 24 h | vlaky bez příplatku a autobusy Volánbusz |
| KlimaTicket Ö (`--card at_klimaticket`) | předplatné | kdykoli | všechny vlaky, autobusy a MHD v Rakousku |
| In Karta IN 100 (`--in-karta 100`) | předplatné | kdykoli | všechny vlaky ČD |

**Německé zemské a přeshraniční jízdenky** (`vyhledavac/passes_de.py`, ceny 2. třídy
ověřené 25. 12. 2026 na webech dopravců a svazů; „→“ = cena od 1. 1. 2027):

| Jízdenka | Cena | Kdy a kde |
|---|---|---|
| Baden-Württemberg-Ticket | 28 € + 9 € za další | celý den, i MHD |
| Brandenburg-Berlin-Ticket (Nacht) | 36,50 → 37,90 € (27 → 28 €) za skupinu do 5 osob | všední dny od 9:00; i MHD, i do Štětína |
| Mecklenburg-Vorpommern-Ticket | po–čt 26 € + 6 €, pá–ne 28 € + 7 € | jen vlaky |
| Niedersachsen-Ticket (plus Groningen) | 31 € + 9 € (38–84 €) | celý den, i Brémy a Hamburk |
| Sachsen- / Sachsen-Anhalt- / Thüringen-Ticket | 37 € + 9 € | všední dny od 9:00 |
| Schleswig-Holstein-Ticket | od 2027 36 € + 6 € | všední dny od 9:00 |
| 24hTicket NRW / 5 Personen / EinzelTicket / eezy | 39,80 → 41,80 € / 59,80 → 62,80 € / 25,80 → 27 € / strop 35,20 → 36,70 € | celé NRW, i MHD |
| SH-Tarif Tageskarte / Kleingruppenkarte | 40,90 € / 49,90 € do 5 osob | Šlesvicko-Holštýnsko a Hamburk |
| Regio120 / Regio120plus, Hopper, Bayern-Hopper | 24,50 / 32,50 €, 8,80 € (zpáteční 13,80 €), 20,20 € | jedna cesta za osobu, délka omezená |
| Stadt-Land-Meer-Ticket (PLUS) | 31 € (40 €), zpáteční 47 € (61 €) | Berlín – Balt |
| Elbe-Labe / Labe-Elbe | 28,50 / 40,50 / 59,50 €, v Česku 420 / 590 / 880 → 430 / 610 / 920 Kč | VVO a Ústecký kraj |
| EgroNet | 33 € + 9 €, v Česku 200 + 100 Kč | Vogtland, Karlovarsko |
| Bayern-Böhmen-Ticket, Prag-Spezial | 47 € + 16 €; Mnichov 68 €, Řezno 52 € | Bavorsko – Plzeň; do Prahy |
| trilex-Tagesticket, Touren-Ticket, Bayerwald (+CZ), Guten Tag Ticket | 35 € + 9 €; 14,50 € + 10 €; 16 (21) €; 32 € + 12 € | jen vlaky daného dopravce / Bavorský les |
| Usedom-Ticket, Dresden-Wrocław-Spezial | 24 → 25 € + 5 €; zpáteční 54–146 € | |
| Bodensee Ticket, triregio (mini), Europass (Mini), Alsa+ 24h | 29–48 €; 22,30 → 27,90 € (10,70 → 13,40 €); 11 € (7,80 €); 43 / 26,50 € | pohraničí CH, AT, FR |
| Veřejná doprava v Lucembursku | zdarma | 2. třída, autobusy, tramvaje |

Spolkovou zemi stanice určuje `geo.land_of` podle souřadnic; když ji nezná, jízdenku nenabídne.
Délka cesty u jízdenek s limitem km je opatrný odhad (vzdušná čára × 1,4). Chybí jízdenky, které
se nepodařilo ověřit: Hessenticket, Rheinland-Pfalz/Saarland, Plus Westharz a Ostharz,
Luxemburg-Spezial, Saar-Elsass, Saar-Lor-Lux, Euregio a Werdenfels + Innsbruck.

**Kombinace jízdenek** (`pass_combo.py`): každá síťová jízdenka – ručně laděná
i z evropského katalogu (`data/eu_tickets.json.gz`, 602 záznamů) – může zaplatit
jen kus cesty. Program najde nejlevnější složení (Bayern-Ticket do Furthu + ČD
dál, Magyarország24 k hranici + jízdenka ÖBB) a mezery nacení u dopravců, v Německu
odhadem podle ceníku. Na trasách 80–700 km si navíc vyžádá **spoje jen regionálními
vlaky** (ÖBB), které běžné hledání nevrací – Dresden → Erfurt ve čtyřech pak jede
na Sachsen-Ticket, Regensburg → Leipzig ve dvou na Quer-durchs-Land-Ticket. Kraje
v HU, PL, SK, CH, SE, NO, DK, GB a Alsasku určuje `data/eu_regions.json.gz`
(GeoNames, CC BY 4.0; přegeneruje `tools/build_regions.py`).

Při hledání **tam i zpět** se síťová jízdenka počítá jednou, ne dvakrát
(Praha – Ostrava a zpět tentýž den nejvýš 799 Kč s ČD). U skupiny se
porovnává s cenou téhož vlaku, takže ji levnější autobus neskryje.

Záměrně chybí: *Bilet Weekendowy MAX* a *Razem w Polskę* (PKP Intercity je
v platném tarifu ani nabídce nemá, ceny pocházely z tiskových zpráv z let
2017–2018), *Skupinová víkendová jízdenka + Německo* (cd.cz ji vede jako
ukončenou), krajské celodenní jízdenky ČD (platí podle čísel tratí, ne
krajů) a *Megye24* (platí v jedné župě, župy stanic program nezná).

### Deutschlandticket a jen regionální vlaky

**Deutschlandticket** (`--dticket`, ve webu přepínač u cestujícího, v GUI
zaškrtávátko): DB dostane „mám Deutschlandticket“ (`deutschlandTicketVorhanden`)
a počítá cenu jen za úseky, na které předplatné neplatí. Hack `regional_pass`
pak nabídne:

* cestu po Německu jen regionálními vlaky, autobusy a MHD bez další jízdenky
  (München → Augsburg RE místo jízdenky DB),
* z Česka jízdenku ČD na první stanici v Německu (Furth im Wald, Bayerisch
  Eisenstein, Schirnding, Marktredwitz, Bad Schandau) a dál s předplatným.

Nabídne se jen, když ho mají všichni cestující od 6 let. Za hranicí platí
jen na vybraných úsecích (hack zná Freilassing – Salzburg Hbf).

**Jen regionální vlaky** (`--regional`, ve webu *Úspory*, v GUI
zaškrtávátko): v Německu a Rakousku zůstanou jen spoje s vlaky, ve kterých
platí Deutschlandticket, Einfach-Raus-Ticket a zemské jízdenky (RE, RB, S,
ALX, REX, R, CJX …). Spoje s ICE, IC, EC, railjetem, WESTbahn nebo nočním
vlakem po DE/AT vypadnou, jinde se spoje neomezují. DB se pak ptá jen na
regionální produkty a shop ÖBB s filtrem „Nur Nahverkehr“, aby se mezi
výsledky dostaly regionální spoje a nezůstal jen zbytek po rychlících
(živě zatím neověřeno – z vývojového prostředí jsou DB i ÖBB blokované).

### Noční vlak s návazností (`night_train`)

European Sleeper prodává jen stanice na své trase, takže přímé hledání ho na
cestu Amsterdam → Bratislava nezná. A IDOS ani plánovač ho mezi nejlepšími
spoji často nemají, protože jede jednou denně a ne každý den. Hack proto:

1. na každé trase vybere stanici nejblíž začátku a nejblíž cíli (polohy měst;
   česká místa z geokodéru Transitous);
2. má-li to smysl (noční vlak veze aspoň polovinu cesty, objížďka nejvýš
   o 35 %), zeptá se European Sleeper na úsek mezi nimi;
3. dokoupí dojezd k vlaku a navazující spoj do cíle (nejlevnější a nejdřív
   v cíli) se skutečným časem přestupu.

Amsterdam → Bratislava 11. 11. 2026: ES 453 do Prahy (sedadlo 1 219 Kč) +
RegioJet 429 Kč = **1 648 Kč**; nejlevnější přímá jízdenka ÖBB stála 3 295 Kč.
S předstihem je European Sleeper levný (Amsterdam → Praha od 50 €), týden
před odjezdem bývají levné kategorie vyprodané (sedadlo 170 €).

### Šetrnost k dopravcům

Hacky běží v pořadí od levných po ty s prohlížečem (IDS, lomená jízdenka,
přestup v Praze/Brně, skryté město, Včasná Evropa, síťové jízdenky – ty se
na ČD ptají nejvýš na dvě vstupní stanice, uvnitř Rakouska vůbec). Každý
se ptá jen tehdy, když trasa podmínky splňuje (zastávka na trase, země,
kategorie vlaků), dílčí dotazy se sdílí přes cache a dotaz na úsek jde jen
na dopravce, kteří ho můžou prodat (`only=["ČD"]` …). Na ČD se každý hack
ptá nejvýš jednou až dvakrát.

**Cesty jen po Česku** se neposílají na ÖBB a ZSSK (jen zdržují; vnitrostátní
spoje a ceny mají čeští dopravci). V přehledu zdrojů u nich stojí „jen zahraničí“.

---

## Testy

```bash
pip install pytest pytest-asyncio
python -m pytest -q
```

Přes 170 testů. Pokrývají mimo jiné konkrétní chyby původní verze: spoje přes
půlnoc, `limit` aplikovaný před řazením, dva různé vlaky považované za
jeden, nebo chybějící cena vydávaná za nekonečnou.

## Licence a fair play

Nástroj je pro osobní použití. Dotazy jsou omezené tempem, aby dopravcům
nezatěžovaly servery. Ceny a dostupnost vždy ověřte u dopravce –
před koupí se mohou lišit.
