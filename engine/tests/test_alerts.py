import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import alerts

SHOPS = {"a": {"name": "A", "ship": 5.0, "freeFrom": 50}, "b": {"name": "B", "ship": 0, "freeFrom": None}}
P = {"id": "x", "brand": "SUNLU", "name": "PLA", "colorName": "Zwart",
     "offers": [{"shop": "a", "price": 15.0, "stock": True}, {"shop": "b", "price": 18.0, "stock": True},
                {"shop": "b", "price": 9.0, "stock": False}]}


def contact(soort, maximum="20", taal="nl"):
    return {"email": "t@x.nl", "attributes": {"PRODUCT": "x", "ALERT_TYPE": soort, "MAX_PRIJS": maximum, "TAAL": taal}}


class AlertTests(unittest.TestCase):
    def test_beste_aanbod_telt_verzending_en_negeert_niet_op_voorraad(self):
        self.assertEqual(alerts.beste_aanbod(P, SHOPS)[0], 18.0)  # 15+5 verzending = 20 > 18 bij B

    def test_prijsalert_eenmalig_en_opnieuw_scherp(self):
        verz, beste = {}, (18.0, P["offers"][1])
        self.assertEqual(alerts.beslis(contact("prijs"), P, True, beste, None, verz), ["prijs"])
        verz["t@x.nl|x|prijs"] = {}
        self.assertEqual(alerts.beslis(contact("prijs"), P, True, beste, None, verz), [])
        alerts.beslis(contact("prijs"), P, True, (25.0, P["offers"][0]), None, verz)
        self.assertEqual(verz, {})

    def test_voorraadalert_alleen_bij_overgang(self):
        beste = (18.0, P["offers"][1])
        self.assertEqual(alerts.beslis(contact("voorraad"), P, True, beste, False, {}), ["voorraad"])
        self.assertEqual(alerts.beslis(contact("voorraad"), P, True, beste, None, {}), [])
        self.assertEqual(alerts.beslis(contact("voorraad"), P, True, beste, True, {}), [])

    def test_beide_en_mail_taal(self):
        beste = (18.0, P["offers"][1])
        self.assertEqual(alerts.beslis(contact("beide"), P, True, beste, False, {}), ["prijs", "voorraad"])
        m = alerts.mail(contact("prijs", taal="en"), P, SHOPS, beste, "prijs", 20)
        self.assertIn("cheaper", m["subject"])
        self.assertIn("utm_campaign=alert_prijs", m["htmlContent"])


class WorkerContactTests(unittest.TestCase):
    def test_afmeldlinks_in_mail_en_headers(self):
        c = contact("prijs")
        c["afmeld"] = "https://w.example/unsubscribe?t=abc"
        c["afmeld_alle"] = "https://w.example/unsubscribe-all?e=t%40x.nl&s=zz"
        m = alerts.mail(c, P, SHOPS, (18.0, P["offers"][1]), "prijs", 20)
        self.assertIn("unsubscribe?t=abc", m["htmlContent"])
        self.assertIn("unsubscribe-all", m["htmlContent"])
        self.assertEqual(m["headers"]["List-Unsubscribe"], "<https://w.example/unsubscribe?t=abc>")
        self.assertEqual(m["headers"]["List-Unsubscribe-Post"], "List-Unsubscribe=One-Click")

    def test_zonder_worker_blijft_mailto(self):
        m = alerts.mail(contact("prijs"), P, SHOPS, (18.0, P["offers"][1]), "prijs", 20)
        self.assertIn("mailto:", m["headers"]["List-Unsubscribe"])
        self.assertNotIn("List-Unsubscribe-Post", m["headers"])


if __name__ == "__main__":
    unittest.main()
