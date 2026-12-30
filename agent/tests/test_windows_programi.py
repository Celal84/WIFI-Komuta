import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import guncelle  # noqa: E402
import masaustu  # noqa: E402
import winutil  # noqa: E402

URL = "https://github.com/Celal84/WIFI-Komuta/releases/download/EX20v_Ag_Kontrol_Merkezi_v1.10.0/Ag_Kontrol_Merkezi_Kurulum_v1.10.0.exe"


def rel(tag="EX20v_Ag_Kontrol_Merkezi_v1.10.0", url=URL):
    return {"tag_name": tag, "assets": [{"browser_download_url": url}]}


class UpdateTest(unittest.TestCase):
    def test_newer_is_numeric(self):
        self.assertTrue(guncelle.pick(rel(), "1.9.0")["newer"])
        self.assertFalse(guncelle.pick(rel(), "1.10.0")["newer"])

    def test_no_installer_or_foreign_url(self):
        self.assertFalse(guncelle.pick({"tag_name": rel()["tag_name"], "assets": []}, "1.0.0")["newer"])
        self.assertFalse(guncelle.pick(rel(url=URL.replace("Celal84", "baska")), "1.0.0")["newer"])
        with self.assertRaises(ValueError):
            guncelle.install("https://example.com/a.exe", Path("."))


class MigrateTest(unittest.TestCase):
    def test_old_data_moves_once(self):
        with tempfile.TemporaryDirectory() as t:
            old, new = Path(t, "eski kurulum", "agent"), Path(t, "yeni")
            (old / "data").mkdir(parents=True)
            new.mkdir()
            (old / "data" / "config.json").write_text("{}")
            (old / "data" / "ex20v.db").write_text("kayit")
            src = masaustu.old_data_dir(f'"C:\\x\\pythonw.exe" "{old}\\server.py" --arka-plan')
            self.assertEqual(src, old / "data")
            self.assertTrue(masaustu.migrate(src, new))
            self.assertEqual((new / "ex20v.db").read_text(), "kayit")
            self.assertTrue((old / "data" / "ex20v.db").exists())
            self.assertFalse(masaustu.migrate(src, new))

    def test_no_old_install(self):
        self.assertIsNone(masaustu.old_data_dir(""))
        self.assertIsNone(masaustu.old_data_dir('"C:\\P\\AgKontrol.exe" --arka-plan'))

    def test_frozen_command(self):
        with mock.patch.object(winutil, "FROZEN", True), mock.patch.object(sys, "executable", "C:\\P\\AgKontrol.exe"):
            self.assertEqual(winutil._command(), '"C:\\P\\AgKontrol.exe" --arka-plan')
