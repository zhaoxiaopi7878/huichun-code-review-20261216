"""使用临时绑定记录和虚构平台响应，不访问 Temu。"""
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import store_health as service
from store_health import temu_sessions as vault
import login_stores as login
import collect


@unittest.skipUnless(os.name == "nt", "Windows DPAPI")
class HealthTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, LOCALAPPDATA=folder.name)
        env.start()
        self.addCleanup(env.stop)
        vault.save_account("demo", {"11": "mallid=11", "22": "mallid=22"}, owner="9001")
        self.version = service.stores()[0]["updated"]
        self.initial = vault.pool_path().read_bytes()
        self.identity = {"success": True, "result": {"accountId": 9001, "mallList": [{"mallId": 11}, {"mallId": 22}]}}
        intercept = patch.object(collect, "request_content", side_effect=AssertionError("unexpected network"))
        self.network = intercept.start()
        self.addCleanup(intercept.stop)

    def exercise(self, responses, expected):
        self.network.reset_mock()
        self.network.side_effect = [x if isinstance(x, Exception) else (json.dumps(x).encode(), None)
                                    for x in responses]
        self.assertEqual(service.run(["11", self.version]), {"state": expected})
        self.assertEqual(len(responses), self.network.call_count)
        self.assertEqual(self.network.call_args.args[1].full_url, login.ACCOUNT)
        self.assertEqual(self.network.call_args.kwargs, {"timeout": 6, "attempts": 1})
        self.assertEqual(self.initial, vault.pool_path().read_bytes())

    def test_metadata_only(self):
        with patch.object(vault, "_unseal", side_effect=AssertionError):
            rows = service.run([])["stores"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(set(rows[0]), {"id", "alias", "name", "updated"})
        self.network.assert_not_called()

    def test_expiry_permission_and_transient_errors(self):
        for code, state in [(401, "expired"), (403, "denied"), (429, "limited"), (503, "unavailable")]:
            with self.subTest(code=code):
                self.exercise([HTTPError("local", code, "private", {}, None)], state)
        self.exercise([TimeoutError("private")], "network")
        self.exercise([{"success": False, "errorMsg": "登录已失效"}], "expired")
        self.exercise([{"success": False, "errorMsg": "private"}], "unavailable")

    def test_store_verification(self):
        self.exercise([self.identity], "valid")
        self.identity["result"]["mallList"] = [{"mallId": 11}]
        self.exercise([self.identity], "valid")
        self.identity["result"]["mallList"] = [{"mallId": 22}]
        self.exercise([self.identity], "changed")
        self.identity["result"]["mallList"] = [{"mallId": 11}]
        self.identity["result"]["accountId"] = 88
        self.exercise([self.identity], "changed")

    def test_reject_unknown_rotated_or_unbound(self):
        self.assertEqual(service.run(["99", self.version]), {"state": "stale"})
        self.assertEqual(service.run(["11", "old"]), {"state": "stale"})
        vault.save_account("legacy", {"33": "mallid=33"})
        self.assertEqual(service.run(["33", service.stores()[-1]["updated"]]), {"state": "unbound"})
        self.network.assert_not_called()
