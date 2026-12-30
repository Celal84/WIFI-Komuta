import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ai  # noqa: E402
import remote  # noqa: E402
import speed  # noqa: E402

GOOD = {"gw_ping": 2, "gw_jitter": 1, "gw_loss": 0, "ping": 14, "jitter": 1, "loss": 0, "down": 95, "down_ping": 25, "down_gw_ping": 3,
        "up": 20, "up_ping": 30, "up_gw_ping": 2, "outages": {"hat": 0, "modem": 0}, "errors": [],
        "dns": [{"name": "Mevcut DNS", "current": True, "median": 12}, {"name": "Google", "current": False, "median": 30}],
        "wifi": {"band": "5", "channel": 36, "signal": 90, "link": 866, "radio": "802.11ac", "own_5g": True, "ap_ax": True,
                 "ch24": 1, "best24": 1, "rivals24": 1, "best_rivals24": 1}}


def ids(plan_down=100, **kw):
    m = {**GOOD, **kw}
    if "wifi_" in kw:
        m["wifi"] = {**GOOD["wifi"], **kw["wifi_"]}
    return [a["id"] for a in speed.build_plan(m, plan_down)]


class PlanTest(unittest.TestCase):
    def test_healthy(self):
        self.assertEqual(ids(), [])

    def test_band_first(self):
        self.assertEqual(ids(down=30, wifi_={"band": "2.4", "link": 72})[0], "bant5")

    def test_wifi_link_limit_not_blamed_on_isp(self):
        got = ids(1000, down=183, wifi_={"link": 300, "radio": "802.11n"})
        self.assertEqual(got[0], "baglanti")
        self.assertNotIn("hat", got)

    def test_slow_line_goes_to_isp(self):
        self.assertEqual(ids(200), ["hat"])

    def test_bufferbloat_source(self):
        self.assertEqual(ids(down_ping=300), ["qos-down"])
        self.assertEqual(ids(down_ping=100, down_gw_ping=80), ["yuk-wifi"])

    def test_missing_values_make_no_claims(self):
        m = {k: None for k in GOOD} | {"dns": [], "errors": []}
        self.assertEqual(speed.build_plan(m, 100), [])

    def test_unknown_source_is_not_guessed(self):
        self.assertEqual(ids(down_ping=150, down_gw_ping=None), [])
        self.assertEqual(ids(200, wifi_={"link": None}), ["kablo-olc"])
        self.assertEqual(ids(200, wifi=None), ["kablo-olc"])
        self.assertEqual(ids(200, wifi=None, path="kablo"), ["hat"])
        self.assertEqual(ids(200, wifi_={"signal": 45}), ["sinyal"])

    def test_full_plan_speed_blames_nothing(self):
        self.assertEqual(ids(100, wifi_={"link": 200}), [])
        self.assertEqual(ids(0, wifi_={"link": 200}), ["baglanti"])

    def test_wifi_load_listed_once(self):
        self.assertEqual(ids(down_ping=100, down_gw_ping=80, up_ping=100, up_gw_ping=80), ["yuk-wifi"])

    def test_dns_and_outage(self):
        self.assertEqual(ids(outages={"hat": 3, "modem": 0}, dns=[{"name": "Mevcut DNS", "current": True, "median": 60},
                         {"name": "Google", "current": False, "median": 20}]), ["kesinti-hat", "dns"])


