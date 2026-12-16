"""只读核验一家绑定店铺并返回完整商品清单中的经营字段。"""
import gzip
import json
import os
import re
import sys
import zlib
from itertools import count
from threading import Event, Thread
from time import monotonic

from store_health import temu_sessions
import login_stores as seller
from collect import PAGE_SIZE


def identifier(value):
    value = str(value)
    if not re.fullmatch(r"[1-9][0-9]{0,23}", value):
        raise ValueError("编号不完整")
    return value


def number(value):
    # 平台未提供销量、库存时保持未知，不能用 0 代替。
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,16}", value):
        value = int(value)
    if type(value) is int and 0 <= value <= 2**53 - 1:
        return value
    return None


class Progress:
    """每次单店读取独立计数，进度只包含阶段和数字。"""

    def __init__(self, report):
        self.report = report

    def begin(self, stage, page=0, done=0, total=None):
        self.page = page
        self.event = dict(stage=stage, page=page, done=done, total=total, received=0, bytes=None)
        self.send()

    def send(self):
        if self.report:
            self.report(self.event.copy())

    def first_page_total(self, total):
        self.event["total"] = total
        self.send()

    def download(self, response):
        encoding = response.headers.get("Content-Encoding", "").strip().lower()
        if encoding not in ("", "identity", "gzip"):
            raise ValueError("不支持的传输编码")
        size = number(response.headers.get("Content-Length"))
        self.event["bytes"] = size
        body = bytearray()
        last = None
        # read1 不必等到缓冲区填满才返回，慢速连接也能显示进度。
        while chunk := response.read1(64 * 1024):
            body.extend(chunk)
            now = monotonic()
            if last is None or now - last >= 0.25:
                self.event["received"] = len(body)
                self.send()
                last = now
        if size is not None and len(body) != size:
            raise ConnectionError("响应长度与传输声明不一致")
        if self.event["received"] != len(body):
            self.event["received"] = len(body)
            # 首页需解析后才知道总款数，合并到该页的末次进度。
            if self.event["stage"] != "page" or self.event["total"] is not None:
                self.send()
        if encoding == "gzip":
            try:
                return gzip.decompress(body)
            except (EOFError, zlib.error, gzip.BadGzipFile):
                raise ConnectionError("压缩传输不完整") from None
        return body


def text(value):
    return value.strip() if isinstance(value, str) else ""


def sku_summary(sku):
    specs = [text(item.get("specName")) for item in sku.get("productSkuSpecList") or []
             if isinstance(item, dict)]
    return dict(id=identifier(sku["productSkuId"]), code=text(sku.get("extCode")),
                spec=" / ".join(filter(None, specs)), today=number(sku.get("todaySalesVolume")),
                stock=number(sku.get("realStock")), price=number(sku.get("supplierPrice")),
                currency=text(sku.get("currencyType")))


def style_summary(row):
    skus = row.get("productSkuSummaries")
    if skus is not None and not isinstance(skus, list):
        raise ValueError("规格清单不完整")
    return dict(id=identifier(row["productId"]), skc=identifier(row["productSkcId"]),
                name=text(row.get("productName")), code=text(row.get("extCode")),
                category=text((row.get("leafCat") or {}).get("catName")),
                status=number(row.get("skcTopStatus")), secondary=number(row.get("skcSecondaryStatus")),
                week=number(row.get("last7DaysSalesVolume")), total=number(row.get("productTotalSalesVolume")),
                createdAt=number(row.get("createdAt")), skus=[sku_summary(sku) for sku in skus or []])


class ListingChanged(ValueError):
    """商品增删会使后面各页的起始位置发生变化。"""


