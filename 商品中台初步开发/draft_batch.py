"""中台草稿批次。只处理清单中列出的店铺和商品，默认仅做本地检查。"""
import argparse
import asyncio
from collections import defaultdict
from contextlib import AsyncExitStack, asynccontextmanager, closing
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
import tempfile

from draft_from_hub import (ADD, DraftClient, HERE, PROJECT, REPORTS, HubReceipt, assigned_store, async_playwright,
                            batch, check_draft_specs, drafts, require, seller, snapshot, store_reports, stores)


@dataclass(frozen=True)
class Job:
    store: str
    code: str
    title: str
    revision: int
    item_id: int | None = None


@dataclass
class Prepared:
    plan: batch.Plan
    folder: Path
    images: list
    sku: dict
    receipt: object
    package: Path
    digest: str
    photo_hash: str


def validate(jobs, shop_limit, product_limit):
    require(type(shop_limit) is int and type(product_limit) is int and min(shop_limit, product_limit) >= 1,
            "店铺和商品并发数都必须为正整数")
    grouped = defaultdict(list)
    keys, titles = set(), set()
    for job in jobs:
        key = (job.store, job.code.casefold())
        title = (job.store, job.title.strip().casefold())
        require(job.title.strip() and key not in keys and title not in titles,
                f"店铺 {job.store} 存在同名、空标题或重复商品，未开始执行")
        grouped[job.store].append(job)
        keys.add(key)
        titles.add(title)
    require(grouped, "任务清单为空")
    return grouped


class Round:
    """同一店铺的写入与列表翻页分开。失败或跳过的任务也必须释放等待者。"""
    def __init__(self, bound, before, jobs):
        self.bound = bound
        self.before = before
        self.ids = {str(r["productDraftId"]) for r in before}
        self.pending = set(jobs)
        self.ready = asyncio.Event()
        self.lookup = None
        self.stop = False

    def finished_writing(self, job):
        self.pending.discard(job)
        if not self.pending:
            self.ready.set()

    async def after(self):
        await self.ready.wait()
        if self.lookup is None:
            self.lookup = asyncio.create_task(self.bound.draft_list())
        return await self.lookup


class ItemClient(DraftClient):
    def __init__(self, group, job, item):
        super().__init__(group.bound, item.receipt, item.plan)
        self.group = group
        self.job = job

    async def post(self, path, payload):
        if self.group.stop and not self.added:
            raise ValueError("该店已暂停，未继续创建")
        reply = await super().post(path, payload)
        if path == ADD:
            number = str((reply.get("result") or {}).get("productDraftId") or "")
            require(reply.get("success") is not False and number.isdecimal() and int(number) > 0
                    and number not in self.group.ids, "新建响应缺少有效的新编号，请核对原请求")
            self.group.ids.add(number)
        return reply

    async def draft_list(self):
        if not self.added:
            return self.group.before
        self.group.finished_writing(self.job)
        rows = await self.group.after()
        matches = [r for r in rows if batch.text(r.get("productName")) == self.job.title]
        require(len(matches) == 1, "远端同名草稿数量异常，请核对")
        # save_one 还将按本商品实际返回的 draftId 和标题核对，之后才写 verified。
        return matches


def result(job, status, *, draft=None, reason=None):
    row = dict(store=job.store, code=job.code, status=status)
    if draft:
        row["draft"] = draft
    if reason:
        row["reason"] = reason
    return row


async def deliver(group, job, prepare):
    item = None
    try:
        async with prepare(job) as item:
            plan = item.plan
            require(plan.stores == [job.store] and plan.key == job.code and
                    plan.row["店铺ID"] == job.store and plan.row["商品标题"] == job.title,
                    "商品或目标店铺不匹配")
            prior = item.receipt.data["stores"].get(job.store)
            if prior is not None:
                matched = [r for r in group.before if r.get("productName") == job.title]
                done = (prior.get("status") == "verified" and not prior.get("productId")
                        and len(matched) == 1 and str(matched[0]["productDraftId"]) == prior.get("draftId")
                        and plan.matches_source(item.receipt.data)
                        and item.receipt.data.get("images") == item.photo_hash
                        and (prior.get("expected") or {}).get("packageSha256") == item.digest)
                return result(job, "skipped" if done else "review", draft=prior.get("draftId"),
                              reason="已核验相同商品" if done else "已有回执，请核对原任务，未重复新建")
            client = ItemClient(group, job, item)
            await drafts.save_one(client, plan, item.folder, item.images, item.sku, item.receipt,
                                  package_path=item.package, package_digest=item.digest)
            state = item.receipt.data["stores"][job.store]
            require(state.get("status") == "verified" and state.get("draftId") and not state.get("productId"),
                    "草稿未完成核验")
            return result(job, "verified", draft=state["draftId"])
    except Exception as exc:
        if any(x in str(exc) for x in ("HTTP 429", "HTTP 403", "HTTP 401", "限流", "频繁", "登录状态")):
            group.stop = True
        state = item.receipt.data["stores"].get(job.store) if item else None
        return result(job, "review" if state else "failed", draft=(state or {}).get("draftId"),
                      reason=str(exc) if isinstance(exc, (ValueError, RuntimeError)) else type(exc).__name__)
    finally:
        group.finished_writing(job)


