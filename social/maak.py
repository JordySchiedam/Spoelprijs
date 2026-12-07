"""Maakt de afbeeldingen voor Instagram en Facebook uit data.json en history.csv.

Gebruik: python social/maak.py data.json history.csv uitmap

Schrijft naar uitmap:
  top5-0-overzicht.png         openingsslide: de goedkoopste per materiaal
  top5-pla.png ... top5-tpu.png  per materiaal de 5 goedkoopste per kilo (incl. verzending)
  dalers.png                   grootste prijsdalingen van de afgelopen 7 dagen (als er genoeg zijn)
  top5.json                    de cijfers achter de afbeeldingen (voor het bijschrift)
De afbeeldingen zijn 1080x1350 (4:5, het formaat van een Instagram-carrousel).
"""
import csv
import datetime as dt
import html
import json
import re
import sys
from pathlib import Path

MATERIALEN = ["PLA", "PETG", "ABS", "ASA", "TPU"]
MAX_GRAM = 3000  # losse spoelen; bulkpakketten (5-10 kg) vertekenen de lijst
MAANDEN = ["jan", "feb", "mrt", "apr", "mei", "jun", "jul", "aug", "sep", "okt", "nov", "dec"]

KLEURWOORDEN = (r"matcha|lavendel|lavender|licht|donker|koud|warm|kaki|khaki|lila|groen|blauw|rood|geel|zwart|wit|"
                r"grijs|oranje|paars|roze|bruin|goud|zilver|naturel|transparant|mint|olijf|beige|light|dark|black|"
                r"white|grey|gray|red|blue|green|yellow|orange|purple|pink|brown|gold|silver|natural|clear")


def basisnaam(naam: str) -> str:
    """Productnaam zonder kleur, zodat hetzelfde filament in tien kleuren één regel wordt."""
    n = naam.replace("™", " ").replace("®", " ")
    n = re.sub(r"^(Spool|Refill)\s+", "", n.strip(), flags=re.I)
    n = re.sub(r"\(\s*(old|new)\s+packaging\s*\)|\boutlet\b", " ", n, flags=re.I)
    n = re.sub(r"\b(" + KLEURWOORDEN + r")\b", " ", n, flags=re.I)
    n = re.sub(r"\(\s*\)|\b\d+\s*x\b", " ", n, flags=re.I)
    n = re.sub(r"\s+(voor|for|met|with)$", "", re.sub(r"\s+", " ", n).strip(" -"), flags=re.I)
    n = re.sub(r"\b(pla|petg|abs|asa|tpu|tpe|hs|cf|gf|pa|pc)\b", lambda m: m.group(1).upper(), n.strip(" -"), flags=re.I)
    return n


def eur(x: float) -> str:
    return "€ " + f"{x:.2f}".replace(".", ",")


def totaal(o: dict, shops: dict) -> float:
    s = shops.get(o["shop"], {})
    gratis = s.get("freeFrom") is not None and o["price"] >= s["freeFrom"]
    return o["price"] + (0 if gratis else (s.get("ship") or 0))


def top5(d: dict, mat: str) -> list[dict]:
    S = d["shops"]
    rijen: dict = {}
    for p in d["products"]:
        if p.get("material") != mat or not p.get("weight") or p["weight"] > MAX_GRAM or p.get("rollen", 1) > 1:
            continue
        for o in p.get("offers", []):
            if not o.get("stock") or not o.get("price") or o["shop"] == "amazon" or o["shop"] not in S:
                continue
            kg = totaal(o, S) / p["weight"] * 1000
            sleutel = (p["brand"].lower(), basisnaam(p["name"]).lower(), p["weight"])
            r = rijen.setdefault(sleutel, {"kg": kg, "p": p, "o": o, "kleuren": set()})
            r["kleuren"].add(p.get("colorName"))
            if kg < r["kg"]:
                r.update(kg=kg, p=p, o=o)
    return sorted(rijen.values(), key=lambda r: r["kg"])[:5]


