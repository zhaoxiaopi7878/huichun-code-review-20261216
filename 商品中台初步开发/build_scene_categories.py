"""从「主营品类及场景」生成中台本地规则。只导出场景编号、名称和主营品类。"""
import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

from openpyxl import load_workbook

OUTPUT = Path(__file__).with_name("scene-categories.json")
LEGACY = "美甲美妆"


def clean(value):
    return " ".join(str(value or "").split())


def read_sheet(path):
    book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        rows = book["主营品类及场景"].iter_rows(max_col=3, values_only=True)
        if [clean(x) for x in next(rows, ())] != ["主营品类", "场景ID", "场景名称"]:
            raise ValueError("场景表应依次包含主营品类、场景ID、场景名称")
        result = {}
        for i, row in enumerate(rows, 2):
            category, code, name = map(clean, row)
            code = code.upper()
            if not any((code, category, name)):
                continue
            if not re.fullmatch(r"CJ[0-9]{7}", code) or not category or not name:
                raise ValueError(f"请检查场景表第 {i} 行的编号、品类和名称")
            value = (name, None if category == LEGACY else category)
            if code in result and result[code] != value:
                raise ValueError(f"场景表中 {code} 对应多条不同的规则")
            result[code] = value
        if not result:
            raise ValueError("场景表为空")
        return result
    finally:
        book.close()


def supplement(rules, tasks):
    # 旧表缺少新增场景，且美甲、美妆尚未拆分。历史只能补缺，不能覆盖明确的表内规则。
    candidates = defaultdict(set)
    for task in tasks:
        code = clean(task.get("sceneId")).upper()
        category = clean(task.get("category"))
        name = re.sub(r"_+[0-9]+$", "", clean(task.get("sceneName")))
        if (re.fullmatch(r"CJ[0-9]{7}", code) and name and category and category != LEGACY
                and task.get("allocationStatus") == "已分配"):
            candidates[code].add((name, category))
    for code, options in candidates.items():
        if len(options) != 1:
            continue
        name, category = next(iter(options))
        if code not in rules or (rules[code] == (name, None) and category in ("美甲", "美妆")):
            rules[code] = (name, category)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("--history", type=Path, help="可选，使用历史扫描记录补全旧版规则表")
    args = parser.parse_args()
    rules = read_sheet(args.workbook)
    if args.history:
        tasks = json.loads(args.history.read_text(encoding="utf-8-sig"))["tasks"]
        supplement(rules, tasks.values())
    content = json.dumps(rules, ensure_ascii=False, sort_keys=True, indent=2)
    tmp = OUTPUT.with_suffix(".json.tmp")
    tmp.write_text(content + "\n", encoding="utf-8")
    tmp.replace(OUTPUT)
    print(f"场景 {len(rules)} 条，品类明确 {sum(bool(c) for n,c in rules.values())} 条")


if __name__ == "__main__":
    main()
