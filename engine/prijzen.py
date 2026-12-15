#!/usr/bin/env python3
"""
Spoelprijs prijzenmotor
=======================

Haalt filamentprijzen op bij Nederlandse webshops en schrijft data.json voor de site.

Bronnen per winkel (zie config/winkels.json):
  - "feed"    : productfeed van een affiliate-netwerk (Awin, Daisycon) als CSV of CSV.gz.
                Prijs, voorraad en affiliate-link komen rechtstreeks uit de feed.
  - "html"    : productpagina uitlezen. Eerst schema.org JSON-LD, daarna meta-tags.
  - "catalogus": hele assortiment van een webshop zonder feed. Methodes:
                  "shopify"   -> /products.json van een Shopify-winkel
                  "sitemap"   -> productpagina's uit de sitemap, gelezen via JSON-LD
                  "categorie" -> categoriepagina's met een JSON-LD ItemList
                Werkt verder net als een feed (EAN-koppeling en automatische catalogus).
  - "handmatig": prijs staat in config/producten.json.

Gebruik:
  python engine/prijzen.py                  # normaal draaien
  python engine/prijzen.py --droog          # niets wegschrijven, alleen tonen
  python engine/prijzen.py --uit data.json  # ander uitvoerbestand

Alleen de standaardbibliotheek van Python 3.9+ is nodig.
"""

from __future__ import annotations

import argparse
import base64
import csv
import gzip
import io
import html as html_lib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

HIER = Path(__file__).resolve().parent
ROOT = HIER.parent
TZ = timezone(timedelta(hours=1))  # Europe/Amsterdam (wintertijd); alleen voor weergave

USER_AGENT = "SpoelprijsBot/1.0 (+https://spoelprijs.nl/bot; prijsvergelijker filament)"
TIMEOUT = 25
MAX_DAGEN_OUD = 3  # zo lang mag een oude prijs blijven staan als ophalen mislukt


# --------------------------------------------------------------------------------------
# Hulpfuncties
# --------------------------------------------------------------------------------------

def parse_prijs(waarde) -> float | None:
    """Zet '€ 1.234,56', '16,49', '16.49' of 16.49 om naar een float."""
    if waarde is None:
        return None
    if isinstance(waarde, (int, float)):
        return round(float(waarde), 2)
    s = re.sub(r"[^\d,.\-]", "", str(waarde))
    if not s or not re.search(r"\d", s):
        return None
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        dui = "." if dec == "," else ","
        s = s.replace(dui, "").replace(dec, ".")
    elif "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    try:
        p = round(float(s), 2)
    except ValueError:
        return None
    return p if p > 0 else None


def _actie_geldig(periode) -> bool:
    """Google-feeds: sale_price_effective_date is 'start/einde' (ISO). Zonder (leesbare) datum telt de actie."""
    try:
        einde = str(periode or "").split("/")[1].strip()
        einde = datetime.fromisoformat(einde.replace("Z", "+00:00"))
        if einde.tzinfo is None:
            einde = einde.replace(tzinfo=timezone.utc)
        return einde >= datetime.now(timezone.utc)
    except (IndexError, ValueError):
        return True


def parse_voorraad(waarde) -> bool | None:
    if waarde is None:
        return None
    s = str(waarde).strip().lower().replace("_", " ")  # Google-feeds: in_stock / out_of_stock
    if not s:
        return None
    if any(w in s for w in ("outofstock", "out of stock", "soldout", "discontinued", "niet op voorraad", "uitverkocht")):
        return False
    if any(w in s for w in ("instock", "in stock", "limitedavailability", "onlineonly", "op voorraad")):
        return True
    if s in ("1", "yes", "ja", "true", "y"):
        return True
    if s in ("0", "no", "nee", "false", "n"):
        return False
    return None