def dalers(d: dict, history: Path, dagen: int = 7) -> list[dict]:
    """Producten waarvan de laagste prijs (op voorraad, zonder Amazon) in een week het meest is gedaald."""
    if not history.exists():
        return []
    # prijzen per dag per (product, winkel): alleen echte dalingen binnen dezelfde winkel tellen,
    # niet een winkel die er deze week bij is gekomen
    per_dag: dict[str, dict[tuple, float]] = {}
    with history.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r.get("voorraad") != "1" or r.get("winkel") == "amazon":
                continue
            try:
                prijs = float(r["prijs"])
            except (TypeError, ValueError):
                continue
            if prijs > 0:
                per_dag.setdefault(r["datum"], {})[(r["product"], r["winkel"])] = prijs
    if not per_dag:
        return []
    nieuwste = max(per_dag)
    doel = (dt.date.fromisoformat(nieuwste) - dt.timedelta(days=dagen)).isoformat()
    eerder = [dag for dag in per_dag if dag <= doel]
    if not eerder:
        return []
    oud, nu = per_dag[max(eerder)], per_dag[nieuwste]
    laagste_nu: dict[str, float] = {}
    for (pid, _), prijs in nu.items():
        laagste_nu[pid] = min(prijs, laagste_nu.get(pid, prijs))
    producten = {p["id"]: p for p in d["products"]}
    uit = []
    for (pid, winkel), prijs in nu.items():
        p = producten.get(pid)
        if not p or (pid, winkel) not in oud or p.get("weight", 0) > MAX_GRAM or p.get("material") not in MATERIALEN:
            continue
        if prijs > laagste_nu[pid] + 0.001:
            continue  # alleen als deze winkel nu ook de goedkoopste is
        verschil = oud[(pid, winkel)] - prijs
        if verschil >= 1 and verschil / oud[(pid, winkel)] >= 0.08:
            uit.append({"p": p, "oud": oud[(pid, winkel)], "nu": prijs, "pct": verschil / oud[(pid, winkel)],
                        "winkel": d["shops"].get(winkel, {}).get("name", winkel)})
    # per product (zonder kleur) één keer
    gezien, beste = set(), []
    for r in sorted(uit, key=lambda r: -r["pct"]):
        k = (r["p"]["brand"].lower(), basisnaam(r["p"]["name"]).lower(), r["p"]["weight"])
        if k not in gezien:
            gezien.add(k)
            beste.append(r)
    return beste[:5]


CSS = """
body{margin:0;width:1080px;height:1350px;font-family:Inter,system-ui,sans-serif;background:#fbf9f8;color:#12161a;display:flex;flex-direction:column;padding:76px;box-sizing:border-box;background-image:repeating-linear-gradient(0deg,rgba(18,22,26,.035) 0 2px,transparent 2px 9px)}
.k{color:#e8590c;font-weight:700;letter-spacing:.14em;font-size:22px;text-transform:uppercase}
h1{font-size:84px;line-height:1;margin:18px 0 12px;letter-spacing:-.03em} h1 em{color:#e8590c;font-style:normal}
.sub{font-size:27px;color:#5f6a72;margin-bottom:40px;line-height:1.35}
.r{display:flex;align-items:center;gap:22px;background:#fff;border:1px solid #e5e5e5;border-radius:22px;padding:34px 30px;margin-bottom:22px}
.n{font:700 30px ui-monospace,monospace;color:#9aa3a9;width:30px;flex:none}
.sw{width:50px;height:50px;border-radius:50%;border:2px solid rgba(0,0,0,.12);flex:none}
.m{font:800 26px Inter,sans-serif;color:#fff;background:#12161a;border-radius:12px;padding:10px 0;width:104px;text-align:center;flex:none}
.t{flex:1;display:flex;flex-direction:column;min-width:0} .t b{font-size:31px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.t small{font-size:22px;color:#5f6a72;margin-top:5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.p{display:flex;flex-direction:column;align-items:flex-end;flex:none} .p b{font:700 40px ui-monospace,monospace} .p small{font-size:19px;color:#5f6a72}
.p s{font:500 22px ui-monospace,monospace;color:#9aa3a9} .p b.d{color:#1f8a4c}
.f{margin-top:auto;display:flex;justify-content:space-between;align-items:center;font-size:25px;color:#5f6a72} .f b{color:#12161a;font-size:36px}
.logo{display:flex;align-items:center;gap:12px} .dot{width:36px;height:36px;border-radius:50%;background:#e8590c;box-shadow:inset 0 0 0 7px #fbf9f8,inset 0 0 0 11px #e8590c}
.swipe{color:#e8590c;font-weight:700}
"""


def html_pagina(kop: str, titel: str, sub: str, rijen: str, voet: str) -> str:
    return (f'<!doctype html><html><head><meta charset="utf-8"><style>{CSS}</style></head><body>'
            f'<div class="k">{kop}</div><h1>{titel}</h1><div class="sub">{sub}</div>{rijen}'
            f'<div class="f"><div class="logo"><span class="dot"></span><b>spoelprijs.nl</b></div><span>{voet}</span></div>'
            '</body></html>')


def e(x) -> str:
    return html.escape(str(x or ""))


def slide_materiaal(mat: str, rijen: list, S: dict, datum: str) -> str:
    items = ""
    for i, r in enumerate(rijen, 1):
        p, o = r["p"], r["o"]
        kl = len(r["kleuren"])
        gew = f"{p['weight'] / 1000:g}".replace(".", ",")
        sub = (f"{kl} kleuren" if kl > 1 else (p.get("colorName") or "")) + f" · {gew} kg · bij {S[o['shop']]['name']}"
        items += (f'<div class="r"><span class="n">{i}</span><span class="sw" style="background:{e(p.get("color") or "#ccc")}"></span>'
                  f'<div class="t"><b>{e(p["brand"])} {e(basisnaam(p["name"]))}</b><small>{e(sub)}</small></div>'
                  f'<div class="p"><b>{eur(r["kg"])}</b><small>per kg</small></div></div>')
    return html_pagina(f"Goedkoopste filament · {datum}", f"Top 5 <em>{e(mat)}</em>",
                       "Laagste prijs per kilo, op voorraad, inclusief verzendkosten<br>Losse spoelen tot 3 kg, elk product één keer",
                       items, "Elke ochtend bijgewerkt")


