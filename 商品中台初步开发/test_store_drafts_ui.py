"""临时中台的店铺草稿箱测试，模拟平台清单、逐店读取和只读详情。"""
import itertools
import json
import re
import tempfile
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from test_group_cache import BASE, hub


def test_store_drafts_ui():
    now = int(time.time() * 1000)

    def product(n, title, category, cid, parent):
        return dict(id=str(8900000000000000000 + n), name=title, category=category,
                    path=parent + " > " + category, cid=cid, sourceType=1,
                    updatedAt=now - n * 600_000)

    def shop(n, name, products):
        return dict(id=str(620000000000000 + n), name=name, updated=f"demo-{n}",
                    health="valid", blocked=False, state="ok", attemptedAt=now, readAt=now,
                    products=products)

    titles = ("三角窗玻璃清洁膏", "汽车前挡油膜清洁膏", "挡风玻璃去污膏", "后视镜水渍清洁膏",
              "汽车玻璃抛光膏", "车窗玻璃油膜去除膏", "车灯研磨抛光膏")
    car = shop(1, "云杉车品", [
        product(i, f"{title} · {size}", "抛光研磨材料", "20308", "汽车用品 > 汽车保养 > 外部护理用品")
        for i, (size, title) in enumerate(itertools.product(("40 g", "80 g", "120 g"), titles), 3)
    ])
    home = shop(2, "青禾家居", [
        product(1, "厨房重油污清洁喷雾", "清洁剂", "12917", "健康和家居用品 > 家庭清洁"),
        product(2, "加厚吸水抹布四件套", "清洁布", "17201", "家居、厨房用品 > 厨房用品")
    ])
    expired = dict(shop(3, "晴野户外", []), blocked=True, health="expired", state="expired", readAt=None)
    fresh = product(0, "柑橘香多用途清洁剂", "清洁剂", "12917", "健康和家居用品 > 家庭清洁")
    detail = dict(fresh, attributes=[{"name": "香味", "value": "柑橘香型"}],
                  skus=[dict(code="HC-QJ-01", spec="500 mL", price=1590, currency="CNY")],
                  images=[], detailImages=[], packageImages=[])
    target = dict(storeId=home["id"], updated=home["updated"])
    calls = []

    def respond(route):
        body = route.request.post_data_json
        calls.append(body)
        if body == {}:
            return route.fulfill(json={"stores": [car, home, expired]})
        if body == {"targets": [target]}:
            assert route.request.headers["accept"] == "application/x-ndjson"
            updated = dict(home, products=[fresh], readAt=now + 1000, attemptedAt=now + 1000)
            events = [{"store": updated}, {"complete": True, "limited": False}]
            return route.fulfill(content_type="application/x-ndjson",
                                 body="".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events))
        if body == dict(target, draftId=fresh["id"]):
            return route.fulfill(json={"state": "ok", "detail": detail})
        return route.fulfill(status=400, json={"error": "意外的测试请求"})

    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        db = Path(tmp) / "test.sqlite"
        Path(str(db) + ".images.txt").write_text(tmp, encoding="utf-8")
        with pw.chromium.launch(channel="chrome", headless=True) as browser, hub(browser, db) as (page, _):
            origin = page.evaluate("location.origin")
            # 模拟平台数据前，先验证管理员在空白中台上读取本地记录及授权校验。
            listing = page.request.post("/store-drafts", headers={"Origin": origin}, data={})
            assert listing.ok and listing.json() == {"stores": []}
            unknown = page.request.post("/store-drafts", headers={"Origin": origin}, data=target)
            assert unknown.status == 400
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
            page.route("**/store-drafts", respond)
            page.set_viewport_size({"width": 1440, "height": 900})
            page.locator('nav [data-id="1"]').click()
            local = page.get_by_role("button", name="本地草稿", exact=True)
            platform = page.get_by_role("button", name="Temu 平台草稿", exact=True)
            expect(local).to_have_attribute("aria-pressed", "true")
            expect(page.locator("#body")).to_contain_text("暂无本地草稿")
            assert not calls

            platform.click()
            stores, query = page.locator("#draftStore"), page.locator("#draftQuery")
            view = page.get_by_role("button", name="查看详情", exact=True)
            read = page.get_by_role("button", name=re.compile("获取草稿"))
            expect(view).to_have_count(20)
            expect(page.locator(".draftSummary")).to_contain_text("23 件草稿")
            expect(stores).to_have_value("")
            assert calls == [{}]
            assert page.url == origin + "/#store-drafts"
            shots = BASE / "preview"
            shots.mkdir(exist_ok=True)
            for width in (1440, 1024, 390, 320):
                page.set_viewport_size({"width": width, "height": 900})
                page.wait_for_load_state("networkidle")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), width
                assert page.locator(".remoteDrafts").evaluate("el => el.scrollWidth <= el.clientWidth + 1"), width
                expect(stores).to_be_visible()
                expect(query).to_be_visible()
                if width in (1440, 390):
                    page.screenshot(path=shots / f"store-drafts-{width}.png", animations="disabled")
            page.set_viewport_size({"width": 1440, "height": 900})
            page.get_by_role("button", name="下一页", exact=True).click()
            expect(view).to_have_count(3)
            stores.select_option(home["id"])
            expect(view).to_have_count(2)
            expect(page.locator("#body")).to_contain_text(home["products"][0]["name"])
            stores.select_option("")
            for term, count in [("吸水抹布", 1), (home["products"][0]["id"], 1),
                                ("清洁布", 1), (home["name"], 2), ("不存在的商品", 0), ("", 20)]:
                query.fill(term)
                expect(view).to_have_count(count)

            # 筛选、搜索和翻页只用缓存。授权失效的店铺不可发起读取。
            stores.select_option(expired["id"])
            expect(read).to_be_disabled()
            stores.select_option(home["id"])
            expect(read).to_be_enabled()
            assert calls == [{}]
            read.click()
            expect(page.locator("#body")).to_contain_text(fresh["name"])
            expect(view).to_have_count(1)
            expect(read).to_be_enabled()
            expect(page.locator(".draftFeedback")).to_contain_text("获取完成")
            assert calls == [{}, {"targets": [target]}]
            view.click()
            dialog = page.get_by_role("dialog")
            for text in (fresh["name"], "柑橘香型", "HC-QJ-01", "500 mL", "15.90"):
                expect(dialog).to_contain_text(text)
            expect(dialog.get_by_role("button", name=re.compile("保存|提交|删除"))).to_have_count(0)
            page.keyboard.press("Escape")
            expect(dialog).to_be_hidden()
            stores.select_option(car["id"])
            expect(view).to_have_count(20)
            local.click()
            expect(page.locator("#body")).to_contain_text("暂无本地草稿")
            expect(query).to_have_count(0)
            assert "#store-drafts" not in page.url
            assert calls == [{}, {"targets": [target]}, dict(target, draftId=fresh["id"])]


if __name__ == "__main__":
    test_store_drafts_ui()
    print("平台草稿箱筛选、分页、单店读取、详情及移动布局测试通过")
