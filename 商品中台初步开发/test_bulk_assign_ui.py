"""在临时中台上用 1,024 件商品检验跨页多选、分配预览及保存结果。"""
import json
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from test_group_cache import BASE, hub


def seed(db, shops):
    titles = ("三角窗玻璃去污膏", "前挡玻璃油膜清洁膏", "汽车玻璃抛光膏", "后视镜玻璃清洁剂",
              "车窗玻璃水渍去除膏", "天窗玻璃清洁膏", "挡风玻璃去污喷雾")
    old = ([shops[0], shops[1]], [shops[2]], [shops[0], shops[2]], [], [])
    before = {}
    rows = []
    for i in range(1, 1025):
        before[i] = old[i % len(old)]
        title = titles[i % len(titles)] if i > 24 else "家用多功能清洁膏"
        path = "汽车用品 > 汽车保养 > 抛光研磨材料" if i > 24 else "家居用品 > 清洁剂"
        product = dict(title=f"{title} · {40 * (i % 4 + 1)} g", code=f"HC-QJ-{i:04d}",
                       stores=before[i], draft=dict(path=path, count=i % 4 + 6),
                       fields={}, photos=0, date=1797300000000 + i)
        rows.append((i, json.dumps(product, ensure_ascii=False)))
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executemany("INSERT INTO products(id,data,rev) VALUES(?,?,1)", rows)
    return before


def read_assignments(db):
    with closing(sqlite3.connect(db)) as conn:
        return {i: json.loads(raw)["stores"] for i, raw in conn.execute("SELECT id,data FROM products")}


def check_widths(page, stage):
    shots = BASE / "preview"
    shots.mkdir(exist_ok=True)
    selectors = ["html", ".listing", "#bulk"]
    if stage == "dialog":
        selectors.extend(["#dialog", "#dialog .dialogBody"])
    for width in (1440, 1024, 390, 320):
        page.set_viewport_size({"width": width, "height": 900})
        for selector in selectors:
            node = page.locator(selector)
            assert node.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), (stage, width, selector)
        if width in (1440, 390):
            page.screenshot(path=shots / f"assign-{stage}-{width}.png", animations="disabled")
    page.set_viewport_size({"width": 1440, "height": 900})


def test_bulk_assign_ui():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        db = Path(tmp) / "batch-test.sqlite"
        Path(str(db) + ".images.txt").write_text(tmp, encoding="utf-8")
        with pw.chromium.launch(channel="chrome", headless=True) as browser, hub(browser, db) as (page, _):
            origin = page.evaluate("location.origin")
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
            shops = page.request.post("/state", data={}, headers={"Origin": origin}).json()["shops"]
            assert len(shops) >= 3
            before = seed(db, shops)
            saves = []
            page.on("request", lambda r: saves.append(r) if r.url == origin + "/assign" else None)
            page.set_viewport_size({"width": 1440, "height": 900})
            page.reload(wait_until="networkidle")
            page.locator('nav [data-id="0"]').click()
            query, status = page.locator("#q"), page.locator("#filter")
            total, count = page.locator("#total"), page.locator("#bulk .selectionCount b")
            head = page.locator('[data-select="0"]')
            assign = page.locator("#bulk [data-act=assign]")
            matches = page.locator("#bulk [data-act=selectMatches]")
            dialog = page.locator("#dialog")
            search, submit = dialog.locator("#shopSearch"), dialog.locator("[type=submit]")

            def shop(name):
                return dialog.locator('[name=store][value=' + json.dumps(name, ensure_ascii=False) + ']')

            expect(total).to_have_text("1024")
            expect(assign).to_be_disabled()
            page.locator('[data-select="1024"]').check()
            page.locator("[data-act=next]").click()
            page.locator('[data-select="1008"]').click(modifiers=["Shift"])
            expect(count).to_have_text("17")
            assert head.evaluate("el => el.indeterminate")
            page.locator("#listSize").select_option("100")
            expect(page.locator("#list tbody :checked")).to_have_count(17)
            head.check()
            expect(count).to_have_text("100")
            matches.click()
            expect(count).to_have_text("1024")
            page.locator("#bulk [data-act=unselect]").click()
            expect(page.locator("#list tbody :checked")).to_have_count(0)
            expect(assign).to_be_disabled()

            # 先勾选一件家用商品，再跨页选中全部 1,000 件汽车商品并排除第一件。
            query.fill("HC-QJ-0001")
            page.locator('[data-select="1"]').check()
            status.select_option("0")
            expect(total).to_have_text("0")
            expect(count).to_have_text("1")
            status.select_option("")
            query.fill("玻璃")
            expect(total).to_have_text("1000")
            matches.click()
            expect(count).to_have_text("1001")
            page.locator('[data-select="1024"]').uncheck()
            expect(count).to_have_text("1000")
            expect(page.locator("#bulk")).to_contain_text("筛选外 1 件")
            check_widths(page, "list")
            assign.click()
            expect(submit).to_be_disabled()
            expect(dialog.locator("[data-review]")).to_have_count(6)
            dialog.locator("#pickNext").click()
            expect(dialog.locator("#pickRows")).to_contain_text("HC-QJ-1017")
            dialog.locator("#shopAll").check()
            expect(dialog.locator("[name=store]:checked")).to_have_count(len(shops))
            dialog.locator("#clearTargets").click()
            expect(submit).to_be_disabled()
            search.fill(shops[0])
            dialog.locator("#shopAll").check()
            expect(dialog.locator("[name=store]:checked")).to_have_count(1)
            page.keyboard.press("Escape")
            expect(dialog).to_be_hidden()
            expect(count).to_have_text("1000")
            assert not saves and read_assignments(db) == before

            # 店铺筛选变化不能丢掉已经勾选、暂时不可见的目标。
            assign.click()
            for name in shops[:2]:
                search.fill(name)
                shop(name).check()
            search.fill("")
            for name in shops[:2]:
                expect(shop(name)).to_be_checked()
            selected = {1, *range(25, 1024)}
            skips = sum(name in before[i] for i in selected for name in shops[:2])
            summary = dialog.locator("#assignSummary")
            expect(summary).to_contain_text(f"新增 {2 * len(selected) - skips} 条分配")
            expect(summary).to_contain_text(f"跳过 {skips} 条重复")
            check_widths(page, "dialog")
            with page.expect_response(lambda r: r.url == origin + "/assign") as result:
                submit.click()
            assert result.value.ok, result.value.text()
            expect(dialog).to_be_hidden()
            assert len(saves) == 1
            after = read_assignments(db)
            assert after.keys() == before.keys()
            for i, stores in after.items():
                expected = set(before[i]) | (set(shops[:2]) if i in selected else set())
                assert set(stores) == expected and len(stores) == len(expected), (i, expected, stores)

            # 沿用上次两店。排除商品 22，商品 1 已有这两店，剩下的单件也必须追加而非覆盖。
            query.fill("家用")
            for i in (1, 21, 22):
                page.locator(f'[data-select="{i}"]').check()
            assign.click()
            dialog.locator("#reuseTargets").click()
            for name in shops[:2]:
                expect(shop(name)).to_be_checked()
            review = dialog.locator("#productSearch")
            for i in (22, 21):
                review.fill(f"HC-QJ-{i:04d}")
                dialog.locator("#pickAll").uncheck()
            expect(submit).to_be_disabled()
            dialog.locator("[data-review]").check()
            expect(summary).to_contain_text("新增 2 条分配")
            submit.click()
            expect(dialog).to_be_hidden()
            expect(count).to_have_text("1")
            expect(page.locator('[data-select="22"]')).to_be_checked()
            remaining = read_assignments(db)
            assert set(remaining[21]) == set(shops[:3])
            assert all(after[i] == remaining[i] for i in after if i != 21)
            assert len(saves) == 2 and len(saves[-1].post_data_json["items"]) == 1

            # 重新加载后，从本地草稿箱按店铺反查实际保存的件数。
            page.reload(wait_until="networkidle")
            page.locator('nav [data-id="1"]').click()
            for name in shops[:3]:
                status.select_option(label=name)
                expect(total).to_have_text(str(sum(name in stores for stores in remaining.values())))

            # 另一位管理员在预览后修改了最后一件，整批都应回退，不能只保存前面的商品。
            page.locator('nav [data-id="0"]').click()
            for i in (1024, 1023):
                page.locator(f'[data-select="{i}"]').check()
            assign.click()
            shop(shops[2]).check()
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE products SET rev=rev+1 WHERE id=1023")
            with page.expect_response(lambda r: r.url == origin + "/assign") as stale:
                submit.click()
            assert stale.value.status == 400
            expect(dialog.locator("output")).to_contain_text("请刷新")
            expect(submit).to_be_enabled()
            page.keyboard.press("Escape")
            expect(dialog).to_be_hidden()
            expect(count).to_have_text("2")
            assert read_assignments(db) == remaining
            page.locator('[data-act="reload"]').click()
            expect(page.locator('#toast')).to_contain_text("列表已刷新")
            expect(count).to_have_text("2")
            expect(page.locator('#list tbody :checked')).to_have_count(2)