def slide_overzicht(beste: dict, S: dict, datum: str) -> str:
    items = ""
    for mat, r in beste.items():
        p, o = r["p"], r["o"]
        items += (f'<div class="r"><span class="m">{e(mat)}</span>'
                  f'<div class="t"><b>{e(p["brand"])} {e(basisnaam(p["name"]))}</b><small>bij {e(S[o["shop"]]["name"])}</small></div>'
                  f'<div class="p"><b>{eur(r["kg"])}</b><small>per kg</small></div></div>')
    return html_pagina(f"Prijzen van {datum}", "Goedkoopste<br><em>filament</em> vandaag",
                       "Per materiaal de laagste prijs per kilo,<br>inclusief verzendkosten. Swipe voor de top 5 →",
                       items, '<span class="swipe">Swipe →</span>')


def slide_dalers(rijen: list, datum: str) -> str:
    items = ""
    for i, r in enumerate(rijen, 1):
        p = r["p"]
        gew = f"{p['weight'] / 1000:g}".replace(".", ",")
        items += (f'<div class="r"><span class="n">{i}</span><span class="sw" style="background:{e(p.get("color") or "#ccc")}"></span>'
                  f'<div class="t"><b>{e(p["brand"])} {e(basisnaam(p["name"]))}</b><small>{e(p.get("colorName"))} · {gew} kg · bij {e(r["winkel"])} · −{r["pct"] * 100:.0f}%</small></div>'
                  f'<div class="p"><s>{eur(r["oud"])}</s><b class="d">{eur(r["nu"])}</b></div></div>')
    return html_pagina(f"Week tot {datum}", "Grootste <em>dalers</em>",
                       "Prijs per spoel nu vergeleken met 7 dagen geleden,<br>in dezelfde winkel (op voorraad, zonder verzendkosten)",
                       items, "Alle prijzen op spoelprijs.nl")


def samenvatting(r: dict, S: dict) -> dict:
    p, o = r["p"], r["o"]
    return {"merk": p["brand"], "naam": basisnaam(p["name"]), "kleuren": len(r["kleuren"]), "gram": p["weight"],
            "winkel": S[o["shop"]]["name"], "per_kg": round(r["kg"], 2)}


def main(argv: list[str]) -> int:
    data, history, uit = Path(argv[0]), Path(argv[1]), Path(argv[2])
    uit.mkdir(parents=True, exist_ok=True)
    d = json.loads(data.read_text(encoding="utf-8"))
    S = d["shops"]
    dag = dt.date.fromisoformat(str(d.get("updated", ""))[:10] or dt.date.today().isoformat())
    datum = f"{dag.day} {MAANDEN[dag.month - 1]}"

    lijsten = {m: top5(d, m) for m in MATERIALEN}
    lijsten = {m: r for m, r in lijsten.items() if len(r) == 5}
    daal = dalers(d, history)

    paginas: list[tuple[str, str]] = []
    if lijsten:
        paginas.append(("top5-0-overzicht.png", slide_overzicht({m: r[0] for m, r in lijsten.items()}, S, datum)))
    for m, r in lijsten.items():
        paginas.append((f"top5-{m.lower()}.png", slide_materiaal(m, r, S, datum)))
    if len(daal) >= 3:
        paginas.append(("dalers.png", slide_dalers(daal, datum)))

    from playwright.sync_api import sync_playwright  # pas hier: de rest werkt ook zonder browser
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        pg = b.new_page(viewport={"width": 1080, "height": 1350})
        for naam, inhoud in paginas:
            pg.set_content(inhoud)
            pg.wait_for_timeout(150)
            pg.screenshot(path=str(uit / naam))
        b.close()

    vast = Path(__file__).parent / "vast"  # vaste uitleg-afbeeldingen meenemen naar de social-branch
    uitleg = sorted(f.name for f in vast.glob("*.png")) if vast.is_dir() else []
    for naam in uitleg:
        (uit / naam).write_bytes((vast / naam).read_bytes())

    info = {
        "datum": dag.isoformat(),
        "carrousel": [n for n, _ in paginas if n.startswith("top5-")],
        "top5": {m: [samenvatting(x, S) for x in r] for m, r in lijsten.items()},
        "dalers": [{"merk": r["p"]["brand"], "naam": basisnaam(r["p"]["name"]), "kleur": r["p"].get("colorName"),
                    "gram": r["p"]["weight"], "winkel": r["winkel"], "oud": r["oud"], "nu": r["nu"], "pct": round(r["pct"] * 100)} for r in daal],
        "dalers_afbeelding": "dalers.png" if len(daal) >= 3 else None,
        "uitleg": uitleg,
        "producten": len(d["products"]),
        "winkels": len(S),
    }
    (uit / "top5.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(paginas)} afbeeldingen, {len(daal)} dalers")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
