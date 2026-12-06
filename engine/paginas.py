#!/usr/bin/env python3
"""
Spoelprijs – vaste pagina's voor Google
=======================================

Maakt elke dag uit data.json losse HTML-pagina's die zoekmachines kunnen lezen:

  /filament/pla/        goedkoopste PLA-filament (ook petg, tpu, abs, ... en mat)
  /merk/esun/           alle eSUN-filamenten
  /merk/esun/pla/       eSUN PLA
  /merken/              overzicht van alle merken
  /sitemap.xml          lijst van alle pagina's

De hoofdpagina (index.html) blijft de vergelijker; deze pagina's linken ernaar
met de juiste filters (?materiaal=PLA&merk=eSUN).

Los draaien:  python engine/paginas.py
"""
from __future__ import annotations

import html
import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

HIER = Path(__file__).resolve().parent
ROOT = HIER.parent
BASIS = "https://spoelprijs.nl"
SITE = json.loads((HIER / "config" / "site.json").read_text(encoding="utf-8")) if (HIER / "config" / "site.json").exists() else {}
MAPPEN = ("filament", "merk", "merken", "gids")  # alleen deze mappen worden elke keer opnieuw gemaakt

MATERIAAL_UITLEG = {
    "PLA": "PLA is het makkelijkste filament om mee te printen: weinig kromtrekken, geen verwarmd bed nodig en verkrijgbaar in de meeste kleuren. Ideaal voor decoratie, prototypes en bakjes zoals Gridfinity.",
    "PETG": "PETG is sterker en hittebestendiger dan PLA en licht flexibel. Een goede keuze voor functionele onderdelen, houders en dingen die buiten of in een warme auto komen.",
    "TPU": "TPU is flexibel filament, bijvoorbeeld voor telefoonhoesjes, dempers en pakkingen. Shore 95A is de gangbare hardheid; print het langzaam en zonder te veel retractie.",
    "ABS": "ABS is taai en hittebestendig, maar heeft een warme, afgesloten printer nodig en geeft geur af tijdens het printen.",
    "ASA": "ASA lijkt op ABS maar is UV-bestendig, waardoor het geschikt is voor onderdelen die buiten worden gebruikt.",
    "PC": "Polycarbonaat (PC) is erg sterk en hittebestendig, maar vraagt een hoge printtemperatuur en een afgesloten printer.",
    "PA": "Nylon (PA) is sterk en slijtvast, maar neemt vocht op: droog het voor het printen.",
    "Mat": "Mat filament heeft geen glans, waardoor laaglijnen minder opvallen. De meeste matte filamenten zijn PLA.",
}


def esc(t) -> str:
    return html.escape(str(t if t is not None else ""), quote=True)


def slug(t: str) -> str:
    t = t.lower().replace("+", "-plus")
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-") or "x"


def eur(v: float) -> str:
    return "€ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def gewicht(g: int) -> str:
    return (f"{g / 1000:g}".replace(".", ",") + " kg") if g >= 1000 else f"{g} g"


# ------------------------------------------------------------------------------------------
# Rekenen (zelfde regels als de site: verzending tenzij boven de gratis-drempel)
# ------------------------------------------------------------------------------------------

def beste(p: dict, shops: dict) -> dict | None:
    def totaal(o):
        s = shops.get(o["shop"], {})
        gratis = s.get("freeFrom")
        return o["price"] + (0 if gratis is not None and o["price"] >= gratis else (s.get("ship") or 0))
    aanbod = [o for o in p.get("offers") or [] if o.get("stock")]
    if not aanbod:
        return None
    o = min(aanbod, key=totaal)
    t = totaal(o)
    return {"o": o, "totaal": t, "verzending": t - o["price"], "perkg": t / (p["weight"] / 1000)}


def rijen(producten: list[dict], shops: dict) -> list[dict]:
    uit = []
    for p in producten:
        b = beste(p, shops)
        if b:
            uit.append({"p": p, **b})
    return sorted(uit, key=lambda r: r["perkg"])


# ------------------------------------------------------------------------------------------
# HTML
# ------------------------------------------------------------------------------------------

