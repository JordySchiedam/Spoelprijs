"""Tests voor de prijzenmotor. Draaien met:  python -m unittest discover -s engine/tests"""

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prijzen as pz  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures"


def furl(naam):
    return (FIX / naam).as_uri()


class TestParsers(unittest.TestCase):
    def test_prijs(self):
        self.assertEqual(pz.parse_prijs("€ 1.234,56"), 1234.56)
        self.assertEqual(pz.parse_prijs("16,49"), 16.49)
        self.assertEqual(pz.parse_prijs("16.49"), 16.49)
        self.assertEqual(pz.parse_prijs("1,234.50"), 1234.5)
        self.assertEqual(pz.parse_prijs("1.299"), 1299.0)
        self.assertEqual(pz.parse_prijs(20), 20.0)
        self.assertIsNone(pz.parse_prijs("gratis"))
        self.assertIsNone(pz.parse_prijs("0,00"))

    def test_voorraad(self):
        self.assertTrue(pz.parse_voorraad("https://schema.org/InStock"))
        self.assertFalse(pz.parse_voorraad("https://schema.org/OutOfStock"))
        self.assertFalse(pz.parse_voorraad("Niet op voorraad"))
        self.assertTrue(pz.parse_voorraad("1"))
        self.assertIsNone(pz.parse_voorraad(""))

    def test_pagina_jsonld(self):
        r = pz.lees_pagina((FIX / "pagina_jsonld.html").read_text(), "6933582309633")
        self.assertEqual((r["price"], r["stock"], r["bron"]), (20.10, True, "json-ld"))

    def test_pagina_meta(self):
        r = pz.lees_pagina((FIX / "pagina_meta.html").read_text())
        self.assertEqual((r["price"], r["stock"], r["bron"]), (19.95, False, "meta"))

    def test_pagina_kapot(self):
        with self.assertRaises(ValueError):
            pz.lees_pagina((FIX / "pagina_kapot.html").read_text())

    def test_feed_gz(self):
        idx = pz.lees_feed(pz.Ophaler(0).haal(furl("awin_feed.csv.gz")), {
            "ean": "ean", "id": "merchant_product_id", "prijs": "search_price",
            "voorraad": "in_stock", "url": "aw_deep_link"})
        self.assertEqual(idx["ean:6933582309633"]["price"], 15.99)
        self.assertEqual(idx["ean:6933582399999"]["price"], 24.49)
        self.assertFalse(idx["id:SUN-TPU-GN"]["stock"])

    def test_affiliate(self):
        w = {"affiliate": True, "affiliate_sjabloon": "{url_raw}?tag={tag}", "affiliate_env": {"tag": "TEST_TAG"}}
        os.environ.pop("TEST_TAG", None)
        self.assertEqual(pz.affiliate_url("https://a.nl/dp/X", w), "https://a.nl/dp/X")
        os.environ["TEST_TAG"] = "spoel-21"
        self.assertEqual(pz.affiliate_url("https://a.nl/dp/X", w), "https://a.nl/dp/X?tag=spoel-21")