class Ophaler:
    """Haalt URL's op met een nette user-agent, robots.txt-check en vertraging per host."""

    def __init__(self, vertraging: float = 3.0):
        self.vertraging = vertraging
        self._laatst: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    def _mag(self, url: str) -> bool:
        p = urllib.parse.urlparse(url)
        if p.scheme not in ("http", "https"):
            return True
        basis = f"{p.scheme}://{p.netloc}"
        if basis not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                req = urllib.request.Request(basis + "/robots.txt", headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                    rp.parse(r.read().decode("utf-8", "replace").splitlines())
                self._robots[basis] = rp
            except Exception:
                self._robots[basis] = None  # geen robots.txt bereikbaar: toegestaan
        rp = self._robots[basis]
        return True if rp is None else rp.can_fetch(USER_AGENT, url)

    def haal(self, url: str, robots: bool = True) -> bytes:
        if robots and not self._mag(url):
            raise PermissionError(f"robots.txt staat {url} niet toe")
        host = urllib.parse.urlparse(url).netloc
        wacht = self.vertraging - (time.time() - self._laatst.get(host, 0))
        if host and wacht > 0:
            time.sleep(wacht)
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,text/csv,*/*;q=0.8",
            "Accept-Language": "nl-NL,nl;q=0.9,en;q=0.5",
        })
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                data = r.read()
        finally:
            self._laatst[host] = time.time()
        if data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
        return data


# --------------------------------------------------------------------------------------
# Bron 1: productfeeds (Awin, Daisycon, ...)
# --------------------------------------------------------------------------------------

def lees_feed(ruw: bytes, kolommen: dict) -> dict[str, dict]:
    """Leest een CSV-feed en geeft {sleutel: aanbieding} terug, per EAN én per winkel-ID."""
    tekst = ruw.decode("utf-8-sig", "replace")
    # losse \r-tekens in omschrijvingen (bijv. bij Coolblue) breken de csv-lezer
    tekst = tekst.replace("\r\n", "\n").replace("\r", " ")
    kop = tekst.split("\n", 1)[0]
    if kop.count(",") > max(kop.count(";"), kop.count("|"), kop.count("\t")):
        dialect = csv.excel  # Awin en Daisycon: gewone komma-csv met aanhalingstekens
    else:
        try:
            dialect = csv.Sniffer().sniff(tekst[:5000], delimiters=",;|\t")
        except csv.Error:
            dialect = csv.excel
    rijen = csv.DictReader(io.StringIO(tekst, newline=""), dialect=dialect)
    index: dict[str, dict] = {}
    for rij in rijen:
        prijs = parse_prijs(rij.get(kolommen.get("prijs", ""), ""))
        if kolommen.get("prijs_actie"):
            # Google-feeds hebben price (normaal) en sale_price (actie): de actieprijs telt als die er is
            actie = parse_prijs(rij.get(kolommen["prijs_actie"], ""))
            if actie is not None and actie > 0 and _actie_geldig(rij.get(kolommen.get("prijs_actie_datum", ""), "")):
                prijs = actie
        if prijs is None:
            continue
        valuta = (rij.get(kolommen.get("valuta", ""), "") or "").strip().upper() if kolommen.get("valuta") else ""
        if valuta and valuta != "EUR":
            continue  # alleen euro-prijzen; een feed met dollars of ponden slaan we over
        aanbod = {
            "price": prijs,
            "stock": parse_voorraad(rij.get(kolommen.get("voorraad", ""), "")),
            "url": (rij.get(kolommen.get("url", ""), "") or "").strip() or None,
            "ship": parse_prijs(rij.get(kolommen.get("verzending", ""), "")) if kolommen.get("verzending") else None,
            "title": (rij.get(kolommen.get("naam", ""), "") or "").strip(),
            # Extra velden voor de automatische catalogus
            "ean": (rij.get(kolommen.get("ean", ""), "") or "").strip().split(";")[0].split(",")[0].strip(),
            "feed_id": (rij.get(kolommen.get("id", ""), "") or "").strip(),
            "brand": (rij.get(kolommen.get("merk", ""), "") or "").strip(),
            "kleur": (rij.get(kolommen.get("kleur", ""), "") or "").strip(),
            "categorie": (rij.get(kolommen.get("categorie", ""), "") or "").strip(),
            "omschrijving": (rij.get(kolommen.get("omschrijving", ""), "") or "")[:600],
        }
        for veld in ("ean", "id"):
            k = kolommen.get(veld)
            if k and rij.get(k):
                for waarde in re.split(r"[;,|\s]+", rij[k].strip()):
                    if waarde:
                        index[f"{veld}:{waarde.lstrip('0')}"] = aanbod
    return index


# --------------------------------------------------------------------------------------
# Automatische catalogus: elk filament uit een feed wordt een product op de site
# --------------------------------------------------------------------------------------

MATERIALEN = [  # volgorde is belangrijk: specifieker eerst
    # PETG/PLA mogen in een woord staan (easyPETG, ecoPLA), maar niet gevolgd door een letter (Plastic)
    (r"PETG(?![a-z])", "PETG"), (r"PLA(?![a-z])", "PLA"), (r"TPU(?![a-z])", "TPU"),
    (r"\bTPE\b", "TPE"), (r"\bfilaflex\b", "TPU"), (r"\be?ABS\b", "ABS"), (r"\be?ASA\b", "ASA"),
    (r"\b(PA|PA6|PA12|NYLON)\b", "PA"), (r"\bPC\b", "PC"),
]
KLEUREN = [  # (zoekwoorden, hex) — voor het spoeltje op de site
    (("transparant", "transparent", "clear", "natural", "naturel", "neutraal"), "#d9e6ea"),
    (("zwart", "black", "charcoal", "jet"), "#1b1b1b"),
    (("wit", "white", "ivory", "bone"), "#f2f2ef"),
    (("grijs", "grey", "gray", "silver", "zilver", "antraciet", "anthracite", "donkergrijs", "lichtgrijs"), "#8d9196"),
    (("rood", "red"), "#d23b2f"), (("oranje", "orange"), "#ef7d22"),
    (("geel", "yellow"), "#f2c230"), (("groen", "green", "olive", "lime", "limegroen", "mint"), "#3c9a4a"),
    (("blauw", "blue", "navy", "teal", "cyan", "cyaan", "donkerblauw", "lichtblauw", "turkoois", "turquoise"), "#2f6fd6"), (("paars", "purple", "violet", "lavender"), "#7d4fc4"),
    (("roze", "pink", "magenta"), "#e86aa6"), (("bruin", "brown", "wood", "coffee", "beige", "skin"), "#8a5a3b"),
    (("goud", "gold", "brons", "bronze", "copper", "koper"), "#c49a3a"),
    (("regenboog", "rainbow", "multicolor", "multikleur"), "#c27ad1"),
]

# Eén schrijfwijze per merk, zodat "Esun", "eSun" en "eSUN" één merk worden
MERKEN = {
    "esun": "eSUN", "sunlu": "SUNLU", "polymaker": "Polymaker", "elegoo": "Elegoo", "creality": "Creality",
    "crealityeu": "Creality", "creality3d": "Creality", "crealityofficial": "Creality", "bambulab": "Bambu Lab", "bambu": "Bambu Lab", "prusament": "Prusament",
    "prusa": "Prusament", "fiberlogy": "Fiberlogy", "colorfabb": "colorFabb", "real": "REAL", "realfilament": "REAL",
    "fill3d": "Fill 3D", "snapmaker": "Snapmaker", "flashforge": "Flashforge", "kexcelled": "Kexcelled",
    "3djake": "3DJake", "1233d": "123-3D", "spectrum": "Spectrum", "spectrumfilaments": "Spectrum", "rosa3d": "Rosa3D", "rosa3dfilaments": "Rosa3D", "verbatim": "Verbatim", "tm3d": "TM3D",
    "anycubic": "Anycubic", "geeetech": "Geeetech", "jayo": "JAYO", "overture": "Overture", "fillamentum": "Fillamentum",
    "extrudr": "Extrudr", "azurefilm": "AzureFilm", "dremel": "Dremel", "dremeldigilab": "Dremel", "filamentz": "Filamentz",
    "eryone": "Eryone", "winkle": "Winkle", "maertz": "Maertz", "gembird": "Gembird", "formfutura": "FormFutura",
    "sainsmart": "SainSmart", "renkforce": "Renkforce", "valedelucs": "ValeDelucs", "primacreator": "PrimaCreator",
    "filoalfa": "FiloAlfa", "creatbot": "CreatBot", "nobufil": "Nobufil", "kingroon": "Kingroon", "raise3d": "Raise3D", "devil": "Devil Design", "devildesign": "Devil Design",
}
# Eerste titelwoord dat géén merk is (bol-titels zonder merk: "PLA Silk ...", "1KG Zwarte PLA+", "3D-filament ...")
GEEN_MERK = {"pla", "petg", "abs", "asa", "tpu", "tpe", "silk", "matte", "mat", "zwarte", "zwart", "witte", "wit",
             "filament", "filaments", "3d", "dual", "multicolor", "premium", "hoogwaardig", "nieuw", "new", "set",
             "navulling", "refill", "rainbow", "regenboog", "carbon", "high", "speed", "hs", "hyper", "pro", "the"}


# Engelse basiskleuren in het Nederlands, zodat "Black" en "Zwart" hetzelfde filament zijn
KLEUR_NL = {
    "black": "Zwart", "white": "Wit", "grey": "Grijs", "gray": "Grijs", "red": "Rood", "blue": "Blauw",
    "green": "Groen", "yellow": "Geel", "orange": "Oranje", "purple": "Paars", "violet": "Paars", "pink": "Roze",
    "brown": "Bruin", "silver": "Zilver", "gold": "Goud", "transparent": "Transparant", "clear": "Transparant",
    "natural": "Naturel", "naturel": "Naturel", "beige": "Beige", "ivory": "Ivoor", "magenta": "Magenta",
    "cyan": "Cyaan", "teal": "Teal", "lavender": "Lavendel", "rainbow": "Regenboog", "bronze": "Brons",
}
AFKORTINGEN = {"PLA", "PETG", "ABS", "ASA", "TPU", "TPE", "PC", "PA", "CF", "GF", "HS", "HF", "PVA", "PET", "RPLA", "CR", "HP", "UV", "ST", "PLA+", "ABS+"}


def kleur_nl(kleur: str) -> str:
    k = (kleur or "").strip()
    return KLEUR_NL.get(k.lower(), k[:1].upper() + k[1:] if k.islower() else k)


def netjes(naam: str) -> str:
    """"RAPID PETG" -> "Rapid PETG": hoofdletterwoorden normaal maken, afkortingen laten staan."""
    def woord(m):
        w = m.group(0)
        kern = re.sub(r"[^A-Z+]", "", w)
        if w.isupper() and len(kern) > 3 and kern not in AFKORTINGEN and not re.search(r"\d", w):
            return w.capitalize()
        return w
    return re.sub(r"[A-Za-z+]+", woord, naam)


def merk_canon(merk: str) -> str:
    merk = (merk or "").strip()
    sleutel = re.sub(r"[^a-z0-9]", "", merk.lower())
    if sleutel in MERKEN:
        return MERKEN[sleutel]
    return merk.title() if merk.islower() or merk.isupper() and len(merk) > 4 else merk


def _gewicht_gram(tekst: str) -> int | None:
    t = tekst.lower().replace(",", ".")
    t = re.sub(r"\bkilogram\b|\bkilo\b", "kg", t)
    t = re.sub(r"\bgrams?\b|\bgram\b", "g", t)
    m = re.search(r"(\d+)\s*[x×]\s*(\d+(?:\.\d+)?)\s*(kg|g)\b", t)
    if m:
        n, w, eenheid = int(m.group(1)), float(m.group(2)), m.group(3)
        return int(round(n * (w * 1000 if eenheid == "kg" else w)))
    treffers = re.findall(r"(\d+(?:\.\d+)?)\s*(kg|g)\b(?!\s*/\s*cm)", t)
    if not treffers:
        return None
    w, eenheid = treffers[-1]
    g = float(w) * 1000 if eenheid == "kg" else float(w)
    return int(round(g)) if 100 <= g <= 25000 else None


def _rollen(titel: str, gewicht: int) -> tuple[int, int]:
    """Aantal rollen in een bundel en het totale gewicht.
    "4 x 1 kg" (al opgeteld door _gewicht_gram), "*4", "4-pack", "4 rollen", "4 pcs", "set van 4"
    en "bundle/value pack" van meerdere kilo's. Eén grote spoel (3 kg, 5 kg) is géén bundel."""
    t = titel.lower().replace(",", ".")
    m = re.search(r"(\d+)\s*[x×]\s*\d+(?:\.\d+)?\s*(kg|g)\b", t)
    if m:
        return int(m.group(1)), gewicht
    m = (re.search(r"\*\s*(\d{1,2})\b", t) or re.search(r"^\s*(\d{1,2})\s*[x×]\s", t)
         or re.search(r"\b(\d{1,2})\s*-?\s*(?:pack|pak|pcs|pieces|stuks|rollen|rolls|spools|spoelen)\b", t)
         or re.search(r"\b(?:set|pack|pak|bundel|bundle)\s+(?:van|of)\s+(\d{1,2})\b", t))
    if m and 2 <= int(m.group(1)) <= 20:
        n = int(m.group(1))
        # gewicht in de titel is per rol (1 kg) of al het totaal (4 kg)?
        return n, gewicht * n if gewicht <= 1500 else gewicht
    if re.search(r"\b(bundle|bundel|value\s*pack|combo|multipack)\b", t) and gewicht >= 2000 and gewicht % 1000 == 0:
        return gewicht // 1000, gewicht
    return 1, gewicht


