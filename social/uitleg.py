"""Maakt eenmalig de vaste uitleg-afbeeldingen (1080x1350) in social/vast/.
Gebruik: python social/uitleg.py   (alleen opnieuw draaien als de teksten veranderen)"""
import html
from pathlib import Path

from maak import CSS  # zelfde huisstijl als de dagelijkse top 5

UITLEG = [
    ("01-prijs-per-kilo", "Slim vergelijken", "Waarom <em>per kilo</em>?",
     "Spoelen zijn niet allemaal 1 kg. Een goedkope spoel kan per kilo juist duur zijn.",
     [("Spoel A", "€ 17,99 voor 750 g", "€ 23,99 /kg"),
      ("Spoel B", "€ 21,99 voor 1 kg", "€ 21,99 /kg"),
      ("Spoel C", "€ 39,99 voor 2 kg", "€ 20,00 /kg")],
     "De goedkoopste spoel (A) is per kilo het duurst"),
    ("02-verzendkosten", "Slim vergelijken", "Verzending <em>telt mee</em>",
     "Een lage prijs met hoge verzendkosten is vaak duurder dan het lijkt.",
     [("Winkel A", "€ 16,99 + € 6,95 verzending", "€ 23,94"),
      ("Winkel B", "€ 19,49, gratis verzending", "€ 19,49"),
      ("Winkel C", "€ 17,99 + € 3,95 verzending", "€ 21,94")],
     "Spoelprijs rekent verzending altijd mee"),
    ("03-pla-vs-petg", "Welk filament?", "<em>PLA</em> of <em>PETG</em>?",
     "De twee populairste materialen, elk met een eigen sterke kant.",
     [("PLA", "Makkelijk printen, strak resultaat, weinig geur", "Decoratie"),
      ("PETG", "Taaier, beter bestand tegen warmte en vocht", "Functioneel"),
      ("Let op", "PLA wordt zacht rond 55-60 °C, bijvoorbeeld in een hete auto", "Tip")],
     "Twijfel je? Begin met PLA"),
    ("04-abs-vs-asa", "Welk filament?", "<em>ABS</em> of <em>ASA</em>?",
     "Allebei sterk en hittebestendig, maar niet even makkelijk.",
     [("ABS", "Sterk en hittebestendig, maar kan kromtrekken", "Binnen"),
      ("ASA", "Lijkt op ABS, maar UV-bestendig", "Buiten"),
      ("Beide", "Liefst een dichte printer en een goed geventileerde ruimte", "Tip")],
     "Voor buiten: kies ASA"),
    ("05-tpu", "Welk filament?", "Flexibel met <em>TPU</em>",
     "Rubberachtig filament voor hoesjes, voetjes en dempers.",
     [("95A", "Het meest gebruikte, nog redelijk stevig", "Start hier"),
      ("Lager getal", "Zachter en flexibeler, maar lastiger te printen", "Gevorderd"),
      ("Printen", "Langzaam printen helpt, direct drive werkt het best", "Tip")],
     "Hoe lager de Shore-waarde, hoe zachter"),
    ("06-droog-bewaren", "Tip", "Filament <em>droog</em> houden",
     "Filament neemt vocht op uit de lucht. Dat zie je terug in je print.",
     [("Signalen", "Knisperen, draadjes en een ruw oppervlak", "Vochtig"),
      ("Bewaren", "Afgesloten bak of zak met silicagel", "Voorkomen"),
      ("Drogen", "Filamentdroger of oven op lage temperatuur", "Oplossen")],
     "Vooral PETG, TPU en nylon zijn gevoelig"),
]


def pagina(kop, titel, sub, rijen, voet):
    items = "".join(
        f'<div class="r"><div class="t"><b>{html.escape(a)}</b><small style="white-space:normal">{html.escape(b)}</small></div>'
        f'<div class="p"><b style="font-size:34px">{html.escape(c)}</b></div></div>' for a, b, c in rijen)
    return (f'<!doctype html><html><head><meta charset="utf-8"><style>{CSS} .r{{padding:56px 36px;margin-bottom:28px}} .t b{{font-size:40px}} .t small{{font-size:28px;margin-top:10px;line-height:1.3}} .sub{{font-size:31px;margin-bottom:48px}} h1{{font-size:92px;margin-top:22px}}</style></head><body>'
            f'<div class="k">{kop}</div><h1>{titel}</h1><div class="sub">{html.escape(sub)}</div>{items}'
            f'<div class="sub" style="margin:26px 0 0;color:#12161a;font-weight:700;font-size:34px">→ {html.escape(voet)}</div>'
            '<div class="f"><div class="logo"><span class="dot"></span><b>spoelprijs.nl</b></div><span>Vergelijk prijs per kilo</span></div>'
            '</body></html>')


if __name__ == "__main__":
    from playwright.sync_api import sync_playwright
    uit = Path(__file__).parent / "vast"
    uit.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        pg = b.new_page(viewport={"width": 1080, "height": 1350})
        for naam, kop, titel, sub, rijen, voet in UITLEG:
            pg.set_content(pagina(kop, titel, sub, rijen, voet))
            pg.wait_for_timeout(150)
            pg.screenshot(path=str(uit / f"uitleg-{naam}.png"))
        b.close()
    print("klaar")
