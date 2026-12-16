"""用临时中台和模拟投递数据测试明细。不访问正式档案库和外部平台。"""
import json
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from test_group_cache import hub, PNG


def test_draft_ledger_ui():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        db = Path(tmp) / "test.sqlite"
        Path(str(db) + ".images.txt").write_text(tmp, encoding="utf-8")
        with pw.chromium.launch(channel="chrome", headless=True) as browser, hub(browser, db) as (page, _):
            check_ledger(page)


def check_ledger(page, screenshots=None):
    origin = page.evaluate("location.origin")
    page.add_init_script("""Object.defineProperty(navigator,'clipboard',{
      value:{ writeText:async text=>window.testClipboard=text }
    })""")
    calls, outside = [], []
    shops = []
    rows = []
    for i,(name,total) in enumerate([("云杉车品",22),("青禾家居",8),("晴野户外",6),("云杉车品",1),("春晓百货",0),("山海居家",0)]):
        shops.append(dict(storeId=str(98660000000000006+i),storeName=name,bound=i!=3,
                          total=total,pending=int(i==0),verified=total-int(i==0),
                          latest=f"2026-12-16 10:{59-i*7}:00" if total else None))
    for n in range(37):
        shop=shops[0 if n<22 else 1 if n<30 else 2 if n<36 else 3]
        old, pending = n == 1, n == 2
        rows.append(dict(id=str(9007199254740993 + n), code=f"HC-SKU-{n:05}",
                         listingCode=None if pending else f"清洁膏_20261216103000_{n:06}",
                         title="汽车玻璃去油膜清洁膏 " + str(n + 1), group="玻璃清洁膏",
                         draftId=None if pending else str(88000000000000000 + n),
                         storeId=shop["storeId"], storeName=shop["storeName"],
                         time=f"2026-12-16 10:{59-n}:00", timeSource="历史档案时间" if old else "投递时间",
                         verified=not pending, verifiedTime=None if pending or old else "2026-12-16 11:00:00",
                         source="history" if old else "hub", origin="历史回执" if old else "中台批量",
                         operator=None if old else "明远", revision=None if old else 5,
                         hasQuery=not (old or pending), imageCount=0 if old else 2))

    def respond(route):
        url = route.request.url
        if not url.startswith(origin + "/"):
            outside.append(url)
            return route.abort()
        path = urlsplit(url).path
        if path == "/listed":
            return route.fulfill(json={"rows": [], "more": False})
        if path == "/draft-ledger-image":
            assert re.fullmatch(r"/draft-ledger-image\?id=\d+&index=[01]", url[len(origin):])
            return route.fulfill(content_type="image/png", body=PNG)
        if path != "/draft-ledger":
            return route.continue_()
        body = route.request.post_data_json
        calls.append(body)
        if body == {"view":"stores"}:
            return route.fulfill(json=dict(stores=shops,bindingsAvailable=True))
        if "id" not in body:
            assert set(body) in ({"storeId","term", "source", "page"},{"storeId","term", "source", "page","status"})
            if body["term"] == "模拟读取异常":
                return route.fulfill(status=400, json={"error": "无法访问档案库"})
            found = [d for d in rows if d["storeId"]==body["storeId"]
                     and (not body["source"] or d["source"] == body["source"])
                     and body["term"] in str(d.values()) and (body.get("status")!="pending" or not d["verified"])]
            start = (body["page"] - 1) * 20
            return route.fulfill(json=dict(rows=found[start:start+20], total=len(found), page=body["page"], pageSize=20))
        d = next(r for r in rows if r["id"] == body["id"])
        if d["source"] == "history":
            return route.fulfill(json=dict(d, fields={"库存": None}, images=[], notes=["早期回执未保存回读结果"],
                                           events=[], verification=None, product=None))
        images = [dict(name=f"清洁膏{i}.png", role=role,
                       url=f"/draft-ledger-image?id={d['id']}&index={i}") for i, role in enumerate(("主图", "详情图"))]
        images.append(dict(name="站外链接", role="详情图", url="https://img.kwcdn.com/invalid.png"))
        details = dict(d, fields={"库存": 0, "商品描述": "清洁膏 <img src=x>", "包装长": 123, "类目属性": {"用途": "清洁"}},
                       images=images, product={"标题": d["title"]}, notes=["仅供核对"],
                       events=[dict(kind="新建草稿", time=d["time"], httpStatus=200,
                                    request={"商品标识": d["code"], "headers": {"Cookie": "不应出现"}},
                                    response={"id": d["draftId"], "message": "</pre><b>转义测试</b>"})],
                       verification={"核验结果": "通过"} if d["verified"] else None)
        return route.fulfill(json=details)

    page.route("**/*", respond)
    page.set_viewport_size({"width": 1440, "height": 900})
    page.get_by_role("button", name="已上架商品", exact=True).click()
    summary = page.get_by_role("button", name="商品汇总", exact=True)
    ledger = page.get_by_role("button", name="草稿上架明细", exact=True)
    expect(summary).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#listedQuery")).to_be_visible()
    ledger.click()
    expect(ledger).to_have_attribute("aria-pressed", "true")
    assert page.url == origin + "/#draft-ledger"
    view = page.get_by_role("button", name="查看详情", exact=True)
    directory=page.locator(".ledgerDirectory")
    shop_rows=page.locator("tr[data-shop]")
    expect(shop_rows).to_have_count(6)
    expect(view).to_have_count(0)
    expect(directory).not_to_contain_text(rows[0]["title"])
    assert calls == [dict(view="stores")]
    page.reload(wait_until="networkidle")
    expect(ledger).to_have_attribute("aria-pressed", "true")
    expect(shop_rows).to_have_count(6)

    def layout(name, target):
        for width in (1440, 1101,1051, 890,801, 390, 320):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (name, width)
            assert target.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), (name, width)
            if screenshots and width in (390, 1440):
                page.screenshot(path=screenshots / f"{name}-{width}.png", animations="disabled")
        page.set_viewport_size({"width": 1440, "height": 900})

    layout("stores", directory)
    search=page.locator("#ledgerShopQuery")
    search.fill("无匹配")
    expect(directory).to_contain_text("未找到匹配的店铺")
    search.fill(shops[-1]["storeId"])
    expect(shop_rows).to_have_count(1)
    shop_rows.locator("button").click()
    expect(page.locator(".draftLedger")).to_contain_text("该店铺暂无上架记录")
    back=page.get_by_role('button',name="返回全部店铺")
    back.click()
    expect(search).to_have_value(shops[-1]["storeId"])
    search.fill("云杉")
    expect(shop_rows).to_have_count(2)
    shop_rows.last.locator("b").first.click()
    expect(view).to_have_count(1)
    expect(page.locator(".ledgerRows")).to_contain_text(rows[-1]["draftId"])
    page.go_back()
    expect(shop_rows).to_have_count(2)
    search.fill("")
    shop_rows.first.click()
    expect(view).to_have_count(20)
    assert calls[-1] == dict(storeId=shops[0]["storeId"],term="",source="",page=1)
    assert page.url==origin+"/#draft-ledger/"+shops[0]["storeId"]
    page.reload(wait_until="networkidle")
    expect(view).to_have_count(20)
    expect(page.locator(".ledgerRows")).to_contain_text("待核对")
    expect(page.locator(".ledgerRows")).to_contain_text("历史档案时间")
    expect(page.locator(".ledgerRows")).to_contain_text("明远")
    expect(page.locator(".ledgerShopHeader")).to_contain_text(shops[0]["storeId"])
    layout("list", page.locator(".draftLedger"))
    page.get_by_role("button", name="下一页").click()
    expect(view).to_have_count(2)
    expect(page.locator(".ledgerRows")).not_to_contain_text(rows[22]["draftId"])
    source, query = page.locator("#ledgerSource"), page.locator("#ledgerQuery")
    source.select_option("history")
    expect(view).to_have_count(1)
    assert calls[-1] == dict(storeId=shops[0]["storeId"],term="", source="history", page=1)
    view.click()
    detail = page.locator(".ledgerDetail")
    for item in ("历史补录", "早期回执未保存回读结果", "核验依据未记录", "操作人", "没有可预览的归档原图"):
        expect(detail).to_contain_text(item)
    page.keyboard.press("Escape")
    source.select_option("hub")
    expect(view).to_have_count(20)
    page.locator("#ledgerStatus").select_option("pending")
    expect(view).to_have_count(1)
    expect(page.locator(".ledgerRows")).to_contain_text("待核对")
    page.locator("#ledgerStatus").select_option("")
    expect(view).to_have_count(20)
    query.fill(rows[2]["code"])
    expect(view).to_have_count(1)
    view.click()
    expect(detail).to_contain_text("避免重复投递")
    page.keyboard.press("Escape")
    query.fill("模拟读取异常")
    expect(page.locator("#body")).to_contain_text("无法访问档案库")
    query.fill(rows[-1]["draftId"])
    expect(page.locator("#body")).to_contain_text("未找到匹配的草稿")
    query.fill(rows[0]["draftId"])
    expect(view).to_have_count(1)
    view.click()
    expect(detail).to_contain_text(rows[0]["listingCode"])
    assert calls[-1] == {"id": rows[0]["id"]}
    expect(detail).to_contain_text("清洁膏 <img src=x>")
    expect(detail).to_contain_text("未随草稿提交")
    expect(detail).not_to_contain_text("不应出现")
    expect(detail.locator("img")).to_have_count(2)
    expect(detail.get_by_role("button", name=re.compile("保存|提交|删除"))).to_have_count(0)
    layout("detail", page.locator(".ledgerDialog .dialogBody"))
    detail.locator("[data-photo]").first.click()
    photo = page.get_by_role("dialog", name="归档原图预览")
    expect(photo).to_contain_text("清洁膏0.png")
    page.keyboard.press("ArrowRight")
    expect(photo).to_contain_text("清洁膏1.png")
    expect(photo.locator("img")).to_have_js_property("naturalWidth", 8)
    page.keyboard.press("Escape")
    expect(photo).to_be_hidden()
    expect(detail).to_be_visible()
    detail.get_by_text("提交内容", exact=True).click()
    detail.get_by_role("button", name="复制 JSON").click()
    expect(detail.get_by_text("已复制", exact=True)).to_be_visible()
    copied = json.loads(page.evaluate("window.testClipboard"))
    assert copied["商品标识"] == rows[0]["code"] and "不应出现" not in str(copied)
    detail.get_by_text("平台回执", exact=True).click()
    expect(detail).to_contain_text("</pre><b>转义测试</b>")
    page.keyboard.press("Escape")
    summary.click()
    expect(page.locator("#listedQuery")).to_be_visible()
    assert "#" not in page.url
    page.goto("/#draft-ledger")
    expect(ledger).to_have_attribute("aria-pressed", "true")
    expect(shop_rows).to_have_count(6)
    expect(view).to_have_count(0)
    assert calls[-1]=={"view":"stores"}
    page.set_viewport_size({"width":390,"height":850})
    shop_rows.nth(1).locator("button").click()
    expect(view).to_have_count(8)
    expect(page.locator(".ledgerRows")).to_contain_text(rows[22]["draftId"])
    back.click()
    expect(shop_rows).to_have_count(6)
    assert not outside, outside


if __name__ == "__main__":
    test_draft_ledger_ui()
    print("草稿上架明细的搜索、筛选、分页、缺失提示、原图预览和报文复制测试通过")
