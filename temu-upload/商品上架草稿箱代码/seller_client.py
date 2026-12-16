"""草稿和上架共用同一店铺数据库和已核验的请求客户端。"""
import re
import sys
from pathlib import Path

from playwright.async_api import Error as PlaywrightError

SESSION_DIR = Path(__file__).resolve().parents[2] / "代码" / "店铺现有商品采集"
if str(SESSION_DIR) not in sys.path:
    sys.path.insert(0, str(SESSION_DIR))
from temu_sessions import load_pool

SELLER_HOST = "https://agentseller.temu.com"
SAVE_PATH = "/visage-agent-seller/product/draft/save"
QUERY_PATH = "/visage-agent-seller/product/draft/query"


class DraftUnavailable(ValueError):
    """旧 ID 的业务错误，仍需结合当前店铺草稿列表判断。"""


def check_store_cookie(store, cookie):
    if not cookie:
        raise ValueError(f"店铺 {store} 缺少 Cookie")
    mall_ids = re.findall(r"(?:^|;\s*)mallid=([^;]*)", cookie)
    if mall_ids != [store]:
        raise ValueError(f"店铺 {store} 的 Cookie 必须包含唯一且匹配的 mallid")


async def verified_client(pw, stack, store, cookie):
    check_store_cookie(store, cookie)
    try:
        ctx = await pw.request.new_context(extra_http_headers={
            "Cookie": cookie, "mallid": store, "Origin": SELLER_HOST,
            "Referer": SELLER_HOST + "/goods/draft", "Accept": "application/json",
        })
    except PlaywrightError:
        raise ValueError(f"店铺 {store} 无法建立请求会话，请检查本机授权。") from None
    stack.push_async_callback(ctx.dispose)
    client = SellerClient(ctx, store)
    await client.verify_store()
    return client


class SellerClient:
    def __init__(self, request, store, receipt=None):
        self.request = request
        self.store = store
        self.receipt = receipt

    async def send(self, path, **kwargs):
        try:
            response = await self.request.post(SELLER_HOST + path, max_redirects=0, **kwargs)
        except PlaywrightError:
            # Playwright 的原始请求日志可能含认证头。
            raise ValueError(f"{self.store} 请求 {path.split('?')[0]} 未收到有效响应") from None
        try:
            if self.receipt is not None and path in (
                "/visage-agent-seller/product/draft/add",
                SAVE_PATH, QUERY_PATH,
            ):
                # 同一接口保存两次，单独保留第一步回执，便于核对和续传。
                state = self.receipt.data["stores"].setdefault(self.store, {})
                records = state.setdefault("responses", {})
                records[path] = {
                    "request": kwargs["data"], "httpStatus": response.status, "body": await response.text(),
                }
                if path == SAVE_PATH and not kwargs["data"].get("goodsLayerDecorationReqs"):
                    records[SAVE_PATH + "#product"] = records[path]
                self.receipt.save()
            if not response.ok:
                if response.status in (401, 403):
                    raise ValueError(f"{self.store} {path.split('?')[0]} HTTP {response.status}，请核对该店的登录状态和权限")
                raise ValueError(f"{self.store} {path.split('?')[0]} HTTP {response.status}")
            try:
                return await response.json()
            except (ValueError, PlaywrightError):
                raise ValueError(f"{self.store} {path.split('?')[0]} 返回的内容无法解析为 JSON") from None
        finally:
            await response.dispose()

    async def post(self, path, payload):
        return await self.send(path, data=payload)

    async def post_multipart(self, path, raw, name, mime, sign):
        return await self.send(path, multipart={
            "image": {"buffer": raw, "name": name, "mimeType": mime},
            "upload_sign": sign, "url_width_height": "true",
        })

    async def result(self, path, body):
        reply = await self.post(path, body)
        if (path == QUERY_PATH and reply.get("success") is False
                and str(reply.get("errorCode")) == "1000001" and reply.get("errorMsg") == "无权访问"):
            raise DraftUnavailable(f"草稿 {body['productDraftId']} 无权访问")
        if reply.get("success") is not True:
            raise ValueError(f"{path} {reply.get('errorCode')} {reply.get('errorMsg')}")
        return reply["result"]

    async def verify_store(self):
        account = await self.result("/api/seller/auth/userInfo", {})
        if self.store not in {str(m["mallId"]) for m in account["mallList"]}:
            raise ValueError(f"当前账号的店铺清单中没有 {self.store}")
        listing = await self.result("/visage-agent-seller/product/skc/pageQuery", {"page": 1, "pageSize": 1})
        if listing["pageItems"]:
            sample = await self.result("/visage-agent-seller/product/query", {
                "productId": listing["pageItems"][0]["productId"], "productEditTaskUid": "",
            })
            if str(sample.get("supplierId")) != self.store:
                raise ValueError(f"商品详情的 supplierId 与目标店铺 {self.store} 不一致")
        print(f"已确认目标店铺 {self.store}", flush=True)

    async def draft_list(self):
        records = []
        ids = set()
        total = None
        page = 1
        while True:
            result = await self.result("/visage-agent-seller/product/draft/pageQuery", {"page": page, "pageSize": 50})
            rows = result["pageItems"]
            if total is None:
                total = int(result["total"])
            records.extend(rows)
            ids.update(str(row["productDraftId"]) for row in rows)
            if (total != int(result["total"]) or len(ids) != len(records) or len(records) > total
                    or any(not str(row["productDraftId"]).isdigit() for row in rows)):
                raise ValueError("草稿列表分页异常或发生变动，请重新核对")
            if len(records) == total:
                return records
            if not rows:
                raise ValueError("草稿列表分页不完整")
            page += 1
