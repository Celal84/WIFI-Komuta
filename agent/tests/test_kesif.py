"""Cihaz tanıma ayrıştırıcıları ve yapay zekâ destekli onarım (ağa dokunmaz)."""
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import doktor  # noqa: E402
import kesif  # noqa: E402


def rr(name, rtype, data):
    return kesif._qname(name) + struct.pack(">2HIH", rtype, 1, 120, len(data)) + data


class Kesif(unittest.TestCase):
    def test_mdns_paketi(self):
        txt = b"".join(bytes([len(x)]) + x for x in (b"md=Chromecast", b"fn=Salon TV"))
        pkt = struct.pack(">6H", 0, 0x8400, 0, 2, 0, 0) + rr("_googlecast._tcp.local", 12, kesif._qname("x._googlecast._tcp.local")) + rr("x.local", 16, txt)
        self.assertEqual([12, 16], [t for _, t, _ in kesif.parse_dns(pkt)])
        self.assertEqual([], kesif.parse_dns(b"\x00" * 12 + b"\xc0\x0c"))

    def test_birlestirme(self):
        tv = kesif.combine({"txt": {"fn": "Salon TV", "md": "Chromecast"}, "services": {"_googlecast"}}, {}, "", [8009], "")
        self.assertEqual(("Salon TV", "Chromecast", "TV / Medya"), (tv["name"], tv["model"], tv["type"]))
        tel = kesif.combine({"txt": {"model": "iPhone15,2"}}, {}, "", [62078], "")
        self.assertEqual(("Apple", "Telefon"), (tel["brand"], tel["type"]))
        pc = kesif.combine({}, {}, "OFIS-PC", [445], "")
        self.assertEqual(("OFIS-PC", "Bilgisayar", "Windows"), (pc["name"], pc["type"], pc["os"]))

    def test_upnp_ve_baska_adres(self):
        f = kesif.upnp_fields("<friendlyName>TV &amp; Ses</friendlyName><manufacturer>LG</manufacturer>")
        self.assertEqual(("TV & Ses", "LG"), (f["name"], f["brand"]))
        self.assertEqual("", kesif._fetch("http://example.com/a.xml", "192.168.1.5"))


class Modem(unittest.TestCase):
    def test_ag_gecidi_tanimi_yeglenir(self):
        media = {"name": "MediaShare:1", "kind": "urn:x:device:MediaServer:1"}
        gw = {"name": "EX20v", "kind": "urn:x:device:InternetGatewayDevice:1"}
        self.assertEqual(gw, kesif.best_description([{}, media, gw]))


class Onarim(unittest.TestCase):
    def test_yapay_zeka_yalniz_izinli_islemi_dener(self):
        done = []

        def check(*_):
            ok = "wifi_reconnect" in done
            return {"level": "ok" if ok else "bad", "title": "t", "fixes": [], "facts": {}}
        out = doktor.heal("x", False, lambda t: None, run=lambda a: done.append(a) or a, check=check,
                          ask=lambda f: {"text": "açıklama", "actions": ["modem_reboot", "wifi_reconnect"]})
        self.assertEqual(["wifi_reconnect"], done)
        self.assertEqual("açıklama", out["advice"])


if __name__ == "__main__":
    unittest.main()