def stress_bulk_assign():
    """用独立空库演练全选 5 万件商品，检查提交次数、页面节点数和每件的最终分配。"""
    count = 50_000
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        db = Path(tmp) / "stress.sqlite"
        Path(str(db) + ".images.txt").write_text(tmp, encoding="utf-8")
        with pw.chromium.launch(channel="chrome", headless=True) as browser, hub(browser, db) as (page, _):
            page.set_default_timeout(60000)
            origin = page.evaluate("location.origin")
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(origin + "/") else r.abort())
            shops = page.request.post("/state", data={}, headers={"Origin": origin}).json()["shops"]
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.executemany("INSERT INTO products(data,rev) VALUES (?,1)",
                                 ((json.dumps(dict(title=f"模拟商品 {i}", code=f"BULK-{i}", stores=[],
                                                   fields={}, photos=0)),) for i in range(count)))
            page.reload(wait_until="networkidle")
            page.locator('nav [data-id="0"]').click()
            page.locator('#bulk [data-act="selectMatches"]').click()
            page.locator('#bulk [data-act="assign"]').click()
            page.locator('#shopAll').check()
            expect(page.locator("#list tbody tr")).to_have_count(15)
            expect(page.locator("#pickRows label")).to_have_count(6)
            expect(page.locator("#assignSummary b")).to_have_text(str(count * len(shops)))
            saves = []
            page.on("request", lambda r: saves.append(r) if r.url == origin + "/assign" else None)
            page.locator('#dialog [type="submit"]').click()
            expect(page.locator("#dialog")).to_be_hidden(timeout=60000)
            expect(page.locator("#bulk .selectionCount b")).to_have_text("0")
            assert len(saves) == 1
            with closing(sqlite3.connect(db)) as conn:
                rows = conn.execute("SELECT rev,json_extract(data,'$.stores') FROM products")
                assert sum(rev == 2 and json.loads(stores) == shops for rev, stores in rows) == count
            print(f"临时库通过 {count} 件商品 × {len(shops)} 家店铺批量分配测试")


if __name__ == "__main__":
    test_bulk_assign_ui()
    print("预上架 1,024 件商品跨页勾选、1,000 件批量分配、持久化和移动布局测试通过")
    if "--stress" in sys.argv:
        stress_bulk_assign()
