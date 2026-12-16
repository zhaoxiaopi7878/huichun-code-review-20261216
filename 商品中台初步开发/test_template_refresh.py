"""离线验证商品详情中的平台模板更新，所有平台请求都由测试响应代替。"""
import json
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from test_group_cache import hub


def test_template_refresh(shots=None):
    fixture = json.loads(Path(__file__).with_name("platform-templates.json").read_text(encoding="utf8"))["20308"]
    platform = dict(fixture, source="temu", updated=10)
    path = ["汽车用品", "汽车保养", "外部护理用品", "抛光研磨材料"]
    parents = ["0", "10", "20", "30"]
    calls, pending = [], []
    mode = "ok"

    def respond(route):
        data = route.request.post_data_json
        if data["action"] == "children":
            cid = data["cid"]
            calls.append(cid)
            level = parents.index(cid)
            if mode == "failed" and level == 2:
                return route.fulfill(status=400, json={"error": "店铺登录已失效。"})
            node = dict(name=path[level], id=(parents + ["20308"])[level+1],
                        path=path[:level+1], leaf=level == 3)
            items = [node]
            if level == 3:
                items.append(dict(name="新增测试类目", id="99991", path=path[:3]+["新增测试类目"], leaf=True))
            if mode == "missing" and level == 3:
                items.pop(0)
            return route.fulfill(json={"nodes": items})
        if data["action"] == "template" and data.get("refresh"):
            assert data["cid"] == "20308"
            if mode == "hold":
                pending.append(route)
                return
            if mode == "failed":
                return route.fulfill(status=400, json={"error": "平台暂时不可用。"})
            if mode == "fallback":
                return route.fulfill(json=dict(fixture, fallback="正在使用本地快照。"))
            if mode == "removed":
                return route.fulfill(json=dict(platform, updated=11,
                                          props=[p for p in platform["props"] if p["key"] != "433432"]))
            return route.fulfill(json=platform)
        route.continue_()

    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        db = Path(tmp) / "test.sqlite"
        Path(str(db)+".images.txt").write_text(tmp, encoding="utf8")
        with pw.chromium.launch(channel="chrome", headless=True) as browser, hub(browser, db) as (page, _):
            page.route("**/catalog", respond)
            page.locator("[data-act=manual]").click()
            cats = page.locator("#categories").get_by_role("button", name="更新平台模板")
            props = page.locator(".properties").get_by_role("button", name="更新平台模板")
            cat_msg, prop_msg = page.locator("#catMessage"), page.locator("#propMessage")
            page.locator("[data-op=local]").click()
            cats.click()
            expect(cat_msg).to_contain_text("更新成功")
            assert calls == ["0"]
            page.fill("#query", "20308")
            page.locator(".hit").first.click()
            field = page.locator('.attribute[data-key="433432"] .choice')
            field.click()
            page.locator(".propertyMenu").get_by_role("button", name="通用", exact=True).click()
            page.fill('[name="商品标题"]', "未保存的标题")

            calls.clear()
            mode = "failed"
            cats.click()
            expect(cat_msg).to_contain_text("更新失败")
            expect(cat_msg).to_contain_text("登录已失效")
            expect(page.locator("[data-op=local]")).to_have_class("current")
            assert calls == parents[:3]
            calls.clear()
            mode = "ok"
            cats.click()
            expect(cat_msg).to_contain_text("更新成功")
            assert calls == parents
            expect(page.locator("#picker .picked")).to_have_text(path)
            expect(page.locator("#picker")).to_contain_text("新增测试类目")
            expect(page.locator("#crumbs")).to_contain_text("20308")
            expect(field).to_have_text("通用")
            mode = "missing"
            cats.click()
            expect(cat_msg).to_contain_text("路径已变更")
            expect(page.locator("#picker .picked")).to_have_text(path)
            mode = "ok"
            cats.click()
            expect(cat_msg).to_contain_text("更新成功")

            mode = "hold"
            props.click()
            expect(prop_msg).to_contain_text("正在更新")
            for button in (cats, props, page.locator("[data-op=save]")):
                expect(button).to_be_disabled()
            pending.pop().fulfill(json=platform)
            expect(prop_msg).to_contain_text("更新成功")
            expect(cat_msg).to_contain_text("更新成功")
            page.set_viewport_size({"width": 390, "height": 660})
            for mode, reason in (("failed", "平台暂时不可用"), ("fallback", "本地快照")):
                props.evaluate("el=>el.scrollIntoView({block:'end'})")
                props.click()
                expect(prop_msg).to_contain_text("更新失败")
                expect(prop_msg).to_contain_text(reason)
                expect(prop_msg).to_be_in_viewport(ratio=0.98)
                expect(field).to_have_text("通用")
            mode = "removed"
            page.once("dialog", lambda dialog: dialog.dismiss())
            props.click()
            expect(prop_msg).to_contain_text("已取消")
            mode = "ok"
            props.click()
            expect(prop_msg).to_contain_text("已是最新版本")
            expect(prop_msg).to_be_in_viewport(ratio=0.98)
            expect(field).to_have_text("通用")
            expect(page.locator('[name="商品标题"]')).to_have_value("未保存的标题")
            expect(page.locator("[data-op=save]")).to_be_enabled()
            for width in (1440, 1024, 480, 390, 320):
                page.set_viewport_size({"width": width, "height": 900})
                scroll = page.locator(".detailScroll")
                scroll.evaluate("el=>el.scrollTop=0")
                assert scroll.evaluate("el=>el.scrollWidth<=el.clientWidth+1"), width
                if shots and width in (1440, 390):
                    page.screenshot(path=Path(shots)/f"refresh-{width}.png", animations="disabled")


if __name__ == "__main__":
    test_template_refresh()
    print("类目和属性模板更新测试通过")
