"""使用临时店铺授权和模拟响应验证平台草稿读取，不访问网络。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import store_drafts as drafts
import collect
from product_monitor import seller, temu_sessions as vault
from store_health import stores


def page(total, *rows):
    return dict(total=total, pageItems=list(rows))


class CommandTests(unittest.TestCase):
    def test_detail_id_validated_before_reading_credentials(self):
        for draft_id in ("../save", "0", "-1", "2.0", "", "9"*25):
            with patch.object(vault, "_business_db") as db:
                self.assertEqual(drafts.run(["11", "version", draft_id]), {"state": "local_error"})
                db.assert_not_called()

    def test_cli_handles_both_modes(self):
        for extra in ([], ["12"]):
            cmd = [sys.executable, "-B", "-X", "utf8", drafts.__file__, "invalid", "v", *extra, "--watch-input"]
            with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
                self.assertEqual(child.wait(timeout=5), 0)
                self.assertEqual(json.load(child.stdout), {"state": "local_error"})
                self.assertEqual(child.stderr.read(), b"")


@unittest.skipUnless(os.name == "nt", "Windows DPAPI")
class DraftTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=temp))
        self.request = self.enterContext(patch.object(collect, "request_content",
                                                      side_effect=AssertionError("禁止真实请求")))
        vault.save_account("demo", {"11": "mallid=11", "22": "mallid=22"}, owner="9001")
        self.args = ["11", stores()[0]["updated"]]
        self.identity = dict(accountId=9001, mallList=[dict(mallId=11), dict(mallId=22)])
        self.cats = dict(cat1=dict(catId=1, catName="汽车用品"), cat2=dict(catId=2, catName="清洁剂"),
                         cat3=dict(catId=0, catName=""))
        self.draft = dict(productDraftId=96001234567890123, productName="测试清洁剂", private="隐藏字段",
                          updatedAt=1760670708000, categories=self.cats, sourceType=0, leafCat=self.cats["cat2"])
        self.sample = dict(supplierId=11, private="隐藏字段")

    def read(self, *responses, detail=False, report=None):
        self.request.reset_mock()
        self.request.side_effect = [
            r if isinstance(r, Exception) else (json.dumps(dict(success=True, result=r)).encode(), None)
            for r in responses]
        before = vault.pool_path().read_bytes()
        args = self.args + (["123"] if detail else [])
        result = drafts.run(args, report)
        self.assertEqual(vault.pool_path().read_bytes(), before)
        self.assertEqual(self.request.call_count, len(responses))
        for call in self.request.call_args_list:
            req = call.args[1]
            self.assertEqual(req.get_header("Mallid"), "11")
            self.assertIn(req.full_url, (seller.ACCOUNT, drafts.LIST, drafts.DETAIL))
            self.assertEqual(call.kwargs["attempts"], 1)
        self.assertNotIn("隐藏字段", json.dumps(result, ensure_ascii=False))
        return result

    def test_multi_page_ids_whitelist_and_ownership(self):
        events = []
        with patch.object(drafts, "PAGE_SIZE", 1):
            result = self.read(self.identity, page(2, self.draft), page(2, dict(productDraftId=123)), self.sample,
                               report=events.append)
        calls = [item.args[1] for item in self.request.call_args_list]
        self.assertEqual([r.full_url for r in calls], [seller.ACCOUNT, drafts.LIST, drafts.LIST, drafts.DETAIL])
        self.assertEqual([json.loads(r.data) for r in calls[1:]],
                         [dict(page=1, pageSize=1), dict(page=2, pageSize=1), dict(productDraftId=96001234567890123)])
        self.assertEqual([e["stage"] for e in events], ["identity", "page", "page", "page", "verify", "saving"])
        self.assertEqual(result, {"state": "ok", "rows": [
            dict(id="96001234567890123", name="测试清洁剂", updatedAt=1760670708000, category="清洁剂",
                 cid="2", path="汽车用品 > 清洁剂", sourceType=0),
            dict(id="123", name="", updatedAt=None, category="", cid="", path="", sourceType=None)]})

    def test_empty_incomplete_and_changed_pages(self):
        self.assertEqual(self.read(self.identity, page(0)), {"state": "ok", "rows": []})
        for data in (page(1), page(1, None), page(1, {}), page(1, dict(productDraftId=0)),
                     page(0, self.draft), page(2, self.draft, self.draft), page(True), dict(total=0)):
            self.assertEqual(self.read(self.identity, data), {"state": "incomplete"})
        events = []
        changed = self.read(self.identity, page(2, self.draft), page(3, self.draft), page(0),
                            report=events.append)
        self.assertEqual(changed, {"state": "ok", "rows": []})
        self.assertEqual([e["stage"] for e in events].count("restart"), 1)
        twice = [page(2, self.draft), page(3, self.draft)] * 2
        self.assertEqual(self.read(self.identity, *twice), {"state": "incomplete"})

    def test_detail_normalizes_skus_and_only_public_images(self):
        base = "https://img.kwcdn.com/product/"
        gallery = [base+"safe.jpg", base+"secret.jpg?signature=key", base+"secret.jpg#secret",
                   "http://img.kwcdn.com/a", "https://img.kwcdn.com.example/a", "https://img.kwcdn.com@other/a"]
        sku = dict(extCode="SKU", supplierPrice=1250, currencyType="CNY",
                   productSkuSpecList=[dict(parentSpecName="颜色", specName="蓝"), dict(specName="大")])
        def layer(index, name, lang):
            return dict(type="image", priority=index, lang=lang, contentList=[dict(imgUrl=base+name)])
        result = self.read(self.identity, dict(self.sample, productDraftId=123, categories=self.cats,
                          productName="洁净", productPropertyList=[dict(propName="材质", propValue="棉", private="隐藏字段")],
                          productSkcList=[dict(productSkuList=[sku]), dict(productSkuList=[{}])],
                          carouselImageUrls=gallery, outerPackageImages=[dict(imageUrl=base+"pack.jpg")],
                          goodsLayerDecorationVOList=[layer(2, "b.jpg", "zh"), layer(1, "a.jpg", None),
                                                      layer(3, "c.jpg", "en")]), detail=True)
        self.assertEqual(json.loads(self.request.call_args.args[1].data), {"productDraftId": 123})
        self.assertEqual(result, {"state": "ok", "detail": dict(
            id="123", name="洁净", category="清洁剂", cid="2", path="汽车用品 > 清洁剂",
            attributes=[dict(name="材质", value="棉")],
            skus=[dict(code="SKU", spec="颜色：蓝 / 大", price=1250, currency="CNY"),
                  dict(code="", spec="", price=None, currency="")],
            images=[base+"safe.jpg"], detailImages=[base+"a.jpg", base+"b.jpg"], packageImages=[base+"pack.jpg"])})

    def test_unbound_stale_or_wrong_store_is_not_forwarded(self):
        self.assertEqual(drafts.run(["11", "old"]), {"state": "stale"})
        self.request.assert_not_called()
        self.assertEqual(self.read(dict(self.identity, accountId=999)), {"state": "changed"})
        self.assertEqual(self.read(dict(self.identity, mallList=[dict(mallId=22)])), {"state": "changed"})
        self.assertEqual(self.read(self.identity, page(1, dict(self.draft, mallId=22))), {"state": "changed"})
        for sample in (dict(supplierId=22), dict(supplierId=11, productDraftId=456), {}):
            self.assertEqual(self.read(self.identity, page(1, self.draft), sample), {"state": "changed"})
            self.assertEqual(self.read(self.identity, sample, detail=True), {"state": "changed"})
        with patch("product_monitor.binding", side_effect=[("demo", self.args[1]), ("demo", "new")]):
            self.assertEqual(self.read(self.identity, self.sample, detail=True), {"state": "stale"})

    def test_no_partial_output_on_failure(self):
        for code, state in [(401, "expired"), (403, "denied"), (429, "limited"), (503, "unavailable")]:
            error = HTTPError("local", code, "隐藏字段", {}, None)
            self.assertEqual(self.read(self.identity, page(2, self.draft), error), {"state": state})
        self.assertEqual(self.read(self.identity, TimeoutError("隐藏字段"), detail=True), {"state": "network"})


if __name__ == "__main__":
    unittest.main()