def read_listing(cookie, mall, progress):
    rows, styles, sku_ids = [], set(), set()
    expected = None
    for page in count(1):
        progress.begin("page", page, len(rows), expected)
        result = seller.result(cookie, seller.URL, {"page": page, "pageSize": PAGE_SIZE},
                               timeout=45, attempts=1, gzip_reader=progress.download)
        items, total = result.get("pageItems"), number(result.get("total"))
        if expected is not None and total is not None and total != expected:
            raise ListingChanged("翻页期间商品总数发生变化")
        if (not isinstance(items, list) or len(items) > PAGE_SIZE or total is None
                or len(rows) + len(items) > total or (not items and len(rows) < total)):
            raise ValueError("分页不完整")
        if expected is None:
            expected = total
            progress.first_page_total(total)
        for item in items:
            if str(item.get("mallId", mall)) != mall:
                raise seller.VerificationError("changed", "商品不属于当前店铺")
            row = style_summary(item)
            if row["skc"] in styles:
                raise ValueError("款式重复")
            styles.add(row["skc"])
            for sku in row["skus"]:
                if sku["id"] in sku_ids:
                    raise ValueError("规格重复")
                sku_ids.add(sku["id"])
            rows.append(row)
        if len(rows) == total:
            break

    # 列表一般不含 mallId。沿用授权工具的单件抽查，优先抽在售商品。
    if rows:
        progress.begin("verify", page, len(rows), expected)
        sample = min(rows, key=lambda r: (r["status"] != 100, r["status"] == 300))
        detail = seller.result(cookie, seller.DETAIL,
                               {"productId": int(sample["id"]), "productEditTaskUid": ""},
                               timeout=18, attempts=1, gzip_reader=progress.download)
        if str(detail.get("supplierId")) != mall or str(detail.get("productId")) != sample["id"]:
            raise seller.VerificationError("changed", "商品归属校验未通过")
    return rows


def binding(db, mall):
    return db.execute("SELECT alias,updated_at FROM store_sessions WHERE mall_id=?", (mall,)).fetchone()


def run_reader(args, read, report=None, *, key="rows"):
    """商品监控与店铺草稿共用单店授权校验和读取后版本复核。"""
    try:
        mall, updated = args
        mall = identifier(mall)
        with temu_sessions._business_db() as db:
            current = binding(db, mall)
            if not current or current[1] != updated:
                return {"state": "stale"}
            alias = current[0]
            record = temu_sessions._read_accounts(db, account=alias, targets={mall}).get(alias)
            if not record or not record.get("owner"):
                return {"state": "unbound"}
            cookie = record["pool"][mall]
    except (ValueError, OSError, KeyError, TypeError):
        return {"state": "local_error"}

    try:
        progress = Progress(report)
        progress.begin("identity")
        owner, stores = seller.identity(cookie, timeout=12, attempts=1, gzip_reader=progress.download)
        if owner != record["owner"] or mall not in stores:
            return {"state": "changed"}
        try:
            result = read(cookie, mall, progress)
        except ListingChanged:
            # 只在总数变化时丢弃旧分页，重新从第一页核对一次。拒绝访问和限流不重试。
            with temu_sessions._business_db() as db:
                if binding(db, mall) != current:
                    return {"state": "stale"}
            progress.begin("restart")
            result = read(cookie, mall, progress)
    except seller.NeedsLogin:
        return {"state": "expired"}
    except seller.VerificationError as exc:
        return {"state": exc.state}
    except seller.LoginError:
        return {"state": "unavailable"}
    except (ValueError, TypeError, AttributeError, KeyError):
        return {"state": "incomplete"}

    # 翻页时授权可能已被替换。只有同一绑定版本的完整结果可供保存。
    try:
        with temu_sessions._business_db() as db:
            if binding(db, mall) != current:
                return {"state": "stale"}
    except (ValueError, OSError):
        return {"state": "local_error"}
    if key == "rows":
        progress.begin("saving", progress.page, len(result), len(result))
    return {"state": "ok", key: result}


def run(args, report=None):
    return run_reader(args, read_listing, report)


def report_progress(event):
    print(json.dumps(event, separators=(",", ":")), file=sys.stderr, flush=True)


def stop_on_disconnect(committing):
    # Node 关闭管道或发送取消信号时，直接结束实际执行请求的解释器。
    # 使用原始描述符，避免后台线程在解释器退出时仍占用 stdin 的缓冲锁。
    try:
        os.read(0, 1)
    except OSError:
        pass
    if not committing.is_set():
        os._exit(130)


def launch(args, runner):
    committing = Event()
    if args and args[-1] == "--watch-input":
        args = args[:-1]
        Thread(target=stop_on_disconnect, args=(committing,), daemon=True).start()
    try:
        payload = json.dumps(runner(args, report_progress), ensure_ascii=False, separators=(",", ":"))
    except Exception:
        # 不把会话、平台报文或内部错误转发到中台。
        payload = '{"state":"unavailable"}'
    # 完整序列化后再一次输出，取消信号不会截断正在提交的结果。
    committing.set()
    print(payload, flush=True)


def main(args):
    launch(args, run)


if __name__ == "__main__":
    main(sys.argv[1:])