CSS = """
:root{--bg:#fff;--panel:#f6f7f8;--ink:#12161a;--muted:#5f6a72;--line:#e4e7ea;--accent:#ec5f1a;--accent-ink:#b8430b;--accent-soft:#fdeee5;--good:#0f7a4a}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 "IBM Plex Sans",system-ui,sans-serif}
a{color:var(--accent-ink)}.wrap{max-width:1040px;margin:0 auto;padding:0 20px}
header{border-bottom:1px solid var(--line)}header .wrap{display:flex;align-items:center;justify-content:space-between;height:64px}
.brand{font:800 20px "Archivo",sans-serif;font-stretch:115%;color:var(--ink);text-decoration:none;display:flex;gap:8px;align-items:center}
.brand i{width:22px;height:22px;border-radius:50%;background:var(--accent);box-shadow:inset 0 0 0 6px #fff,inset 0 0 0 9px var(--accent)}
nav a{color:var(--ink);text-decoration:none;font-weight:600;font-size:14px}
.crumbs{font-size:13px;color:var(--muted);margin:22px 0 4px}.crumbs a{color:var(--muted)}
h1{font:800 clamp(28px,4.2vw,42px)/1.1 "Archivo",sans-serif;font-stretch:112%;margin:6px 0 14px;letter-spacing:-.01em}
h2{font:700 22px "Archivo",sans-serif;margin:38px 0 12px}
.lead{font-size:18px;color:#2b3238;max-width:760px}
.facts{display:flex;flex-wrap:wrap;gap:10px;margin:18px 0 6px}.facts span{background:var(--panel);border-radius:999px;padding:6px 14px;font-size:14px}
.tablewrap{overflow-x:auto;border:1px solid var(--line);border-radius:14px;margin-top:18px}
table{width:100%;border-collapse:collapse;font-size:14px}th,td{padding:11px 14px;text-align:left;border-bottom:1px solid var(--line);white-space:nowrap}
th{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);background:var(--panel)}tr:last-child td{border-bottom:0}
td.n,th.n{text-align:right;font-family:"IBM Plex Mono",monospace}td.p{white-space:normal;min-width:220px}td.p small{color:var(--muted)}
.dot{display:inline-block;width:12px;height:12px;border-radius:50%;margin-right:8px;vertical-align:-1px;border:1px solid rgba(0,0,0,.15)}
.go{display:inline-block;background:var(--accent);color:#fff;text-decoration:none;font-weight:600;border-radius:999px;padding:6px 14px}
.cta{display:inline-block;margin:22px 0 4px;background:var(--ink);color:#fff;text-decoration:none;font-weight:600;border-radius:999px;padding:12px 22px}
.links{display:flex;flex-wrap:wrap;gap:8px}.links a{border:1px solid var(--line);border-radius:999px;padding:6px 14px;text-decoration:none;color:var(--ink);font-size:14px}
.links a:hover,.go:hover{filter:brightness(.95)}
.uitleg{background:var(--panel);border-radius:14px;padding:16px 20px;margin-top:26px;max-width:760px}
@media (max-width:640px){td:nth-child(1),th:nth-child(1),td:nth-child(4),th:nth-child(4),td:nth-child(5),th:nth-child(5){display:none}td.p{min-width:0}th,td{padding:10px}}
.artikel{max-width:900px}.artikel>p,.artikel>ul,.artikel>.lead{max-width:760px}.artikel p,.artikel li{font-size:17px;color:#2b3238}.artikel h2{margin-top:34px}
.artikel table{font-size:15px}.tip{border-left:4px solid var(--accent);background:var(--accent-soft);padding:12px 16px;border-radius:0 10px 10px 0;margin:18px 0}
.gidsen{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:14px;margin-top:20px}
.gidsen a{display:block;border:1px solid var(--line);border-radius:14px;padding:16px 18px;text-decoration:none;color:var(--ink)}
.gidsen a b{display:block;font:700 18px "Archivo",sans-serif;margin-bottom:4px}.gidsen a span{color:var(--muted);font-size:14px}
footer{border-top:1px solid var(--line);margin-top:56px;padding:26px 0 40px;font-size:13px;color:var(--muted)}
"""

KOP = """<!DOCTYPE html>
<html lang="nl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{titel}</title><meta name="description" content="{beschrijving}"><link rel="canonical" href="{url}">
<meta property="og:title" content="{titel}"><meta property="og:description" content="{beschrijving}"><meta property="og:url" content="{url}"><meta property="og:type" content="website"><meta property="og:image" content="https://spoelprijs.nl/og.png"><meta property="og:image:width" content="1200"><meta property="og:image:height" content="630"><meta property="og:site_name" content="Spoelprijs"><meta name="twitter:card" content="summary_large_image">
<meta name="theme-color" content="#ffffff">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Ccircle cx='16' cy='16' r='14' fill='%23ec5f1a'/%3E%3Ccircle cx='16' cy='16' r='5' fill='white'/%3E%3C/svg%3E">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@112..118,700..800&family=IBM+Plex+Mono:wght@500&family=IBM+Plex+Sans:wght@400;600&display=swap" rel="stylesheet">
<style>{css}</style>
<script type="application/ld+json">{ld}</script>
</head><body>
<header><div class="wrap"><a class="brand" href="/"><i></i>Spoelprijs</a><nav><a href="/gids/" style="margin-right:18px">Gidsen</a><a href="/">Alle filamenten vergelijken →</a></nav></div></header>
<main class="wrap">
"""

