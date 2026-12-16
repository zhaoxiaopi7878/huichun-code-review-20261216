"""仅用临时授权库及虚构卖家响应，验证商品监控只读边界和数据口径。"""
import gzip
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from email.message import Message
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request

import product_monitor as monitor
from product_monitor import seller, temu_sessions as vault
from store_health import stores
import collect


def page(total, *items):
    return {"total": total, "pageItems": list(items)}


def response(body, compressed=False, with_length=True):
    if compressed:
        body = gzip.compress(body)
    stream = io.BytesIO(body)
    stream.headers = Message()
    if compressed:
        stream.headers["Content-Encoding"] = "gzip"
    if with_length:
        stream.headers["Content-Length"] = str(len(body))
    return stream


class DownloadTests(unittest.TestCase):
    def test_throttled_stream_and_unknown_length(self):
        events = []
        progress = monitor.Progress(events.append)
        progress.begin("page", 2, 500, 750)
        size = 64 * 1024
        body = b"x" * (4 * size + 2)
        with patch.object(monitor, "monotonic", side_effect=[0, .1, .25, .3, .4]):
            self.assertEqual(progress.download(response(body, with_length=False)), body)
        self.assertEqual([e["received"] for e in events], [0, size, 3 * size, len(body)])
        self.assertTrue(all(e["bytes"] is None and e["done"] == 500 for e in events))

    def test_truncation_or_bad_gzip_fails(self):
        progress = monitor.Progress(None)
        progress.begin("page", 1)
        short = response(b"{}")
        short.headers.replace_header("Content-Length", "5")
        invalid = response(gzip.compress(b"{}")[:-3])
        invalid.headers["Content-Encoding"] = "gzip"
        for stream in (short, invalid):
            with self.assertRaises(ConnectionError):
                progress.download(stream)

    def test_default_collector_does_not_negotiate_or_decode(self):
        opener = Mock(batch_limit=None)
        stream = response(b"{}", compressed=True)
        expected = stream.getvalue()
        opener.open.return_value = stream
        request = Request(seller.URL)
        self.assertEqual(collect.request_content(opener, request), (expected, None))
        self.assertIsNone(request.get_header("Accept-encoding"))