def herken_filament(titel: str, categorie: str = "", merk: str = "", kleur: str = "", extra: str = "") -> dict | None:
    """Maakt van een feedregel een productbeschrijving, of None als het geen 1,75 mm-filamentrol is."""
    # Joybuy-samenwerkingen: "JOYBUY x ANYCUBIC", "JOYBUY&Creality", "ANYCUBICxJOYBUY" -> alleen het merk
    titel = re.sub(r"\bjoybuy\s*(?:x|&)\s*|\s*(?:x|&)\s*joybuy\b", " ", titel, flags=re.I)
    titel = re.sub(r"\b(3d-?)?print(er)?filament\b", "filament", titel, flags=re.I)
    titel = re.sub(r"\br(PLA|PETG|ABS|ASA|TPU)\b", r"\1", titel)  # gerecycled: "rPETG" -> PETG (Recycling Fabrik)
    categorie = re.sub(r"[\w-]*filament-and-resin[\w-]*", " ", categorie, flags=re.I)  # tag, geen hars
    tekst = f"{titel} {categorie}"
    laag = tekst.lower()
    if "filament" not in laag:
        return None
    if re.search(r"2[.,]85|3[.,]0+\s*mm|\b3\s*mm\b", laag):
        return None  # andere diameter
    if re.search(r"random\s*colou?r|mystery|willekeurig|verrassing", laag):
        return None  # verrassingspakketten: geen vaste kleur, niet eerlijk te vergelijken
    if re.search(r"vacu[uü]m|opbergza|bewaarza|\bzakken\b", laag):
        return None  # opbergzakken voor filament
    if re.search(r"\bresin\b|\bhars\b|pellets?\b|granula(at|te)|\bmegapack\b|\*\s*\d{2,}\b|\b\d{1,2}\s*x\s*(re)?fill|\bkobra\b|\bace\s*2\b", laag):
        return None  # geen filament (hars, korrels), refill-multipacks of printerbundels
    if re.search(r"\b(printer|nozzle|dryer|droger|hotend|extruder|pen|spoolholder|spoelhouder|sample|proef)\b", laag) and not re.search(r"\d\s*(kg|g)\b", laag):
        return None
    gewicht = _gewicht_gram(titel) or (_gewicht_gram(extra) if extra else None)  # extra: omschrijving uit de feed
    if not gewicht:
        return None
    rollen, gewicht = _rollen(titel, gewicht)
    if gewicht > 20000:
        return None
    materiaal = next((m for patroon, m in MATERIALEN if re.search(patroon, titel, re.I)), None)
    if not materiaal:
        return None
    mat = bool(re.search(r"\bmat(t|te)?\b", titel, re.I))
    shore = re.search(r"\b(\d{2})\s*A\b", titel)
    kleurnaam = kleur.strip()
    zoek = (kleurnaam or titel).lower()
    hex_ = next((h for woorden, h in KLEUREN if any(w in zoek for w in woorden)), "#9aa0a6")

    if not merk:  # geen merk meegegeven: zoek een bekend merk in de titel, anders het eerste woord
        woorden = re.findall(r"[\w+-]+", titel)
        sleutels = [re.sub(r"[^a-z0-9]", "", w.lower()) for w in woorden]
        # per positie eerst het woordpaar ("Bambu Lab"), dan het woord: het eerste merk in de titel wint
        merk = next((MERKEN[k] for i in range(len(sleutels))
                     for k in (sleutels[i] + (sleutels[i + 1] if i + 1 < len(sleutels) else ""), sleutels[i]) if k in MERKEN), "")
        if not merk:
            eerste = woorden[0] if woorden else ""
            goed = re.fullmatch(r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ&+-]{2,}", eerste) and eerste.lower().strip("+-") not in GEEN_MERK
            merk = eerste if goed else "Overig"
    # "Silk - Cyaan" als kleur: het eerste deel hoort bij de naam
    extra = ""
    if " - " in kleurnaam:
        extra, kleurnaam = [x.strip() for x in kleurnaam.split(" - ", 1)]
    naam = re.split(r",(?!\d)", titel)[0]
    for m in {merk, merk_canon(merk)} - {""}:
        naam = re.sub(r"(?<![\w])" + re.escape(m) + r"(?![\w])", " ", naam, flags=re.I)
    naam = re.sub(r"\b1[.,]75\s*mm\b|\d+(?:[.,]\d+)?\s*(kg|g)\b|/", " ", naam, flags=re.I)
    naam = re.sub(r"\bfilaments?\s+3d\b|\b(3d[\s-]*)?(print(er|ing)[\s-]*)?filaments?\b|\b3d[\s-]*print(er|ing)\b|\(\s*(rfid)?\s*\)|\brfid\b", " ", naam, flags=re.I)
    if extra and extra.lower() not in naam.lower():
        naam = f"{naam} {extra}"
    if kleurnaam:
        naam = re.sub(re.escape(kleurnaam) + r"\s*$", "", naam.strip(), flags=re.I)
    naam = re.sub(r"\s+", " ", naam).strip(" -–") or materiaal
    if not kleurnaam:
        woorden = re.findall(r"[a-zà-ÿ]+", laag)
        gevonden = next((w for w in woorden for zoekw, _ in KLEUREN if w in zoekw), None)
        kleurnaam = gevonden.capitalize() if gevonden else "Zie winkel"
        if gevonden:
            naam = re.sub(r"\b" + re.escape(gevonden) + r"\b", " ", naam, flags=re.I)
            naam = re.sub(r"\s+", " ", naam).strip(" -–") or materiaal

    naam = re.sub(r"\s*\([^)]*$", "", naam)  # afgebroken "(..." aan het eind
    naam = re.sub(r"(\s*\|\s*)+", " ", naam)  # Fillamentum: "PETG HFFR | 750 g | 1.75"
    naam = re.sub(r"\b\d*\s*-?\s*deals?\b|\b1[.,]75\b", " ", naam, flags=re.I)  # Anycubic "10- Deals", losse "1.75"
    naam = re.sub(r"\(\s*refill\s*\)", " Refill ", naam, flags=re.I)  # "(Refill 1kg / 1.75mm)" -> "Refill" (filter op de site)
    naam = re.sub(r"\(\s*(spool|spoel)?\s*\)", " ", naam, flags=re.I)
    naam = re.sub(r"[™®]", " ", naam)
    naam = re.sub(r"^\s*\d{1,2}\s*[x×]\s|\*\s*\d{1,2}\b|\b\d{1,2}\s*[x×]\s*(?=\s|$)|\b\d{1,2}\s*-?\s*(pack|pak|pcs|stuks|rollen|rolls|spools)\b", " ", naam, flags=re.I)
    naam = re.sub(r"\(\s*\)", " ", naam)
    naam = re.sub(r"\[[^\]]*%[^\]]*\]|\(\s*-?\d+\s*%[^)]*\)", " ", naam)  # "[-28% OFF]", "(-50%)"
    naam = re.sub(r"\(?\b(new|old)\s+packaging\b\)?", " ", naam, flags=re.I)  # zelfde filament, andere doos
    if re.search(r"\brefill\b", naam, re.I):
        naam = re.sub(r"\bwith\s+spool\b", "+ spoel", naam, flags=re.I)  # Elegoo: navulling mét losse spoel
    else:
        naam = re.sub(r"\bwith\s+spool\b", " ", naam, flags=re.I)  # Bambu/Elegoo: gewone rol (tegenover "Refill")
    naam = re.sub(r"^\s*spool\s+|\s+spool\s*(?=\(|$)", " ", naam.strip(), flags=re.I)  # "Easy PLA Spool"
    naam = re.sub(r"\b(\w+)(\s+\1\b)+", r"\1", naam, flags=re.I)  # "Refill Refill"
    # bol-titels: reclamezinnen en de streepjes die overblijven na het weghalen van merk/gewicht/1.75 mm
    naam = re.sub(r"\b(morgen\s+in\s+huis|snelle\s+levering|voor\s+(en\s+|&\s+)?(3d|fdm)\b.*|voor\s*$)", " ", naam, flags=re.I)
    naam = re.sub(r"[-–\s]*\ben\s+3d[- ]?pen(s)?\b", " ", naam, flags=re.I)  # bol: "... voor 3D printers en 3D pen"
    naam = re.sub(r"\(\s*[-–\s]*\)", " ", naam)
    naam = re.sub(r"(\s*[-–]\s*){2,}", " – ", naam)
    naam = netjes(re.sub(r"\s+", " ", naam).strip(" -–")) or materiaal
    kleurnaam = kleur_nl(kleurnaam)
    p = {"brand": merk_canon(merk or titel.split()[0]), "name": naam, "material": materiaal,
         "color": hex_, "colorName": kleurnaam, "weight": gewicht}
    if mat:
        p["matte"] = True
    if rollen > 1:
        p["rollen"] = rollen
    if shore and materiaal in ("TPU", "TPE"):
        p["shore"] = shore.group(1) + "A"
    return p


_RUIS = r"\b(filament|3d|printing|printer|rfid|1[.,]75\s*mm|1[.,]75|mm|spool|spoel|the)\b"


def sleutel_van(p: dict) -> str:
    """Grove sleutel om hetzelfde filament bij winkels zonder EAN te herkennen: merk|naam|kleur|gewicht."""
    def norm(t):
        t = (t or "").lower()
        t = re.sub(r"\(.*?\)", " ", t)
        t = re.sub(_RUIS, " ", t)
        return re.sub(r"[^a-z0-9+]+", "", t)
    merk = norm(p.get("brand"))
    naam = norm(p.get("name"))
    if merk and naam.startswith(merk):
        naam = naam[len(merk):]
    return f"{merk}|{naam}|{norm(kleur_nl(p.get('colorName')))}|{p.get('weight')}"


_KORT_MATERIAAL = re.compile(r"^(PLA\+?|PETG|ABS|ASA|TPU|PA\d*|PC)(?:[ -]?(Basic|Basis|Plus|Lite|Pro|HF|CF))?", re.I)
_KORT_VARIANT = re.compile(r"\b(Matte?|Silk|Textuur|Texture|Metallic|Glitter|Marble|Marmer|Glow|Rainbow|Dual|Tri|Transparent|Translucent)\b", re.I)


def korte_naam(naam: str) -> str:
    """Joybuy zet reclametekst in de titel ('PLA-Basic - Hoge snelheid & kosteneffectief ...'). Hou het materiaal
    over, plus een eventueel variantwoord (Matte, Silk, Textuur ...); de kleur staat al in een eigen veld."""
    m = _KORT_MATERIAAL.match(naam.strip())
    if not m or len(naam.strip()) <= m.end() + 1:
        return naam
    rest = naam[m.end():]
    kort = m.group(0).replace(" -", "-").strip()
    if m.group(2) and "-" not in kort and " " not in kort:
        kort = f"{m.group(1)}-{m.group(2)}"
    kort = re.sub(r"\bBasis\b", "Basic", kort)  # Nederlandse spelling in titels, elders heet het Basic
    extra = [v.group(1).capitalize() for v in _KORT_VARIANT.finditer(rest[:40])]
    return " ".join([kort] + [e for e in dict.fromkeys(extra)]).strip()