VOET = """</main>
{teller}
<footer><div class="wrap">
<p>Spoelprijs vergelijkt elke dag de prijzen van 3D-printer filament bij Nederlandse en Europese webshops, per kilo en inclusief verzendkosten. Sommige links zijn advertentielinks: als je daarna iets koopt, krijgen wij een kleine vergoeding. Jij betaalt niets extra en het heeft geen invloed op de volgorde. Als Amazon-partner verdienen wij aan in aanmerking komende aankopen.</p>
<p>Prijzen bijgewerkt op {datum}. Controleer de actuele prijs altijd bij de winkel. Een project van The IT Assistant{kvk} · <a href="mailto:info@spoelprijs.nl">info@spoelprijs.nl</a> · Volg ons op <a href="https://www.instagram.com/spoelprijs/" rel="noopener">Instagram</a> en <a href="https://www.facebook.com/profile.php?id=61597152366815" rel="noopener">Facebook</a></p>
</div></footer>
</body></html>
"""


def pagina(pad: str, titel: str, beschrijving: str, kruimels: list[tuple[str, str]], body: str, ld: list, datum: str) -> str:
    url = f"{BASIS}{pad}"
    crumbs = " › ".join([f'<a href="{esc(h)}">{esc(t)}</a>' for t, h in kruimels[:-1]] + [esc(kruimels[-1][0])])
    ld = ld + [{
        "@context": "https://schema.org", "@type": "BreadcrumbList",
        "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": t, "item": f"{BASIS}{h}"} for i, (t, h) in enumerate(kruimels)],
    }]
    return (KOP.format(titel=esc(titel), beschrijving=esc(beschrijving), url=esc(url), css=CSS,
                       ld=json.dumps(ld, ensure_ascii=False).replace("</", "<\\/"))
            + f'<div class="crumbs">{crumbs}</div>\n' + body
            + VOET.format(datum=esc(datum), kvk=(f" · KvK {esc(SITE['kvk'])}" if SITE.get("kvk") else ""), teller=teller()))


def teller() -> str:
    code = SITE.get("goatcounter")
    if not code:
        return ""
    return (f'<script data-goatcounter="https://{esc(code)}.goatcounter.com/count" async src="https://gc.zgo.at/count.js"></script>'
            '<script>document.addEventListener("click",function(e){var a=e.target.closest&&e.target.closest("a[href]");'
            'if(!a||a.host===location.host||!window.goatcounter||!window.goatcounter.count)return;'
            'window.goatcounter.count({path:"uit/"+a.hostname.replace(/^www\\./,""),title:a.textContent.trim().slice(0,60),event:true});});</script>')


def tabel(rs: list[dict], shops: dict, max_rijen: int = 25) -> str:
    regels = []
    for i, r in enumerate(rs[:max_rijen], 1):
        p, o = r["p"], r["o"]
        s = shops.get(o["shop"], {})
        rel = "sponsored nofollow noopener" if s.get("affiliate") else "nofollow noopener"
        regels.append(
            f'<tr><td class="n">{i}</td>'
            f'<td class="p"><span class="dot" style="background:{esc(p.get("color") or "#9aa0a6")}"></span><b>{esc(p["brand"])} {esc(p["name"])}</b><br>'
            f'<small>{esc(p.get("colorName"))} · {gewicht(p["weight"])}</small></td>'
            f'<td>{esc(s.get("name", o["shop"]))}</td><td class="n">{eur(o["price"])}</td>'
            f'<td class="n">{"gratis" if r["verzending"] == 0 else eur(r["verzending"])}</td>'
            f'<td class="n"><b>{eur(r["perkg"])}</b></td>'
            f'<td><a class="go" href="{esc(o.get("url") or "/")}" target="_blank" rel="{rel}">Bekijk</a></td></tr>')
    return ('<div class="tablewrap"><table><thead><tr><th class="n">#</th><th>Filament</th><th>Winkel</th><th class="n">Prijs</th>'
            '<th class="n">Verzending</th><th class="n">Per kg</th><th></th></tr></thead><tbody>' + "".join(regels) + "</tbody></table></div>")


def itemlist(rs: list[dict], max_rijen: int = 25) -> dict:
    """Eenvoudige lijst voor Google. Bewust zonder Product/Offer-opmaak: wij verkopen niets zelf,
    en Product-opmaak laat Google ons als winkel beoordelen (afbeelding, retourbeleid, verzending)."""
    return {
        "@context": "https://schema.org", "@type": "ItemList",
        "itemListElement": [{
            "@type": "ListItem", "position": i + 1,
            "name": f'{r["p"]["brand"]} {r["p"]["name"]} {r["p"].get("colorName", "")} {gewicht(r["p"]["weight"])}'.strip(),
            "url": r["o"].get("url") or BASIS,
        } for i, r in enumerate(rs[:max_rijen])],
    }


