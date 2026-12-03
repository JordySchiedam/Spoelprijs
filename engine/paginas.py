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
MAPPEN = ("filament", "merk", "merken")  # alleen deze mappen worden elke keer opnieuw gemaakt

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
footer{border-top:1px solid var(--line);margin-top:56px;padding:26px 0 40px;font-size:13px;color:var(--muted)}
"""

KOP = """<!DOCTYPE html>
<html lang="nl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{titel}</title><meta name="description" content="{beschrijving}"><link rel="canonical" href="{url}">
<meta property="og:title" content="{titel}"><meta property="og:description" content="{beschrijving}"><meta property="og:url" content="{url}"><meta property="og:type" content="website">
<meta name="theme-color" content="#ffffff">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Ccircle cx='16' cy='16' r='14' fill='%23ec5f1a'/%3E%3Ccircle cx='16' cy='16' r='5' fill='white'/%3E%3C/svg%3E">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@112..118,700..800&family=IBM+Plex+Mono:wght@500&family=IBM+Plex+Sans:wght@400;600&display=swap" rel="stylesheet">
<style>{css}</style>
<script type="application/ld+json">{ld}</script>
</head><body>
<header><div class="wrap"><a class="brand" href="/"><i></i>Spoelprijs</a><nav><a href="/">Alle filamenten vergelijken →</a></nav></div></header>
<main class="wrap">
"""

VOET = """</main>
{teller}
<footer><div class="wrap">
<p>Spoelprijs vergelijkt elke dag de prijzen van 3D-printer filament bij Nederlandse en Europese webshops, per kilo en inclusief verzendkosten. Sommige links zijn advertentielinks: als je daarna iets koopt, krijgen wij een kleine vergoeding. Jij betaalt niets extra en het heeft geen invloed op de volgorde. Als Amazon-partner verdienen wij aan in aanmerking komende aankopen.</p>
<p>Prijzen bijgewerkt op {datum}. Controleer de actuele prijs altijd bij de winkel. Een project van The IT Assistant{kvk} · <a href="mailto:info@spoelprijs.nl">info@spoelprijs.nl</a></p>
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
    return {
        "@context": "https://schema.org", "@type": "ItemList",
        "itemListElement": [{
            "@type": "ListItem", "position": i + 1,
            "item": {
                "@type": "Product", "name": f'{r["p"]["brand"]} {r["p"]["name"]} {r["p"].get("colorName", "")} {gewicht(r["p"]["weight"])}'.strip(),
                "brand": {"@type": "Brand", "name": r["p"]["brand"]},
                **({"gtin13": r["p"]["ean"]} if r["p"].get("ean") and len(r["p"]["ean"]) == 13 else {}),
                "offers": {"@type": "Offer", "price": f'{r["o"]["price"]:.2f}', "priceCurrency": "EUR",
                           "availability": "https://schema.org/InStock", "url": r["o"].get("url") or BASIS},
            },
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

    # 4. sitemap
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
