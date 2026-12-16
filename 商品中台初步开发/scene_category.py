"""按图片组目录中的场景信息匹配运营主营品类，独立于原品和平台类目。"""
import json
import re
import unicodedata
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

CATALOG = Path(__file__).with_name("scene-categories.json")
SCENE = re.compile(r"CJ[0-9]{7}(?![0-9])", re.IGNORECASE)


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def result(method, code="", name="", category=""):
    return dict(sceneMatch=method, sceneId=code, sceneName=name, businessCategory=category or "")


class SceneIndex:
    def __init__(self, rules):
        self.by_id = rules
        self.by_name = defaultdict(list)
        self.prefixes = defaultdict(list)
        for code, pair in rules.items():
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError("场景规则应包含名称和主营品类")
            name, category = pair
            if not SCENE.fullmatch(code) or code != code.upper() or not isinstance(name, str) or not normalized(name):
                raise ValueError("无效场景规则")
            if category is not None and (not isinstance(category, str) or not category.strip()):
                raise ValueError("无效主营品类")
            self.by_name[normalized(name)].append(code)
        for name in self.by_name:
            self.prefixes[name[0]].append(name)

    def match(self, group):
        text = normalized(group)
        codes = set(SCENE.findall(text.upper()))
        if codes:
            if len(codes) != 1:
                return result("ambiguous")
            code = next(iter(codes))
            if code not in self.by_id:
                # 避免新场景被较短的已知关键词错误归类。
                return result("unknown", code)
            name, category = self.by_id[code]
            return result("id" if category else "review", code, name, category)

        # 扫描整段名称，不能在找到第一个短词时结束。编号重复对应同一品类时只确定品类。
        longest = 0
        for i, char in enumerate(text):
            for name in self.prefixes.get(char, ()):
                if len(name) < longest or not text.startswith(name, i):
                    continue
                if len(name) > longest:
                    codes.clear()
                    longest = len(name)
                codes.update(self.by_name[name])
        if not codes:
            return result("unmatched")
        names = {self.by_id[c][0] for c in codes}
        categories = {self.by_id[c][1] for c in codes}
        code = next(iter(codes)) if len(codes) == 1 else ""
        name = next(iter(names)) if len(names) == 1 else ""
        if len(categories) != 1:
            return result("ambiguous", code, name)
        category = next(iter(categories))
        return result("name" if category else "review", code, name, category)


@lru_cache(maxsize=1)
def load_index():
    try:
        rules = json.loads(CATALOG.read_text(encoding="utf-8-sig"))
        if not isinstance(rules, dict) or not rules:
            return None
        return SceneIndex(rules)
    except (OSError, ValueError, TypeError):
        # 规则异常时仍允许查看图片、核对原品和加入预上架。
        return None


def match_scene(group):
    index = load_index()
    return index.match(group) if index else result("unavailable")
