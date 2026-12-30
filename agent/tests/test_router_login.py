import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import router  # noqa: E402

CFG = {"router_host": "192.168.1.1", "router_user": "admin", "router_password": "x"}


@unittest.skipUnless(router.AVAILABLE, "modem kütüphanesi yok")
class LoginTest(unittest.TestCase):
    def test_web_login_modem_is_tried_once(self):
        client = mock.Mock()
        client.authorize.side_effect = Exception()
        with mock.patch.object(router, "_web_login", return_value=client), \
             mock.patch.object(router, "_login_page", return_value="var forbidTime=0;"), \
             mock.patch.object(router, "TplinkRouterProvider") as provider:
            with self.assertRaises(router.RouterError) as e:
                router._connect(CFG)
        self.assertIn("'user'", str(e.exception))
        self.assertEqual(client.authorize.call_count, 1)
        provider.get_client.assert_not_called()

    def test_locked(self):
        self.assertIn("kilitledi", router.refusal("var forbidTime=30;", "user"))


if __name__ == "__main__":
    unittest.main()
