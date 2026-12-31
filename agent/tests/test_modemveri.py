"""TR EX20v veri nesnelerinin ayrıştırılması (gerçek modeme dokunmaz)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import modemveri  # noqa: E402

HOSTS = """[1,1,0,0,0,0]0
hostName=tv
IPAddress=192.168.1.9
MACAddress=AA:BB:CC:DD:EE:01
active=1
interfaceType=802.11
X_TP_WlConnBand=5GHz
[4,1,0,0,0,0]0
MACAddress=AA:BB:CC:DD:EE:04
active=1
interfaceType=802.11
layer2Interface=InternetGatewayDevice.LANDevice.1.WLANConfiguration.3.
[2,1,0,0,0,0]0
MACAddress=AA-BB-CC-DD-EE-02
active=1
interfaceType=Ethernet
[3,1,0,0,0,0]0
MACAddress=AA:BB:CC:DD:EE:03
active=0
[error]0
"""
WLAN = "".join(f"[1,{i},0,0,0,0]0\nSSID=ag{i}\nenable={int(i % 2)}\nX_TP_Band={b}\nchannel=6\n"
               for i, b in ((1, "2.4GHz"), (2, "2.4GHz"), (3, "5GHz"), (4, "5GHz"))) + "[error]0\n"


class Fake(modemveri.Modem):
    def __init__(self):
        self.sent = []

    def cgi(self, kind, oid, stack=modemveri.ZERO, attrs=()):
        self.sent.append((kind, oid, stack, tuple(attrs)))
        if oid == "LAN_HOST_ENTRY":
            return modemveri.parse(HOSTS)
        if oid == "LAN_WLAN" and kind == modemveri.LIST:
            return modemveri.parse(WLAN)
        if kind in (modemveri.SET, modemveri.OP):
            return []
        raise modemveri.ModemError("yok")


class Veri(unittest.TestCase):
    def test_okuma(self):
        v = Fake().read()
        self.assertEqual(["host_5g", "host_5g", "wired"], [d["type"] for d in v["devices"]])
        self.assertEqual({"host_2g": True, "guest_2g": False, "host_5g": True, "guest_5g": False}, v["wifi"])
        self.assertIsNone(v["dsl"])

    def test_wifi_parolasi_istenmez(self):
        m = Fake()
        m.read()
        asked = [a for s in m.sent for a in s[3]]
        for secret in ("keyPassphrase", "X_TP_PreSharedKey", "X_RadiusPassword"):
            self.assertNotIn(secret, asked)

    def test_ag_kapatma_dogru_kayda_gider(self):
        m = Fake()
        m.switch_wifi("guest_5g", True)
        self.assertEqual((modemveri.SET, "LAN_WLAN", "1,4,0,0,0,0", ("enable=1",)), m.sent[-1])

    def test_istek_bicimi_ve_hata(self):
        self.assertEqual("[ACT_REBOOT#0,0,0,0,0,0#0,0,0,0,0,0]0,0\r\n", modemveri.body("ACT_REBOOT"))
        self.assertEqual("[X#0,0,0,0,0,0#0,0,0,0,0,0]0,2\r\na\r\nb\r\n", modemveri.body("X", attrs=("a", "b")))
        with self.assertRaises(modemveri.ModemError):
            modemveri.parse("[error]9005\n")


if __name__ == "__main__":
    unittest.main()
