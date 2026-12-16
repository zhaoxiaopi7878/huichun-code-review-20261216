"""在临时中台验证手动商品和图片组的规格增删、重开和隔离。"""
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from test_group_cache import hub, make_group, read_groups


def spec_fields(pairs):
    return {f"规格{i}{key}": value for i, pair in enumerate(pairs, 1)
            for key, value in zip(("名称", "值"), pair)}


def check_stored(db, title, pairs):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        rows = conn.execute("SELECT data FROM products WHERE json_extract(data,'$.title')=?", (title,)).fetchall()
    assert len(rows) == 1, title
    fields = json.loads(rows[0][0])["fields"]
    actual = {key: value for key, value in fields.items() if key.startswith("规格") and value}
    assert actual == spec_fields(pairs), actual
    return fields


def test_product_specs():
    manual, photo = "折叠收纳箱", "棉麻桌布"
    pairs = [("颜色", "雾蓝色"), ("尺寸", "45 × 32 × 28 cm"), ("材质", "牛津布"), ("容量", "40 L")]
    other = [("花型", "细条纹"), ("尺寸", "90 × 120 cm"), ("形状", "长方形")]
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        db, folder = Path(tmp) / "test.sqlite", Path(tmp) / "图库"
        make_group(folder, "SP02_" + photo)
        Path(str(db) + ".images.txt").write_text(str(folder), encoding="utf-8")
        with pw.chromium.launch(channel="chrome", headless=True) as browser, hub(browser, db) as (page, actions):
            dialog = page.locator(".productDialog")
            section = dialog.locator(".goodsColumn section").filter(
                has=page.get_by_role("heading", name="价格与规格", exact=True))
            add = section.locator("[data-op=addSpec]")
            save = dialog.locator("[data-op=save]")
            specs = section.locator('[data-detail][name^="规格"]')

            def field(name):
                return dialog.locator(f'[data-detail][name="{name}"]')

            def check_editor(values):
                expect(save).to_be_enabled()
                expect(add).to_have_text("新增规格")
                expect(specs).to_have_count(len(values) * 2)
                for key, value in spec_fields(values).items():
                    expect(field(key)).to_have_value(value)

            def fill_specs(values):
                check_editor([("", ""), ("", "")])
                for i, (name, value) in enumerate(values, 1):
                    if i > 2:
                        add.click()
                        check_editor(values[:i - 1] + [("", "")])
                    field(f"规格{i}名称").fill(name)
                    field(f"规格{i}值").fill(value)
                check_editor(values)

            def commit(title, values):
                with page.expect_response(lambda r: r.url.endswith("/state")):
                    save.click()
                expect(dialog).to_have_count(0)
                page.wait_for_load_state("networkidle")
                return check_stored(db, title, values)

            page.set_viewport_size({"width": 1440, "height": 1000})
            page.locator("[data-act=manual]").click()
            field("商品标题").fill(manual)
            for name, value in [("SKU价格(元)", "39.90"), ("供应商价格(元)", "26.50"),
                                ("建议售价(USD)", "12.90"), ("币种", "CNY")]:
                field(name).fill(value)
            fill_specs(pairs)
            assert commit(manual, pairs)["SKU价格(元)"] == "39.90"

            # 第二个商品从图片组详情进入，新增规格不得沿用上一件的输入或行数。
            read_groups(page)
            page.locator("#scanList [data-details]").click()
            expect(save).to_have_text("保存并加入预上架")
            fill_specs(other)
            commit(photo, other)
            expect(page.locator("[data-existing]")).to_be_visible()
            assert actions.count("scan") == 1

            page.locator('nav [data-id="0"]').click()
            reopen = page.get_by_role("button", name=manual, exact=True)
            reopen.click()
            check_editor(pairs)
            shots = Path(__file__).resolve().parent / "preview"
            shots.mkdir(exist_ok=True)
            section.evaluate("el=>el.scrollIntoView({block:'center'})")
            section.screenshot(path=shots / "editor-specs.png", animations="disabled")
            for width in (390, 320):
                page.set_viewport_size({"width": width, "height": 900})
                section.scroll_into_view_if_needed()
                assert section.evaluate("el=>el.scrollWidth<=el.clientWidth+1"), width
                assert dialog.locator(".detailScroll").evaluate("el=>el.scrollWidth<=el.clientWidth+1"), width

            # 删掉中间一项后，原第四项前移，旧字段也必须从持久化数据中消失。
            page.set_viewport_size({"width": 1440, "height": 1000})
            page.once("dialog", lambda confirm: confirm.accept())
            section.locator('[data-op=removeSpec][data-index="3"]').click()
            remaining = pairs[:2] + pairs[3:]
            check_editor(remaining)
            fields = commit(manual, remaining)
            assert not fields.get("规格4名称") and not fields.get("规格4值")
            assert fields["SKU价格(元)"] == "39.90"
            reopen.click()
            check_editor(remaining)
            dialog.get_by_role("button", name="取消", exact=True).click()
            expect(dialog).to_have_count(0)
            page.get_by_role("button", name=photo, exact=True).click()
            check_editor(other)
            add.click()
            field("规格4值").fill("不保存")
            page.once("dialog", lambda confirm: confirm.accept())
            dialog.get_by_role("button", name="取消", exact=True).click()
            expect(dialog).to_have_count(0)
            check_stored(db, photo, other)

            # 已上架记录复用详情弹窗，但不应允许新增、删除或修改规格。
            def listed(route):
                if route.request.post_data_json.get("id"):
                    route.fulfill(json={"title": photo, "code": "S1", "fields": spec_fields(other)})
                else:
                    event = dict(store="1", name="甲店", time="2026-12-15 10:00:00", kind="created")
                    route.fulfill(json={"rows": [dict(id="1", code="S1", title=photo, events=[event])]})
            page.route("**/listed", listed)
            page.locator('nav [data-id="7"]').click()
            page.locator(".listed [data-details]").click()
            expect(field("规格3值")).to_have_value("长方形")
            expect(field("规格3值")).not_to_be_editable()
            expect(add).to_have_count(0)
            expect(section.locator("[data-op=removeSpec]")).to_have_count(0)


if __name__ == "__main__":
    test_product_specs()
    print("商品规格增删、保存回显、单商品隔离与移动布局测试通过")