def feitjes(rs: list[dict], alle: list[dict]) -> str:
    winkels = {o["shop"] for p in alle for o in p.get("offers") or []}
    merken = {p["brand"] for p in alle}
    gem = sum(r["perkg"] for r in rs) / len(rs)
    return (f'<div class="facts"><span><b>{len(alle)}</b> filamenten</span><span><b>{len(merken)}</b> merken</span>'
            f'<span><b>{len(winkels)}</b> winkels</span><span>gemiddeld <b>{eur(gem)}</b> per kg</span></div>')


def link_lijst(items: list[tuple[str, str]]) -> str:
    return '<div class="links">' + "".join(f'<a href="{esc(h)}">{esc(t)}</a>' for t, h in items) + "</div>"


# ------------------------------------------------------------------------------------------
# Gidsen: vaste tekst met een live prijsblok
# ------------------------------------------------------------------------------------------

def blok(producten: list[dict], shops: dict, materiaal=None, mat=None, shore=None, merk=None, gewicht=1000,
         n=5, titel="", link="") -> str:
    """Tabel met de goedkoopste filamenten die aan het filter voldoen."""
    sel = [p for p in producten
           if (materiaal is None or p["material"] == materiaal) and (mat is None or bool(p.get("matte")) == mat)
           and (shore is None or p.get("shore") == shore) and (merk is None or p["brand"] == merk)
           and (gewicht is None or p["weight"] == gewicht)]
    rs = rijen(sel, shops)
    if not rs:
        return ""
    kop = f'<h3 style="margin:26px 0 0">{esc(titel)}</h3>' if titel else ""
    meer = f'<p><a href="{esc(link)}">Meer vergelijken →</a></p>' if link else ""
    return kop + tabel(rs, shops, n) + meer


def _pla_of_petg(b):
    return """
<p class="lead">PLA en PETG zijn samen goed voor het grootste deel van alles wat thuis geprint wordt. Ze lijken op elkaar, maar ze zijn voor verschillende dingen het beste.</p>
<h2>Kort gezegd</h2>
<ul>
<li><b>Kies PLA</b> voor decoratie, prototypes, bakjes, figuren en alles wat binnen blijft. Het print het makkelijkst en het mooiste.</li>
<li><b>Kies PETG</b> voor onderdelen die sterk moeten zijn, iets moeten kunnen buigen, of in de zon, de auto of buiten komen.</li>
</ul>
<h2>De verschillen</h2>
<div class="tablewrap"><table><thead><tr><th></th><th>PLA</th><th>PETG</th></tr></thead><tbody>
<tr><td>Printgemak</td><td>Heel makkelijk</td><td>Makkelijk, iets meer draadjes</td></tr>
<tr><td>Sterkte</td><td>Stijf maar bros</td><td>Taaier, breekt minder snel</td></tr>
<tr><td>Hittebestendig</td><td>Tot ongeveer 55 °C</td><td>Tot ongeveer 75 °C</td></tr>
<tr><td>Buiten / UV</td><td>Matig</td><td>Redelijk</td></tr>
<tr><td>Nozzle (richtwaarde)</td><td>190–220 °C</td><td>230–250 °C</td></tr>
<tr><td>Printbed (richtwaarde)</td><td>50–60 °C</td><td>70–85 °C</td></tr>
</tbody></table></div>
<p class="tip">Houd altijd de temperaturen op de spoel of de website van het merk aan; die verschillen per filament.</p>
<h2>Wat kost het?</h2><p>De goedkoopste rollen van 1 kg van vandaag, inclusief verzendkosten:</p>
""" + b(materiaal="PLA", titel="Goedkoopste PLA (1 kg)", link="/filament/pla/") + b(materiaal="PETG", titel="Goedkoopste PETG (1 kg)", link="/filament/petg/")


def _gridfinity(b):
    return """
<p class="lead">Gridfinity is een systeem van modulaire opbergbakjes op een raster van 42 mm. Je print een basisplaat en zoveel bakjes als je wilt, voor gereedschap, schroeven of kantoorspullen.</p>
<h2>Welk filament?</h2>
<p><b>PLA is voor bijna iedereen de beste keuze.</b> Het print snel en strak, de bakjes passen precies en het is het goedkoopst per kilo. Gridfinity-bakjes zijn niet zwaar belast, dus de extra sterkte van PETG heb je meestal niet nodig.</p>
<ul>
<li><b>PLA</b>: voor lades, gereedschapskisten en bureau. De standaard.</li>
<li><b>PETG</b>: als de bakjes in een warme schuur, bus of zolder staan, of als ze vaak hard gebruikt worden.</li>
<li><b>Mat PLA</b>: verbergt laaglijnen, waardoor grote bakjes er netter uitzien.</li>
</ul>
<h2>Tips</h2>
<ul>
<li>Een laaghoogte van 0,2 mm is meer dan genoeg; bakjes hoeven niet superfijn.</li>
<li>Kies één of twee vaste kleuren, dan oogt een volle lade rustig. Of geef elk soort onderdeel een eigen kleur.</li>
<li>Bakjes zijn licht: uit een rol van 1 kg haal je er al snel tientallen, afhankelijk van de maat.</li>
</ul>
<h2>Goedkoopste filament voor Gridfinity</h2>
""" + b(materiaal="PLA", titel="Goedkoopste PLA (1 kg)", n=8, link="/filament/pla/") + b(materiaal="PLA", mat=True, titel="Goedkoopste mat PLA (1 kg)", link="/filament/mat/")