def auto_producten(feeds: dict[str, dict], winkels: dict, bestaand: list[dict]) -> list[dict]:
    """Voegt alle filamenten uit feeds/catalogi met "auto_catalogus" toe die nog niet in de catalogus staan.
    Hetzelfde filament bij een tweede winkel (zelfde EAN of zelfde merk/naam/kleur/gewicht) wordt
    aan het bestaande product gekoppeld in plaats van dubbel toegevoegd."""
    gezien = {p["ean"].lstrip("0") for p in bestaand if p.get("ean")}
    per_sleutel: dict[str, dict] = {sleutel_van(p): p for p in bestaand}
    nieuw: list[dict] = []
    for sleutel, index in feeds.items():
        w = winkels.get(sleutel, {})
        if not w.get("auto_catalogus"):
            continue
        uniek = {id(a): a for a in index.values()}.values()
        teller = 0
        niet_herkend: list[str] = []
        al_bekend = 0
        for a in uniek:
            ean = a.get("ean", "").lstrip("0")
            if ean and ean in gezien:
                al_bekend += 1
                continue
            extra = a.get("omschrijving", "")
            std = winkels.get(sleutel, {}).get("standaard_gewicht")
            if std and not _gewicht_gram(a.get("title", "")) and not _gewicht_gram(extra):
                extra = f"{std} g"  # winkel zet het gewicht nergens in de feed (Coolblue: bijna altijd 1 kg)
            p = herken_filament(a.get("title", ""), a.get("categorie", ""), a.get("brand", ""), a.get("kleur", ""), extra)
            if not p:
                if len(niet_herkend) < 4:
                    niet_herkend.append(a.get("title", "")[:60] + " | cat: " + a.get("categorie", "")[:90])
                continue
            if w.get("naam_opschonen"):
                p["name"] = korte_naam(p["name"])
            sl = sleutel_van(p)
            if sl in per_sleutel:
                ander = per_sleutel[sl]
                if sleutel not in ander.setdefault("winkels", {}):
                    ander["winkels"][sleutel] = {"sleutel": sl}
                continue
            p["id"] = re.sub(r"[^a-z0-9]+", "-", f"auto-{sleutel}-{ean or a.get('feed_id')}".lower()).strip("-")
            p["auto"] = True
            if ean:
                p["ean"] = ean
                gezien.add(ean)
            # Ook bij andere feeds aanbieden als het EAN daar voorkomt
            p["winkels"] = {sleutel: ({} if ean else {"id": a.get("feed_id")})}
            for ander, idx in feeds.items():
                if ander != sleutel and ean and f"ean:{ean}" in idx:
                    p["winkels"][ander] = {}
            per_sleutel[sl] = p
            nieuw.append(p)
            teller += 1
            if teller >= w.get("auto_max", 2000):
                break
        if niet_herkend or al_bekend:
            print(f"  auto {sleutel}: {teller} nieuw, {al_bekend} al bekend (EAN), niet herkend o.a.: {niet_herkend}")
    return nieuw


# --------------------------------------------------------------------------------------
# Bron 2: productpagina's (JSON-LD / meta-tags)
# --------------------------------------------------------------------------------------

class _PaginaParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.jsonld: list[str] = []
        self.meta: dict[str, str] = {}
        self._in_ld = False
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "script" and a.get("type", "").lower() == "application/ld+json":
            self._in_ld, self._buf = True, []
        elif tag == "meta":
            sleutel = a.get("property") or a.get("itemprop") or a.get("name")
            if sleutel and "content" in a:
                self.meta.setdefault(sleutel.lower(), a["content"])
        elif a.get("itemprop") in ("price", "availability"):
            waarde = a.get("content") or a.get("href")
            if waarde:
                self.meta.setdefault(a["itemprop"], waarde)

    def handle_data(self, data):
        if self._in_ld:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._in_ld:
            self.jsonld.append("".join(self._buf))
            self._in_ld = False


def _producten_in(obj):
    if isinstance(obj, list):
        for x in obj:
            yield from _producten_in(x)
    elif isinstance(obj, dict):
        t = obj.get("@type")
        typen = t if isinstance(t, list) else [t]
        if "Product" in typen or "ProductGroup" in typen:
            yield obj
        for k in ("@graph", "hasVariant", "mainEntity", "itemListElement", "item"):
            if k in obj:
                yield from _producten_in(obj[k])


def _aanbiedingen(product: dict):
    offers = product.get("offers")
    if isinstance(offers, dict):
        offers = [offers]
    for o in offers or []:
        if not isinstance(o, dict):
            continue
        if o.get("@type") == "AggregateOffer" and "price" not in o:
            yield {"price": o.get("lowPrice"), "availability": o.get("availability")}
        else:
            prijs, munt = o.get("price"), o.get("priceCurrency")
            spec = o.get("priceSpecification")
            if prijs is None and spec:  # WooCommerce: priceSpecification als object of lijst
                specs = spec if isinstance(spec, list) else [spec]
                s0 = next((x for x in specs if isinstance(x, dict) and x.get("price") is not None), None)
                if s0:
                    prijs, munt = s0.get("price"), munt or s0.get("priceCurrency")
            yield {"price": prijs, "availability": o.get("availability"), "currency": munt}


def lees_pagina(html: str, ean: str | None = None) -> dict:
    """Haalt prijs en voorraad uit een productpagina. Gooit ValueError als er geen prijs is."""
    p = _PaginaParser()
    p.feed(html)
    kandidaten = []
    for blok in p.jsonld:
        try:
            data = json.loads(blok.strip())
        except json.JSONDecodeError:
            continue
        for prod in _producten_in(data):
            gtin = str(prod.get("gtin13") or prod.get("gtin") or prod.get("ean") or "").lstrip("0")
            for o in _aanbiedingen(prod):
                prijs = parse_prijs(o.get("price"))
                if prijs and (o.get("currency") in (None, "", "EUR")):
                    kandidaten.append((gtin, prijs, parse_voorraad(o.get("availability"))))
    if kandidaten:
        if ean:
            passend = [k for k in kandidaten if k[0] == ean.lstrip("0")]
            if passend:
                kandidaten = passend
        _, prijs, voorraad = min(kandidaten, key=lambda k: k[1])
        return {"price": prijs, "stock": voorraad, "bron": "json-ld"}

    prijs = parse_prijs(p.meta.get("product:price:amount") or p.meta.get("og:price:amount") or p.meta.get("price"))
    if prijs:
        voorraad = parse_voorraad(p.meta.get("product:availability") or p.meta.get("og:availability") or p.meta.get("availability"))
        return {"price": prijs, "stock": voorraad, "bron": "meta"}
    raise ValueError("geen prijs gevonden op de pagina")


# --------------------------------------------------------------------------------------
# Bron 3: hele webshop zonder feed (Shopify, sitemap, categoriepagina's)
# --------------------------------------------------------------------------------------

_DIAM_GEW = re.compile(r"(\d[.,]\d+\s*mm|\d+(?:[.,]\d+)?\s*(kg|g)\b|refill|spool|spoel|rfid|with spool|without spool)", re.I)


def _schoon_kleur(k: str) -> str:
    k = (k or "").replace("（", "(").replace("）", ")")
    k = re.sub(r"\(.*?\)|#?[0-9A-F]{6}\b", " ", k or "")
    return re.sub(r"\s+", " ", k).strip(" -–/")


def _splits_titel(titel: str) -> tuple[str, str]:
    """"PLA - OFF Black" -> ("PLA", "OFF Black"); laat staan als het rechterdeel een gewicht/diameter is."""
    q = re.match(r'^(.*?)\s*["“„](.+?)["”]\s*(.*)$', titel)
    if q and len(q.group(2)) <= 40:  # Fillamentum: 'PLA Extrafill "Marrakesh Red"'
        return f"{q.group(1)} {q.group(3)}".strip(), _schoon_kleur(q.group(2))
    if " - " in titel:
        links, rechts = titel.rsplit(" - ", 1)
        if not _DIAM_GEW.search(rechts) and len(rechts) <= 40:
            return links.strip(), _schoon_kleur(rechts)
    return titel, ""


def _aanbod(index: dict, a: dict) -> None:
    """Zet een aanbieding in de index onder EAN, id en (als het een filament is) de grove sleutel.
    a["max_kg"]: hogere prijs per kilo is vrijwel zeker een verkeerd gewicht (bundel als 1 kg) en wordt overgeslagen."""
    if a.get("max_kg"):
        p = herken_filament(a["title"], a.get("categorie", ""), a.get("brand", ""), a.get("kleur", ""))
        if p and a["price"] / p["weight"] * 1000 > a["max_kg"]:
            return
    if a.get("ean"):
        index[f"ean:{a['ean'].lstrip('0')}"] = a
    index[f"id:{a['feed_id']}"] = a
    p = herken_filament(a["title"], a.get("categorie", ""), a.get("brand", ""), a.get("kleur", ""))
    if p:
        index.setdefault(f"sleutel:{sleutel_van(p)}", a)


