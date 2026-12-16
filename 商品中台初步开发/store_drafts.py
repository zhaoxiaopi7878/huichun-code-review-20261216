"""只读获取 Temu 单店草稿清单，按需查看一条草稿详情。"""
import json
import re
import sys
from functools import partial
from http.client import IncompleteRead
from itertools import count
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from product_monitor import ListingChanged, identifier, launch, number, run_reader, seller, text
from collect import LoginExpired, ORIGIN, StopRedirect, read_seller_json, seller_headers

PAGE_SIZE = 50
LIST = ORIGIN + "/visage-agent-seller/product/draft/pageQuery"
DETAIL = ORIGIN + "/visage-agent-seller/product/draft/query"


def fetch(cookie, progress, *, draft_id=None):
    # URL 与正文均由本机生成，不接受调用方指定接口或透传平台参数。
    if draft_id is None:
        url, body = LIST, {"page": progress.page, "pageSize": PAGE_SIZE}
    else:
        url, body = DETAIL, {"productDraftId": int(identifier(draft_id))}
    headers = seller_headers(cookie)
    headers.pop("anti-content", None)
    headers["Referer"] = ORIGIN + "/goods/draft"
    request = Request(url, data=json.dumps(body).encode(), headers=headers)
    try:
        data = read_seller_json(build_opener(StopRedirect()), request, timeout=30,
                                attempts=1, gzip_reader=progress.download)
    except LoginExpired:
        raise seller.NeedsLogin() from None
    except HTTPError as exc:
        exc.close()
        state = {403: "denied", 429: "limited"}.get(exc.code, "unavailable")
        raise seller.VerificationError(state, "无法获取草稿") from None
    except (OSError, IncompleteRead):
        raise seller.VerificationError("network", "读取草稿时网络中断") from None
    if not isinstance(data, dict) or data.get("success") is not True:
        # 已失效草稿也可能返回“无权访问”，不能据此判定整家店铺授权失效。
        raise seller.LoginError("平台未返回草稿")
    if not isinstance(data.get("result"), dict):
        raise ValueError("草稿信息不完整")
    return data["result"]


def base(row, draft_id):
    cats = row.get("categories") or {}
    nodes = [cats.get("cat" + str(i)) or {} for i in range(1, 11)]
    nodes = [n for n in nodes if text(n.get("catName")) or number(n.get("catId"))]
    leaf = row.get("leafCat") or (nodes[-1] if nodes else {})
    names = [text(n.get("catName")) for n in nodes]
    category = text(leaf.get("catName")) or (names[-1] if names else "")
    if category and (not names or names[-1] != category):
        names.append(category)
    cid = leaf.get("catId")
    return dict(id=draft_id, name=text(row.get("productName")), category=category,
                path=" > ".join(filter(None, names)), cid=identifier(cid) if cid and cid != "0" else "")


def verified_detail(cookie, mall, progress, draft_id):
    data = fetch(cookie, progress, draft_id=draft_id)
    # 平台详情通常只回显 supplierId，若另有草稿编号也须逐一核对。
    if (str(data.get("supplierId")) != mall or str(data.get("mallId", mall)) != mall
            or (data.get("productDraftId") is not None and str(data["productDraftId"]) != draft_id)):
        raise seller.VerificationError("changed", "草稿归属不符")
    return data


def read_listing(cookie, mall, progress):
    rows, seen = [], set()
    expected = None
    for page in count(1):
        progress.begin("page", page, len(rows), expected)
        data = fetch(cookie, progress)
        items, total = data.get("pageItems"), number(data.get("total"))
        if total is not None and expected is not None and total != expected:
            raise ListingChanged("草稿数量变动")
        if (total is None or not isinstance(items, list) or len(items) > PAGE_SIZE
                or len(rows) + len(items) > total or (not items and len(rows) < total)):
            raise ValueError("草稿分页不完整")
        if expected is None:
            expected = total
            progress.first_page_total(total)
        for item in items:
            if any(str(item.get(key, mall)) != mall for key in ("mallId", "supplierId")):
                raise seller.VerificationError("changed", "草稿不属于当前店铺")
            draft_id = identifier(item["productDraftId"])
            if draft_id in seen:
                raise ValueError("草稿编号重复")
            seen.add(draft_id)
            rows.append(dict(base(item, draft_id), updatedAt=number(item.get("updatedAt")),
                             sourceType=number(item.get("sourceType"))))
        if len(rows) == expected:
            break
    if rows:
        # 摘要通常没有店铺编号，仅抽查一条归属，不下载图片、不缓存详情。
        progress.begin("verify", page, len(rows), expected)
        verified_detail(cookie, mall, progress, rows[0]["id"])
    return rows


def images(urls):
    # 只输出公开图床的无参数地址，不透传平台签名、凭据或原始附件。
    return [url for url in urls if isinstance(url, str)
            and re.fullmatch(r"https://img\.kwcdn\.com/[^?#\s\\]+", url)]


def sku_summary(sku):
    specs = []
    for spec in sku.get("productSkuSpecList") or []:
        name, value = text(spec.get("parentSpecName")), text(spec.get("specName"))
        if value:
            specs.append(name + "：" + value if name else value)
    return dict(code=text(sku.get("extCode")), spec=" / ".join(specs),
                price=number(sku.get("supplierPrice")), currency=text(sku.get("currencyType")))


def read_detail(cookie, mall, progress, *, draft_id):
    progress.begin("verify", 1, 0, 1)
    data = verified_detail(cookie, mall, progress, draft_id)
    attrs = [dict(name=text(p.get("propName")), value=text(p.get("propValue")))
             for p in data.get("productPropertyList") or []]
    skus = [sku_summary(sku) for skc in data.get("productSkcList") or []
            for sku in skc.get("productSkuList") or []]
    layers = sorted(data.get("goodsLayerDecorationVOList") or [], key=lambda x: number(x.get("priority")) or 0)
    details = images(item.get("imgUrl") for layer in layers
                     if layer.get("type") == "image" and layer.get("lang") in (None, "", "zh")
                     for item in layer.get("contentList") or [])
    gallery = images(data.get("carouselImageUrls") or []) or images([data.get("materialImgUrl")])
    packages = images(item.get("imageUrl") for item in data.get("outerPackageImages") or [])
    return dict(base(data, draft_id), attributes=attrs, skus=skus, images=gallery,
                detailImages=details, packageImages=packages)


def run(args, report=None):
    if len(args) == 3:
        try:
            draft_id = identifier(args[2])
        except ValueError:
            return {"state": "local_error"}
        return run_reader(args[:2], partial(read_detail, draft_id=draft_id), report, key="detail")
    return run_reader(args, read_listing, report)


if __name__ == "__main__":
    launch(sys.argv[1:], run)
