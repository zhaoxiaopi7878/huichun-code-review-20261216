"""用模拟的 MySQL 客户端验证图片组扫描与加入预上架，全程离线。"""
import json
import unittest

from scene_db import saved_matches, scan_matches


FOLDER = r"D:\测试图库\园艺"
SIG = "a7" * 32
NAMED = "YP-DEMO_测试花盆_01"
NUMBERED = "YP-O'Neill_CJ0880002_测试花盆_02"


class FakeArchive:
    def __init__(self):
        self.rows = [
            ("CJ0880001", "测试花盆", "园艺水族"),
            ("CJ0880002", "测试车门", "汽车养护"),
            ("CJ0880003", "待定场景", None),
        ]
        self.reads = []
        self.writes = []

    @staticmethod
    def literal(value):
        return "NULL" if value is None else "_utf8mb4 X'" + str(value).encode("utf-8").hex() + "'"

    def execute(self, sql):
        if "START TRANSACTION" in sql.upper():
            self.writes.append(sql)
            return ""
        self.reads.append(sql)
        return "\r\n".join(json.dumps(row, ensure_ascii=False) for row in self.rows)


class SceneDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeArchive()

    def test_scan_uses_one_fresh_rule_set_per_batch(self):
        skipped = {"group": "损坏组", "error": "无法读取图片"}
        rows = [{"group": name, "signature": SIG}
                for name in (NAMED, NUMBERED, "YP-1_待定场景", "YP-2_未收录")]
        scan_matches(self.db, FOLDER, rows + [skipped])
        self.assertEqual([row["sceneMatch"] for row in rows], ["name", "id", "review", "unmatched"])
        self.assertEqual([row["businessCategory"] for row in rows], ["园艺水族", "汽车养护", "", ""])
        self.assertNotIn("sceneMatch", skipped)
        self.assertEqual(len(self.db.reads), 1)
        self.assertEqual(len(self.db.writes), 1)
        sql = self.db.writes[0]
        self.assertIn("COMMIT", sql.upper())
        self.assertIn(self.db.literal(NUMBERED), sql)
        self.assertNotIn(NUMBERED, sql)
        self.assertNotIn(self.db.literal(skipped["group"]), sql)
        self.db.rows[0] = ("CJ0880001", "测试花盆", "家居清洁")
        again = [{"group": NAMED, "signature": SIG}]
        scan_matches(self.db, FOLDER, again)
        self.assertEqual(again[0]["businessCategory"], "家居清洁")
        self.assertEqual(len(self.db.reads), 2)

    def test_saved_results_keep_request_order_for_identical_signatures(self):
        # 两组图片可以相同。按名称区分，不能只看签名或依赖数据库返回顺序。
        self.db.rows = [
            (NUMBERED, SIG.upper(), "id", "CJ0880002", "测试车门", "汽车养护"),
            (NAMED, SIG.upper(), "unmatched", None, None, None),
        ]
        groups = [{"group": name, "signature": SIG} for name in (NAMED, NUMBERED)]
        self.assertEqual(saved_matches(self.db, FOLDER, groups), [
            dict(sceneMatch="unmatched", sceneId="", sceneName="", businessCategory=""),
            dict(sceneMatch="id", sceneId="CJ0880002", sceneName="测试车门", businessCategory="汽车养护"),
        ])
        self.assertEqual(len(self.db.reads), 1)
        self.assertNotIn(NUMBERED, self.db.reads[0])
        self.assertFalse(self.db.writes)

    def test_saved_matches_reject_missing_renamed_or_changed_group(self):
        for pair in (None, (NUMBERED, SIG), (NAMED, "b8" * 32)):
            with self.subTest(pair=pair):
                self.db.rows = [(*pair, "name", "CJ0880001", "测试花盆", "园艺水族")] if pair else []
                with self.assertRaises(ValueError):
                    saved_matches(self.db, FOLDER, [{"group": NAMED, "signature": SIG}])
        self.assertFalse(self.db.writes)

    def test_invalid_catalog_does_not_publish_results(self):
        self.db.rows = [("无效编号", "测试花盆", "园艺水族")]
        with self.assertRaises(ValueError):
            scan_matches(self.db, FOLDER, [{"group": NAMED, "signature": SIG}])
        self.assertFalse(self.db.writes)

    def test_bad_signature_rejects_the_whole_scan(self):
        rows = [{"group": NAMED, "signature": SIG},
                {"group": NUMBERED, "signature": SIG[:-1] + "'"}]
        with self.assertRaises(ValueError):
            scan_matches(self.db, FOLDER, rows)
        self.assertFalse(self.db.writes)

    def test_large_scan_publishes_once(self):
        rows = [{"group": f"{NAMED}_{num:04d}", "signature": SIG} for num in range(1001)]
        scan_matches(self.db, FOLDER, rows)
        self.assertEqual(len(self.db.reads), 1)
        self.assertEqual(len(self.db.writes), 1)
        for row in (rows[0], rows[500], rows[-1]):
            self.assertIn(self.db.literal(row["group"]), self.db.writes[0])

    def test_scope_of_saved_results_is_per_normalized_folder(self):
        self.db.rows = [(NAMED, SIG, "name", "CJ0880001", "测试花盆", "园艺水族")]
        for folder in (FOLDER, "d:/测试图库/园艺/", FOLDER + "二"):
            saved_matches(self.db, folder, [{"group": NAMED, "signature": SIG}])
        first, same, different = self.db.reads
        self.assertEqual(first, same)
        self.assertNotEqual(first, different)

    def test_empty_batches_do_not_create_matches(self):
        scan_matches(self.db, FOLDER, [])
        for sql in self.db.writes:
            self.assertNotIn("INSERT INTO", sql.upper())
        self.db.rows = []
        self.assertEqual(saved_matches(self.db, FOLDER, []), [])


if __name__ == "__main__":
    unittest.main()
