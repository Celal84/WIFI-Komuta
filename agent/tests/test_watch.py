import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from xml.dom import minidom

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import netutil  # noqa: E402
import watch  # noqa: E402
import winutil  # noqa: E402


class WatchTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = str(Path(self.dir.name) / "t.db")
        self.now, self.net, self.modem, self.sent = 1_000_000.0, True, True, []
        self.w = self.make()

    def tearDown(self):
        self.dir.cleanup()

    def make(self):
        return watch.Watcher(lambda: sqlite3.connect(self.path), lambda: self.modem, lambda: None,
                             net_up=lambda: self.net, notify=lambda t, b: self.sent.append((t, b)), clock=lambda: self.now)

    def go(self, sec):
        end = self.now + sec
        while self.now < end:
            self.now += self.w.tick()

    def outs(self):
        return self.w.report(24)["outages"]

    def test_line_outage(self):
        self.go(300)
        self.net = False
        t0 = self.now
        self.go(120)
        self.assertEqual(self.w.report(24)["state"], "kesik")
        self.net = True
        self.go(30)
        o, = self.outs()
        self.assertEqual((o["cause"], o["start"], o["cut"]), ("hat", t0, False))
        self.assertAlmostEqual(o["end"] - o["start"], 120, delta=10)
        self.assertEqual(len(self.sent), 1)

    def test_modem_cause(self):
        self.go(300)
        self.net = self.modem = False
        self.go(60)
        self.assertEqual(self.outs()[0]["cause"], "modem")

    def test_blip_ignored(self):
        self.go(300)
        self.net = False
        self.go(5)
        self.net = True
        self.go(60)
        self.assertEqual(self.outs(), [])

    def test_sleep_is_not_outage(self):
        self.go(300)
        self.now += 8 * 3600
        self.net = self.modem = False  # uyanınca Wi-Fi henüz yok
        self.go(30)
        self.net = self.modem = True
        self.go(60)
        r = self.w.report(24)
        self.assertEqual(r["outages"], [])
        self.assertEqual(len(r["sessions"]), 2)
        self.assertLess(r["watched"], 600)

    def test_sleep_during_outage(self):
        self.go(300)
        self.net = False
        self.go(100)
        self.now += 3600
        self.net = True
        self.go(60)
        o, = self.outs()
        self.assertTrue(o["cut"])
        self.assertLess(o["end"] - o["start"], 110)

    def test_restart_closes_open_outage(self):
        self.go(300)
        self.net = False
        self.go(100)
        self.now += 3600
        self.w = self.make()
        o, = self.outs()
        self.assertTrue(o["cut"])
        self.assertLess(o["end"] - o["start"], 110)

    def test_new_device_after_learning(self):
        d = [{"mac": "aa:bb:cc:dd:ee:ff", "ip": "192.168.1.9", "hostname": ""}]
        self.w.new_devices(d)
        self.assertEqual(self.sent, [])
        self.now += watch.LEARN + 1
        self.w.new_devices(d)
        self.assertIn("192.168.1.9", self.sent[0][1])

    def test_manuf_padded_columns(self):
        m = netutil.parse_manuf("# x\n14:5D:34         \tBilian      \tShenzhen Bilian\n00:55:DA:10:00:00/28\tKisa\tUzun\n")
        self.assertEqual(m, {"14:5D:34": "Shenzhen Bilian", "00:55:DA:1": "Uzun"})

    def test_toast_escapes(self):
        x = winutil.toast_xml("Yeni <cihaz>", 'a & b "$(calc)" \x01ğüşıİ', "http://localhost:8080/")
        texts = [t.firstChild.data for t in minidom.parseString(x).getElementsByTagName("text")]
        self.assertEqual(texts[:2], ["Yeni <cihaz>", 'a & b "$(calc)" ğüşıİ'])


if __name__ == "__main__":
    unittest.main()
