"""从中台已分配的单个图片商品保存一条 Temu 草稿。默认只在本机检查。"""
import argparse
import asyncio
from collections import defaultdict
from contextlib import AsyncExitStack, closing
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
from time import perf_counter

from playwright.async_api import async_playwright
from catalog import spec_limit
from store_health import stores

HERE = Path(__file__).resolve().parent
PROJECT = Path(os.environ.get("TEMU_UPLOAD", "E:/ai工作区/temu-upload"))
sys.path.insert(0, str(PROJECT / "商品上架草稿箱代码"))
import batch_upload as batch
import save_drafts as drafts
import seller_client as seller
from draft_journal import HubReceipt

REPORTS = PROJECT / "草稿回执"
ADD = "/visage-agent-seller/product/draft/add"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_draft_specs(code, fields):
    # 按旧版入参列提取字段前检查，避免额外规格被静默丢弃。
    for name, value in fields.items():
        match = re.fullmatch(r"规格([1-9][0-9]*)(?:名称|值)", name)
        if match and match[1] not in ("1", "2") and batch.text(value):
            raise ValueError(f"商品 {code} 已填写第 {match[1]} 组规格。当前草稿脚本只支持前两组规格，"
                             "该商品未投递，本地资料已保留。")


def assigned_store(product, store, bindings, *, single=True):
    names = product["stores"]
    matches = [s for s in bindings if s["id"] == store and s["name"] in names]
    require(len(matches) == 1 and sum(s["name"] == matches[0]["name"] for s in bindings) == 1,
            "未分配指定店铺或店铺名无法唯一匹配 ID")
    if single:
        require(len(names) == 1, "单件入口要求只分配一家店")
        require(str(product.get("sourceMallId", store)) == store, "来源店与目标店不一致")
    return matches[0]


def store_reports(store):
    require(store.isascii() and store.isdecimal() and not store.startswith("0"), "店铺 ID 无效")
    return batch.children_path(REPORTS, "hub-" + store)