def _shopify(w: dict, ophaler: "Ophaler") -> dict:
    basis = w["url"].rstrip("/")
    index: dict[str, dict] = {}
    for pagina in range(1, w.get("max_paginas", 20) + 1):
        data = json.loads(ophaler.haal(f"{basis}/products.json?limit=250&page={pagina}").decode("utf-8"))
        producten = data.get("products", [])
        if not producten:
            break
        for pr in producten:
            if w.get("titel_uitsluiten") and re.search(w["titel_uitsluiten"], pr.get("title", ""), re.I):
                continue
            opties = [o.get("name", "") for o in pr.get("options", [])]
            kleur_i = next((i for i, n in enumerate(opties) if re.search(r"kleur|colou?r|farbe", n, re.I)), None)
            tags = pr.get("tags", [])
            categorie = " ".join([pr.get("product_type", ""), " ".join(tags) if isinstance(tags, list) else str(tags), w.get("categorie_extra", "")])
            basis_titel, titel_kleur = _splits_titel(pr.get("title", ""))
            for v in pr.get("variants", []):
                waarden = [v.get(f"option{i + 1}") or "" for i in range(len(opties))]
                kleur = _schoon_kleur(waarden[kleur_i]) if kleur_i is not None and kleur_i < len(waarden) else ""
                overig = [x for i, x in enumerate(waarden) if i != kleur_i and x and x.lower() != "default title"]
                if not kleur:
                    kleur = titel_kleur
                    # zonder kleuroptie: een optie die geen gewicht/diameter is, is meestal de kleur
                    if not kleur:
                        kandidaat = [x for x in overig if not _DIAM_GEW.search(x)]
                        if len(kandidaat) == 1:
                            kleur = _schoon_kleur(kandidaat[0])
                            overig.remove(kandidaat[0])
                prijs = parse_prijs(v.get("price"))
                if not prijs:
                    continue
                if w.get("variant_uitsluiten") and re.search(w["variant_uitsluiten"], " ".join(waarden), re.I):
                    continue  # bv. regio-varianten die niet naar ons land leveren
                titel = f"{basis_titel} {' '.join(_zonder_dubbel(basis_titel, overig) if w.get('dubbele_opties_weg') else overig)}".strip()
                if not any(re.search(pat, titel, re.I) for pat, _ in MATERIALEN) and any(re.search(pat, pr.get("title", ""), re.I) for pat, _ in MATERIALEN):
                    # _splits_titel haalde het materiaal weg ("Kleur - rPETG"): volledige producttitel terug
                    titel = f"{pr.get('title', '')} {' '.join(overig)}".strip()
                if w.get("standaard_gewicht") and not _gewicht_gram(titel):
                    titel += f" {w['standaard_gewicht']}g"  # winkel noemt geen gewicht: standaard (meestal 1 kg)
                _aanbod(index, {
                    "price": prijs,
                    "stock": bool(v.get("available", True)),
                    "url": f"{basis}/products/{pr.get('handle')}?variant={v.get('id')}",
                    "ship": None,
                    "title": titel,
                    "ean": str(v.get("barcode") or "").strip() if re.fullmatch(r"\d{8,14}", str(v.get("barcode") or "").strip()) else "",
                    "feed_id": str(v.get("id")),
                    "brand": w.get("merk") or pr.get("vendor", ""),
                    "kleur": kleur,
                    "categorie": categorie, "max_kg": w.get("max_prijs_per_kg"),
                })
    return index


def _zonder_dubbel(basis_titel: str, opties: list) -> list:
    """Laat optiewaarden weg (of kort ze in) die al in de producttitel staan,
    bv. titel 'PLA Silk+ Filament' met optie 'PLA Silk' -> niets extra."""
    def n(t):
        return re.sub(r"[^a-z0-9 ]", "", t.lower().replace("+", " ")).split()
    titel_w = n(basis_titel)
    uit = []
    for x in opties:
        woorden = n(x)
        if not woorden:
            continue
        i = 0
        while i < len(woorden) and woorden[i] in titel_w:
            i += 1
        if i == len(woorden):
            continue
        rest = x.split()[i:] if i else x.split()
        uit.append(" ".join(rest))
    return uit


def _eigenschap(prod: dict, *namen: str) -> str:
    for e in prod.get("additionalProperty") or []:
        if isinstance(e, dict) and str(e.get("name", "")).lower() in namen:
            return str(e.get("value", ""))
    return ""


def _uit_jsonld(html: str, pagina_url: str, w: dict, index: dict) -> int:
    """Leest alle Product-blokken (ook varianten en ItemLists) van een pagina in de index."""
    p = _PaginaParser()
    p.feed(html)
    teller = 0
    for blok in p.jsonld:
        try:
            data = json.loads(blok.strip())
        except json.JSONDecodeError:
            continue
        groepen = {}
        for prod in _producten_in(data):
            t = prod.get("@type")
            typen = t if isinstance(t, list) else [t]
            if "ProductGroup" in typen:
                for var in prod.get("hasVariant") or []:
                    if isinstance(var, dict):
                        groepen[id(var)] = prod
                continue
            groep = groepen.get(id(prod), {})
            aanb = [o for o in _aanbiedingen(prod) if parse_prijs(o.get("price")) and o.get("currency") in (None, "", "EUR")]
            if not aanb:
                continue
            beste = min(aanb, key=lambda o: parse_prijs(o["price"]))
            offers = prod.get("offers")
            offer_url = (offers[0] if isinstance(offers, list) and offers else offers or {}).get("url") if isinstance(offers, (list, dict)) else None
            merk = prod.get("brand") or groep.get("brand") or {}
            merk = merk.get("name", "") if isinstance(merk, dict) else str(merk)
            naam = str(prod.get("name", ""))
            delen = [d.strip() for d in naam.split(" / ")]
            basis, kleur = _splits_titel(delen[0])
            kleur = kleur or _schoon_kleur(_eigenschap(prod, "kleur", "color", "colour", "farbe") or str(prod.get("color") or ""))
            gewicht = _eigenschap(prod, "gewicht", "weight", "netto gewicht", "inhoud")
            titel = " ".join([basis] + delen[1:] + ([gewicht] if gewicht and not _gewicht_gram(naam) else []))
            gtin = str(prod.get("gtin13") or prod.get("gtin") or prod.get("ean") or "").strip()
            if not gtin and re.fullmatch(r"(mpn:|gtin:|ean:)?\d{8,14}", str(prod.get("productID") or "")):
                gtin = str(prod["productID"]).split(":")[-1]  # IdoSell: "mpn:5903175657015"
            _aanbod(index, {
                "price": parse_prijs(beste["price"]),
                "stock": parse_voorraad(beste.get("availability")) is not False,
                "url": urllib.parse.urljoin(pagina_url, offer_url or prod.get("url") or pagina_url),
                "ship": None,
                "title": titel,
                "ean": gtin if re.fullmatch(r"\d{8,14}", gtin) else "",
                "feed_id": str(prod.get("sku") or offer_url or prod.get("url") or naam),
                "brand": w.get("merk") or merk,
                "kleur": kleur,
                "categorie": " ".join([_eigenschap(prod, "materiaal", "material"), w.get("categorie_extra", "")]),
            })
            teller += 1
    return teller


def _sitemap_urls(w: dict, ophaler: "Ophaler") -> list[str]:
    te_doen = list(w["sitemaps"] if isinstance(w.get("sitemaps"), list) else [w["sitemap"]])
    urls: list[str] = []
    gezien = set()
    while te_doen:
        sm = te_doen.pop(0)
        if sm in gezien:
            continue
        gezien.add(sm)
        tekst = ophaler.haal(sm).decode("utf-8", "replace")
        locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", tekst)
        if "<sitemapindex" in tekst:
            filt = w.get("sitemap_filter", "product")
            te_doen += [l for l in locs if re.search(filt, l, re.I)]
        else:
            urls += locs
    patroon = re.compile(w.get("url_filter", "filament|pla|petg|tpu"), re.I)
    uitsluiten = re.compile(w["url_uitsluiten"], re.I) if w.get("url_uitsluiten") else None
    gekozen = [u for u in dict.fromkeys(urls) if patroon.search(u) and not (uitsluiten and uitsluiten.search(u))]
    return gekozen[: w.get("max_paginas", 600)]


def _magento_config(html: str) -> dict | None:
    """Haalt het "jsonConfig"-blok (configureerbaar product met varianten) uit een Magento-pagina."""
    i = html.find('"jsonConfig"')
    if i < 0:
        return None
    start = html.find("{", i + 12)
    try:
        cfg, _ = json.JSONDecoder().raw_decode(html, start)
    except (ValueError, json.JSONDecodeError):
        return None
    return cfg if isinstance(cfg, dict) else None


def _uit_magento(html: str, pagina_url: str, w: dict, index: dict) -> int:
    """Magento-winkels zonder JSON-LD: varianten (kleuren) en prijzen uit jsonConfig.
    Gewicht staat vaak niet op de pagina; dan geldt w["standaard_gewicht"] (gram)."""
    m = re.search(r"<h1[^>]*>([\s\S]*?)</h1>", html)
    kop = re.sub(r"<[^>]+>|\s+", " ", m.group(1)).strip() if m else ""
    if not kop:
        m = re.search(r'property="og:title" content="([^"]+)"', html)
        kop = m.group(1).strip() if m else ""
    kop = re.sub(r"(?i)(\d)\s*(kg)(?=\d)", r"\1\2 ", kop)  # "PLA+5KG1.75MM" -> "PLA+5KG 1.75MM"
    kop = re.sub(r"/\s*(\d{3,5})\s*$", r" \1g", kop)  # colorFabb: "PLA/PHA WHITE 1.75 / 750" -> "... 750g"
    kop = re.sub(r"\b1\.75\b(?!\s*mm)", "1.75mm", kop)
    if not kop or (w.get("titel_uitsluiten") and re.search(w["titel_uitsluiten"], kop, re.I)):
        return 0
    merk = w.get("merk", "")
    titel = kop if not merk or merk.lower() in kop.lower() else f"{merk} {kop}"
    if not _gewicht_gram(titel) and w.get("standaard_gewicht"):
        titel += f" {w['standaard_gewicht']}g"
    if not re.search(r"\d[.,]\d+\s*mm", titel, re.I):
        titel += " 1.75mm"
    cfg = _magento_config(html)
    teller = 0
    if not cfg:  # enkelvoudig product (elke kleur/maat een eigen pagina): prijs incl. btw
        prijs = re.search(r'data-price-amount="([\d.]+)"[^>]*data-price-type="finalPrice"', html) or \
            re.search(r'product:price:amount" content="([^"]+)"', html)
        munt = re.search(r'product:price:currency" content="([^"]+)"', html)
        if prijs and parse_prijs(prijs.group(1)) and (not munt or munt.group(1) == "EUR"):
            if re.search(r'class="stock (un)?available', html):
                op_voorraad = 'class="stock available' in html
            else:
                op_voorraad = not re.search(r"out of stock|nicht vorrätig|uitverkocht", html, re.I)
            ean = re.search(r'"gtin\d*"\s*:\s*"?(\d{8,14})', html) or re.search(r"\bean\b[^0-9<]{0,40}(\d{13})\b", html, re.I)
            _aanbod(index, {"price": round(parse_prijs(prijs.group(1)), 2), "stock": op_voorraad,
                            "url": pagina_url, "ship": None, "title": titel, "ean": ean.group(1) if ean else "",
                            "feed_id": pagina_url, "brand": merk, "kleur": "", "categorie": w.get("categorie_extra", "")})
            teller = 1
        return teller
    kleur_attr = next((a for a in (cfg.get("attributes") or {}).values() if re.search(r"colou?r|kleur|farbe", f"{a.get('code')} {a.get('label')}", re.I)), None)
    if not kleur_attr:
        return 0
    verkoopbaar = set()
    for opties in (cfg.get("salable") or {}).values():
        for kinderen in (opties or {}).values():
            verkoopbaar.update(str(k) for k in kinderen)
    prijzen = cfg.get("optionPrices") or {}
    skus = cfg.get("sku") or {}
    gram = _gewicht_gram(titel) or 1000
    max_kg = w.get("max_prijs_per_kg")  # eSUN EU zet niet-leverbare producten op een nepprijs (€87,99 / €99,99)
    for optie in kleur_attr.get("options") or []:
        for kind in optie.get("products") or []:
            kind = str(kind)
            prijs = parse_prijs(((prijzen.get(kind) or {}).get("finalPrice") or {}).get("amount"))
            if not prijs or (max_kg and prijs / gram * 1000 > max_kg):
                continue
            _aanbod(index, {
                "price": prijs,
                "stock": kind in verkoopbaar if cfg.get("salable") is not None else True,
                "url": pagina_url, "ship": None, "title": titel, "ean": "",
                "feed_id": str(skus.get(kind) or f"{pagina_url}#{kind}"),
                "brand": merk, "kleur": _schoon_kleur(str(optie.get("label", ""))).title(),
                "categorie": w.get("categorie_extra", ""),
            })
            teller += 1
    return teller