class TestDraai(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.winkels = {
            "jake": {"naam": "3DJake", "type": "feed", "affiliate": True, "feed_url": furl("awin_feed.csv.gz"),
                     "kolommen": {"ean": "ean", "id": "merchant_product_id", "prijs": "search_price",
                                  "voorraad": "in_stock", "url": "aw_deep_link"},
                     "verzending": 4.95, "gratis_vanaf": 49},
            "pro": {"naam": "Proshop", "type": "html", "affiliate": False, "verzending": 6.99, "gratis_vanaf": None},
            "amz": {"naam": "Amazon.nl", "type": "handmatig", "affiliate": True, "max_dagen_handmatig": 1,
                    "affiliate_sjabloon": "{url_raw}?tag={tag}", "affiliate_env": {"tag": "TEST_TAG"},
                    "verzending": 3.99, "gratis_vanaf": 20},
        }
        self.producten = [
            {"id": "matte-wit", "brand": "SUNLU", "name": "PLA Matte", "material": "PLA", "color": "#fff",
             "colorName": "Wit", "weight": 1000, "ean": "6933582309633",
             "winkels": {"jake": {}, "pro": {"url": furl("pagina_jsonld.html")},
                         "amz": {"url": "https://www.amazon.nl/dp/X", "prijs": 17.49, "gecontroleerd": "2026-11-17"}}},
            {"id": "kapot", "brand": "X", "name": "Y", "material": "PLA", "color": "#000", "colorName": "Zwart",
             "weight": 1000, "winkels": {"pro": {"url": furl("pagina_kapot.html")}}},
        ]
        (self.tmp / "w.json").write_text(json.dumps(self.winkels))
        (self.tmp / "p.json").write_text(json.dumps(self.producten))
        os.environ["TEST_TAG"] = "spoel-21"
        self.nu = datetime(2026, 11, 17, 22, 0, tzinfo=pz.TZ)

    def run_(self, nu=None):
        return pz.draai(self.tmp / "w.json", self.tmp / "p.json", self.tmp / "data.json", self.tmp / "h.csv",
                        ophaler=pz.Ophaler(0), nu=nu or self.nu)

    def test_volledige_run(self):
        res = self.run_()
        data = json.loads((self.tmp / "data.json").read_text())
        self.assertEqual(len(data["products"]), 2)  # kapot product blijft staan, zonder prijs
        self.assertEqual(data["products"][1]["offers"], [])
        offers = {o["shop"]: o for o in data["products"][0]["offers"]}
        self.assertEqual(offers["jake"]["price"], 15.99)
        self.assertTrue(offers["jake"]["url"].startswith("https://www.awin1.com"))
        self.assertEqual(offers["pro"]["price"], 20.10)
        self.assertEqual(offers["amz"]["url"], "https://www.amazon.nl/dp/X?tag=spoel-21")
        self.assertEqual(res["_rapport"]["ok"], 3)
        self.assertEqual(len(res["_rapport"]["mislukt"]), 1)
        self.assertEqual(len((self.tmp / "h.csv").read_text().strip().splitlines()), 4)  # kop + 3

    def test_oude_prijs_bij_storing(self):
        self.run_()
        # Proshop-pagina 'valt weg'
        self.producten[0]["winkels"]["pro"]["url"] = furl("bestaat_niet.html")
        (self.tmp / "p.json").write_text(json.dumps(self.producten))
        res = self.run_(self.nu + timedelta(days=1))
        pro = [o for o in res["products"][0]["offers"] if o["shop"] == "pro"][0]
        self.assertTrue(pro["stale"])
        self.assertEqual(pro["price"], 20.10)
        # na 4 dagen verdwijnt hij
        res = self.run_(self.nu + timedelta(days=4))
        self.assertFalse([o for o in res["products"][0]["offers"] if o["shop"] == "pro"])

    def test_handmatige_prijs_te_oud(self):
        res = self.run_(self.nu + timedelta(days=3))
        self.assertFalse([o for o in res["products"][0]["offers"] if o["shop"] == "amz"])


class TestAutoCatalogus(unittest.TestCase):
    def test_herken(self):
        p = pz.herken_filament("eSUN PETG Black, 1.75 mm / 1000 g", "Filament", "eSUN", "Black")
        self.assertEqual((p["material"], p["weight"], p["name"], p["colorName"], p["color"]), ("PETG", 1000, "PETG", "Zwart", "#1b1b1b"))
        p = pz.herken_filament("3DJake ecoPLA Matt Black, 1.75 mm / 1000 g", "Filament", "3DJake", "Black")
        self.assertTrue(p["matte"])
        p = pz.herken_filament("SUNLU PLA+ Bundle 4x 1 kg, 1.75 mm", "Filament", "SUNLU", "Mixed")
        self.assertEqual((p["material"], p["weight"]), ("PLA", 4000))
        for t in ["Elegoo ABS-Like Resin V2.0 1kg", "Fillamentum PLA Pellets 1kg", "Anycubic PC 10- Deals *100 1KG",
                  "Bambu Lab PLA Basic 10-20 Pack Refill *20 Black 1kg", "Rosa3D Megapack 10x ReFill PLA Starter 1kg"]:
            self.assertIsNone(pz.herken_filament(t, "Filament", t.split()[0], ""), t)
        self.assertEqual(pz.herken_filament("Fillamentum PETG HFFR | 750 g | 1.75", "Filament", "Fillamentum", "")["name"], "PETG Hffr")
        p = pz.herken_filament("Siraya Tech Flex TPU 95A Black, 1.75 mm / 1000 g", "Filament", "Siraya Tech", "Black")
        self.assertEqual((p["material"], p["shore"]), ("TPU", "95A"))
        # Geen filament, verkeerde diameter of geen gewicht: niet toevoegen
        self.assertIsNone(pz.herken_filament("Prusa Core One 3D Printer Kit", "3D Printers"))
        self.assertIsNone(pz.herken_filament("PLA Extrafill White, 2.85 mm / 750 g", "Filament"))
        self.assertIsNone(pz.herken_filament("Elegoo PLA Grey 1.75 mm", "Filament"))
        # Dichtheid (g/cm³) is geen gewicht
        self.assertIsNone(pz.herken_filament("PLA White 1.75 mm, 1.24 g/cm3", "Filament"))

    def test_draai_met_auto(self):
        tmp = Path(tempfile.mkdtemp())
        winkels = {"jake": {"naam": "3DJake", "type": "feed", "affiliate": True, "auto_catalogus": True,
                            "feed_url": furl("awin_auto.csv"),
                            "kolommen": {"ean": "ean", "id": "merchant_product_id", "naam": "product_name",
                                         "prijs": "search_price", "voorraad": "in_stock", "url": "aw_deep_link",
                                         "merk": "brand_name", "kleur": "colour", "categorie": "merchant_category"},
                            "verzending": 4.95, "gratis_vanaf": 49}}
        catalogus = [{"id": "sunlu-pla-matte-white", "brand": "SUNLU", "name": "PLA Matte", "material": "PLA",
                      "color": "#fff", "colorName": "Wit", "weight": 1000, "ean": "6933582309633", "winkels": {}}]
        (tmp / "w.json").write_text(json.dumps(winkels))
        (tmp / "p.json").write_text(json.dumps(catalogus))
        res = pz.draai(tmp / "w.json", tmp / "p.json", tmp / "d.json", None, ophaler=pz.Ophaler(0))
        ids = [p["id"] for p in res["products"]]
        # Catalogusproduct krijgt automatisch de feedprijs, zonder dubbel product
        self.assertEqual(res["products"][0]["offers"][0]["price"], 15.99)
        self.assertEqual(sum(1 for p in res["products"] if p.get("ean") == "6933582309633"), 1)
        # 5 nieuwe: eSUN PETG, PolyFlex 750 g, PLA+ bundel, ecoPLA Matt, PolyTerra (printer, 2.85 mm en zonder gewicht vallen af)
        self.assertEqual(res["_rapport"]["auto"], 5)
        self.assertEqual(len(ids), 6)
        tpu = next(p for p in res["products"] if p["material"] == "TPU")
        self.assertEqual(tpu["weight"], 750)
        self.assertTrue(all(p["offers"] for p in res["products"]))


class TestValuta(unittest.TestCase):
    def test_alleen_euro(self):
        csvtekst = "ean,search_price,currency,product_name\n111,20.00,EUR,PLA zwart\n222,25.00,USD,PLA wit\n"
        idx = pz.lees_feed(csvtekst.encode(), {"ean": "ean", "prijs": "search_price", "valuta": "currency", "naam": "product_name"})
        self.assertIn("ean:111", idx)
        self.assertNotIn("ean:222", idx)


class NepOphaler:
    def __init__(self, paginas):
        self.paginas = paginas
        self.gevraagd = []
    def haal(self, url, robots=True):
        self.gevraagd.append(url)
        for k, v in self.paginas.items():
            if url.startswith(k):
                return v.encode("utf-8") if isinstance(v, str) else v
        raise OSError("404 " + url)


SHOPIFY = json.dumps({"products": [
    {"title": "PLA - OFF Black", "handle": "pla-off-black", "vendor": "TM3D", "product_type": "", "tags": [],
     "options": [{"name": "Diameter"}, {"name": "Gewicht"}],
     "variants": [{"id": 1, "option1": "1.75mm", "option2": "1KG", "price": "11.99", "available": True},
                  {"id": 2, "option1": "2.85mm", "option2": "1KG", "price": "12.99", "available": True}]},
    {"title": "Polymaker PolyTerra PLA", "handle": "polyterra", "vendor": "Polymaker", "product_type": "Filament", "tags": [],
     "options": [{"name": "Kleur"}, {"name": "Gewicht"}],
     "variants": [{"id": 3, "option1": "Charcoal Black", "option2": "1 kg", "price": "19.99", "available": False}]},
    {"title": "Spoelhouder", "handle": "houder", "vendor": "TM3D", "product_type": "Accessoire", "tags": [],
     "options": [{"name": "Title"}], "variants": [{"id": 4, "option1": "Default Title", "price": "5.00", "available": True}]},
]})

BAMBU = """<html><script type="application/ld+json">{"@context":"https://schema.org/","@type":"ProductGroup","name":"PLA Pure",
"brand":{"@type":"Brand","name":"Bambu Lab"},"hasVariant":[
{"@type":"Product","sku":"11","name":"PLA Pure - Milky Pink (17200) / Refill / 1kg","offers":{"@type":"Offer","url":"https://b/x?id=11","priceCurrency":"EUR","price":18.99,"availability":"https://schema.org/InStock"}},
{"@type":"Product","sku":"12","name":"PLA Pure - Milky Pink (17200) / Spool / 1kg","offers":{"@type":"Offer","url":"https://b/x?id=12","priceCurrency":"EUR","price":22.99,"availability":"https://schema.org/OutOfStock"}}]}</script></html>"""

ITEMLIST = """<html><script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"OnlineStore","name":"X"},
{"@type":"ItemList","itemListElement":[{"@type":"ListItem","position":1,"url":"https://d/p/a/","item":{"@type":"Product","sku":"Q1","gtin13":"6971636403180",
"name":"3D Filament Creality PLA+ 1.75mm grijs 1kg","brand":{"@type":"Brand","name":"Creality"},
"offers":[{"@type":"Offer","url":"https://d/p/a/","availability":"https://schema.org/InStock","price":11.22,"priceCurrency":"EUR"}]}}]}]}</script></html>"""

PRODUCTPAGINA = """<script type="application/ld+json">{"@context":"https://schema.org","@type":"Product","name":"Fiberlogy Easy PLA Black 1 kg",
"brand":{"@type":"Brand","name":"Fiberlogy"},"gtin13":"5902560990706","sku":"F1","additionalProperty":[{"@type":"PropertyValue","name":"Kleur","value":"Zwart"}],
"offers":{"@type":"Offer","availability":"https://schema.org/InStock","price":23.95,"priceCurrency":"EUR","url":"https://f/pla-filament/easy-black"}}</script>"""

SITEMAP = "<urlset><url><loc>https://f/pla-filament/easy-black</loc></url><url><loc>https://f/over-ons</loc></url></urlset>"


MAGENTO = """<html><h1 class="page-title"><span>PLA-Matte</span></h1>
<script type="text/x-magento-init">{"[data-role=swatch-options]": {"Magento_Swatches/js/swatch-renderer": {"jsonConfig": {"attributes":{"93":{"id":"93","code":"color","label":"Color","options":[{"id":"58","label":"BLACK","products":[3167]},{"id":"50","label":"MINT GREEN","products":[3164]}]}},"optionPrices":{"3167":{"finalPrice":{"amount":12.99}},"3164":{"finalPrice":{"amount":13.99}}},"salable":{"93":{"58":[3167]}},"sku":{"3167":"PLA-MT175O-BK1P1","3164":"PLA-MT175O-MG1P1"}}, "jsonSwatchConfig": {}}}}</script></html>"""


class TestMagento(unittest.TestCase):
    W = {"merk": "eSUN", "categorie_extra": "filament", "standaard_gewicht": 1000, "titel_uitsluiten": "resin|\\bset\\b"}

    def test_varianten(self):
        idx = {}
        self.assertEqual(pz._uit_magento(MAGENTO, "https://e/pla-matte-product", self.W, idx), 2)
        zwart, mint = idx["id:PLA-MT175O-BK1P1"], idx["id:PLA-MT175O-MG1P1"]
        self.assertEqual((zwart["price"], zwart["stock"], mint["stock"]), (12.99, True, False))
        p = pz.herken_filament(mint["title"], mint["categorie"], mint["brand"], mint["kleur"])
        self.assertEqual((p["brand"], p["material"], p["weight"], p["colorName"], p.get("matte")), ("eSUN", "PLA", 1000, "Mintgroen" if pz.kleur_nl("Mint Green") == "Mintgroen" else pz.kleur_nl("Mint Green"), True))

    def test_gewicht_in_titel_en_uitsluiten(self):
        idx = {}
        pz._uit_magento(MAGENTO.replace("PLA-Matte", "PLA+5KG1.75MM"), "https://e/x-product", self.W, idx)
        a = idx["id:PLA-MT175O-BK1P1"]
        self.assertEqual(pz.herken_filament(a["title"], a["categorie"], a["brand"], a["kleur"])["weight"], 5000)
        self.assertEqual(pz._uit_magento(MAGENTO.replace("PLA-Matte", "S300 Standard Resin"), "https://e/r-product", self.W, {}), 0)
        self.assertEqual(pz.herken_filament("eSUN eABS-HS 1.75mm 1000g", "filament", "eSUN")["material"], "ABS")

    def test_nepprijs_overslaan(self):
        w = dict(self.W, max_prijs_per_kg=60)
        self.assertEqual(pz._uit_magento(MAGENTO.replace("12.99", "87.99").replace("13.99", "87.99"), "https://e/x-product", w, {}), 0)
        self.assertEqual(pz._uit_magento(MAGENTO, "https://e/x-product", w, {}), 2)


class TestCatalogus(unittest.TestCase):
    def test_shopify(self):
        o = NepOphaler({"https://s/products.json?limit=250&page=1": SHOPIFY, "https://s/products.json?limit=250&page=2": '{"products": []}'})
        idx, samen = pz.lees_catalogus({"methode": "shopify", "url": "https://s", "categorie_extra": "filament"}, o)
        tm = idx["id:1"]
        self.assertEqual(tm["kleur"], "OFF Black")
        self.assertEqual(tm["price"], 11.99)
        p = pz.herken_filament(tm["title"], tm["categorie"], tm["brand"], tm["kleur"])
        self.assertEqual((p["material"], p["weight"], p["colorName"]), ("PLA", 1000, "OFF Black"))
        self.assertIsNone(pz.herken_filament(idx["id:2"]["title"], idx["id:2"]["categorie"]))  # 2,85 mm
        self.assertFalse(idx["id:3"]["stock"])
        self.assertEqual(idx["id:3"]["kleur"], "Charcoal Black")
        self.assertIn("?variant=3", idx["id:3"]["url"])

    def test_productgroep_varianten(self):
        idx = {}
        pz._uit_jsonld(BAMBU, "https://b/x", {"categorie_extra": "filament"}, idx)
        a = idx["id:11"]
        self.assertEqual((a["brand"], a["kleur"], a["price"]), ("Bambu Lab", "Milky Pink", 18.99))
        p = pz.herken_filament(a["title"], a["categorie"], a["brand"], a["kleur"])
        self.assertEqual(p["name"], "PLA Pure Refill")
        self.assertFalse(idx["id:12"]["stock"])

    def test_itemlist_en_kleur_uit_titel(self):
        o = NepOphaler({"https://d/g/pla/": ITEMLIST})
        idx, _ = pz.lees_catalogus({"methode": "categorie", "paginas": ["https://d/g/pla/"]}, o)
        a = idx["ean:6971636403180"]
        self.assertEqual(a["price"], 11.22)
        p = pz.herken_filament(a["title"], a["categorie"], a["brand"], a["kleur"])
        self.assertEqual((p["colorName"], p["material"]), ("Grijs", "PLA"))

    def test_sitemap(self):
        o = NepOphaler({"https://f/sitemap.xml": SITEMAP, "https://f/pla-filament/easy-black": PRODUCTPAGINA})
        idx, samen = pz.lees_catalogus({"methode": "sitemap", "sitemap": "https://f/sitemap.xml", "url_filter": r"-filament/"}, o)
        self.assertNotIn("https://f/over-ons", o.gevraagd)
        a = idx["ean:5902560990706"]
        self.assertEqual((a["kleur"], a["price"]), ("Zwart", 23.95))

    def test_koppelen_op_sleutel(self):
        bestaand = [{"id": "pt", "brand": "Polymaker", "name": "PolyTerra PLA", "colorName": "Charcoal Black", "weight": 1000, "winkels": {}}]
        o = NepOphaler({"https://s/products.json?limit=250&page=1": SHOPIFY, "https://s/products.json?limit=250&page=2": '{"products": []}'})
        idx, _ = pz.lees_catalogus({"methode": "shopify", "url": "https://s"}, o)
        self.assertIn("sleutel:" + pz.sleutel_van(bestaand[0]), idx)
        nieuw = pz.auto_producten({"filamentz": idx}, {"filamentz": {"auto_catalogus": True}}, bestaand)
        self.assertTrue(all(p["brand"] != "Polymaker" for p in nieuw))
        self.assertIn("filamentz", bestaand[0]["winkels"])


class TestGeschiedenis(unittest.TestCase):
    def test_laagste_per_dag(self):
        with tempfile.TemporaryDirectory() as d:
            h = Path(d) / "history.csv"
            h.write_text("datum,product,winkel,prijs,voorraad\n"
                         "2026-11-01,a,x,20.00,1\n2026-11-01,a,y,15.00,0\n2026-11-02,a,y,14.00,1\n"
                         "2025-01-01,a,x,1.00,1\n", encoding="utf-8")
            data = pz.schrijf_geschiedenis(h, Path(d) / "geschiedenis.json", datetime(2026, 12, 1, tzinfo=pz.TZ))
            self.assertEqual(data["p"]["a"], [["2026-11-01", 20.0, "x"], ["2026-11-02", 14.0, "y"]])
            self.assertTrue((Path(d) / "geschiedenis.json").exists())


class TestMerkEnNaam(unittest.TestCase):
    def test_een_merk(self):
        self.assertEqual({pz.merk_canon(m) for m in ("Esun", "eSun", "eSUN")}, {"eSUN"})

    def test_zelfde_filament_twee_winkels(self):
        a = pz.herken_filament("Esun 3D printer Filament ABS+ 1,75mm zwart 1kg", "", "Esun", "")
        b = pz.herken_filament("ABS+ filament 1kg", "filament", "eSun", "Zwart")
        self.assertEqual(a["name"], "ABS+")
        self.assertEqual(pz.sleutel_van(a), pz.sleutel_van(b))


class TestPaginas(unittest.TestCase):
    def test_paginas_en_sitemap(self):
        sys.path.insert(0, str(Path(pz.__file__).parent))
        import paginas
        prods = [{"id": f"p{i}", "brand": "eSUN", "name": "PLA+", "material": "PLA", "colorName": k, "color": "#000000", "weight": 1000,
                  "offers": [{"shop": "a", "price": 15 + i, "stock": True, "url": "https://a/x"}]} for i, k in enumerate(["Zwart", "Wit", "Grijs", "Rood", "Blauw"])]
        data = {"updated": "2026-12-03T05:00:00+01:00", "shops": {"a": {"name": "Winkel A", "ship": 5, "freeFrom": None}}, "products": prods}
        with tempfile.TemporaryDirectory() as d:
            paden = paginas.maak_paginas(data, Path(d))
            self.assertIn("/filament/pla/", paden)
            self.assertIn("/merk/esun/pla/", paden)
            pla = (Path(d) / "filament/pla/index.html").read_text(encoding="utf-8")
            self.assertIn("€\u00a020,00", pla)  # 15 + 5 verzending per kilo
            self.assertIn("https://spoelprijs.nl/merk/esun/", (Path(d) / "sitemap.xml").read_text(encoding="utf-8"))


class TestBol(unittest.TestCase):
    def test_bol_zoekresultaten(self):
        class NepApi:
            def __init__(self, *a): pass
            def zoek(self, term, pagina, per_pagina=50):
                if pagina > 1:
                    return {"results": []}
                return {"results": [{"ean": "6971636403180", "title": "eSUN PLA+ Filament 1.75mm 1kg Zwart",
                                     "url": "https://www.bol.com/nl/nl/p/x/1/", "offer": {"price": 18.99}}]}
        oud, pz.BolApi = pz.BolApi, NepApi
        os.environ["BOL_CLIENT_ID"], os.environ["BOL_CLIENT_SECRET"] = "a", "b"
        try:
            idx, samen = pz.lees_catalogus({"methode": "bol", "zoektermen": ["pla filament"]}, None)
        finally:
            pz.BolApi = oud
        a = idx["ean:6971636403180"]
        p = pz.herken_filament(a["title"], a["categorie"], a["brand"], a["kleur"])
        self.assertEqual((p["brand"], p["name"], p["colorName"]), ("eSUN", "PLA+", "Zwart"))

    def test_bol_affiliate_link(self):
        os.environ["BOL_SITE_ID"] = "12345"
        w = {"affiliate": True, "affiliate_env": {"site": "BOL_SITE_ID"},
             "affiliate_sjabloon": "https://partner.bol.com/click/click?p=2&t=url&s={site}&f=TXL&url={url}&name=Spoelprijs"}
        self.assertIn("s=12345", pz.affiliate_url("https://www.bol.com/nl/nl/p/x/1/", w))


class TestRommeligeFeed(unittest.TestCase):
    def test_cr_in_omschrijving(self):
        ruw = ('ean,product_name,search_price,description,currency\n'
               '8711111111111,Creality Hyper PLA Filament Wit,19.99,"Mooi\rfilament\r\nvan 1 kg",EUR\n'
               '8711111111112,Creality Hyper PETG Filament Zwart,21.99,Zonder aanhalingstekens\rmaar met CR,EUR\n').encode()
        idx = pz.lees_feed(ruw, {"ean": "ean", "naam": "product_name", "prijs": "search_price", "omschrijving": "description", "valuta": "currency"})
        self.assertIn("ean:8711111111111", idx)
        self.assertIn("ean:8711111111112", idx)
        a = idx["ean:8711111111111"]
        self.assertEqual(pz.herken_filament(a["title"], "", "", "", a["omschrijving"])["weight"], 1000)


class TestStandaardGewicht(unittest.TestCase):
    def test_coolblue_zonder_gewicht(self):
        ruw = ('ean,product_name,search_price,description,currency,merchant_category\n'
               '6971636403999,Creality Hyper PETG Filament Wit,21.99,Sterk en temperatuurbestendig,EUR,3D filamenten\n').encode()
        kol = {"ean": "ean", "naam": "product_name", "prijs": "search_price", "omschrijving": "description", "valuta": "currency", "categorie": "merchant_category"}
        idx = pz.lees_feed(ruw, kol)
        nieuw = pz.auto_producten({"coolblue": idx}, {"coolblue": {"auto_catalogus": True, "standaard_gewicht": 1000}}, [])
        self.assertEqual([(p["name"], p["weight"]) for p in nieuw], [("Hyper PETG", 1000)])
        self.assertEqual(pz._gewicht_gram("spoel van 750 gram"), 750)



class TestShopifyStandaardGewicht(unittest.TestCase):
    def test_elegoo_en_anycubic(self):
        prod = {"products": [
            {"title": "PLA Translucent", "handle": "pla-translucent", "product_type": "3D Filaments", "tags": [], "options": [{"name": "Color"}],
             "variants": [{"id": 1, "price": "14.99", "available": True, "option1": "Light Grey"}]},
            {"title": "PLA Translucent Filament 10 kg", "handle": "x", "product_type": "3D Filaments", "tags": [], "options": [{"name": "PLA Translucent (Color)"}],
             "variants": [{"id": 2, "price": "115.99", "available": True, "option1": "Red"}]},
            {"title": "PLA Translucent", "handle": "y", "product_type": "", "tags": [], "options": [{"name": "Color"}, {"name": "Size"}],
             "variants": [{"id": 3, "price": "19.99", "available": True, "option1": "Translucent Pink (#FFA3B5\uff09", "option2": "1KG"}]},
            {"title": "PLA Pro White 4 Pack Bundle", "handle": "z", "product_type": "", "tags": [], "options": [{"name": "Weight"}],
             "variants": [{"id": 4, "price": "80.99", "available": True, "option1": "1kg"}]},
        ]}
        o = NepOphaler({"https://e/products.json?limit=250&page=1": json.dumps(prod), "https://e/products.json?limit=250&page=2": '{"products": []}'})
        w = {"methode": "shopify", "url": "https://e", "merk": "Elegoo", "categorie_extra": "filament", "standaard_gewicht": 1000, "titel_uitsluiten": "bundle|\\bpack\\b"}
        idx, _ = pz.lees_catalogus(w, o)
        a, b, c = idx["id:1"], idx["id:2"], idx["id:3"]
        self.assertEqual(pz.herken_filament(a["title"], a["categorie"], a["brand"], a["kleur"])["weight"], 1000)
        self.assertEqual(pz.herken_filament(b["title"], b["categorie"], b["brand"], b["kleur"])["weight"], 10000)
        self.assertEqual(c["kleur"], "Translucent Pink")
        self.assertNotIn("id:4", idx)


COLORFABB = """<h1 class="page-title"><span>PLA/PHA STANDARD WHITE 1.75 / 750</span></h1>
<span data-price-amount="22.372901" data-price-type="finalPrice"></span><span data-price-amount="18.49" data-price-type="basePrice"></span>
<div class="stock unavailable" title="Availability"><span>Out of stock</span></div><td data-th="EAN">8719033551008</td>"""

WOO = """<h1 class="product_title entry-title">Easy PETG Filament</h1>
<form class="variations_form cart" data-product_variations="[{&quot;attributes&quot;:{&quot;attribute_pa_woocommercecolor&quot;:&quot;easy_petg-oligray&quot;,&quot;attribute_pa_waga&quot;:&quot;1-kg-en&quot;,&quot;attribute_pa_woocommercediam&quot;:&quot;175-mm-en&quot;},&quot;display_price&quot;:22.94,&quot;is_in_stock&quot;:true,&quot;sku&quot;:&quot;3S-PETG.E-OG-100-175&quot;,&quot;variation_id&quot;:11},{&quot;attributes&quot;:{&quot;attribute_pa_woocommercecolor&quot;:&quot;easy_petg-oligray&quot;,&quot;attribute_pa_waga&quot;:&quot;1-kg-en&quot;,&quot;attribute_pa_woocommercediam&quot;:&quot;285-mm-en&quot;},&quot;display_price&quot;:22.94,&quot;is_in_stock&quot;:true,&quot;sku&quot;:&quot;X285&quot;,&quot;variation_id&quot;:12}]">
<select name="attribute_pa_woocommercecolor"><option value="">Choose</option><option value="easy_petg-oligray">Olive Gray RAL 7002</option></select>
<select name="attribute_pa_waga"><option value="1-kg-en">1 kg</option></select>
<select name="attribute_pa_woocommercediam"><option value="175-mm-en">1,75 mm</option><option value="285-mm-en">2,85 mm</option></select></form>"""

ROSA = """<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"Product","name":"FILAMENT 3D ReFill PETG Standard HS Dark Red (Refill 1kg / 1.75mm)","brand":{"@type":"Brand","name":"ROSA 3D Filaments"},"offers":[{"@type":"Offer","price":17.05,"priceCurrency":"EUR","availability":"https://schema.org/InStock","url":"/en/filament-3d-refill-petg-dark-red-refill-1kg-175mm"}]}]}</script>"""

SPECTRUM = """<script type="application/ld+json">{"@context":"http://schema.org","@type":"Product","name":"Filament Spectrum PLA Premium 1.75mm DEEP BLACK 1kg","productID":"mpn:5903175657015","brand":{"@type":"Brand","name":"Spectrum Filaments"},"offers":[{"@type":"Offer","availability":"http://schema.org/InStock","price":"18.90","priceCurrency":"EUR"}]}</script>"""


class TestNieuweWinkels(unittest.TestCase):
    def test_colorfabb(self):
        idx = {}
        pz._uit_magento(COLORFABB, "https://colorfabb.com/pla-pha-standard-white-1-75-750", {"merk": "colorFabb", "categorie_extra": "filament"}, idx)
        a = idx["ean:8719033551008"]
        self.assertEqual((a["price"], a["stock"]), (22.37, False))
        p = pz.herken_filament(a["title"], a["categorie"], a["brand"], a["kleur"])
        self.assertEqual((p["brand"], p["material"], p["weight"], p["colorName"]), ("colorFabb", "PLA", 750, "Wit"))

    def test_woocommerce(self):
        idx = {}
        n = pz._uit_woocommerce(WOO, "https://fiberlogy.com/en/product/easy-petg-filament/", {"merk": "Fiberlogy", "categorie_extra": "filament"}, idx)
        self.assertEqual(n, 2)
        a = idx["id:3S-PETG.E-OG-100-175"]
        self.assertEqual((a["kleur"], a["price"]), ("Olive Gray RAL 7002", 22.94))
        self.assertIn("attribute_pa_woocommercecolor=easy_petg-oligray", a["url"])
        p = pz.herken_filament(a["title"], a["categorie"], a["brand"], a["kleur"])
        self.assertEqual((p["material"], p["weight"]), ("PETG", 1000))
        b = idx["id:X285"]
        self.assertIsNone(pz.herken_filament(b["title"], b["categorie"], b["brand"], b["kleur"]))  # 2,85 mm

    def test_rosa_relatieve_url_en_spectrum_ean(self):
        idx = {}
        pz._uit_jsonld(ROSA, "https://www.rosa3d.pl/en/x", {"merk": "Rosa3D", "categorie_extra": "filament"}, idx)
        a = next(iter(idx.values()))
        self.assertEqual(a["url"], "https://www.rosa3d.pl/en/filament-3d-refill-petg-dark-red-refill-1kg-175mm")
        p = pz.herken_filament(a["title"], a["categorie"], a["brand"], a["kleur"])
        self.assertNotIn("(", p["name"])
        idx = {}
        pz._uit_jsonld(SPECTRUM, "https://shop.spectrumfilaments.com/p", {"merk": "Spectrum", "categorie_extra": "filament"}, idx)
        self.assertIn("ean:5903175657015", idx)


class TestPriceSpecification(unittest.TestCase):
    def test_woocommerce_lijst(self):
        html = """<script type="application/ld+json">{"@context":"https://schema.org/","@type":"Product","name":"Polymaker HT-PLA Pro rood 1,75 mm 1 kg","gtin13":"6938936718666","offers":[{"@type":"Offer","priceSpecification":[{"@type":"UnitPriceSpecification","price":"20.50","priceCurrency":"EUR","valueAddedTaxIncluded":true}],"availability":"https://schema.org/InStock","url":"https://nozzlelab.eu/product/x/"}]}</script>"""
        idx = {}
        pz._uit_jsonld(html, "https://nozzlelab.eu/product/x/", {"categorie_extra": "filament"}, idx)
        a = idx["ean:6938936718666"]
        self.assertEqual((a["price"], a["stock"]), (20.5, True))
        p = pz.herken_filament(a["title"], a["categorie"], a["brand"], a["kleur"])
        self.assertEqual((p["brand"], p["material"], p["weight"], p["colorName"]), ("Polymaker", "PLA", 1000, "Rood"))


    def test_google_feed_actieprijs_en_voorraad(self):
        kol = {"ean": "gtin", "id": "id", "naam": "title", "prijs": "price", "prijs_actie": "sale_price",
               "prijs_actie_datum": "sale_price_effective_date", "voorraad": "availability", "url": "aw_deep_link"}
        ruw = (
            "id,title,gtin,price,sale_price,sale_price_effective_date,availability,aw_deep_link\n"
            "1,A PLA 1 kg,111,9.99 EUR,8.99 EUR,2099-01-01T00:00+0000/2099-01-08T00:00+0000,in_stock,https://x/1\n"
            "2,B PETG 1 kg,222,13.99 EUR,8.99 EUR,2020-01-01T00:00+0000/2020-01-08T00:00+0000,out_of_stock,https://x/2\n"
        ).encode()
        idx = pz.lees_feed(ruw, kol)
        self.assertEqual(idx["ean:111"]["price"], 8.99)       # actieprijs geldt
        self.assertTrue(idx["ean:111"]["stock"])
        self.assertEqual(idx["ean:222"]["price"], 13.99)      # verlopen actie: gewone prijs
        self.assertFalse(idx["ean:222"]["stock"])             # out_of_stock

    def test_joybuy_feed_sluit_lampen_resin_en_printers_uit(self):
        for titel in ("Aigostar WiFi slimme G95 E27 filamentlamp - gloeilamp",
                      "ANYCUBIC Standaard 3D-printer Resin 405nm UV - Grijs, 1 kg",
                      "Epson Matrixprinter FX-2190IIN"):
            self.assertIsNone(pz.herken_filament(titel, "Electronics > Print, Copy, Scan & Fax > 3D Printers", "", "", ""), titel)


    def test_korte_naam_joybuy(self):
        casos = {
            "PLA-Basic - . Hoge snelheid & kosteneffectiviteit. Upgrade PLA voor meeste printers.": "PLA-Basic",
            "PLA+ oceaanblauw - rol voor snel en soepel printen": "PLA+",
            "PETG : Hoge slagvastheid": "PETG",
            "PLA Basis – spoel": "PLA Basic",
            "PLA Basic - Textuur": "PLA Basic Textuur",
            "PETG-Basic": "PETG-Basic",
            "Silk PLA Goud": "Silk PLA Goud",  # begint niet met het materiaal: ongemoeid laten
        }
        for oud, nieuw in casos.items():
            self.assertEqual(pz.korte_naam(oud), nieuw, oud)


if __name__ == "__main__":
    unittest.main()


class TestWooStore(unittest.TestCase):
    def test_store_api(self):
        import json as _j
        data = [{"name": "Polymaker HT-PLA Pro rood 1,75 mm 1 kg", "permalink": "https://x/p/", "sku": "1", "is_in_stock": True,
                 "prices": {"price": "2050", "currency_code": "EUR", "currency_minor_unit": 2}, "categories": [{"name": "PLA"}]}]

        class F:
            def haal(self, url):
                return _j.dumps(data if "page=1" in url else []).encode()
        idx = pz._woo_store({"url": "https://x", "categorie_extra": "filament"}, F())
        self.assertEqual(idx["sleutel:polymaker|htplapro|rood|1000"]["price"], 20.5)

    def test_store_api_leeg_is_fout(self):
        class F:
            def haal(self, url):
                return b"<html>blocked</html>"
        with self.assertRaises(ValueError):
            pz._woo_store({"url": "https://x"}, F())


class TestNaamOpschonen(unittest.TestCase):
    def naam(self, t):
        p = pz.herken_filament(t, "filament")
        return p and p["name"]

    def test_merktekens_en_verpakking(self):
        self.assertEqual(self.naam("Polymaker Panchroma™ Matte PLA Spool (New Packaging) Black 1kg"), "Panchroma Matte PLA")

    def test_with_spool(self):
        self.assertEqual(self.naam("Bambu Lab PLA Basic with spool 1kg"), "PLA Basic")
        self.assertEqual(self.naam("Elegoo PLA Basic Refill with spool 1kg"), "PLA Basic Refill + spoel")

    def test_dubbel_woord_en_korting(self):
        self.assertEqual(self.naam("Elegoo PLA Basic Refill Refill 1kg"), "PLA Basic Refill")
        self.assertEqual(self.naam("Anycubic [-28% OFF] PLA Basic 1kg"), "PLA Basic")

    def test_bundels_en_printerbundels(self):
        p = pz.herken_filament("Creality Hyper Value Pack PLA *4 1kg", "filament")
        self.assertEqual((p["weight"], p["rollen"], p["name"]), (4000, 4, "Hyper Value Pack PLA"))
        self.assertIsNone(pz.herken_filament("Anycubic ACE 2 Pro for Kobra 3 +petg*4 (-50%) 1kg", "filament"))

    def test_max_prijs_per_kg(self):
        idx = {}
        pz._aanbod(idx, {"price": 104, "title": "Anycubic PLA Basic 1kg", "categorie": "filament", "feed_id": "1", "max_kg": 50})
        self.assertEqual(idx, {})


class TestZoekMethode(unittest.TestCase):
    def test_links_uit_zoekpaginas(self):
        paginas = {
            "https://x.nl/s?k=filament&page=1": b'<a href="/dp/esun-pla-zwart/1">a</a><a href="/dp/philips-hue-filamentlamp/2">b</a>',
            "https://x.nl/s?k=filament&page=2": b'<a href="/dp/esun-pla-zwart/1">a</a>',
        }

        class F:
            def haal(self, url):
                return paginas.get(url, b"")
        w = {"url": "https://x.nl", "zoekpaginas": ["https://x.nl/s?k=filament&page={pagina}"],
             "link_patroon": r"/dp/[a-z0-9-]+/\d+", "url_filter": "filament|pla", "url_uitsluiten": "lamp|hue"}
        self.assertEqual(pz._zoek_urls(w, F()), ["https://x.nl/dp/esun-pla-zwart/1"])

    def test_joybuy_naam(self):
        p = pz.herken_filament("JOYBUY x ANYCUBIC PLA Basic printfilament, 1 kg spoel, 1,75 mm diameter - Zwart", "filament")
        self.assertEqual((p["brand"], p["name"]), ("Anycubic", "PLA Basic"))


class TestBundels(unittest.TestCase):
    def test_rollen(self):
        gevallen = {
            "Sunlu PLA 4 x 1 kg zwart": (4000, 4),
            "eSUN PLA+ 4-pack 1kg zwart filament": (4000, 4),
            "Snapmaker SnapSpeed PLA Cmyk Lithophane Bundle 4kg": (4000, 4),
            "Elegoo PLA 3kg zwart filament": (3000, None),
            "Polymaker PolyTerra PLA 1kg": (1000, None),
        }
        for t, (g, r) in gevallen.items():
            p = pz.herken_filament(t, "filament")
            self.assertEqual((p["weight"], p.get("rollen")), (g, r), t)


class TestBolTitels(unittest.TestCase):
    def test_merkloos_wordt_overig(self):
        p = pz.herken_filament("1KG Zwarte PLA+ Filament – Hoogwaardig Extra Sterk 1.75mm", "filament")
        self.assertEqual(p["brand"], "Overig")
        self.assertNotIn("– –", p["name"])

    def test_eerste_merk_wint(self):
        p = pz.herken_filament("FormFutura EasyFil ePETG Filament 1.75mm 1kg - Traffic Red - Bambu Coil", "filament")
        self.assertEqual(p["brand"], "FormFutura")

    def test_opbergzakken_geen_filament(self):
        self.assertIsNone(pz.herken_filament("20 stuks - vacuüm opbergzakken voor filament 1kg PETG", "filament"))

    def test_nx_vooraan_is_bundel(self):
        p = pz.herken_filament("5X Zwarte PLA+ Filament 1kg – Hoogwaardig", "filament")
        self.assertEqual((p["rollen"], p["weight"]), (5, 5000))

    def test_kingroon_midden_in_titel(self):
        p = pz.herken_filament("TPU Filament 1.75mm 1kg Kingroon – Flexibel – AMS Compatibel", "filament")
        self.assertEqual(p["brand"], "Kingroon")

    def test_refill_tussen_haakjes_blijft_zichtbaar(self):
        p = pz.herken_filament("Polymaker PolyTerra PLA (Refill 1kg / 1.75mm) Charcoal Black", "filament")
        self.assertIn("Refill", p["name"])


class TestBewaarOudeAanbiedingen(unittest.TestCase):
    def _vorige(self, checked):
        return {"products": [{"id": "a", "name": "A", "offers": [
            {"shop": "kapot", "price": 20.0, "stock": True, "url": "u", "checked": checked},
            {"shop": "heel", "price": 19.0, "stock": True, "url": "u2", "checked": checked}]}]}

    def test_behoudt_recente_aanbieding_van_mislukte_winkel(self):
        nu = datetime(2026, 12, 11, 12, 0, tzinfo=pz.TZ)
        uit = [{"id": "a", "name": "A", "offers": [{"shop": "heel", "price": 18.0}]}]
        n = pz.bewaar_oude_aanbiedingen(uit, self._vorige("2026-12-10T05:00:00+01:00"), {"kapot"}, nu)
        self.assertEqual(n, 1)
        shops = {o["shop"]: o for o in uit[0]["offers"]}
        self.assertTrue(shops["kapot"]["stale"])
        self.assertEqual(shops["heel"]["price"], 18.0)

    def test_te_oud_wordt_niet_behouden(self):
        nu = datetime(2026, 12, 11, 12, 0, tzinfo=pz.TZ)
        uit = [{"id": "a", "name": "A", "offers": []}]
        n = pz.bewaar_oude_aanbiedingen(uit, self._vorige("2026-12-01T05:00:00+01:00"), {"kapot"}, nu)
        self.assertEqual(n, 0)
        self.assertEqual(uit[0]["offers"], [])

    def test_voegt_ontbrekend_product_toe(self):
        nu = datetime(2026, 12, 11, 12, 0, tzinfo=pz.TZ)
        uit = []
        n = pz.bewaar_oude_aanbiedingen(uit, self._vorige("2026-12-11T04:00:00+01:00"), {"kapot"}, nu)
        self.assertEqual(n, 1)
        self.assertEqual(uit[0]["id"], "a")
        self.assertEqual([o["shop"] for o in uit[0]["offers"]], ["kapot"])
