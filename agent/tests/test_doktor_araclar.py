"""1.8.0: teşhis kararı, onarım merdiveni, cihaz günlüğü, rapor, bildirim ve yeni uçlar."""
import sqlite3
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import araclar  # noqa: E402
import doktor  # noqa: E402

GOOD = {"ip_ok": True, "signal": 80, "band": "5", "gw_ok": True, "gw_ping": 3, "gw_loss": 0, "net_ok": True, "ping": 20,
        "loss": 0, "dns_ok": True, "dns_ms": 20, "web": "ok", "proxy": False}


class Teshis(unittest.TestCase):
    def test_saglam_ag(self):
        d = doktor.judge(GOOD)
        self.assertEqual(("ok", []), (d["level"], d["fixes"]))
        self.assertEqual(6, len(d["steps"]))

    def test_sira_ve_oneriler(self):
        cases = [({"ip_ok": False}, "wifi_reconnect"), ({"gw_ok": False, "net_ok": False}, "wifi_reconnect"),
                 ({"net_ok": False, "web": "yok", "dns_ok": False}, "dns_flush"), ({"proxy": True, "web": "yok"}, "proxy_off"),
                 ({"dns_ok": False, "web": "yok"}, "dns_flush"), ({"gw_ping": 90}, "wifi_reconnect")]
        for change, first in cases:
            d = doktor.judge({**GOOD, **change})
            self.assertNotEqual("ok", d["level"], change)
            self.assertEqual(first, d["fixes"][0], change)

    def test_modem_yeniden_baslatma_yalnizca_giris_varsa(self):
        f = {**GOOD, "net_ok": False, "web": "yok"}
        self.assertNotIn("modem_reboot", doktor.judge(f)["fixes"])
        self.assertIn("modem_reboot", doktor.judge(f, True)["fixes"])
        self.assertNotIn("modem_reboot", doktor.AUTO)

    def test_onarim_duzelince_durur_ve_yonetici_islemi_kendiliginden_yapmaz(self):
        states = [{**GOOD, "dns_ok": False, "web": "yok"}, GOOD]
        ran = []
        out = doktor.heal("x", True, lambda t: None, run=lambda a: ran.append(a) or "oldu", check=lambda g, m: doktor.judge(states.pop(0), m))
        self.assertEqual((["dns_flush"], "ok"), (ran, out["after"]["level"]))
        ran.clear()
        out = doktor.heal("x", True, lambda t: None, run=lambda a: ran.append(a) or "oldu",
                          check=lambda g, m: doktor.judge({**GOOD, "net_ok": False, "web": "yok"}, m))
        self.assertEqual(["dns_flush"], ran)

    def test_yapay_zeka_yaniti_yalnizca_listeden(self):
        r = doktor.parse_ai('Tabii: {"aciklama": "DNS bozuk", "eylemler": ["dns_flush", "format c:", "modem_reboot", 5]}')
        self.assertEqual(["dns_flush", "modem_reboot"], r["actions"])
        self.assertEqual([], doktor.parse_ai("düz yazı")["actions"])

    def test_yapay_zekaya_kimlik_gitmez(self):
        text = doktor.ai_payload(GOOD, "yavaş")
        self.assertNotIn("192.168", text)


class Araclar(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute("CREATE TABLE devices(mac TEXT PRIMARY KEY, name TEXT, hostname TEXT, vendor TEXT, last_ip TEXT)")
        araclar.init(self.con)
        araclar.init(self.con)  # ikinci kurulum hata vermez

    def scan(self, found):
        cols = ("mac", "name", "hostname", "vendor", "last_ip", "online", "miss")
        known = {r[0]: dict(zip(cols, r)) for r in self.con.execute("SELECT * FROM devices")}
        for mac, d in found.items():
            if mac not in known:
                self.con.execute("INSERT INTO devices(mac,name,hostname,vendor,last_ip) VALUES(?,'','tv','',?)", (mac, d["ip"]))
        araclar.track(self.con, found, known, time.time())

    def test_gunluk(self):
        dev = {"aa": {"ip": "192.168.1.5"}}
        for found in (dev, dev, {"bb": {"ip": "192.168.1.6"}}, dev, {}, {}):
            self.scan(found)
        kinds = [e["kind"] for e in reversed(araclar.events(self.con)) if e["mac"] == "aa"]
        self.assertEqual(["yeni", "gitti"], kinds)  # tek kaçırma "ayrıldı" sayılmaz

    def test_uyandirma_paketi(self):
        p = araclar.magic_packet("aa:bb:cc:dd:ee:ff")
        self.assertEqual(102, len(p))
        with self.assertRaises(ValueError):
            araclar.magic_packet("aa:bb")

    def test_rapor_ve_zaman(self):
        now = time.mktime((2026, 12, 31, 21, 5, 0, 0, 0, -1))
        araclar.log_add(self.con, {"down": 30.5, "up": 5, "ping": 20, "loss": 0, "path": "wifi"}, now)
        araclar.log_add(self.con, {"down": None, "up": None, "ping": None, "loss": 100, "path": "wifi"}, now + 60)
        rows = araclar.log_rows(self.con)
        s = araclar.summary(rows, 100)
        self.assertEqual((1, 30.5, 1), (s["low"], s["evening"], s["outage"]))
        self.assertIn("30,5", araclar.report_csv(rows))
        self.assertIn("Akşam", araclar.report_html(rows, 100, []))
        self.assertTrue(araclar.due([21], now - 3600, now))
        self.assertFalse(araclar.due([21], now - 60, now))
        self.assertFalse(araclar.due([9], 0, now))

    def test_bildirim_hatasi_gizli_bilgi_tasimaz(self):
        with mock.patch("urllib.request.urlopen", side_effect=OSError("https://api.telegram.org/botGIZLI")):
            errors = araclar.send({"tg_token": "GIZLI", "tg_chat": "1"}, "a", "b")
        self.assertEqual(["Telegram gönderilemedi"], errors)
        self.assertEqual([], araclar.send({}, "a", "b"))


if __name__ == "__main__":
    unittest.main()