def _uit_woocommerce(html: str, pagina_url: str, w: dict, index: dict) -> int:
    """WooCommerce-producten met varianten: data-product_variations (prijs incl. btw, voorraad, sku)
    plus de labels uit de keuzelijsten, zodat "1-kg-en" weer "1 kg" wordt."""
    m = re.search(r'data-product_variations="([^"]*)"', html)
    if not m:
        return _uit_jsonld(html, pagina_url, w, index)  # enkelvoudig product: JSON-LD
    try:
        varianten = json.loads(html_lib.unescape(m.group(1)))
    except json.JSONDecodeError:
        return 0
    if not isinstance(varianten, list):
        return 0
    k = re.search(r"<h1[^>]*>([\s\S]*?)</h1>", html)
    kop = html_lib.unescape(re.sub(r"<[^>]+>|\s+", " ", k.group(1))).strip() if k else ""
    if not kop or (w.get("titel_uitsluiten") and re.search(w["titel_uitsluiten"], kop, re.I)):
        return 0
    labels: dict[str, dict[str, str]] = {}
    for naam, blok in re.findall(r'<select[^>]*name="(attribute_[^"]+)"([\s\S]*?)</select>', html):
        labels[naam] = {v: html_lib.unescape(t).strip() for v, t in re.findall(r'<option[^>]*value="([^"]+)"[^>]*>([^<]*)<', blok)}
    merk = w.get("merk", "")
    teller = 0
    for v in varianten:
        if not isinstance(v, dict):
            continue
        prijs = parse_prijs(v.get("display_price"))
        if not prijs:
            continue
        kleur, rest = "", []
        for attr, waarde in (v.get("attributes") or {}).items():
            tekst = labels.get(attr, {}).get(waarde) or re.sub(r"[-_]", " ", re.sub(r"-(en|de|nl)$", "", str(waarde)))
            tekst = re.sub(r"(\d),(\d)", r"\1.\2", tekst)  # "2,85 mm" -> "2.85 mm"
            if re.search(r"colou?r|kleur|farbe|kolor", attr, re.I):
                kleur = _schoon_kleur(tekst)
            elif tekst:
                rest.append(tekst)
        titel = " ".join([kop if not merk or merk.lower() in kop.lower() else f"{merk} {kop}"] + rest)
        if w.get("standaard_gewicht") and not _gewicht_gram(titel):
            titel += f" {w['standaard_gewicht']}g"
        sku = str(v.get("sku") or v.get("variation_id") or "")
        _aanbod(index, {
            "price": prijs, "stock": bool(v.get("is_in_stock", True)),
            "url": f"{pagina_url}{'&' if '?' in pagina_url else '?'}" + urllib.parse.urlencode(v.get("attributes") or {}),
            "ship": None, "title": titel, "ean": "", "feed_id": sku or f"{pagina_url}#{v.get('variation_id')}",
            "brand": merk, "kleur": kleur, "categorie": w.get("categorie_extra", ""),
        })
        teller += 1
    return teller