def _tpu(b):
    return """
<p class="lead">Een telefoonhoesje moet buigen, klappen opvangen en toch zijn vorm houden. Daarvoor gebruik je flexibel filament: TPU.</p>
<h2>Welke hardheid?</h2>
<p>De hardheid van TPU staat als Shore-waarde op de spoel. <b>95A is de beste keuze voor hoesjes</b>: stevig genoeg om strak om de telefoon te zitten, flexibel genoeg om hem erin te klikken. Zachter TPU (85A of 90A) voelt rubberachtiger maar is lastiger te printen.</p>
<h2>Zo print je TPU</h2>
<ul>
<li><b>Langzaam</b>: begin rond 20–40 mm/s. Er bestaan ook "high speed" TPU's die sneller kunnen.</li>
<li><b>Weinig of geen retractie</b>: flexibel filament kan anders vastlopen in de extruder.</li>
<li><b>Droog</b>: TPU trekt vocht aan. Een natte spoel geeft draadjes en belletjes; droog hem zo nodig eerst.</li>
<li>Print het hoesje met de achterkant op het bed, dan heb je weinig of geen support nodig.</li>
</ul>
<p class="tip">Lees ook <a href="/gids/filament-drogen/">filament drogen</a>: bij TPU maakt het een groot verschil.</p>
<h2>Goedkoopste TPU 95A</h2>
""" + b(materiaal="TPU", shore="95A", gewicht=None, n=8, link="/filament/tpu/") + "<h2>Alle TPU</h2>" + b(materiaal="TPU", gewicht=None, link="/filament/tpu/")


def _snapmaker_u1(b):
    return """
<p class="lead">De Snapmaker U1 is een printer met meerdere printkoppen, waardoor je in meerdere kleuren of materialen tegelijk kunt printen zonder veel afval. Welk filament werkt er goed mee?</p>
<h2>Elk merk 1,75 mm werkt</h2>
<p>De U1 gebruikt gewoon filament van 1,75 mm. Je bent dus niet gebonden aan Snapmaker-spoelen. Het eigen filament van Snapmaker heeft wel een RFID-chip, waardoor de printer type en kleur automatisch herkent. Bij andere merken stel je dat zelf in de slicer in.</p>
<h2>Welk materiaal?</h2>
<ul>
<li><b>PLA</b>: voor het meeste werk en meerkleurenprints. Het makkelijkst en het goedkoopst.</li>
<li><b>PETG</b>: voor sterkere en hittebestendige onderdelen.</li>
<li><b>TPU 95A</b>: voor flexibele dingen zoals hoesjes en dempers. Print langzaam.</li>
<li><b>ABS en ASA</b>: printen het best in een afgesloten printer; zonder afdekking krijg je sneller kromtrekken.</li>
</ul>
<p class="tip">Print je in meerdere kleuren, kies dan per kleur hetzelfde type filament (bijvoorbeeld allemaal PLA). Dan hechten de lagen goed en zijn de instellingen gelijk.</p>
<h2>Snapmaker-filament (met RFID)</h2>
""" + b(merk="Snapmaker", gewicht=None, n=8, link="/merk/snapmaker/") + "<h2>Goedkoopste PLA van alle merken</h2>" + b(materiaal="PLA", link="/filament/pla/")


