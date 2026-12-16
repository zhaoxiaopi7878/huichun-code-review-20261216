"""离线回归主营品类的规则优先级、歧义和历史资料补充。"""
import unittest
from unittest.mock import patch

from build_scene_categories import supplement
from scene_category import SceneIndex, match_scene


class MatchingTests(unittest.TestCase):
    def setUp(self):
        self.index = SceneIndex({
            "CJ0000001": ("空调", "家居清洁"),
            "CJ0000002": ("汽车空调出风口", "汽车养护"),
            "CJ0000003": ("地板", "家居清洁"),
            "CJ0000004": ("地板", "家居清洁"),
            "CJ0000005": ("玻璃", "家装修补"),
            "CJ0000006": ("玻璃", "家居清洁"),
            "CJ0000007": ("润唇", None),
        })

    def test_id_has_priority(self):
        row = self.index.match("YP-X_cj0000001_汽车空调出风口_01_JADI")
        self.assertEqual(row, {"sceneName": "空调", "sceneId": "CJ0000001",
                               "businessCategory": "家居清洁", "sceneMatch": "id"})
        self.assertEqual(self.index.match("CJ0000005_玻璃_01")["businessCategory"], "家装修补")
        self.assertEqual(self.index.match("YP-X_CJ9999999_地板")["sceneMatch"], "unknown")
        self.assertEqual(self.index.match("YP-X_CJ0000001_CJ0000002")["sceneMatch"], "ambiguous")

    def test_longest_and_ties(self):
        row = self.index.match("YP-1_空调与汽车空调出风口_03")
        self.assertEqual(row["businessCategory"], "汽车养护")
        self.assertEqual(row["sceneId"], "CJ0000002")
        row = self.index.match("YP-1_地板_02_HIZA")
        self.assertEqual(row["businessCategory"], "家居清洁")
        self.assertFalse(row["sceneId"])
        for group in ("YP-1_玻璃_02", "YP-1_空调地板玻璃"):
            self.assertEqual(self.index.match(group)["sceneMatch"], "ambiguous")
        self.assertEqual(self.index.match("YP-1_润唇_05")["sceneMatch"], "review")
        self.assertEqual(self.index.match("YP-1_无此场景")["sceneMatch"], "unmatched")

    def test_missing_rules_do_not_block_scan(self):
        with patch("scene_category.load_index", return_value=None):
            self.assertEqual(match_scene("YP-X_地板")["sceneMatch"], "unavailable")
        with self.assertRaises(ValueError):
            SceneIndex({"CJ0000001": "玻璃"})

    def test_history_only_fills_missing_unambiguous_rules(self):
        rules = {"CJ0000001": ("空调", "家居清洁"), "CJ0000002": ("指甲", None)}
        def task(num, category, scene):
            return dict(sceneId=f"CJ{num:07d}", sceneName=scene, category=category, allocationStatus="已分配")
        supplement(rules, [
            task(1, "汽车养护", "空调"), task(2, "美甲", "指甲"),
            task(3, "家装修补", "玻璃"), task(3, "家居清洁", "玻璃"),
            task(4, "美甲美妆", "其他"), task(5, "汽车养护", "方向盘__03"),
            dict(task(6, "汽车养护", "车灯"), allocationStatus="待补规则")
        ])
        self.assertEqual(rules, {"CJ0000001": ("空调", "家居清洁"), "CJ0000002": ("指甲", "美甲"),
                                 "CJ0000005": ("方向盘", "汽车养护")})

    def test_deployed_catalog(self):
        for group, category in [("YP-X_宠物航空箱_01", "家居清洁"), ("YP-X_水晶饰品粘贴_02", "美甲"),
                                ("YP-X_CJ0000820_01", "美妆"), ("YP-X_汽车车窗三角饰板_01", "汽车养护")]:
            self.assertEqual(match_scene(group)["businessCategory"], category)
        self.assertEqual(match_scene("YP-X_玻璃_02")["sceneMatch"], "ambiguous")


if __name__ == "__main__":
    unittest.main()
