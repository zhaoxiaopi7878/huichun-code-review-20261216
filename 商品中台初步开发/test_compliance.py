"""在独立的中台、临时数据库和图片目录中验证物流属性与统一协议。"""
import json
import io
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from openpyxl import Workbook

from test_group_cache import hub, make_group, read_groups


AGREEMENT = {
    "合规协议版本": "V2.0",
    "合规协议URL": "https://dl.kwcdn.com/seller-public-file-us-tag/2079f603b6/56888d17d8166a6700c9f3e82972e813.html",
}


def stored_fields(db, title):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        rows = conn.execute("SELECT data FROM products WHERE json_extract(data, '$.title')=?", (title,)).fetchall()
    assert len(rows) == 1, title
    fields = json.loads(rows[0][0])["fields"]
    assert all(fields.get(key) == value for key, value in AGREEMENT.items()), fields
    return fields


def test_compliance():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        db, folder = Path(tmp) / "test.sqlite", Path(tmp) / "图库"
        make_group(folder, "HC01_直接加入")
        Path(str(db) + ".images.txt").write_text(str(folder), encoding="utf-8")
        with pw.chromium.launch(channel="chrome", headless=True) as browser, hub(browser, db) as (page, actions):
            title = "手动新建测试商品"
            logistics = page.locator(".logistics")
            sensitive = logistics.get_by_role("radio", name="敏感品", exact=True)
            regular = logistics.get_by_role("radio", name="非敏感品", exact=True)
            save_button = page.locator('[data-op="save"]')

            def field(name):
                return page.locator(f'[data-detail][name="{name}"]')

            def option(name):
                return logistics.get_by_role("checkbox", name=name, exact=True)

            def check_agreement():
                for key, value in AGREEMENT.items():
                    expect(field(key)).to_have_value(value)
                    expect(field(key)).not_to_be_editable()

            def save():
                with page.expect_response(lambda r: r.url.endswith("/state")):
                    save_button.click()
                expect(page.locator(".productDialog")).to_have_count(0)
                page.wait_for_load_state("networkidle")
                return stored_fields(db, title)

            def post(path, data):
                return page.request.post(path, headers={"Origin": page.url.rstrip("/")}, data=data)

            page.locator("[data-act=manual]").click()
            field("商品标题").fill(title)
            check_agreement()
            sensitive.check()
            for label in ("纯电", "内电", "磁性", "液体", "粉末", "膏体", "刀具"):
                expect(option(label)).to_be_visible()
            liquid, battery = field("液体容量(mL)"), field("储电容量(Wh)")
            expect(liquid).to_be_hidden()
            expect(battery).to_be_hidden()
            option("磁性").check()
            option("液体").check()
            liquid.fill("1000.1")
            save_button.click()
            expect(page.locator("#saveError")).not_to_be_empty()
            liquid.fill("100.5")
            fields = save()
            assert str(fields["是否敏感(0/1)"]) == "1"
            assert sorted(fields["敏感属性"].split("、")) == sorted(["磁性", "液体"])
            assert fields["液体容量(mL)"] == "100.5"

            page.locator('nav [data-id="0"]').click()
            reopen = page.get_by_role("button", name=title, exact=True)
            reopen.click()
            check_agreement()
            expect(sensitive).to_be_checked()
            expect(option("磁性")).to_be_checked()
            expect(option("液体")).to_be_checked()
            expect(liquid).to_have_value("100.5")
            option("液体").uncheck()
            expect(liquid).to_be_hidden()
            option("内电").check()
            battery.fill("99.125")
            fields = save()
            assert sorted(fields["敏感属性"].split("、")) == sorted(["磁性", "内电"])
            assert not fields.get("液体容量(mL)") and fields["储电容量(Wh)"] == "99.125"

            reopen.click()
            expect(battery).to_have_value("99.125")
            regular.check()
            expect(battery).to_be_hidden()
            expect(option("内电")).to_be_hidden()
            fields = save()
            assert str(fields["是否敏感(0/1)"]) == "0"
            assert not any(fields.get(k) for k in ("敏感属性", "液体容量(mL)", "储电容量(Wh)"))
            reopen.click()
            expect(regular).to_be_checked()
            check_agreement()
            page.get_by_role("button", name="取消", exact=True).click()

            # 不借助页面校验，单独验证服务端的数值约束和协议覆盖。
            for kind, name, invalid in [("液体", "液体容量(mL)", "0"), ("液体", "液体容量(mL)", "1.25"),
                                        ("内电", "储电容量(Wh)", "100.001"), ("纯电", "储电容量(Wh)", "1.1234")]:
                details = {"商品标题": "无效输入", "是否敏感(0/1)": "1", "敏感属性": kind, name: invalid}
                result = post("/draft", {"details": details})
                assert result.status == 400, result.text()
            changed = {"合规协议版本": "V0", "合规协议URL": "https://example.invalid/"}
            response = post("/draft", {"details": {"商品标题": "统一协议", **changed}})
            assert response.ok, response.text()
            stored_fields(db, "统一协议")
            saved = response.json()
            edited = post("/edit", {"id": saved["id"], "rev": saved["rev"], "changes": changed})
            assert edited.ok, edited.text()
            stored_fields(db, "统一协议")

            page.locator('nav [data-id="5"]').click()
            read_groups(page)
            page.locator("[data-add]").click()
            expect(page.locator("[data-existing]")).to_be_visible()
            stored_fields(db, "直接加入")
            assert actions.count("scan") == 1

            # 旧表的自填协议不覆盖中台的统一值，保存的原文件不修改。
            make_group(folder, "HC02_导入测试")
            book = Workbook()
            book.active.append(["商品标识", "商品图片标识", "商品标题", "合规协议版本", "合规协议URL"])
            book.active.append(["HC02", "HC02_导入测试", "导入测试", "V0", "https://example.invalid/"])
            buf = io.BytesIO()
            book.save(buf)
            book.close()
            headers = {"Origin": page.url.rstrip("/")}
            preview = page.request.post("/preview?name=test.xlsx", headers=headers, data=buf.getvalue())
            assert preview.ok, preview.text()
            finish = page.request.post("/finish?id="+preview.json()["id"], headers=headers)
            assert finish.ok, finish.text()
            stored_fields(db, "导入测试")
            original = page.request.get("/original?id="+str(finish.json()["batch"]))
            assert original.ok and original.body() == buf.getvalue()


if __name__ == "__main__":
    test_compliance()
    print("物流敏感属性与统一协议测试通过")