async def dispatch(jobs, open_shop, prepare, *, shop_limit=3, product_limit=5):
    grouped = validate(jobs, shop_limit, product_limit)
    slots = asyncio.Semaphore(shop_limit)
    outcomes = {}

    async def run_shop(store, queue):
        async with slots:
            try:
                async with open_shop(store) as bound:
                    require(bound.store == store, "店铺会话不匹配")
                    for i in range(0, len(queue), product_limit):
                        block = queue[i:i+product_limit]
                        group = Round(bound, await bound.draft_list(), block)
                        async with asyncio.TaskGroup() as tasks:
                            pending = {job: tasks.create_task(deliver(group, job, prepare)) for job in block}
                        outcomes.update({job: task.result() for job, task in pending.items()})
                        if group.stop:
                            for job in queue[i+len(block):]:
                                outcomes[job] = result(job, "paused", reason="该店限流或授权异常，已停止后续任务")
                            break
            except Exception:
                for job in queue:
                    if job not in outcomes:
                        outcomes[job] = result(job, "paused", reason="店铺核验或列表读取失败，未继续投递")
    async with asyncio.TaskGroup() as tasks:
        for store, queue in grouped.items():
            tasks.create_task(run_shop(store, queue))
    return [outcomes[job] for job in jobs]


def manifest(path, bindings):
    rows = json.loads(path.read_text(encoding="utf-8-sig"))
    require(isinstance(rows, list) and rows, "任务文件需要包含商品和店铺的数组")
    jobs = []
    with closing(sqlite3.connect((HERE/"local.sqlite").as_uri()+"?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        # 商品编码位于 JSON 内。只扫描一次，后续每个任务按主键读取并重查版本和店铺。
        ids = defaultdict(list)
        for item_id, code in db.execute("SELECT id,json_extract(data,'$.code') FROM products"):
            ids[code].append(item_id)
        records = {}
        checked = set()
        for spec in rows:
            require(isinstance(spec, dict) and set(spec) == {"code", "store"} and
                    all(isinstance(s, str) for s in spec.values()), "任务只允许 code 和 store 两个文本字段")
            code, store = spec["code"], spec["store"]
            batch.safe_name(code, "商品标识")
            if store not in checked:
                store_reports(store)
                checked.add(store)
            if code not in records:
                require(len(ids[code]) == 1, "需要唯一的中台商品")
                rev, raw = db.execute("SELECT rev,data FROM products WHERE id=?", (ids[code][0],)).fetchone()
                product = json.loads(raw)
                check_draft_specs(code, product["fields"])
                records[code] = (rev, product)
            revision, product = records[code]
            assigned_store(product, store, bindings, single=False)
            jobs.append(Job(store, code, product["title"], revision, ids[code][0]))
    return jobs


def stage(job, folder, bindings, package, digest, *, receipts=True, operator=None, sending=False):
    capture = {}
    plan, _, images, sku, revision = snapshot(job.code, job.store, folder, batch_bindings=bindings,
                                             item_id=job.item_id, capture=capture)
    require(revision == job.revision, "商品在执行前被修改，请重新检查")
    photo_hash = batch.image_digest(folder, images, sku["SKU图文件名"])
    receipt = None
    if receipts:
        # 旧脚本按整个商品重写回执，批次按店分区，避免同商品跨店覆盖。
        legacy = batch.Receipt(REPORTS, job.code)
        receipt = HubReceipt(store_reports(job.store), job.code)
        require(not (set(receipt.data["stores"]) - {job.store}), "分店回执包含其他店铺，停止执行")
        require(not legacy.from_db or legacy.data["stores"], "旧回执状态不完整，请核对")
        if job.store in legacy.data["stores"]:
            require(not receipt.from_db and not receipt.data["stores"], "新旧回执同时存在，请先核对")
            receipt = legacy
        elif receipt.from_db and not receipt.data.get("stores"):
            raise ValueError("发现未完成的历史回执，请核对")
        receipt.row = plan.row
        if not receipt.data["stores"]:
            receipt.data.update(digest=plan.digest, targets=plan.stores, images=photo_hash)
            if sending:
                package = receipt.prepare(capture, plan, folder, images, sku, package, digest, operator, "中台批量")
    return Prepared(plan, folder, images, sku, receipt, package, digest, photo_hash)


async def run(path, shop_limit, product_limit, send=False, operator=None):
    bindings = stores()
    jobs = manifest(path, bindings)
    validate(jobs, shop_limit, product_limit)
    root = Path((PROJECT/"图库目录.txt").read_text(encoding="utf-8-sig").strip())
    package, digest = drafts.read_package_image(root)
    if not send:
        for job in jobs:
            with tempfile.TemporaryDirectory() as folder:
                stage(job, Path(folder), bindings, package, digest, receipts=False)
        return [result(job, "local-check") for job in jobs]

    @asynccontextmanager
    async def prepare(job):
        with tempfile.TemporaryDirectory(prefix="hub-batch-") as folder:
            yield await asyncio.to_thread(stage, job, Path(folder), bindings, package, digest,
                                          operator=operator, sending=True)

    @asynccontextmanager
    async def open_shop(store):
        async with AsyncExitStack() as stack:
            [target] = [s for s in bindings if s["id"] == store]
            pool = await asyncio.to_thread(seller.load_pool, target["alias"], {store})
            yield await seller.verified_client(pw, stack, store, pool[store])

    with batch.batch_lock(REPORTS):
        async with async_playwright() as pw:
            return await dispatch(jobs, open_shop, prepare, shop_limit=shop_limit, product_limit=product_limit)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--shops", type=int, default=3)
    parser.add_argument("--per-shop", type=int, default=5)
    parser.add_argument("--operator", help="本次操作人，未填写时记录运行脚本的系统账号")
    parser.add_argument("--send", action="store_true", help="仅在确认后才真实保存清单里的草稿")
    args = parser.parse_args()
    rows = asyncio.run(run(args.manifest, args.shops, args.per_shop, args.send, args.operator))
    print(json.dumps(rows, ensure_ascii=False))
    if any(r["status"] not in ("verified", "skipped", "local-check") for r in rows):
        raise SystemExit(1)
