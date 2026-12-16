"""按 Temu 商品列表的筛选条件读取状态分组，按商品和款式严格核对二级状态。"""
from datetime import datetime


def style(row):
    return int(row["productId"]), str(row.get("productSkcId"))


def secondary_mapping(request, groups, targets, mall, page_size):
    matched = {}
    for group in groups:
        code = int(group["skcSecondaryStatus"])
        total = int(group["skcTotal"])
        if total < 0:
            raise ValueError("二级状态计数无效")
        received = 0
        for page in range(1, (total + page_size - 1) // page_size + 1):
            result = request("pageQuery", {"page": page, "pageSize": page_size,
                                           "skcTopStatus": 200, "skcSecondaryStatus": code})
            items = result["pageItems"]
            if int(result["total"]) != total or len(items) != min(page_size, total - received):
                raise ValueError("二级筛选总数变化")
            for row in items:
                key = style(row)
                if (str(row.get("mallId", mall)) != str(mall) or key not in targets or key in matched
                        or row.get("skcTopStatus") != 200 or row.get("skcSecondaryStatus", code) != code):
                    raise ValueError("二级筛选与商品清单不一致")
                matched[key] = code
            received += len(items)
    if set(matched) != set(targets):
        raise ValueError("二级状态清单不完整")
    return matched


def capture(rows, mall, request, page_size):
    if not rows or not any("skcTopStatus" in row or "skcStatus" in row for row in rows):
        return
    observed = datetime.now().astimezone().isoformat(timespec="microseconds")
    for row in rows:
        row["statusObservedAt"] = observed
    counts = request("countStatus", {"page": 1, "pageSize": page_size})
    groups = counts["skcTopStatusCountList"]
    if not isinstance(groups, list) or not groups:
        raise ValueError("未返回状态分组")
    for group in groups:
        int(group["skcTopStatus"])
        int(group["skcTotal"])
        for sub in group.get("skcSecondaryStatusCountList") or []:
            int(sub["skcSecondaryStatus"])
            int(sub["skcTotal"])
    # 只在首条原始记录携带一次，Excel 复制到其他目录后仍可完整导入。
    rows[0]["statusCountResult"] = counts
    targets = {style(r): r for r in rows if r.get("skcTopStatus") == 200}
    if not targets or all(r.get("skcSecondaryStatus") is not None for r in targets.values()):
        return
    group = next((g for g in groups if g["skcTopStatus"] == 200), None)
    if not group or int(group["skcTotal"]) != len(targets):
        raise ValueError("状态统计与商品清单不一致")
    mapping = secondary_mapping(request, group.get("skcSecondaryStatusCountList") or [],
                                targets, mall, page_size)
    if any(r.get("skcSecondaryStatus") not in (None, mapping[k]) for k, r in targets.items()):
        raise ValueError("与列表二级状态冲突")
    for key, row in targets.items():
        if row.get("skcSecondaryStatus") is None:
            row["skcSecondaryStatus"] = mapping[key]
            row["secondaryStatusSource"] = "pageQuery filter"
