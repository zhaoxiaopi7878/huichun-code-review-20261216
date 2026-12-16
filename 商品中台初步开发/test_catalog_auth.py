"""离线核对中台类目查询。只在临时目录中操作虚构的授权记录。"""
import io
import json
import os
import ssl
from urllib.error import URLError
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch

import catalog
import temu_sessions


class TemplateLimitsTests(unittest.TestCase):
    def test_display_text_does_not_change_required_flags_or_choice_ids(self):
        raw = {"properties": [
            {"templatePid": 1, "name": "品牌名", "lang2Name": {"en": "Brand"}, "isImportant": True,
             "required": False, "propertyChooseTitle": "选择品牌", "noteText": "核对品牌",
             "values": [{"vid": 23, "value": "示例", "lang2Value": {"en": "Example"}, "noteText": "说明"}]},
            {"templatePid": 2, "name": "成分", "required": True, "isImportant": False,
             "refPropLangList": [{"lang": "en", "nameAlias": "Composition"}],
             "values": [{"vid": 35, "value": "其他", "lang2Value": None,
                         "propValueLangList": [{"lang": "en", "value": "Other"}]}]},
            {"templatePid": 3, "name": "编号", "controlType": 0, "numberInputTitle": "输入编号"},
        ]}
        brand, material, number = catalog.clean(raw)["props"]
        self.assertFalse(brand["required"])
        self.assertTrue(brand["important"])
        self.assertEqual((brand["en"], brand["chooseTitle"], brand["note"]), ("Brand", "选择品牌", "核对品牌"))
        self.assertEqual(brand["values"], [{"id": "23", "label": "示例", "parents": [], "en": "Example", "note": "说明"}])
        self.assertTrue(material["required"])
        self.assertFalse(material["important"])
        self.assertEqual((material["en"], material["values"][0]["en"]), ("Composition", "Other"))
        self.assertEqual((number["en"], number["chooseTitle"], number["numberTitle"]), ("", "", "输入编号"))

    def test_clean_preserves_zero_and_separate_axis_and_value_limits(self):
        raw = dict(templateId=7, inputMaxSpecNum=0, singleSpecValueNum="30", chooseAllQualifySpec=False,
                   properties=[dict(templatePid=1, name="颜色", chooseMaxNum=8)])
        result = catalog.clean(raw)
        self.assertEqual(result["format"], 2)
        self.assertEqual(result["inputMaxSpecNum"], 0)
        self.assertEqual(result["singleSpecValueNum"], 30)
        self.assertIs(result["chooseAllQualifySpec"], False)
        self.assertEqual(result["props"][0]["max"], 8)
        result = catalog.clean(dict(raw, inputMaxSpecNum="2", singleSpecValueNum=0, chooseAllQualifySpec=True))
        self.assertEqual(result["inputMaxSpecNum"], 2)
        self.assertEqual(result["singleSpecValueNum"], 0)
        self.assertIs(result["chooseAllQualifySpec"], True)

    def test_unknown_or_malformed_limits_are_null(self):
        raw = dict(properties=[dict(templatePid=1, name="颜色", chooseMaxNum=4)])
        for value in (None, False, True, -1, 1.5, "", "2.0", "-1", "many", [], {}, 2**53, "1"*5000):
            with self.subTest(value=str(value)[:20]):
                result = catalog.clean(dict(raw, inputMaxSpecNum=value, singleSpecValueNum=value))
                self.assertIsNone(result["inputMaxSpecNum"])
                self.assertIsNone(result["singleSpecValueNum"])
        missing = catalog.clean(raw)
        for key in ("inputMaxSpecNum", "singleSpecValueNum", "chooseAllQualifySpec"):
            self.assertIsNone(missing[key])
        self.assertIsNone(catalog.clean(dict(raw, chooseAllQualifySpec="false"))["chooseAllQualifySpec"])


@unittest.skipUnless(os.name == "nt", "Windows DPAPI")
class CatalogAuthTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, LOCALAPPDATA=folder.name, TEMU_COOKIE="mallid=999")
        env.start()
        self.addCleanup(env.stop)
        patcher = patch.object(catalog, "build_opener")
        self.opener = patcher.start()
        self.addCleanup(patcher.stop)

    def test_no_database_no_request(self):
        with self.assertRaisesRegex(ValueError, "加密店铺数据库"):
            catalog.read("children", 0)
        self.opener.assert_not_called()

    def test_only_first_store_is_opened_and_no_credentials_leave_backend(self):
        temu_sessions.save_account("demo", {"42": "mallid=42", "21": "mallid=21"})
        result = {"categoryNodeVOS": [{"catId": 8, "catName": "demo", "isLeaf": True}]}
        response = json.dumps({"result": result}).encode()
        self.opener.return_value.open.return_value = io.BytesIO(response)
        with patch.object(catalog, "load_pool", wraps=temu_sessions.load_pool) as source:
            out = catalog.fetch("children", 0)
            source.assert_called_once_with("demo", {"42"})
        request = self.opener.return_value.open.call_args.args[0]
        self.assertEqual(request.get_header("Mallid"), "42")
        self.assertEqual(out, [{"id": "8", "name": "demo", "leaf": True}])
        self.assertNotIn("mallid", json.dumps(out))

    def test_denied_store_is_not_replaced(self):
        temu_sessions.save_account("demo", {"42": "mallid=42", "21": "mallid=21"})
        self.opener.return_value.open.return_value = io.BytesIO(b'{"success":false}')
        with self.assertRaises(ValueError):
            catalog.read("template", 12)
        self.opener.return_value.open.assert_called_once()
        request = self.opener.return_value.open.call_args.args[0]
        self.assertEqual(json.loads(request.data), {"catId": 12, "langList": ["en"]})

    def test_interrupted_read_retries_only_once(self):
        temu_sessions.save_account("demo", {"42": "mallid=42"})
        error = URLError(ssl.SSLEOFError())
        self.opener.return_value.open.side_effect = [error, error]
        with self.assertRaises(URLError):
            catalog.read("template", 12)
        self.assertEqual(self.opener.return_value.open.call_count, 2)

    def test_clean_preserves_optional_sales_sku_text_and_conditional_values(self):
        raw = {"properties": [
            {"templatePid": 1, "name": "颜色", "isSale": True, "chooseMaxNum": 2,
             "values": [{"vid": 11, "value": "蓝"}, {"vid": 12, "value": "绿"}]},
            {"templatePid": 2, "name": "色号", "parentTemplatePid": 1, "isSku": True,
             "templatePropertyValueParentList": [{"vidList": ["22"], "parentVidList": [11]}],
             "values": [{"vid": 22, "value": "海蓝"}]},
            {"templatePid": 3, "name": "部件编号", "controlType": 0, "maxValue": "1000"},
        ]}
        sale, sku, free = catalog.clean(raw)["props"]
        self.assertFalse(sale["required"])
        self.assertTrue(sale["sale"] and sku["sku"])
        self.assertEqual(sale["max"], 2)
        self.assertEqual(sku["values"][0]["parents"], ["11"])
        self.assertTrue(free["free"])
        self.assertEqual(free["control"], 0)
