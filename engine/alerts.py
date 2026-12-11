#!/usr/bin/env python3
"""Prijs- en voorraadalerts versturen via Brevo.

Draait na de dagelijkse prijzenrun. Haalt de actieve aanmeldingen op uit Brevo-lijst 3,
vergelijkt ze met data.json en mailt wie een melding verdient. Geheugen staat in alerts_state.json.

Standaard een proefrun: er wordt niets verstuurd en niets opgeslagen. Echt versturen kan alleen
met ALERTS_VERSTUUR=1 (en BREVO_API_KEY).

Bron van de aanmeldingen: staat ALERTS_API_URL + ALERTS_READ_TOKEN in de omgeving, dan komen ze uit de
Cloudflare Worker (cloudflare/worker.js): meerdere alerts per adres en echte afmeldlinks. Anders (oude route)
uit Brevo-lijst 3, met één alert per adres en afmelden via mail.

Een contact in Brevo heeft attributen PRODUCT (product-id), ALERT_TYPE (prijs/voorraad/beide),
MAX_PRIJS (per rol, incl. verzending) en TAAL (nl/en). Let op: een e-mailadres heeft maar één
set attributen, dus één alert per adres (de laatste aanmelding wint).
"""
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIJST_ID = 3
AFZENDER = {"name": "Spoelprijs", "email": "prijsalert@spoelprijs.nl"}
SITE = "https://spoelprijs.nl"
API = "https://api.brevo.com/v3"


def beste_aanbod(product, winkels):
    """Goedkoopste aanbod dat op voorraad is, met prijs per rol incl. verzending (NL)."""
    beste = None
    for o in product.get("offers", []):
        if not o.get("stock"):
            continue
        s = winkels.get(o["shop"], {})
        gratis = s.get("freeFrom")
        verzend = 0 if (gratis is not None and o["price"] >= gratis) else (s.get("ship") or 0)
        totaal = round(o["price"] + verzend, 2)
        if beste is None or totaal < beste[0]:
            beste = (totaal, o)
    return beste


def beslis(contact, product, nu_voorraad, beste, vorige_voorraad, verzonden):
    """Geeft een lijst meldingen ('prijs' of 'voorraad') en past verzonden aan voor opnieuw scherpstellen."""
    attr = contact.get("attributes") or {}
    soort = (attr.get("ALERT_TYPE") or "").strip().lower()
    email = contact["email"]
    pid = attr.get("PRODUCT")
    acties = []
    if soort in ("prijs", "beide"):
        try:
            maximum = float(str(attr.get("MAX_PRIJS")).replace(",", "."))
        except (TypeError, ValueError):
            maximum = 0
        sleutel = f"{email}|{pid}|prijs"
        if beste and maximum > 0 and beste[0] <= maximum:
            if sleutel not in verzonden:
                acties.append("prijs")
        elif sleutel in verzonden:
            del verzonden[sleutel]  # prijs is weer boven het maximum: opnieuw scherpstellen
    if soort in ("voorraad", "beide"):
        if vorige_voorraad is False and nu_voorraad:
            acties.append("voorraad")
    return acties


def mail(contact, product, winkels, beste, soort, maximum):
    attr = contact.get("attributes") or {}
    taal = "en" if (attr.get("TAAL") or "").lower() == "en" else "nl"
    naam = f"{product['brand']} {product['name']} {product.get('colorName', '')}".strip()
    totaal, o = beste
    winkel = winkels.get(o["shop"], {}).get("name", o["shop"])
    link = f"{SITE}/?q={urllib.parse.quote(naam)}&utm_source=alert&utm_medium=email&utm_campaign=alert_{soort}"
    prijs = f"€ {totaal:.2f}".replace(".", ",") if taal == "nl" else f"€{totaal:.2f}"
    if taal == "nl":
        onderwerp = f"Goed nieuws: {naam} is " + ("goedkoper" if soort == "prijs" else "weer op voorraad")
        regel = (f"{naam} is nu {prijs} per rol (incl. verzending) bij {winkel}, onder je maximum." if soort == "prijs"
                 else f"{naam} is weer op voorraad, vanaf {prijs} per rol (incl. verzending) bij {winkel}.")
        knop, na = "Bekijk op Spoelprijs", "De prijs en voorraad kunnen intussen veranderd zijn. De winkel is leidend."
        af = "Geen alerts meer? Mail naar info@spoelprijs.nl met 'afmelden' en we verwijderen je meteen."
        hoi = "Hoi,"
    else:
        onderwerp = f"Good news: {naam} is " + ("cheaper" if soort == "prijs" else "back in stock")
        regel = (f"{naam} is now {prijs} per spool (incl. shipping) at {winkel}, below your maximum." if soort == "prijs"
                 else f"{naam} is back in stock, from {prijs} per spool (incl. shipping) at {winkel}.")
        knop, na = "View on Spoelprijs", "Price and stock may have changed since. The shop's own page is leading."
        af = "No more alerts? Email info@spoelprijs.nl with 'unsubscribe' and we will remove you right away."
        hoi = "Hi,"
    afmeld = contact.get("afmeld")
    if afmeld:
        alle = contact.get("afmeld_alle")
        af = (f'<a href="{afmeld}" style="color:#5f6a72">{"Deze alert uitzetten" if taal == "nl" else "Turn off this alert"}</a>'
              + (f' · <a href="{alle}" style="color:#5f6a72">{"Alle alerts uitzetten" if taal == "nl" else "Turn off all alerts"}</a>' if alle else ""))
    html = (f'<div style="font-family:Arial,Helvetica,sans-serif;color:#12161a;max-width:560px;font-size:16px;line-height:1.5">'
            f'<p style="font-size:20px;font-weight:bold">Spoelprijs</p><p>{hoi}</p><p>{regel}</p>'
            f'<p><a href="{link}" style="display:inline-block;background:#ec5f1a;color:#fff;text-decoration:none;'
            f'font-weight:bold;padding:12px 22px;border-radius:999px">{knop}</a></p>'
            f'<p style="font-size:14px;color:#5f6a72">{na}</p>'
            f'<p style="font-size:12px;color:#5f6a72;border-top:1px solid #e4e7ea;padding-top:12px">{af}<br>'
            f'Spoelprijs, The IT Assistant, KvK 78095131 · <a href="{SITE}/privacy/" style="color:#5f6a72">Privacy</a></p></div>')
    return {"sender": AFZENDER, "to": [{"email": contact["email"]}], "subject": onderwerp, "htmlContent": html,
            "replyTo": {"email": "info@spoelprijs.nl"}, "tags": ["alert", soort],
            "headers": ({"List-Unsubscribe": f"<{afmeld}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"} if afmeld
                        else {"List-Unsubscribe": "<mailto:info@spoelprijs.nl?subject=afmelden>"})}