class WorkerTests(unittest.TestCase):
    python = [sys.executable, "-B", "-X", "utf8"]

    def test_default_ignores_eof_and_watched_worker_exits_normally_with_open_pipe(self):
        # 无效店铺 ID 在打开授权数据库前即返回，直接验证真实命令行。
        for flags, stdin in (([], subprocess.DEVNULL), (["--watch-input"], subprocess.PIPE)):
            command = self.python + [monitor.__file__, "invalid", "version", *flags]
            with subprocess.Popen(command, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                self.assertEqual(proc.wait(timeout=5), 0)
                self.assertEqual(json.loads(proc.stdout.read()), {"state": "local_error"})
                self.assertEqual(proc.stderr.read(), b"")

    def test_cancel_blocked_worker_without_partial_result(self):
        # 用实际解释器（Windows 下包括 venv 启动器）阻塞模拟请求，不接触平台。
        script = """
import sys, time, product_monitor as monitor
def blocked(args, report):
    assert args == ["11", "version"]
    report({"stage": "page"})
    time.sleep(8)
    return {"state": "ok", "rows": []}
monitor.run = blocked
monitor.main(sys.argv[1:])
"""
        command = self.python + ["-c", script, "11", "version", "--watch-input"]
        for signal in ("eof", "byte"):
            with self.subTest(signal=signal), subprocess.Popen(
                    command, cwd=os.path.dirname(monitor.__file__), stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                self.assertEqual(json.loads(proc.stderr.readline()), {"stage": "page"})
                if signal == "eof":
                    proc.stdin.close()
                else:
                    proc.stdin.write(b"x")
                    proc.stdin.flush()
                self.assertEqual(proc.wait(timeout=3), 130)
                self.assertEqual(proc.stdout.read(), b"")
                self.assertEqual(proc.stderr.read(), b"")


@unittest.skipUnless(os.name == "nt", "Windows DPAPI")
class MonitorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=folder.name))
        self.transport = collect.request_content
        self.network = self.enterContext(patch.object(collect, "request_content",
                                                       side_effect=AssertionError("禁止访问真实网络")))
        self.enterContext(patch.object(monitor, "PAGE_SIZE", 1))
        vault.save_account("demo", {"11": "mallid=11", "22": "mallid=22"}, owner="9001")
        self.args = ["11", stores()[0]["updated"]]
        self.identity = {"accountId": 9001, "mallList": [{"mallId": 11}, {"mallId": 22}]}
        self.first = {"productId": 901, "productSkcId": 902, "skcTopStatus": 200, "skcStatus": 11,
                      "productName": "雨刷", "leafCat": {"catName": "汽车配件"}, "extCode": "A",
                      "createdAt": 1760670708000, "last7DaysSalesVolume": None, "productTotalSalesVolume": 0,
                      "private": "不应转发", "productSkuSummaries": [
                          {"productSkuId": 96001234567890123, "extCode": "A-1", "supplierPrice": 1260,
                           "currencyType": "CNY", "todaySalesVolume": None, "realStock": 0,
                           "productSkuSpecList": [{"specName": "黑色"}, {"specName": "长款"}],
                           "private": "不应转发"}]}
        self.second = {"productId": 903, "productSkcId": 904, "skcTopStatus": 100,
                       "last7DaysSalesVolume": 2, "productTotalSalesVolume": 16}
        self.detail = {"supplierId": 11, "productId": 903}

    def read(self, *responses, report=None):
        self.network.reset_mock()
        self.network.side_effect = [
            data if isinstance(data, Exception) else (json.dumps({"success": True, "result": data}).encode(), None)
            for data in responses]
        before = vault.pool_path().read_bytes()
        result = monitor.run(self.args, report)
        self.assertEqual(before, vault.pool_path().read_bytes())
        self.assertEqual(len(responses), self.network.call_count)
        for request in self.network.call_args_list:
            self.assertEqual(request.args[1].get_header("Mallid"), "11")
            self.assertEqual(request.kwargs["attempts"], 1)
        return result

    def test_pages_and_whitelist(self):
        result = self.read(self.identity, page(2, self.first), page(2, self.second), self.detail)
        calls = [call.args[1] for call in self.network.call_args_list]
        self.assertEqual([r.full_url for r in calls], [seller.ACCOUNT, seller.URL, seller.URL, seller.DETAIL])
        self.assertEqual([json.loads(r.data) for r in calls[1:]], [
            {"page": 1, "pageSize": 1}, {"page": 2, "pageSize": 1}, {"productId": 903, "productEditTaskUid": ""}])
        self.assertEqual(result["state"], "ok")
        first, second = result["rows"]
        self.assertEqual(first, dict(id="901", skc="902", name="雨刷", category="汽车配件", code="A",
                                     status=200, secondary=None, createdAt=1760670708000, week=None, total=0,
                                     skus=[dict(id="96001234567890123", code="A-1", spec="黑色 / 长款",
                                                currency="CNY", price=1260, today=None, stock=0)]))
        self.assertEqual((second["status"], second["week"], second["total"], second["skus"]), (100, 2, 16, []))

    def test_empty_store(self):
        self.assertEqual(self.read(self.identity, page(0)), {"state": "ok", "rows": []})

    def test_image_fields_do_not_trigger_requests_or_enter_snapshot(self):
        cdn = "https://img.kwcdn.com/product/"
        sku = dict(self.first["productSkuSummaries"][0], thumbUrl=cdn + "sku.jpg")
        item = dict(self.first, mainImageUrl=cdn + "main.jpg", productSkuSummaries=[sku])
        detail = dict(productId=901, supplierId=11, materialImgUrl=cdn + "material.jpg",
                      carouselImageUrls=[cdn + "carousel.jpg"],
                      outerPackageImages=[{"imageUrl": cdn + "wrap.jpg",
                                           "signedImageUrl": cdn + "wrap.jpg?signature=test"}],
                      productSkcList=[{"productSkcId": 902, "previewImgUrls": [cdn + "preview.jpg"],
                                       "colorImageUrl": cdn + "color.jpg", "productSkuList": [sku]}])
        events = []
        with patch.object(collect, "read_image", side_effect=AssertionError("不应下载图片")), \
                patch.object(collect, "store_image", side_effect=AssertionError("不应保存图片")):
            result = self.read(self.identity, page(1, item), detail, report=events.append)
        self.assertEqual(result["state"], "ok")
        self.assertEqual([call.args[1].full_url for call in self.network.call_args_list],
                         [seller.ACCOUNT, seller.URL, seller.DETAIL])
        self.assertNotIn("kwcdn.com", json.dumps([result, events]))

    def test_progress_stream_with_compressed_and_plain_responses(self):
        self.network.side_effect = self.transport
        payloads = [self.identity, page(2, self.first), page(2, self.second), self.detail]
        streams = [response(json.dumps({"success": True, "result": data}).encode(),
                            compressed=i != 2, with_length=i != 2) for i, data in enumerate(payloads)]
        sizes = [len(s.getvalue()) for s in streams]
        opener = Mock(batch_limit=None)
        opener.open.side_effect = streams
        with patch.object(seller, "build_opener", return_value=opener), redirect_stderr(io.StringIO()) as err:
            result = monitor.run(self.args, monitor.report_progress)
        self.assertEqual(result["state"], "ok")
        self.assertEqual(opener.open.call_count, len(streams))
        for call in opener.open.call_args_list:
            self.assertEqual(call.args[0].get_header("Accept-encoding"), "gzip")
        events = [json.loads(line) for line in err.getvalue().splitlines()]
        for event in events:
            self.assertEqual(set(event), {"stage", "page", "done", "total", "received", "bytes"})
            self.assertTrue(all(v is None or type(v) is int for k, v in event.items() if k != "stage"))
        self.assertEqual([(e["stage"], e["page"], e["done"], e["total"]) for e in events if not e["received"]],
                         [("identity", 0, 0, None), ("page", 1, 0, None), ("page", 2, 1, 2),
                          ("verify", 2, 2, 2), ("saving", 2, 2, 2)])
        for i in (1, 2):
            last = [e for e in events if e["stage"] == "page" and e["page"] == i][-1]
            self.assertEqual(last, dict(stage="page", page=i, done=i-1, total=2,
                                        received=sizes[i], bytes=sizes[i] if i == 1 else None))

    def test_partial_or_duplicated_pages_rejected(self):
        duplicate_sku = dict(self.second, productSkuSummaries=self.first["productSkuSummaries"])
        for response in (page(2), page(2, self.first), page(2, duplicate_sku),
                         page(2, {"productId": 12}), page(2, None), {"pageItems": [self.second]}):
            self.assertEqual(self.read(self.identity, page(2, self.first), response), {"state": "incomplete"})
        for response in (page(True), page(0, self.first), page(-1), {"total": 0, "pageItems": None}):
            self.assertEqual(self.read(self.identity, response), {"state": "incomplete"})

    def test_changed_total_restarts_from_first_page_once(self):
        result = self.read(self.identity, page(2, self.first), page(3, self.second),
                           page(1, self.second), self.detail)
        self.assertEqual(result["state"], "ok")
        self.assertEqual([r["id"] for r in result["rows"]], ["903"])
        self.assertEqual([json.loads(c.args[1].data)["page"] for c in self.network.call_args_list[1:4]], [1, 2, 1])
        self.assertEqual(self.read(self.identity, page(2, self.first), page(3, self.second),
                                   page(3, self.first), page(4, self.second)), {"state": "incomplete"})

    def test_mismatched_identity_list_or_detail(self):
        self.assertEqual(self.read(dict(self.identity, accountId=999)), {"state": "changed"})
        self.assertEqual(self.read(dict(self.identity, mallList=[{"mallId": 22}])), {"state": "changed"})
        self.assertEqual(self.read(self.identity, page(1, dict(self.second, mallId=22))), {"state": "changed"})
        for wrong in (dict(self.detail, supplierId=22), dict(self.detail, productId=901)):
            self.assertEqual(self.read(self.identity, page(1, self.second), wrong), {"state": "changed"})

    def test_unbound_and_rotated_credentials(self):
        self.assertEqual(monitor.run(["11", "old"]), {"state": "stale"})
        self.assertEqual(monitor.run(["99", self.args[1]]), {"state": "stale"})
        vault.save_account("old", {"33": "mallid=33"})
        self.assertEqual(monitor.run(["33", stores()[-1]["updated"]]), {"state": "unbound"})
        self.network.assert_not_called()
        with patch.object(monitor, "binding", side_effect=[("demo", self.args[1]), ("demo", "new")]):
            self.assertEqual(self.read(self.identity, page(0)), {"state": "stale"})

    def test_read_errors_do_not_return_partial_data_or_details(self):
        for code, state in [(401, "expired"), (403, "denied"), (429, "limited"), (503, "unavailable")]:
            error = HTTPError("local", code, "private", {}, None)
            self.assertEqual(self.read(self.identity, page(2, self.first), error), {"state": state})
        self.assertEqual(self.read(self.identity, TimeoutError("private")), {"state": "network"})


if __name__ == "__main__":
    unittest.main()
