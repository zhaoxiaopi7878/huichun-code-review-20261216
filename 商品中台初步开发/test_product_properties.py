"""使用已保存的 Temu 模板验证选填、多选、联动及草稿回显。"""
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from test_group_cache import hub


def test_product_properties(shots=None):
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        db = Path(tmp) / "test.sqlite"
        Path(str(db) + ".images.txt").write_text(tmp, encoding="utf-8")
        with pw.chromium.launch(channel="chrome", headless=True) as browser, hub(browser, db) as (page, _):
            def prop(key):
                return page.locator(f'.attribute[data-key="{key}"] .choice')

            def choose(key, label):
                prop(key).click()
                page.locator(".propertyMenu").get_by_role("button", name=label, exact=True).click()

            def new(cid):
                page.locator("[data-act=manual]").click()
                page.fill("#query", cid)
                page.locator(".hit").first.click()
                expect(page.locator("#propStats")).to_be_visible()

            stats = page.locator("#propStats")
            fields = page.locator("#properties .attribute")
            optional = page.locator('#properties .attribute[data-required="false"]')

            def check_fields(required_count, optional_keys):
                expect(fields).to_have_count(required_count + len(optional_keys))
                flags = fields.evaluate_all("els => els.map(el => el.dataset.required)")
                assert flags == ["true"] * required_count + ["false"] * len(optional_keys)
                assert set(optional.evaluate_all("els => els.map(el => el.dataset.key)")) == optional_keys
                for control in optional.locator(".choice").all():
                    expect(control).to_be_visible()
                    expect(control).to_be_enabled()

            new("12917")
            check_fields(8, {"995122", "995126", "995127", "995129", "1700098"})
            expect(stats).to_contain_text("属性填写率（0/13）")
            expect(stats).to_contain_text("选填 0 / 5")
            page.fill('[data-detail][name="商品标题"]', "选填多选测试")
            choose("995126", "无香")
            choose("995127", "芳香疗法")
            choose("995123", "过氧化氢")
            page.locator(".propertyMenu").get_by_role("button", name="三苯基锡化合物", exact=True).click()
            page.keyboard.press("Escape")
            expect(prop("995123")).to_contain_text("过氧化氢、三苯基锡化合物")
            prop("995129").click()
            page.locator(".propertyMenu input").fill("示例品牌")
            page.keyboard.press("Enter")
            expect(page.locator('[data-detail][name="品牌"]')).to_have_value("示例品牌")
            expect(stats).to_contain_text("选填 3 / 5")
            expect(stats).to_contain_text("属性填写率（4/13）")
            page.get_by_role("radio", name="敏感品", exact=True).check()
            page.get_by_role("checkbox", name="液体", exact=True).check()
            page.get_by_role("checkbox", name="磁性", exact=True).check()
            page.fill('[name="液体容量(mL)"]', "80.5")
            for width in (1440, 1024, 640, 390, 320):
                page.set_viewport_size({"width": width, "height": 900})
                if width in (1440, 390, 320):
                    columns = fields.evaluate_all(
                        "els => new Set(els.map(el => Math.round(el.getBoundingClientRect().left))).size")
                    assert columns == (3 if width == 1440 else 1), (width, columns)
                page.locator(".detailScroll").evaluate("el => el.scrollTop = el.scrollHeight")
                assert page.locator(".detailScroll").evaluate("el => el.scrollWidth <= el.clientWidth+1"), width
                if shots and width in (1440, 390):
                    page.locator(".logistics").evaluate("el=>el.scrollIntoView({block:'center'})")
                    page.screenshot(path=Path(shots)/f"logistics-{width}.png", animations="disabled")
            page.set_viewport_size({"width": 1440, "height": 900})
            page.locator('[data-op="save"]').click()
            expect(page.locator(".productDialog")).to_have_count(0)
            page.click('nav [data-id="0"]')
            page.get_by_role("button", name="选填多选测试", exact=True).click()
            expect(prop("995126")).to_contain_text("无香")
            expect(prop("995127")).to_contain_text("芳香疗法")
            expect(prop("995129")).to_contain_text("示例品牌")
            expect(stats).to_contain_text("选填 3 / 5")
            expect(prop("995123")).to_contain_text("过氧化氢、三苯基锡化合物")
            with closing(sqlite3.connect(db)) as conn:
                product = json.loads(conn.execute("SELECT data FROM products").fetchone()[0])
            attrs = product["fields"]["类目属性"].splitlines()
            assert "香味=无香" in attrs and "商品属性=芳香疗法" in attrs
            assert sum(a.startswith("特殊成分=") for a in attrs) == 2
            assert len(product["draft"]["answers"]["995123"]) == 2
            # 清空选填项后，草稿的可读文本和结构化答案都应删除该值。
            prop("995127").hover()
            page.locator('.attribute[data-key="995127"] [data-op="clear"]').click()
            expect(stats).to_contain_text("选填 2 / 5")
            expect(stats).to_contain_text("属性填写率（3/13）")
            page.locator('[data-op="save"]').click()
            expect(page.locator(".productDialog")).to_have_count(0)
            with closing(sqlite3.connect(db)) as conn:
                cleared = json.loads(conn.execute("SELECT data FROM products").fetchone()[0])
            assert "995127" not in cleared["draft"]["answers"]
            assert "商品属性=芳香疗法" not in cleared["fields"]["类目属性"]
            page.get_by_role("button", name="选填多选测试", exact=True).click()
            expect(prop("995127")).to_have_text("请选择")
            expect(stats).to_contain_text("选填 2 / 5")
            page.get_by_role("button", name="取消", exact=True).click()
            page.click('nav [data-id="5"]')
            new("20308")
            check_fields(7, {"603900"})
            expect(stats).to_contain_text("属性填写率（0/8）")
            expect(stats).to_contain_text("选填 0 / 1")
            stats.get_by_role("button", name="选填 0 / 1").click()
            expect(prop("603900")).to_be_focused()
            help_button = page.get_by_role("button", name="新增商标资质")
            help_button.click()
            expect(page.locator(".brandInstructions")).to_contain_text("主账号")
            help_button.click()
            expect(page.locator(".brandInstructions")).to_be_hidden()
            expect(fields.locator(".propertyName")).to_contain_text(
                ["车型", "主体材质", "成分", "功效", "预期用途", "商品数量", "容量", "品牌名"])
            expect(fields.locator(".propertyName")).to_contain_text(
                ["Model", "Major Material", "Composition", "Effect", "Intended Usage",
                 "Number Of Products", "Capacity", "Brand"])
            prop("961929").click()
            page.locator(".propertyMenu input").fill("Tempered Glass")
            expect(page.locator(".propertyMenu .valueOption")).to_have_count(1)
            page.locator(".propertyMenu").get_by_role("button", name="钢化玻璃", exact=True).click()
            expect(prop("961929")).to_have_text("钢化玻璃")
            check_fields(7, {"603900"})
            expect(stats).to_contain_text("属性填写率（1/8）")
            page.get_by_role("button", name="清空主体材质").click()
            expect(page.locator(".propError:visible")).to_have_text("主体材质不能为空")
            choose("961929", "其它植物材料制")
            expect(page.locator(".propError:visible")).to_have_count(0)
            choose("1428919", "原木")
            expect(prop("1429475")).to_be_visible()
            expect(stats).to_contain_text("属性填写率（2/10）")
            prop("1429475").click()
            page.locator(".propertyMenu .valueOption").first.click()
            choose("1428919", "再生木")
            expect(prop("1429475")).to_have_count(0)
            expect(stats).to_contain_text("属性填写率（2/9）")
            choose("1428919", "原木")
            expect(prop("1429475")).to_have_text("请选择")
            page.locator('[data-op="save"]').click()
            expect(page.locator(".productDialog")).to_have_count(0)

            # 更新模板后同名属性和相同选项可能已换编号。
            cached = json.loads(Path(__file__).with_name('platform-templates.json').read_text(encoding='utf8'))["12917"]
            cached.update(source="temu", updated=1)
            scent = next(p for p in cached["props"] if p["name"] == "香味")
            scent["key"] = "9001"
            next(v for v in scent["values"] if v["label"] == "无香")["id"] = "999"
            cached["props"].append(dict(name="测试编号", key="9002", control=0, values=[], free=True, max=1, maxValue=1000))
            with closing(sqlite3.connect(db)) as conn:
                conn.execute("INSERT OR REPLACE INTO category_cache VALUES(?,?)", ("tpl:12917", json.dumps(cached)))
                conn.commit()
            page.click('nav [data-id="0"]')
            page.get_by_role("button", name="选填多选测试", exact=True).click()
            expect(prop("9001")).to_contain_text("无香")
            number = page.get_by_role("textbox", name="测试编号")
            expect(number).to_have_attribute("maxlength", "1000")
            number.fill("A-123")
            page.locator('[data-op="save"]').click()
            expect(page.locator(".productDialog")).to_have_count(0)
            page.get_by_role("button", name="选填多选测试", exact=True).click()
            expect(number).to_have_value("A-123")
            expect(prop("9001")).to_contain_text("无香")


if __name__ == "__main__":
    test_product_properties()
    print("商品属性回归测试通过")
