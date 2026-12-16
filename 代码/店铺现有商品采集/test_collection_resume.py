"""离线回归测试。运行 py -m unittest -v test_collection_resume。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from email.utils import formatdate
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import collect
import collect_stores
from collection_state import BatchRateLimit, RateLimitPaused, file_lock


def limited(value=None):
    headers = {"Retry-After": value} if value is not None else {}
    return HTTPError("https://example.invalid", 429, "limit", headers, None)


class CollectionResumeTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.batch = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.checkpoint = self.batch / "checkpoints" / "101"
        self.state = self.checkpoint / "state"
        self.target = self.batch / "101.xlsx"
        self.rows = [{"productId": i, "productSkcId": i * 10} for i in (1, 2, 3)]
        self.page = stack.enter_context(patch.object(collect, "fetch", return_value={
            "success": True, "result": {"pageItems": self.rows, "total": 3}}))
        self.config = stack.enter_context(patch.object(collect, "read_seller_json",
                                                     return_value={"success": True, "result": {}}))
        self.detail = stack.enter_context(patch.object(collect, "fetch_detail", side_effect=self.valid))
        self.export = stack.enter_context(patch.object(collect, "write_excel", side_effect=self.write_records))
        stack.enter_context(patch.dict(os.environ, {"TEMU_COOKIE": "mallid=999", "TEMU_BATCH_WORKER": ""}))
        stack.enter_context(patch.object(collect, "store_index", return_value={"101": "test"}))
        stack.enter_context(patch.object(collect, "load_pool", return_value={"101": "mallid=101"}))
        stack.enter_context(patch.object(sys, "argv", ["collect.py", "--output-dir", str(self.batch), "--excel-only"]))

    @staticmethod
    def valid(opener, headers, product):
        return {"productId": product, "materialImgUrl": f"https://img.kwcdn.com/{product}.jpg"}

    @staticmethod
    def write_records(source, target, mall):
        target.write_bytes(Path(source).read_bytes())

    def test_interruption_resumes_missing_rows_without_relisting(self):
        def interrupt(opener, headers, product):
            if product == 2:
                raise KeyboardInterrupt
            return self.valid(opener, headers, product)
        self.detail.side_effect = interrupt
        with self.assertRaises(KeyboardInterrupt):
            collect.main()
        self.assertFalse(self.target.exists())
        self.assertEqual(len(list(self.checkpoint.glob("*.json"))), 1)
        self.detail.reset_mock()
        self.detail.side_effect = self.valid
        collect.main()
        self.page.assert_called_once()
        self.assertEqual([c.args[2] for c in self.detail.call_args_list], [2, 3])
        self.assertEqual([json.loads(r)["productId"] for r in self.target.read_bytes().splitlines()], [1, 2, 3])

    def test_failed_item_retried_after_others_and_stays_pending_until_repaired(self):
        def fail_one(opener, headers, product):
            if product == 2:
                raise HTTPError("local", 503, "unavailable", {}, None)
            return self.valid(opener, headers, product)
        self.detail.side_effect = fail_one
        self.target.write_bytes(b"previous workbook")
        with self.assertRaisesRegex(ValueError, "尚缺 1 条"):
            collect.main()
        self.assertEqual([c.args[2] for c in self.detail.call_args_list], [1, 2, 3, 2])
        self.assertEqual(self.target.read_bytes(), b"previous workbook")
        pending = json.loads((self.state / "pending.json").read_bytes())
        self.assertEqual(next(iter(pending.values()))["productId"], "2")
        self.detail.reset_mock()
        self.detail.side_effect = self.valid
        collect.main()
        self.detail.assert_called_once()
        self.assertEqual(self.detail.call_args.args[2], 2)
        self.assertEqual(json.loads((self.state / "pending.json").read_bytes()), {})

    def test_corrupt_checkpoint_and_export_failure(self):
        self.export.side_effect = PermissionError("workbook open")
        with self.assertRaises(PermissionError):
            collect.main()
        bad = self.checkpoint / (collect.checkpoint_key(self.rows[2]) + ".json")
        bad.write_text("{", encoding="utf-8")
        self.detail.reset_mock()
        self.export.side_effect = self.write_records
        collect.main()
        self.detail.assert_called_once()
        self.assertEqual(self.detail.call_args.args[2], 3)
        self.page.assert_called_once()
        self.detail.reset_mock()
        self.config.reset_mock()
        collect.main()
        self.detail.assert_not_called()
        self.config.assert_not_called()

    def test_legacy_checkpoint_and_multiple_styles(self):
        self.rows[2] = {"productId": 2, "productSkcId": 21}
        self.checkpoint.mkdir(parents=True)
        old = dict(self.rows[0], productDetail=self.valid(None, None, 1), originLabels={})
        (self.checkpoint / (collect.checkpoint_key(self.rows[0]) + ".json")).write_text(
            json.dumps(old, indent=2), encoding="utf-8")
        collect.main()
        self.detail.assert_called_once()
        self.assertEqual(self.detail.call_args.args[2], 2)
        records = [json.loads(line) for line in self.target.read_bytes().splitlines()]
        self.assertEqual([r["productSkcId"] for r in records], [10, 20, 21])
        self.assertEqual(records[0]["collectedImages"][0]["role"], "主图")

    def test_partial_listing_not_committed(self):
        self.page.side_effect = [
            {"success": True, "result": {"pageItems": self.rows[:1], "total": 3}},
            {"success": True, "result": {"pageItems": self.rows[1:], "total": 4}}]
        with self.assertRaisesRegex(ValueError, "总数变化"):
            collect.main()
        self.assertFalse((self.state / "listing.json").exists())
        self.detail.assert_not_called()

    def test_login_failure_keeps_checkpoint_and_stops_immediately(self):
        self.detail.side_effect = [self.valid(None, None, 1), collect.LoginExpired("expired")]
        with self.assertRaises(collect.LoginExpired):
            collect.main()
        self.assertEqual(self.detail.call_count, 2)
        self.assertTrue((self.batch / "登录失效" / "101.expired").exists())
        self.assertFalse(self.target.exists())

    def test_multistore_reports_incomplete_batch_on_shared_pause(self):
        stores = {str(i): "test" for i in range(1, 9)}
        with patch.object(collect_stores, "store_index", return_value=stores), \
                patch.object(sys, "argv", ["collect_stores.py", "--output-dir", str(self.batch)]), \
                patch.object(collect_stores.subprocess, "run", return_value=Mock(returncode=75)) as child:
            self.assertEqual(collect_stores.main(), 75)
        self.assertLessEqual(child.call_count, 3)


class SharedLimitTests(unittest.TestCase):
    def test_waits_then_retries_the_same_request_and_shares_pause_on_manual_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            gate = BatchRateLimit(Path(temp))
            other = BatchRateLimit(Path(temp))
            now = [1000000.0]
            def advance(seconds):
                now[0] += seconds
            send = Mock(side_effect=[limited(), limited(), limited("480")])
            with patch("collection_state.time.time", side_effect=lambda: now[0]), \
                    patch("collection_state.time.sleep", side_effect=advance) as sleep:
                with self.assertRaises(RateLimitPaused):
                    gate.request(send)
                self.assertEqual([c.args[0] for c in sleep.call_args_list], [60, 300])
                probe = Mock(return_value=b"recovered")
                with self.assertRaises(RateLimitPaused):
                    other.request(probe)
                with self.assertRaises(RateLimitPaused):
                    other.start()
                probe.assert_not_called()
                advance(480)
                other.start()
                self.assertEqual(other.request(probe), b"recovered")

    def test_retry_after_date_is_respected(self):
        with tempfile.TemporaryDirectory() as temp:
            gate = BatchRateLimit(Path(temp))
            now = [1000000.0]
            def advance(seconds):
                now[0] += seconds
            send = Mock(side_effect=[limited(formatdate(now[0] + 121, usegmt=True)), b"ok"])
            with patch("collection_state.time.time", side_effect=lambda: now[0]), \
                    patch("collection_state.time.sleep", side_effect=advance) as sleep:
                self.assertEqual(gate.request(send), b"ok")
            sleep.assert_called_once_with(121)

    def test_store_lock_excludes_a_second_process_and_is_released(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "store.lock"
            code = ("from pathlib import Path\nfrom collection_state import file_lock\n"
                    "import sys\ntry:\n with file_lock(Path(sys.argv[1]), wait=False): pass\n"
                    "except ValueError: sys.exit(9)")
            command = [sys.executable, "-B", "-c", code, str(path)]
            with file_lock(path):
                self.assertEqual(subprocess.run(command, cwd=Path(__file__).parent).returncode, 9)
            self.assertEqual(subprocess.run(command, cwd=Path(__file__).parent).returncode, 0)


if __name__ == "__main__":
    unittest.main()