def _drogen(b):
    return """
<p class="lead">Filament trekt vocht uit de lucht. Na een tijdje open op de printer krijg je daardoor draadjes, knappende geluidjes, een ruw oppervlak en zwakkere prints. Drogen lost dat op.</p>
<h2>Wanneer drogen?</h2>
<ul>
<li>Als je knapperige geluidjes hoort tijdens het printen, of stoom of belletjes ziet.</li>
<li>Bij veel meer draadjes (stringing) dan normaal.</li>
<li>Bij TPU, nylon (PA) en PETG eigenlijk altijd als de spoel een tijd open heeft gelegen.</li>
</ul>
<h2>Richtwaarden</h2>
<div class="tablewrap"><table><thead><tr><th>Materiaal</th><th>Temperatuur</th><th>Tijd</th></tr></thead><tbody>
<tr><td>PLA</td><td>45–55 °C</td><td>4–6 uur</td></tr>
<tr><td>PETG</td><td>60–65 °C</td><td>4–6 uur</td></tr>
<tr><td>TPU</td><td>50–55 °C</td><td>4–8 uur</td></tr>
<tr><td>ABS / ASA</td><td>60–80 °C</td><td>4–6 uur</td></tr>
<tr><td>Nylon (PA)</td><td>70–80 °C</td><td>8–12 uur</td></tr>
</tbody></table></div>
<p class="tip">Dit zijn richtwaarden. Kijk altijd op de spoel of de site van het merk, en ga nooit boven de verwekingstemperatuur: PLA wordt al zacht rond 55–60 °C.</p>
<h2>Hoe?</h2>
<ul>
<li><b>Filamentdroger</b>: het makkelijkst; sommige kun je ook tijdens het printen gebruiken.</li>
<li><b>Oven</b>: kan, maar veel ovens zijn op lage temperaturen onnauwkeurig. Controleer met een thermometer en blijf erbij.</li>
<li><b>Bewaren</b>: een afsluitbare bak of zak met silicagel voorkomt dat je vaak hoeft te drogen.</li>
</ul>
<h2>Meer lezen</h2>
"""


GIDSEN = [
    {"slug": "pla-of-petg", "kort": "PLA of PETG?", "titel": "PLA of PETG: welk filament kies je?",
     "beschrijving": "De verschillen tussen PLA en PETG in sterkte, hittebestendigheid en printgemak, met de goedkoopste rollen van vandaag.",
     "inhoud": _pla_of_petg},
    {"slug": "filament-voor-gridfinity", "kort": "Filament voor Gridfinity", "titel": "Het beste filament voor Gridfinity en opbergbakjes",
     "beschrijving": "Welk filament je gebruikt voor Gridfinity-bakjes, met tips en de goedkoopste PLA per kilo.",
     "inhoud": _gridfinity},
    {"slug": "tpu-telefoonhoesje", "kort": "TPU voor telefoonhoesjes", "titel": "Telefoonhoesje printen: welk TPU-filament?",
     "beschrijving": "Waarom TPU 95A het beste is voor telefoonhoesjes, hoe je het print en waar het het goedkoopst is.",
     "inhoud": _tpu},
    {"slug": "filament-snapmaker-u1", "kort": "Filament voor de Snapmaker U1", "titel": "Welk filament voor de Snapmaker U1?",
     "beschrijving": "Welke filamenten goed werken op de Snapmaker U1, wat RFID-spoelen doen en de goedkoopste opties.",
     "inhoud": _snapmaker_u1},
    {"slug": "filament-drogen", "kort": "Filament drogen", "titel": "Filament drogen: wanneer, hoe heet en hoe lang",
     "beschrijving": "Herken vochtig filament en droog het goed: temperaturen en tijden voor PLA, PETG, TPU, ABS en nylon.",
     "inhoud": _drogen},
]


# ------------------------------------------------------------------------------------------
# Hoofdroutine
# ------------------------------------------------------------------------------------------