def snapshot(code, store, folder, *, batch_bindings=None, item_id=None, capture=None):
    batch.safe_name(code, "商品标识")
    with closing(sqlite3.connect((HERE / "local.sqlite").as_uri()+"?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if item_id is None:
            rows = db.execute("SELECT id,rev,data FROM products WHERE json_extract(data,'$.code')=?", (code,)).fetchall()
        else:
            rows = db.execute("SELECT id,rev,data FROM products WHERE id=?", (item_id,)).fetchall()
        require(len(rows) == 1, "需要唯一的中台商品")
        item, revision, raw = rows[0]
        product = json.loads(raw)
        binding = assigned_store(product, store, stores() if batch_bindings is None else batch_bindings,
                                 single=batch_bindings is None)
        fields = product["fields"]
        require(product["code"] == fields.get("商品标识") == code and fields.get("商品图片标识") == product.get("group"),
                "商品资料与图片组不一致")
        check_draft_specs(code, fields)
        group = batch.safe_name(product["group"], "商品图片标识")
        count = 0
        for name, data in db.execute("SELECT path,bytes FROM media WHERE owner=? ORDER BY id", (item,)):
            path = folder
            for part in Path(name).parts:
                path = batch.children_path(path, batch.safe_name(part, "图片路径"))
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as dst:
                dst.write(data)
            count += 1
        require(count and count == product["photos"], "中台图片副本不完整")
        if capture is not None:
            # 与投递使用同一个 SQLite 读事务，保留未进入脚本固定表头的中台资料。
            capture.update(storeId=store, name=binding["name"], revision=revision, product=product)
    row = {k: fields.get(k) for k in (*batch.HEADERS, *batch.LIMIT_COLUMNS)}
    row["店铺ID"] = store
    limits = batch.prepare_logistics(row, {})
    batch.validate(row)
    plan = batch.Plan(item, row, code, group, batch.store_ids(store), sensitive_limit=limits)
    require(plan.stores == [store], "只允许一家目标店铺")
    images, thumb = batch.image_rows(folder)
    images = [image for image in images if image["用途"] != "外包装图"]
    sku = dict(row, SKU图文件名=thumb)
    sku["价格(元)"] = row["SKU价格(元)"]
    return plan, binding, images, sku, revision


class DraftClient(seller.SellerClient):
    """只允许草稿所需接口，禁止创建正式商品和第二条草稿。"""
    def __init__(self, verified, receipt, plan):
        super().__init__(verified.request, verified.store, receipt)
        self.plan = plan
        self.calls = defaultdict(list)
        self.added = False
        self.before = None
        self.matching = None

    async def post(self, path, payload):
        endpoints = {
            "/anniston-agent-seller/category/children/list": "category",
            "/anniston-agent-seller/category/template/query": "template",
            "/anniston-agent-seller/category/brand/property/value/pageQuery": "brand",
            "/anniston-agent-seller/sku/spec/parent/list": "spec",
            "/anniston-agent-seller/sku/spec/byName/queryOrAdd": "spec",
            "/visage-agent-seller/config/common/category/query": "limits",
            "/visage-agent-seller/product/draft/pageQuery": "list",
            ADD: "add", seller.SAVE_PATH: "save", seller.QUERY_PATH: "query"
        }
        kind = "signature" if path.startswith("/general_auth/get_signature?") else endpoints.get(path)
        require(kind and self.plan.stores == [self.store], "非本次草稿任务的请求")
        if path == ADD:
            require(not self.added, "已尝试新建过草稿，禁止再次新建")
            self.added = True
        if path in (seller.SAVE_PATH, seller.QUERY_PATH):
            state = self.receipt.data["stores"][self.store]
            require(state.get("draftId") and str(payload.get("productDraftId")) == state["draftId"],
                    "草稿编号与回执不一致")
        if path == seller.SAVE_PATH:
            def comparable(name, value):
                return ("品牌", value.casefold()) if name in batch.BRAND_NAMES else (name, value)
            expected = sorted(comparable(r["属性名"], r["属性值"]) for r in batch.attrs(self.plan.row["类目属性"]))
            actual = sorted(comparable(r["propName"], r["propValue"]) for r in payload["productPropertyReqs"])
            require(expected == actual and payload["productName"] == self.plan.row["商品标题"],
                    "模板转换后标题或属性变化，停止保存")
        start = perf_counter()
        try:
            if kind in ("add", "save", "query") and isinstance(self.receipt, HubReceipt):
                self.receipt.issue(path, payload)
            reply = await super().post(path, payload)
            if kind == "template" and reply.get("success") is not False:
                template = reply.get("result") or {}
                limit = spec_limit(template.get("inputMaxSpecNum"))
                if limit is not None:
                    used = sum(bool(batch.text(self.plan.row.get(f"规格{i}名称"))) for i in (1, 2))
                    require(used <= limit, f"商品 {self.plan.key} 已填写 {used} 组自定义规格，"
                            f"Temu 当前类目上限为 {limit} 组。已停止投递。")
            return reply
        finally:
            self.calls[kind].append(round(perf_counter()-start, 4))

    async def post_multipart(self, path, raw, name, mime, sign):
        require(path.startswith("/api/galerie/v3/store_image?"), "不支持的图片请求")
        start = perf_counter()
        try:
            return await super().post_multipart(path, raw, name, mime, sign)
        finally:
            self.calls["image"].append(round(perf_counter()-start, 4))

    async def draft_list(self):
        rows = await super().draft_list()
        if self.before is None:
            self.before = len(rows)
        self.matching = sum(r.get("productName") == self.plan.row["商品标题"] for r in rows)
        self.after = len(rows)
        if self.added:
            require(self.matching == 1, "远端同名草稿数量异常，请核对")
        return rows


async def run(code, store, send=False, operator=None):
    start = perf_counter()
    with tempfile.TemporaryDirectory(prefix="hub-draft-") as tmp:
        folder = Path(tmp)
        capture = {}
        plan, binding, images, sku, revision = snapshot(code, store, folder, capture=capture)
        root = Path((PROJECT/"图库目录.txt").read_text(encoding="utf-8-sig").strip())
        package, digest = drafts.read_package_image(root)
        photo_hash = batch.image_digest(folder, images, sku["SKU图文件名"])
        result = dict(code=code, store=store, title=plan.row["商品标题"], revision=revision,
                      images=sum(i["用途"]=="轮播图" for i in images), attributes=len(batch.attrs(plan.row["类目属性"])),
                      bytes=sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())+package.stat().st_size)
        if not send:
            result["mode"] = "local-check"
            return result
        with batch.batch_lock(REPORTS):
            require(not batch.archive_db.read(store_reports(store), code), "已有批量投递回执，不再创建")
            receipt = HubReceipt(REPORTS, code)
            require(not receipt.from_db and not receipt.data.get("stores"), "已有回执，请先核对原任务，不再创建")
            receipt.row = plan.row
            receipt.data.update(digest=plan.digest, images=photo_hash, targets=plan.stores)
            package = receipt.prepare(capture, plan, folder, images, sku, package, digest, operator, "中台单件")
            auth = perf_counter()
            async with AsyncExitStack() as stack:
                pw = await stack.enter_async_context(async_playwright())
                pool = seller.load_pool(binding["alias"], {store})
                bound = await seller.verified_client(pw, stack, store, pool[store])
                client = DraftClient(bound, receipt, plan)
                ready = perf_counter()
                await drafts.save_one(client, plan, folder, images, sku, receipt,
                                      package_path=package, package_digest=digest)
                verified = perf_counter()
                state = receipt.data["stores"][store]
                require(state.get("status") == "verified" and not state.get("productId")
                        and client.matching == 1, "请核对远端草稿和本地回执")
                result.update(draft=state["draftId"], before=client.before, after=client.after,
                              status=state["status"], requests=dict(client.calls),
                              prepare=auth-start, auth=ready-auth, save_and_check=verified-ready,
                              through_verified=verified-start)
    result["total"] = perf_counter()-start
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--code", required=True)
    parser.add_argument("--store", required=True)
    parser.add_argument("--operator", help="本次操作人，未填写时记录运行脚本的系统账号")
    parser.add_argument("--send", action="store_true", help="确认对该商品与店铺执行一次真实草稿保存")
    args = parser.parse_args()
    try:
        print(json.dumps(asyncio.run(run(args.code, args.store, args.send, args.operator)), ensure_ascii=False))
    except (ValueError, RuntimeError, OSError) as exc:
        sys.exit(str(exc))