def brevo(methode, pad, sleutel, body=None):
    req = urllib.request.Request(API + pad, method=methode, data=json.dumps(body).encode() if body else None,
                                 headers={"api-key": sleutel, "accept": "application/json", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        tekst = r.read().decode()
        return json.loads(tekst) if tekst else {}


def contacten_worker(basis, token):
    """Actieve alerts uit de Worker, in dezelfde vorm als een Brevo-contact (plus afmeldlinks)."""
    req = urllib.request.Request(basis.rstrip("/") + "/list", headers={"Authorization": "Bearer " + token, "User-Agent": "Spoelprijs-alerts/1.0 (+https://spoelprijs.nl)", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        rijen = json.loads(r.read().decode())
    uit = []
    for a in rijen:
        uit.append({"email": a["email"], "id": a["id"],
                    "attributes": {"PRODUCT": a["product"], "ALERT_TYPE": a["type"], "MAX_PRIJS": str(a.get("max") or 0), "TAAL": a.get("taal", "nl")},
                    "afmeld": f"{basis.rstrip('/')}/unsubscribe?t={a['id']}",
                    "afmeld_alle": f"{basis.rstrip('/')}/unsubscribe-all?e={urllib.parse.quote(a['email'])}&s={a['alle']}"})
    return uit


def contacten(sleutel):
    uit, offset = [], 0
    while True:
        d = brevo("GET", f"/contacts/lists/{LIJST_ID}/contacts?limit=500&offset={offset}", sleutel)
        rij = d.get("contacts", [])
        uit += [c for c in rij if not c.get("emailBlacklisted")]
        if len(rij) < 500:
            return uit
        offset += 500


def main():
    echt = os.environ.get("ALERTS_VERSTUUR") == "1"
    sleutel = os.environ.get("BREVO_API_KEY", "")
    if not sleutel:
        print("Geen BREVO_API_KEY: niets te doen.")
        return 0
    data = json.loads((ROOT / "data.json").read_text(encoding="utf-8"))
    winkels = data["shops"]
    producten = {p["id"]: p for p in data["products"]}
    pad = ROOT / "alerts_state.json"
    staat = json.loads(pad.read_text(encoding="utf-8")) if pad.exists() else {}
    voorraad_vorig = staat.get("voorraad", {})
    verzonden = staat.get("verzonden", {})
    voorraad_nu = {}
    verstuurd = 0
    api, token = os.environ.get("ALERTS_API_URL", ""), os.environ.get("ALERTS_READ_TOKEN", "")
    lijst = contacten_worker(api, token) if api and token else contacten(sleutel)
    print(f"{len(lijst)} actieve alerts, modus: {'ECHT' if echt else 'PROEF'}")
    for c in lijst:
        attr = c.get("attributes") or {}
        pid = attr.get("PRODUCT")
        p = producten.get(pid)
        if not p:
            print(f"  onbekend product {pid!r} voor {c['email']}")
            continue
        beste = beste_aanbod(p, winkels)
        nu = beste is not None
        voorraad_nu[pid] = nu
        for soort in beslis(c, p, nu, beste, voorraad_vorig.get(pid), verzonden):
            try:
                maximum = float(str(attr.get("MAX_PRIJS")).replace(",", "."))
            except ValueError:
                maximum = 0
            bericht = mail(c, p, winkels, beste, soort, maximum)
            print(f"  -> {soort}-alert voor {c['email']}: {bericht['subject']}")
            if echt:
                brevo("POST", "/smtp/email", sleutel, bericht)
                verzonden[f"{c['email']}|{pid}|{soort}"] = {"datum": date.today().isoformat(), "prijs": beste[0]}
                verstuurd += 1
    if echt:
        for pid, v in voorraad_nu.items():
            voorraad_vorig[pid] = v
        pad.write_text(json.dumps({"voorraad": voorraad_vorig, "verzonden": verzonden}, indent=1, sort_keys=True), encoding="utf-8")
    print(f"Klaar, {verstuurd} verstuurd.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
