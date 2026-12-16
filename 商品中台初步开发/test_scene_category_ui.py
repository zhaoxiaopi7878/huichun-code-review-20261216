"""仅用临时图库和中台验证「新建商品」中的主营品类匹配。"""
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from test_group_cache import BASE, PNG, hub, make_group, read_groups


# 「汽车空调出风口」优先于「空调」，而 CJ0000233（羽绒服）优先于名称。
SHORT = "YP-QJSJ-01_空调_01"
LONG = "YP-QJSJ-01_汽车空调出风口_02_JADI"
NUMBERED = "YP-QJSJ-01_CJ0000233_汽车空调出风口_03"
NAIL = "YP-UVGTJ-10G_水晶饰品粘贴_01"
UNKNOWN = "YP-TEST-01_云海月影_01"
AMBIGUOUS = "YP-TEST-02_玻璃_02"
EXPECTED = {
    SHORT: "家居清洁",
    LONG: "汽车养护",
    NUMBERED: "家居清洁",
    NAIL: "美甲",
    UNKNOWN: "未匹配",
    AMBIGUOUS: "待核对",
}


def find_row(page, name):
    return page.locator("#scanList tbody tr").filter(has=page.get_by_text(name, exact=True))


def verify_categories(page, *, has_original):
    expect(page.locator("#scanInfo")).to_contain_text("主营品类已匹配 4 组")
    expect(page.locator("#scanInfo")).to_contain_text("原品已匹配 3 组" if has_original else "原品库待接入")
    headers = page.locator("#scanList th")
    expect(headers.filter(has_text="主营品类")).to_have_count(1)
    expect(headers.filter(has_text="原品名")).to_have_count(int(has_original))
    expect(headers.filter(has_text="类目与属性")).to_have_count(1)
    expect(page.locator(".groupBusiness")).to_have_count(len(EXPECTED))
    for name, category in EXPECTED.items():
        expect(find_row(page, name).locator(".groupBusiness")).to_have_text(category)
    expect(find_row(page, LONG).locator(".groupBrand")).to_have_text("JADI")
    assert "按场景名称匹配" in find_row(page, LONG).locator(".groupBusiness").get_attribute("title")
    assert "按场景编号匹配" in find_row(page, NUMBERED).locator(".groupBusiness").get_attribute("title")
    if has_original:
        expect(find_row(page, LONG).locator(".originalName")).to_have_text("多用途清洁剂")
        expect(find_row(page, LONG).locator(".groupMatch")).to_contain_text("已匹配")


def verify_layout(page, *, screenshots=False):
    page.wait_for_load_state("networkidle")
    for width in (1440, 1280, 1051, 1024, 931, 820, 390, 320):
        page.set_viewport_size({"width": width, "height": 900})
        for selector in ("html", ".imageQueue", "#scanList"):
            assert page.locator(selector).evaluate("e => e.scrollWidth <= e.clientWidth + 1"), (width, selector)
        assert page.locator(".groupBusiness").evaluate_all(
            """cells => cells.every(cell => {
                const rect = cell.getBoundingClientRect()
                return rect.width > 0 && rect.height > 0 && rect.left >= 0 && rect.right <= innerWidth + 1
                    && cell.scrollWidth <= cell.clientWidth + 1
            })"""
        ), width
        if screenshots and width in (1440, 390):
            page.screenshot(path=BASE / "preview" / f"scene-category-{width}.png",
                            full_page=True, animations="disabled")
    page.set_viewport_size({"width": 1440, "height": 900})


def test_scene_category_ui():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        db, library = Path(tmp) / "test.sqlite", Path(tmp) / "模拟图库"
        Path(str(db) + ".images.txt").write_text(str(library), encoding="utf-8")
        for name in EXPECTED:
            make_group(library, name)
            for n in (1, 2):
                (library / name / f"轮播图{n}.png").write_bytes(PNG)
        with pw.chromium.launch(channel="chrome", headless=True) as browser:
            with hub(browser, db) as (page, actions):
                origin = page.evaluate("location.origin")
                page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
                read_groups(page)
                verify_categories(page, has_original=False)
                verify_layout(page)

                # 只有部分原品能匹配 Temu 类目。主营品类应继续按图片组场景独立显示。
                with closing(sqlite3.connect(db)) as con, con:
                    con.execute("CREATE TABLE 原品库(原品码 TEXT PRIMARY KEY,类目ID INTEGER,类目属性 TEXT,原品名 TEXT)")
                    con.execute("INSERT INTO 原品库 VALUES(?,?,?,?)", ("YP-QJSJ-01", 12917, "", "多用途清洁剂"))
                read_groups(page)
                verify_categories(page, has_original=True)
                expect(page.locator("#toast")).to_be_hidden()
                verify_layout(page, screenshots=True)

                # 名称、原品和品牌均不含「美甲」，只有主营品类能命中此组。
                search = page.locator("#groupQuery")
                search.fill("美甲")
                expect(page.locator(".groupIdentity b")).to_have_text([NAIL])
                search.fill("家居清洁")
                expect(page.locator(".groupBusiness")).to_have_text(["家居清洁", "家居清洁"])
                search.fill("CJ0000936")
                expect(page.locator(".groupIdentity b")).to_have_text([NAIL])
                search.fill("")
                expect(page.locator(".groupBusiness")).to_have_count(len(EXPECTED))

                # 缺少场景映射时仍可保存，系统不应给商品自动分店。
                status = page.locator('select[aria-label="筛选图片组"]')
                status.select_option("unclassified")
                expect(page.locator(".groupBusiness")).to_have_count(2)
                expect(find_row(page, AMBIGUOUS)).to_be_visible()
                find_row(page, UNKNOWN).locator("[data-add]").click()
                expect(find_row(page, UNKNOWN).locator(".groupAction")).to_contain_text("已加入")
                status.select_option("")
                find_row(page, NAIL).locator("[data-add]").click()
                expect(find_row(page, NAIL).locator(".groupAction")).to_contain_text("已加入")
                assert actions.count("scan") == 2
                with closing(sqlite3.connect(db)) as con:
                    records = [json.loads(row[0]) for row in con.execute("SELECT data FROM products")]
                    assert len(records) == 2 and all(not row["stores"] for row in records)
                    assert {r["group"]: r["businessCategory"] for r in records} == {NAIL: "美甲", UNKNOWN: ""}

            # 重开中台后即使图库暂时离线，也能从上一次扫描清单看到原有匹配。
            library.rename(library.with_name("临时离线"))
            with hub(browser, db) as (page, actions):
                verify_categories(page, has_original=True)
                expect(find_row(page, UNKNOWN).locator(".groupAction")).to_contain_text("已加入")
                expect(find_row(page, NAIL).locator(".groupAction")).to_contain_text("已加入")
                assert "scan" not in actions


if __name__ == "__main__":
    test_scene_category_ui()
    print("主营品类匹配、原品列切换、桌面与移动布局、未匹配加入及重开缓存验证通过")