def maak_paginas(data: dict, root: Path = ROOT) -> list[str]:
    shops = data.get("shops", {})
    producten = [p for p in data.get("products", []) if p.get("offers")]
    nu = datetime.fromisoformat(data["updated"]) if data.get("updated") else datetime.now()
    datum = nu.strftime("%d-%m-%Y")
    for m in MAPPEN:
        shutil.rmtree(root / m, ignore_errors=True)

    paden: list[str] = []

    def schrijf(pad: str, inhoud: str):
        doel = root / pad.strip("/") / "index.html"
        doel.parent.mkdir(parents=True, exist_ok=True)
        doel.write_text(inhoud, encoding="utf-8")
        paden.append(pad)

    # groepen
    per_mat: dict[str, list] = {}
    for p in producten:
        per_mat.setdefault(p["material"], []).append(p)
        if p.get("matte"):
            per_mat.setdefault("Mat", []).append(p)
    per_merk: dict[str, list] = {}
    for p in producten:
        per_merk.setdefault(p["brand"], []).append(p)

    materialen = [m for m, ps in sorted(per_mat.items(), key=lambda x: -len(x[1])) if len(rijen(ps, shops)) >= 3]
    merken = [m for m, ps in sorted(per_merk.items(), key=lambda x: -len(x[1])) if len(rijen(ps, shops)) >= 3]
    mat_links = [(f"{m}-filament" if m != "Mat" else "Mat filament", f"/filament/{slug(m)}/") for m in materialen]
    merk_links = [(m, f"/merk/{slug(m)}/") for m in merken]

    def naam_mat(m):
        return "mat filament" if m == "Mat" else f"{m}-filament"

    # 1. materiaalpagina's
    for m in materialen:
        alle = per_mat[m]
        rs = rijen(alle, shops)
        top = rs[0]
        pad = f"/filament/{slug(m)}/"
        qs = urlencode({"materiaal": m})
        top_merken = [(f"{b} {m}" if m != "Mat" else f"{b} mat", f"/merk/{slug(b)}/{slug(m)}/")
                      for b in merken if m != "Mat" and len(rijen([p for p in per_merk[b] if p["material"] == m], shops)) >= 5][:14]
        body = (f'<h1>Goedkoopste {esc(naam_mat(m))} van vandaag</h1>'
                f'<p class="lead">We vergelijken elke dag {len(alle)} {esc(naam_mat(m))}s bij Nederlandse en Europese webshops, per kilo en inclusief verzendkosten. '
                f'Op dit moment is <b>{esc(top["p"]["brand"])} {esc(top["p"]["name"])}</b> ({esc(top["p"].get("colorName"))}, {gewicht(top["p"]["weight"])}) '
                f'het voordeligst: <b>{eur(top["perkg"])} per kilo</b> bij {esc(shops.get(top["o"]["shop"], {}).get("name", top["o"]["shop"]))}.</p>'
                + feitjes(rs, alle)
                + f'<h2>Top {min(25, len(rs))} op prijs per kilo</h2>' + tabel(rs, shops)
                + f'<a class="cta" href="/?{esc(qs)}">Filter alle {len(alle)} {esc(naam_mat(m))}s op merk, kleur en gewicht →</a>'
                + (f'<div class="uitleg"><b>Over {esc(naam_mat(m))}</b><br>{esc(MATERIAAL_UITLEG[m])}</div>' if m in MATERIAAL_UITLEG else "")
                + (f'<h2>{esc(m)} per merk</h2>' + link_lijst(top_merken) if top_merken else "")
                + '<h2>Andere materialen</h2>' + link_lijst([x for x in mat_links if x[1] != pad]))
        schrijf(pad, pagina(pad, f"Goedkoopste {naam_mat(m)} – prijzen per kilo vergeleken | Spoelprijs",
                            f"{len(alle)} {naam_mat(m)}s vergeleken bij {len({o['shop'] for p in alle for o in p['offers']})} webshops. Vandaag vanaf {eur(top['perkg'])} per kilo inclusief verzendkosten.",
                            [("Home", "/"), (naam_mat(m)[:1].upper() + naam_mat(m)[1:], pad)], body, [itemlist(rs)], datum))

    # 2. merkpagina's en merk + materiaal
    for b in merken:
        alle = per_merk[b]
        rs = rijen(alle, shops)
        top = rs[0]
        pad = f"/merk/{slug(b)}/"
        mats_b = sorted({p["material"] for p in alle}, key=lambda m: -sum(1 for p in alle if p["material"] == m))
        sub = [(f"{b} {m}", f"/merk/{slug(b)}/{slug(m)}/") for m in mats_b if len(rijen([p for p in alle if p["material"] == m], shops)) >= 5]
        body = (f'<h1>{esc(b)} filament: prijzen vergeleken</h1>'
                f'<p class="lead">Alle {len(alle)} filamenten van {esc(b)} met de laagste prijs per kilo, inclusief verzendkosten, bij '
                f'{len({o["shop"] for p in alle for o in p["offers"]})} webshops. Het voordeligst is nu <b>{esc(b)} {esc(top["p"]["name"])}</b> '
                f'({esc(top["p"].get("colorName"))}) voor <b>{eur(top["perkg"])} per kilo</b>.</p>'
                + feitjes(rs, alle)
                + f'<h2>Goedkoopste {esc(b)}-filamenten</h2>' + tabel(rs, shops)
                + f'<a class="cta" href="/?{esc(urlencode({"merk": b}))}">Filter alle {len(alle)} {esc(b)}-filamenten →</a>'
                + (f'<h2>{esc(b)} per materiaal</h2>' + link_lijst(sub) if sub else "")
                + '<h2>Andere merken</h2>' + link_lijst([x for x in merk_links if x[1] != pad][:24]))
        schrijf(pad, pagina(pad, f"{b} filament – prijzen vergelijken | Spoelprijs",
                            f"Vergelijk {len(alle)} {b}-filamenten op prijs per kilo inclusief verzendkosten. Vandaag vanaf {eur(top['perkg'])} per kilo.",
                            [("Home", "/"), ("Merken", "/merken/"), (b, pad)], body, [itemlist(rs)], datum))
        for m in mats_b:
            deel = [p for p in alle if p["material"] == m]
            rs2 = rijen(deel, shops)
            if len(rs2) < 5:
                continue
            top2 = rs2[0]
            pad2 = f"/merk/{slug(b)}/{slug(m)}/"
            body2 = (f'<h1>{esc(b)} {esc(m)} filament: goedkoopste prijs</h1>'
                     f'<p class="lead">{len(deel)} kleuren en varianten {esc(b)} {esc(m)} vergeleken. Vandaag het voordeligst: '
                     f'<b>{esc(top2["p"]["name"])}</b> in {esc(top2["p"].get("colorName"))} voor <b>{eur(top2["perkg"])} per kilo</b> '
                     f'bij {esc(shops.get(top2["o"]["shop"], {}).get("name", top2["o"]["shop"]))}.</p>'
                     + feitjes(rs2, deel) + tabel(rs2, shops, 40)
                     + f'<a class="cta" href="/?{esc(urlencode({"merk": b, "materiaal": m}))}">Filter {esc(b)} {esc(m)} op kleur en gewicht →</a>'
                     + f'<h2>Meer</h2>' + link_lijst([(f"Alle {b}-filamenten", pad), (f"Alle {m}-filamenten", f"/filament/{slug(m)}/")]))
            schrijf(pad2, pagina(pad2, f"{b} {m} filament – goedkoopste prijs per kilo | Spoelprijs",
                                 f"{b} {m} in {len(deel)} varianten vergeleken. Vandaag vanaf {eur(top2['perkg'])} per kilo inclusief verzendkosten.",
                                 [("Home", "/"), ("Merken", "/merken/"), (b, pad), (m, pad2)], body2, [itemlist(rs2, 40)], datum))

    # 3. merkenoverzicht
    regels = []
    for b in merken:
        rs = rijen(per_merk[b], shops)
        regels.append(f'<tr><td class="p"><a href="/merk/{slug(b)}/"><b>{esc(b)}</b></a></td><td class="n">{len(per_merk[b])}</td>'
                      f'<td class="n">{eur(rs[0]["perkg"])}</td></tr>')
    body = ('<h1>Alle filamentmerken</h1><p class="lead">Kies een merk om alle filamenten van dat merk te vergelijken op prijs per kilo, inclusief verzendkosten.</p>'
            '<div class="tablewrap"><table><thead><tr><th>Merk</th><th class="n">Filamenten</th><th class="n">Vanaf per kg</th></tr></thead><tbody>'
            + "".join(regels) + '</tbody></table></div><h2>Per materiaal</h2>' + link_lijst(mat_links))
    schrijf("/merken/", pagina("/merken/", "Filamentmerken vergelijken – eSUN, SUNLU, Bambu Lab en meer | Spoelprijs",
                               f"{len(merken)} filamentmerken vergeleken op prijs per kilo inclusief verzendkosten.",
                               [("Home", "/"), ("Merken", "/merken/")], body, [], datum))

    # 4. gidsen
    for g in GIDSEN:
        pad = f"/gids/{g['slug']}/"
        body = (f'<article class="artikel"><h1>{esc(g["titel"])}</h1>'
                + g["inhoud"](lambda **f: blok(producten, shops, **f))
                + '<h2>Meer gidsen</h2>' + link_lijst([(x["kort"], f"/gids/{x['slug']}/") for x in GIDSEN if x is not g])
                + "</article>")
        schrijf(pad, pagina(pad, f"{g['titel']} | Spoelprijs", g["beschrijving"],
                            [("Home", "/"), ("Gidsen", "/gids/"), (g["kort"], pad)], body,
                            [{"@context": "https://schema.org", "@type": "Article", "headline": g["titel"],
                              "description": g["beschrijving"], "dateModified": nu.date().isoformat(),
                              "author": {"@type": "Organization", "name": "Spoelprijs"}}], datum))
    body = ('<h1>Gidsen</h1><p class="lead">Praktische uitleg over 3D-printer filament, met de actuele laagste prijzen erbij.</p><div class="gidsen">'
            + "".join(f'<a href="/gids/{g["slug"]}/"><b>{esc(g["kort"])}</b><span>{esc(g["beschrijving"])}</span></a>' for g in GIDSEN)
            + '</div>')
    schrijf("/gids/", pagina("/gids/", "Filament gidsen: PLA, PETG, TPU en meer | Spoelprijs",
                             "Uitleg over het kiezen, gebruiken en drogen van 3D-printer filament, met actuele prijzen.",
                             [("Home", "/"), ("Gidsen", "/gids/")], body, [], datum))

    # 5. sitemap
    lastmod = nu.date().isoformat()
    urls = ["/"] + paden
    sm = ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
          + "".join(f"  <url><loc>{BASIS}{u}</loc><lastmod>{lastmod}</lastmod><changefreq>daily</changefreq></url>\n" for u in urls)
          + "</urlset>\n")
    (root / "sitemap.xml").write_text(sm, encoding="utf-8")
    return paden


if __name__ == "__main__":
    data = json.loads((ROOT / "data.json").read_text(encoding="utf-8"))
    p = maak_paginas(data, ROOT)
    print(f"{len(p)} pagina's gemaakt + sitemap.xml")
    sys.exit(0)