class BolApi:
    """Marketing Catalog API van bol (voor affiliates). Inloggen met client credentials;
    een token is ~5 minuten geldig en wordt hergebruikt."""
    TOKEN_URL = "https://login.bol.com/token?grant_type=client_credentials"
    BASIS = "https://api.bol.com/marketing/catalog/v1"

    def __init__(self, client_id: str, secret: str, ophaler: "Ophaler"):
        self.sleutel = base64.b64encode(f"{client_id}:{secret}".encode()).decode()
        self.ophaler = ophaler
        self.token, self.tot = "", 0.0

    def _token(self) -> str:
        if time.time() < self.tot - 30:
            return self.token
        req = urllib.request.Request(self.TOKEN_URL, data=b"", method="POST", headers={
            "Authorization": f"Basic {self.sleutel}", "Accept": "application/json", "Content-Length": "0"})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            d = json.loads(r.read().decode("utf-8"))
        self.token, self.tot = d["access_token"], time.time() + int(d.get("expires_in", 299))
        return self.token

    def zoek(self, term: str, pagina: int, per_pagina: int = 50) -> dict:
        q = urllib.parse.urlencode({"search-term": term, "country-code": "NL", "page": pagina,
                                    "page-size": per_pagina, "include-offer": "true", "include-image": "false"})
        wacht = self.ophaler.vertraging - (time.time() - self.ophaler._laatst.get("api.bol.com", 0))
        if wacht > 0:
            time.sleep(min(wacht, 1.0))
        req = urllib.request.Request(f"{self.BASIS}/products/search?{q}", headers={
            "Authorization": f"Bearer {self._token()}", "Accept": "application/json",
            "Accept-Language": "nl-NL", "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return json.loads(r.read().decode("utf-8"))
        finally:
            self.ophaler._laatst["api.bol.com"] = time.time()


def _bol(w: dict, ophaler: "Ophaler") -> dict:
    cid, geheim = os.environ.get(w.get("client_id_env", "BOL_CLIENT_ID")), os.environ.get(w.get("secret_env", "BOL_CLIENT_SECRET"))
    if not cid or not geheim:
        raise RuntimeError("nog geen bol API-sleutel (secrets BOL_CLIENT_ID en BOL_CLIENT_SECRET)")
    api = BolApi(cid, geheim, ophaler)
    index: dict[str, dict] = {}
    for term in w.get("zoektermen", ["pla filament", "petg filament", "tpu filament"]):
        for pagina in range(1, w.get("max_paginas", 8) + 1):
            data = api.zoek(term, pagina)
            resultaten = data.get("results") or data.get("products") or []
            if not resultaten:
                break
            for pr in resultaten:
                offer = pr.get("offer") or {}
                prijs = parse_prijs(offer.get("price"))
                ean = str(pr.get("ean") or "").strip()
                if not prijs or not ean:
                    continue
                titel = str(pr.get("title") or "")
                _aanbod(index, {
                    "price": prijs, "stock": True, "url": pr.get("url") or f"https://www.bol.com/nl/nl/s/?searchtext={ean}",
                    "ship": None, "title": titel, "ean": ean, "feed_id": ean,
                    "brand": "", "kleur": "", "categorie": "filament" if "filament" in term else "",
                    "max_kg": w.get("max_prijs_per_kg"),
                })
            if len(resultaten) < 50:
                break
    return index


def _woo_store(w: dict, ophaler: "Ophaler") -> dict:
    """WooCommerce Store API (/wp-json/wc/store/v1/products): 100 producten per verzoek,
    prijzen in centen zoals in de winkel getoond (incl. btw), voorraad, sku en categorieën."""
    basis = w["url"].rstrip("/")
    index: dict[str, dict] = {}
    for pagina in range(1, w.get("max_paginas", 30) + 1):
        ruw = ophaler.haal(f"{basis}/wp-json/wc/store/v1/products?per_page=100&page={pagina}")
        try:
            producten = json.loads(ruw.decode("utf-8", "replace"))
        except json.JSONDecodeError:
            raise ValueError(f"geen JSON van de Store API (pagina {pagina}): {ruw[:120]!r}")
        if not isinstance(producten, list) or not producten:
            break
        for pr in producten:
            naam = html_lib.unescape(pr.get("name") or "")
            if not naam or (w.get("titel_uitsluiten") and re.search(w["titel_uitsluiten"], naam, re.I)):
                continue
            prijzen = pr.get("prices") or {}
            try:
                prijs = int(prijzen.get("price")) / 10 ** int(prijzen.get("currency_minor_unit", 2))
            except (TypeError, ValueError):
                continue
            if not prijs or (prijzen.get("currency_code") and prijzen["currency_code"] != "EUR"):
                continue
            categorie = " ".join([c.get("name", "") for c in pr.get("categories", [])] + [w.get("categorie_extra", "")])
            basis_titel, kleur = _splits_titel(naam)
            _aanbod(index, {
                "price": round(prijs, 2),
                "stock": bool(pr.get("is_in_stock", True)),
                "url": pr.get("permalink") or basis,
                "ship": None,
                "title": naam,
                "ean": "",
                "feed_id": str(pr.get("sku") or pr.get("id")),
                "brand": w.get("merk", ""),
                "kleur": kleur,
                "categorie": categorie, "max_kg": w.get("max_prijs_per_kg"),
            })
        if len(producten) < 100:
            break
    if not index:
        raise ValueError("Store API gaf geen producten")
    return index


def _zoek_urls(w: dict, ophaler: "Ophaler") -> list[str]:
    """Productlinks uit de zoekresultaten van een winkel (voor winkels zonder feed of sitemap).
    w["zoekpaginas"]: URL's met {pagina}; w["link_patroon"]: regex voor productpaden;
    w["zoek_max"]: hoeveel resultaatpagina's per zoekterm (standaard 6)."""
    patroon = re.compile(w["link_patroon"])
    filter_ = re.compile(w.get("url_filter", "filament"), re.I)
    uitsluiten = re.compile(w["url_uitsluiten"], re.I) if w.get("url_uitsluiten") else None
    gezien: dict[str, None] = {}
    for zoek in w["zoekpaginas"]:
        for n in range(1, w.get("zoek_max", 6) + 1):
            try:
                html = ophaler.haal(zoek.format(pagina=n)).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                break
            nieuw = 0
            for pad in patroon.findall(html):
                url = urllib.parse.urljoin(w["url"], pad)
                if url not in gezien and filter_.search(url) and not (uitsluiten and uitsluiten.search(url)):
                    gezien[url] = None
                    nieuw += 1
            if not nieuw:
                break
    return list(gezien)[: w.get("max_paginas", 400)]


def lees_catalogus(w: dict, ophaler: "Ophaler") -> tuple[dict, str]:
    """Geeft (index, samenvatting) terug voor een winkel van type "catalogus"."""
    methode = w.get("methode")
    if methode == "woo_store":
        index = _woo_store(w, ophaler)
        return index, f"{len({id(a) for a in index.values()})} producten (WooCommerce Store API)"
    if methode == "bol":
        index = _bol(w, ophaler)
        return index, f"{len({id(a) for a in index.values()})} producten (bol API)"
    if methode == "shopify":
        index = _shopify(w, ophaler)
        return index, f"{len({id(a) for a in index.values()})} varianten (shopify)"
    index: dict[str, dict] = {}
    lezer = {"magento": _uit_magento, "woocommerce": _uit_woocommerce}.get(w.get("pagina_type"), _uit_jsonld)
    if methode == "sitemap":
        paginas = _sitemap_urls(w, ophaler)
        if not paginas:
            raise ValueError("sitemap gaf geen bruikbare productpagina's (geblokkeerd of ander formaat?)")
    elif methode == "categorie":
        paginas = list(w["paginas"])
    elif methode == "zoek":
        paginas = _zoek_urls(w, ophaler)
        if not paginas:
            raise ValueError("zoekpagina's gaven geen productlinks (geblokkeerd of ander formaat?)")
    else:
        raise ValueError(f"onbekende catalogusmethode {methode}")
    fouten = 0
    for url in paginas:
        try:
            lezer(ophaler.haal(url).decode("utf-8", "replace"), url, w, index)
        except Exception:  # noqa: BLE001
            fouten += 1
    return index, f"{len(paginas)} pagina's, {len({id(a) for a in index.values()})} producten" + (f", {fouten} mislukt" if fouten else "")


# --------------------------------------------------------------------------------------
# Affiliate-links
# --------------------------------------------------------------------------------------

def affiliate_url(url: str, winkel: dict) -> str:
    """Zet een gewone winkel-URL om in een affiliate-link volgens winkels.json."""
    sjabloon = winkel.get("affiliate_sjabloon")
    if not url or not sjabloon or not winkel.get("affiliate"):
        return url
    waarden = {k: os.environ.get(v, "") for k, v in winkel.get("affiliate_env", {}).items()}
    if any(not v for v in waarden.values()):
        return url  # nog geen ID ingesteld: gewone link
    waarden["url"] = urllib.parse.quote(url, safe="")
    waarden["url_raw"] = url
    return sjabloon.format(**waarden)


# --------------------------------------------------------------------------------------
# Hoofdprogramma
# --------------------------------------------------------------------------------------

def laad_json(pad: Path, standaard=None):
    try:
        return json.loads(pad.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return standaard


def schrijf_geschiedenis(history_pad: Path, uit: Path, nu: datetime, dagen: int = 90) -> dict:
    """Maakt uit history.csv een klein bestand voor de grafiek op de site:
    per product per dag de laagste prijs (op voorraad als dat kan) en bij welke winkel."""
    grens = (nu.date() - timedelta(days=dagen)).isoformat()
    per: dict[str, dict[str, tuple]] = {}
    with history_pad.open(newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("datum", "") < grens:
                continue
            try:
                prijs = float(r["prijs"])
            except (KeyError, ValueError):
                continue
            voorraad = r.get("voorraad") == "1"
            dag = per.setdefault(r["product"], {})
            # sorteer: eerst op voorraad, dan op prijs
            kandidaat = (not voorraad, prijs, r["winkel"])
            if r["datum"] not in dag or kandidaat < dag[r["datum"]]:
                dag[r["datum"]] = kandidaat
    data = {
        "updated": nu.isoformat(timespec="seconds"),
        "dagen": dagen,
        "p": {pid: [[d, round(v[1], 2), v[2]] for d, v in sorted(dag.items())] for pid, dag in per.items()},
    }
    tmp = uit.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(uit)
    return data


def bewaar_oude_aanbiedingen(uit_producten: list, vorige: dict, mislukt: set, nu: datetime) -> int:
    """Als een hele catalogus mislukt (of leeg terugkomt), blijven de aanbiedingen van de vorige run
    staan (hoogstens MAX_DAGEN_OUD dagen oud, gemarkeerd als "stale"). Zo valt een winkel niet
    weg door een tijdelijke storing (HTML i.p.v. JSON, 403, time-out). Geeft het aantal terug."""
    if not mislukt:
        return 0
    per_id = {p["id"]: p for p in uit_producten}
    teller = 0
    for prod in vorige.get("products", []):
        for o in prod.get("offers", []):
            if o.get("shop") not in mislukt or not o.get("checked"):
                continue
            try:
                leeftijd = nu - datetime.fromisoformat(o["checked"])
            except ValueError:
                continue
            if leeftijd > timedelta(days=MAX_DAGEN_OUD):
                continue
            doel = per_id.get(prod["id"])
            if doel is None:
                doel = {k: v for k, v in prod.items() if k != "offers"} | {"offers": []}
                uit_producten.append(doel)
                per_id[prod["id"]] = doel
            if any(x.get("shop") == o["shop"] for x in doel["offers"]):
                continue
            doel["offers"].append({**o, "stale": True})
            teller += 1
    return teller


def draai(winkels_pad: Path, producten_pad: Path, uit_pad: Path, history_pad: Path | None,
          droog: bool = False, ophaler: Ophaler | None = None, nu: datetime | None = None) -> dict:
    winkels = laad_json(winkels_pad)
    producten = laad_json(producten_pad)
    vorige = laad_json(uit_pad, {}) or {}
    ophaler = ophaler or Ophaler()
    nu = nu or datetime.now(TZ)
    nu_iso = nu.isoformat(timespec="seconds")

    # Oude prijzen bewaren voor als een winkel tijdelijk niet bereikbaar is
    oud: dict[tuple[str, str], dict] = {}
    for prod in vorige.get("products", []):
        for o in prod.get("offers", []):
            oud[(prod["id"], o["shop"])] = o

    # Feeds één keer per winkel inladen
    feeds: dict[str, dict] = {}
    rapport = {"ok": 0, "oud": 0, "mislukt": [], "feeds": {}}
    for sleutel, w in winkels.items():
        if w.get("type") != "feed" or w.get("actief") is False:
            continue
        url = os.environ.get(w.get("feed_env", ""), "") or w.get("feed_url", "")
        if not url:
            rapport["feeds"][sleutel] = "geen feed-URL ingesteld (" + w.get("feed_env", "?") + ")"
            continue
        try:
            feeds[sleutel] = lees_feed(ophaler.haal(url, robots=False), w["kolommen"])
            rapport["feeds"][sleutel] = f"{len(feeds[sleutel])} regels"
        except Exception as e:  # noqa: BLE001
            rapport["feeds"][sleutel] = f"mislukt: {e}"

    # Webshops zonder feed: hele assortiment inlezen. Elke winkel is een andere server, dus
    # ze lopen naast elkaar (per server blijft de wachttijd tussen verzoeken gelden).
    catalogi = [(k, w) for k, w in winkels.items() if w.get("type") == "catalogus" and w.get("actief") is not False]

    def _lees(item):
        sleutel, w = item
        try:
            return sleutel, lees_catalogus(w, ophaler), None
        except Exception as e:  # noqa: BLE001
            return sleutel, None, e

    with ThreadPoolExecutor(max_workers=max(1, min(8, len(catalogi)))) as pool:
        resultaten = list(pool.map(_lees, catalogi))  # map houdt de volgorde van winkels.json aan
    mislukte_catalogi: set[str] = set()
    for sleutel, res, fout in resultaten:
        if fout is not None:
            rapport["feeds"][sleutel] = f"mislukt: {fout}"
            mislukte_catalogi.add(sleutel)
        else:
            feeds[sleutel], rapport["feeds"][sleutel] = res
            if not feeds[sleutel]:  # leeg terug: behandelen als storing
                mislukte_catalogi.add(sleutel)

    for prod in producten:
        prod["brand"] = merk_canon(prod.get("brand", ""))

    # Catalogusproducten met een EAN ook vergelijken bij elke feed waarin dat EAN voorkomt
    for prod in producten:
        ean = (prod.get("ean") or "").lstrip("0")
        if not ean:
            continue
        for sleutel, idx in feeds.items():
            if sleutel not in prod.setdefault("winkels", {}) and f"ean:{ean}" in idx:
                prod["winkels"][sleutel] = {}
    # ... en zonder EAN op merk/naam/kleur/gewicht bij winkels zonder feed
    for prod in producten:
        sl = sleutel_van(prod)
        for sleutel, idx in feeds.items():
            if winkels.get(sleutel, {}).get("type") == "catalogus" and sleutel not in prod.setdefault("winkels", {}) and f"sleutel:{sl}" in idx:
                prod["winkels"][sleutel] = {"sleutel": sl}

    # Alle overige filamenten uit de feeds automatisch toevoegen
    auto = auto_producten(feeds, winkels, producten)
    rapport["auto"] = len(auto)
    producten = producten + auto

    uit_producten = []
    history_rijen = []
    for prod in producten:
        aanbiedingen = []
        for sleutel, cfg in prod.get("winkels", {}).items():
            w = winkels.get(sleutel)
            if not w or w.get("actief") is False:
                continue
            try:
                if w["type"] in ("feed", "catalogus"):
                    if sleutel not in feeds:
                        raise RuntimeError("feed niet beschikbaar")
                    zoek = [f"id:{cfg['id']}"] if cfg.get("id") else []
                    if cfg.get("sleutel"):
                        zoek.append(f"sleutel:{cfg['sleutel']}")
                    if prod.get("ean"):
                        zoek.append(f"ean:{prod['ean'].lstrip('0')}")
                    treffer = next((feeds[sleutel][k] for k in zoek if k in feeds[sleutel]), None)
                    if not treffer:
                        raise LookupError("product niet in feed")
                    gevonden = dict(treffer)
                    url = gevonden.get("url") or cfg.get("url")
                    # Feed-links van Awin/Daisycon zijn al affiliate-links
                    if url and (w["type"] == "catalogus" or not w.get("feed_is_affiliate", True)):
                        url = affiliate_url(url, w)
                elif w["type"] == "html":
                    html = ophaler.haal(cfg["url"]).decode("utf-8", "replace")
                    gevonden = lees_pagina(html, prod.get("ean"))
                    url = affiliate_url(cfg["url"], w)
                elif w["type"] == "handmatig":
                    gevonden = {"price": parse_prijs(cfg.get("prijs")), "stock": cfg.get("voorraad", True)}
                    if not gevonden["price"]:
                        raise ValueError("geen handmatige prijs")
                    url = affiliate_url(cfg.get("url", ""), w)
                    gecontroleerd = cfg.get("gecontroleerd")
                    if gecontroleerd:
                        leeftijd = (nu.date() - datetime.fromisoformat(gecontroleerd).date()).days
                        if leeftijd > w.get("max_dagen_handmatig", 7):
                            raise ValueError(f"handmatige prijs is {leeftijd} dagen oud")
                else:
                    raise ValueError(f"onbekend type {w['type']}")

                aanbod = {
                    "shop": sleutel,
                    "price": gevonden["price"],
                    "stock": gevonden.get("stock") if gevonden.get("stock") is not None else True,
                    "url": url,
                    "checked": nu_iso,
                }
                aanbiedingen.append(aanbod)
                rapport["ok"] += 1
                history_rijen.append([nu.date().isoformat(), prod["id"], sleutel, f"{aanbod['price']:.2f}", int(aanbod["stock"])])
            except Exception as e:  # noqa: BLE001
                vorig = oud.get((prod["id"], sleutel))
                if vorig and vorig.get("checked"):
                    leeftijd = nu - datetime.fromisoformat(vorig["checked"])
                    if leeftijd <= timedelta(days=MAX_DAGEN_OUD):
                        aanbiedingen.append({**vorig, "stale": True})
                        rapport["oud"] += 1
                        rapport["mislukt"].append(f"{prod['id']} @ {sleutel}: {e} (oude prijs gebruikt)")
                        continue
                rapport["mislukt"].append(f"{prod['id']} @ {sleutel}: {e}")

        # Ook producten zonder prijs gaan mee; de site toont die onderaan als "nog geen prijs"
        uit_producten.append({
            k: prod[k] for k in ("id", "brand", "name", "material", "color", "colorName", "weight", "rollen", "matte", "shore", "ean", "auto")
            if k in prod
        } | {"offers": aanbiedingen})

    behouden = bewaar_oude_aanbiedingen(uit_producten, vorige, mislukte_catalogi, nu)
    if behouden:
        rapport["oud"] += behouden
        rapport["mislukt"].append(f"catalogus mislukt voor {', '.join(sorted(mislukte_catalogi))}: {behouden} oude aanbiedingen behouden (max {MAX_DAGEN_OUD} dagen)")
    uitvoer = {
        "updated": nu_iso,
        "demo": False,
        "shops": {
            k: {"name": w["naam"], "affiliate": bool(w.get("affiliate")), "ship": w.get("verzending", 0), "freeFrom": w.get("gratis_vanaf"),
                **({"land": w["land"]} if w.get("land") else {}),
                # bulkkorting (handmatig bijgehouden, met controledatum; de site verbergt hem na 14 dagen)
                **({"bulk": w["bulk"]} if isinstance(w.get("bulk"), dict) else {}),
                # levertijd in werkdagen naar NL (bron: "winkel" = van hun site, "schatting" = nog niet nagekeken)
                **({"lever": w["levertijd"]} if isinstance(w.get("levertijd"), dict) else {}),
                # België: eigen tarief, False = levert niet, geen sleutel = zelfde als NL (niet nagekeken)
                **({"be": None} if w.get("be") is False else
                   {"be": {"ship": w["be"].get("verzending", 0), "freeFrom": w["be"].get("gratis_vanaf"),
                           "zeker": bool(w["be"].get("zeker", True))}} if isinstance(w.get("be"), dict) else {})}
            for k, w in winkels.items() if w.get("actief") is not False
        },
        "products": uit_producten,
    }

    if not droog:
        if rapport["ok"] == 0 and vorige.get("products"):
            print("Niets opgehaald: bestaande data.json blijft staan.", file=sys.stderr)
        else:
            tmp = uit_pad.with_suffix(".tmp")
            tmp.write_text(json.dumps(uitvoer, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(uit_pad)
            try:  # vaste pagina's voor Google (filament/, merk/, merken/, sitemap.xml)
                sys.path.insert(0, str(HIER))
                import paginas
                rapport["paginas"] = len(paginas.maak_paginas(uitvoer, uit_pad.parent))
            except Exception as e:  # noqa: BLE001 - pagina's mogen de prijzen nooit tegenhouden
                rapport["paginas"] = f"mislukt: {e}"
        if history_pad and history_rijen:
            nieuw = not history_pad.exists()
            with history_pad.open("a", newline="", encoding="utf-8") as f:
                schrijver = csv.writer(f)
                if nieuw:
                    schrijver.writerow(["datum", "product", "winkel", "prijs", "voorraad"])
                schrijver.writerows(history_rijen)
        if history_pad and history_pad.exists():
            schrijf_geschiedenis(history_pad, uit_pad.with_name("geschiedenis.json"), nu)

    uitvoer["_rapport"] = rapport
    return uitvoer


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Spoelprijs prijzenmotor")
    ap.add_argument("--winkels", default=str(HIER / "config" / "winkels.json"))
    ap.add_argument("--producten", default=str(HIER / "config" / "producten.json"))
    ap.add_argument("--uit", default=str(ROOT / "data.json"))
    ap.add_argument("--history", default=str(ROOT / "history.csv"))
    ap.add_argument("--droog", action="store_true", help="niets wegschrijven")
    ap.add_argument("--vertraging", type=float, default=3.0, help="seconden tussen verzoeken naar dezelfde winkel")
    a = ap.parse_args(argv)

    res = draai(Path(a.winkels), Path(a.producten), Path(a.uit), Path(a.history), a.droog, Ophaler(a.vertraging))
    r = res["_rapport"]
    winkels_cfg = laad_json(Path(a.winkels)) or {}
    print(f"Prijzen opgehaald: {r['ok']}  ·  oude prijs gebruikt: {r['oud']}  ·  producten: {len(res['products'])}")
    for k, v in r["feeds"].items():
        print(f"  {'catalogus' if winkels_cfg.get(k, {}).get('type') == 'catalogus' else 'feed'} {k}: {v}")
    if r.get("paginas"):
        print(f"  pagina's voor Google: {r['paginas']}")
    if r.get("auto"):
        print(f"  + {r['auto']} filamenten automatisch toegevoegd uit de feeds")
    # Meldingen over een ontbrekende feed samenvatten in één regel per winkel
    zonder_feed: dict[str, int] = {}
    for m in r["mislukt"]:
        if m.endswith(": feed niet beschikbaar") or m.endswith(": product niet in feed"):
            winkel = m.split(" @ ")[1].split(":")[0]
            zonder_feed[winkel] = zonder_feed.get(winkel, 0) + 1
        else:
            print(f"  ! {m}")
    for winkel, n in zonder_feed.items():
        print(f"  - {winkel}: {n} producten niet gevonden of nog geen feed")
    return 0 if r["ok"] or r["oud"] else 1


if __name__ == "__main__":
    sys.exit(main())