class RemoteTest(unittest.TestCase):
    """Tünelden gelen istek 127.0.0.1'den görünür; yine de yerel sayılmamalıdır."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        import server
        cls.s = server
        cls.old = (server.DB_PATH, server.CFG_PATH, server.CFG)
        server.DB_PATH, server.CFG_PATH = Path(cls.dir.name) / "t.db", Path(cls.dir.name) / "c.json"
        server.CFG = {"agent_key": "123456", "router_host": "192.168.1.1", "pair_secret": "s" * 32, "remote": True}
        server.init_db()
        server.REMOTE = remote.Remote(server.app, Path(cls.dir.name), "t", server.pair_secret)

    @classmethod
    def tearDownClass(cls):
        cls.s.DB_PATH, cls.s.CFG_PATH, cls.s.CFG = cls.old
        cls.s.REMOTE = None
        cls.dir.cleanup()

    def call(self, path, method="GET", token=None, body=b"", origin="https://celal84.github.io"):
        h = [(b"host", b"x"), (b"origin", origin.encode()), (b"content-type", b"application/json")]
        if token:
            h.append((b"x-pair-token", token.encode()))
        out, sent = {}, []

        async def recv():
            if sent:
                await asyncio.sleep(3600)
            sent.append(1)
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(m):
            if m["type"] == "http.response.start":
                out["status"], out["headers"] = m["status"], dict(m["headers"])
            else:
                out["body"] = out.get("body", b"") + m.get("body", b"")
        scope = {"type": "http", "http_version": "1.1", "method": method, "path": path, "raw_path": path.encode(), "query_string": b"",
                 "root_path": "", "scheme": "http", "headers": h, "client": ("127.0.0.1", 5), "server": ("127.0.0.1", 80), "asgi": {"version": "3.0"}}
        asyncio.run(self.s.REMOTE.gate(scope, recv, send))
        return out

    def test_auth(self):
        good = remote.derive("s" * 32, "erisim")
        for path in ("/api/health", "/api/devices", "/api/key", "/api/docs", "/index.html"):
            for tok in (None, "x", remote.derive("s" * 32, "imza")):
                self.assertEqual(self.call(path, token=tok)["status"], 401, path)
        self.assertEqual(self.call("/api/health", token=good)["status"], 200)
        self.assertEqual(self.call("/index.html", token=good)["status"], 404)

    def test_local_only_stays_local(self):
        good = remote.derive("s" * 32, "erisim")
        self.assertEqual(self.call("/api/key", token=good)["status"], 403)
        self.assertEqual(self.call("/api/shutdown", "POST", good)["status"], 403)
        self.assertEqual(self.call("/api/remote", "POST", good, b'{"reset":true}')["status"], 403)
        self.assertNotIn(b"pair_url", self.call("/api/remote", token=good)["body"])
        self.assertEqual(self.call("/api/router/wifi", "POST", good, b'{"band":"host_5g","enable":false}')["status"], 409)

    def lan(self, method, path, ip="192.168.1.77", host="192.168.1.20:8080", **kw):
        from fastapi.testclient import TestClient
        return TestClient(self.s.app, client=(ip, 5)).request(method, path, headers={"host": host, **kw.pop("headers", {})}, **kw)

    def test_dns_rebinding(self):
        for path in ("/api/key", "/api/remote", "/index.html"):
            self.assertEqual(self.lan("GET", path, "127.0.0.1", "evil.example:8080").status_code, 403)
        for host in ("localhost:8080", "127.0.0.1:8080", "[::1]:8080", "EVPC:8080", "evpc.local:8080"):
            self.assertEqual(self.lan("GET", "/api/key", "127.0.0.1", host).status_code, 200, host)

    def test_device_edit_needs_key(self):
        url = "/api/devices/aa:bb:cc:dd:ee:ff"
        self.assertEqual(self.lan("PUT", url, json={"trusted": True}).status_code, 401)
        self.assertEqual(self.lan("DELETE", url).status_code, 401)
        self.assertEqual(self.lan("PUT", url, json={"trusted": True}, headers={"x-agent-key": "123456"}).status_code, 200)

    def test_key_guessing_locked(self):
        url = "/api/devices/aa:bb:cc:dd:ee:ff"
        got = [self.lan("DELETE", url, "192.168.1.66", headers={"x-agent-key": f"{i:06d}"}).status_code for i in range(12)]
        self.assertEqual(got, [401] * 10 + [429] * 2)
        self.assertEqual(self.lan("DELETE", url, "192.168.1.67", headers={"x-agent-key": "123456"}).status_code, 200)

    def test_secrets_sealed_on_disk(self):
        s = self.s
        s.CFG_PATH.write_text('{"agent_key":"123456","router_password":"modemsifre","pair_secret":"eskisir"}', encoding="utf-8")
        for _ in range(2):  # eski düz kayıt taşınır, sonra şifreli okunur
            cfg = s.load_cfg()
            self.assertEqual((cfg["router_password"], cfg["pair_secret"]), ("modemsifre", "eskisir"))
            if os.name == "nt":
                self.assertNotIn("modemsifre", s.CFG_PATH.read_text(encoding="utf-8"))
                self.assertNotIn("eskisir", s.CFG_PATH.read_text(encoding="utf-8"))

    def test_cors(self):
        r = self.call("/api/health")
        self.assertEqual(r["headers"][b"access-control-allow-origin"], b"https://celal84.github.io")
        self.assertEqual(self.call("/api/speed", "POST", remote.derive("s" * 32, "erisim"), b"{}", "https://evil.example")["status"], 403)

    def test_signature(self):
        a = remote.announcement("a" * 32, "https://x.trycloudflare.com", "1", 5)
        self.assertEqual(a["s"], remote.sign("a" * 32, "https://x.trycloudflare.com", 5))
        self.assertNotEqual(a["s"], remote.sign("b" * 32, "https://x.trycloudflare.com", 5))
        self.assertNotIn("a" * 32, str(a) + remote.topic("a" * 32))


class AiTest(unittest.TestCase):
    RUN = {"plan_down": 100, "plan": [{"title": "T", "why": "W"}], "m": GOOD}

    def test_payload_has_no_identity(self):
        nets = {"interface": {"ssid": "GizliAg", "band": "5", "channel": 36, "signal": 90, "rx": 300, "radio": "802.11n"},
                "networks": [{"ssid": "GizliAg", "bssid": "aa:bb:cc:dd:ee:ff", "band": "5", "signal": 90, "channel": 36, "radio": "802.11ax"}]}
        text = ai.payload({**self.RUN, "m": {**GOOD, "wifi": speed.wifi_facts(nets)}})
        for x in ("GizliAg", "aa:bb", "192.168"):
            self.assertNotIn(x, text)

    def test_provider(self):
        self.assertEqual((ai.provider("sk-ant-x"), ai.provider("AIzaX")), ("claude", "gemini"))
        self.assertRaises(ai.AIError, ai.provider, "sk-proj-x")

    def test_gemini_reply(self):
        rep = {"candidates": [{"content": {"parts": [{"text": "düşünce", "thought": True}, {"text": " Durum iyi "}]}}]}
        with mock.patch.object(ai, "_gemini", return_value=rep):
            self.assertEqual(ai.comment("AIzaX", self.RUN), "Durum iyi")

    @unittest.skipUnless(os.name == "nt", "DPAPI")
    def test_key_sealed(self):
        v = ai.seal("cok-gizli")
        self.assertNotIn("gizli", v)
        self.assertEqual(ai.unseal(v), "cok-gizli")


if __name__ == "__main__":
    unittest.main()
