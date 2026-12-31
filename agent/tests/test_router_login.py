"""Sahte modemle giriş kapısı ve istemci testleri (gerçek modeme dokunmaz)."""
import base64
import json
import sys
import tempfile
import threading
import unittest
from binascii import unhexlify
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import router  # noqa: E402

if router.AVAILABLE:
    from Crypto.Cipher import PKCS1_v1_5
    from Crypto.PublicKey import RSA

    KEY = RSA.generate(1024)


class Modem:
    password, tries, logged, ret_token = "dogru123", 0, False, 'var token="abc123"; var modelName="EX20v";'
    logins = 0


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, text):
        data = text.encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/cgi/getParm":
            return self.send(f'var ee="{KEY.e:06x}";\nvar nn="{KEY.n:X}";\n$.ret=0;')
        self.send(f"var authTimes={Modem.tries}; var forbidTime=0; " + (Modem.ret_token if Modem.logged else ""))

    def do_POST(self):
        u = urlsplit(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        if u.path == "/cgi/getParm":
            self.send(f'var ee="{KEY.e:06x}";\nvar nn="{KEY.n:X}";\n$.ret=0;')
        elif u.path == "/cgi/getBusy":
            self.send(f"var isLogined={int(Modem.logged)};\nvar isBusy=0;\n$.ret=0;")
        elif u.path == "/cgi/login":
            Modem.logins += 1
            pw = PKCS1_v1_5.new(KEY).decrypt(unhexlify(parse_qs(u.query)["Passwd"][0]), b"")
            if base64.b64decode(pw).decode() == Modem.password:
                Modem.logged, Modem.tries = True, 0
                self.send("$.ret=0;")
            else:
                Modem.tries += 1
                self.send("$.ret=71233;")
        elif u.path == "/cgi" and u.query == "8":
            Modem.logged = False
            self.send("[cgi]0\n$.ret=0;")
        elif u.path == "/cgi" and "DEV2_HOST_ENTRY" in body:
            self.send("[1,0,0,0,0,0]0\nphysAddress=AA:BB\nIPAddress=192.168.1.9\n[error]0\n")
        else:
            self.send("[error]9005\n")


@unittest.skipUnless(router.AVAILABLE, "modem kütüphanesi yok")
class LoginTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.host = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        Modem.tries, Modem.logged, Modem.logins = 0, False, 0
        router._backoff.update(until=0.0, step=30)
        router._own_stale = False
        router._cache.clear()
        self.block = mock.Mock()
        router.on_block = self.block
        self.cfg = {"router_host": self.host, "router_user": "admin", "router_password": Modem.password}

    def test_login_diagnose_logout(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.object(router, "DATA", Path(t)):
            info = router.connect(self.cfg)
            report = (Path(t) / "tani.json").read_text(encoding="utf-8")
        self.assertTrue(info["readable"])
        self.assertFalse(Modem.logged)
        self.assertEqual(Modem.logins, 1)
        for secret in (Modem.password, "abc123", "AA:BB", "192.168.1.9"):
            self.assertNotIn(secret, report)
        self.assertIn("physAddress", report)
        self.assertFalse(json.loads(report)["after"]["logged"])

    def test_wrong_password_blocks_saved_config(self):
        with self.assertRaises(router.RouterError) as e:
            router._connect({**self.cfg, "router_password": "yanlis"})
        self.assertIn("'user'", str(e.exception))
        self.block.assert_called_once()
        with self.assertRaises(router.RouterError):
            router._connect({**self.cfg, "router_blocked": True})
        self.assertEqual(Modem.logins, 1)

    def test_wrong_password_on_form_does_not_block(self):
        with self.assertRaises(router.RouterError):
            router.connect({**self.cfg, "router_password": "yanlis"})
        self.block.assert_not_called()

    def test_no_attempt_near_lock(self):
        Modem.tries = 3
        with self.assertRaises(router.RouterError):
            router._connect(self.cfg)
        self.assertEqual(Modem.logins, 0)

    def test_background_leaves_other_session(self):
        Modem.logged = True
        with self.assertRaises(router.RouterError):
            router._connect({**self.cfg, "background": True})
        self.assertEqual(Modem.logins, 0)
        router._connect(self.cfg)  # kullanıcı isteği oturumu devralır
        self.assertEqual(Modem.logins, 1)


    def test_token_missing_leaves_safe_trace(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.object(router, "DATA", Path(t)),                 mock.patch.object(Modem, "ret_token", 'var token = ""; var gizliDeger="ZZSECRET";'):
            with self.assertRaises(router.RouterError):
                router._connect(self.cfg)
            trace = (Path(t) / "giris_izi.json").read_text(encoding="utf-8")
        self.assertIn("gizliDeger", trace)
        for secret in (Modem.password, "ZZSECRET"):
            self.assertNotIn(secret, trace)
        self.assertEqual(Modem.logins, 1)

    def test_main_page_without_token(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.object(router, "DATA", Path(t)), \
                mock.patch.object(Modem, "ret_token", '<script>$.loadMain("status.htm");</script>'):
            info = router.connect(self.cfg)
        self.assertTrue(info["readable"])
        self.assertFalse(Modem.logged)  # belirteçsiz oturum da kapatılır
        self.assertEqual(Modem.logins, 1)

    def test_single_quoted_token(self):
        with mock.patch.object(Modem, "ret_token", "var token = 'abc123';"):
            router._connect(self.cfg)


if __name__ == "__main__":
    unittest.main()
