"""使用临时类目模板和真实本机接口验证规格数量限制，不查询卖家平台。"""
import json
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from test_group_cache import hub
from test_product_specs import check_stored, spec_fields


# 仅测试数据采用以下上限，不代表这些类目在线上的实际限制。
CATEGORIES = {0: "20321", 1: "17100", 2: "12917", 3: "20308"}
PAIRS = [("容量", "40 L"), ("重量", "950 g"), ("材质", "棉麻"), ("数量", "2 件")]


def seed_templates(db):
    source = json.loads(Path(__file__).with_name("platform-templates.json").read_text(encoding="utf-8"))
    templates = {
        cid: dict(source[cid], format=2, source="temu", updated=100 + limit, inputMaxSpecNum=limit)
        for limit, cid in CATEGORIES.items()
    }
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executemany("INSERT OR REPLACE INTO category_cache(key,content) VALUES(?,?)",
                         [("tpl:" + cid, json.dumps(tpl)) for cid, tpl in templates.items()])
    return templates


def test_spec_limits():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        db = Path(tmp) / "test.sqlite"
        Path(str(db) + ".images.txt").write_text(tmp, encoding="utf-8")
        with pw.chromium.launch(channel="chrome", headless=True) as browser, hub(browser, db) as (page, _):
            templates = seed_templates(db)
            title = "多规格收纳箱"
            dialog = page.locator(".productDialog")
            inputs = dialog.locator('[data-detail][name^="规格"]:visible:enabled:not([readonly])')
            add = dialog.locator("[data-op=addSpec]")
            save = dialog.locator("[data-op=save]")
            origin = page.evaluate("location.origin")

            def field(key):
                return dialog.locator(f'[data-detail][name="{key}"]')

            def choose(limit):
                cid = CATEGORIES[limit]
                dialog.locator("#query").fill(cid)
                dialog.locator(f'.hit[data-cid="{cid}"]').click()
                expect(dialog.locator("#crumbs")).to_contain_text(cid)
                expect(dialog.locator("#propStats")).to_be_visible()
                if limit:
                    expect(dialog.locator("#specLimit")).to_contain_text(f"{limit} 组")
                else:
                    expect(dialog.locator("#specLimit")).to_contain_text("不支持")

            def commit(limit):
                expect(save).to_be_enabled()
                with page.expect_response(lambda r: r.url.endswith("/draft")) as pending:
                    save.click()
                response = pending.value
                assert response.ok, response.text()
                expect(dialog).to_have_count(0)
                page.wait_for_load_state("networkidle")
                check_stored(db, title, PAIRS[:limit])
                result = response.json()
                assert result["draft"]["cid"] == CATEGORIES[limit]
                return {"id": result["id"], "rev": result["rev"]}

            def draft(limit, details, **ref):
                cid = CATEGORIES[limit]
                data = dict(cid=cid, version=templates[cid]["updated"], answers={}, details=details, **ref)
                return page.request.post("/draft", headers={"Origin": origin}, data=data)

            page.locator("[data-act=manual]").click()
            expect(inputs).to_have_count(4)
            field("商品标题").fill(title)
            choose(3)
            expect(inputs).to_have_count(4)
            expect(add).to_be_enabled()
            add.click()
            expect(inputs).to_have_count(6)
            expect(add).to_be_disabled()
            for key, value in spec_fields(PAIRS[:3]).items():
                field(key).fill(value)
            ref = commit(3)

            page.locator('nav [data-id="0"]').click()
            reopen = page.get_by_role("button", name=title, exact=True)
            reopen.click()
            expect(dialog.locator("#crumbs")).to_contain_text(CATEGORIES[3])
            expect(add).to_be_disabled()
            for key, value in spec_fields(PAIRS[:3]).items():
                expect(field(key)).to_have_value(value)

            # 改类目时保留已填数据，不能静默截断。即使只提交类目也应校验旧商品的完整规格。
            choose(2)
            expect(add).to_be_disabled()
            expect(field("规格3名称")).to_have_value("材质")
            expect(field("规格3值")).to_have_value("棉麻")
            if save.is_enabled():
                save.click()
            expect(dialog).to_be_visible()
            expect(dialog).to_contain_text(re.compile(r"超出|超限|超过|移除|请删除|请清空|无法保存|不能保存"))
            assert draft(2, {}, **ref).status == 400
            check_stored(db, title, PAIRS[:3])
            page.once("dialog", lambda confirm: confirm.accept())
            dialog.locator('[data-op=removeSpec][data-index="3"]').click()
            expect(inputs).to_have_count(4)
            expect(add).to_be_disabled()
            edited = commit(2)
            reopen.click()
            expect(dialog.locator("#crumbs")).to_contain_text(CATEGORIES[2])
            expect(inputs).to_have_count(4)
            expect(field("规格3名称")).to_have_count(0)
            # 模板更新只降低数量上限，属性选项未变。旧数据保留到用户选择删除为止。
            cid = CATEGORIES[2]
            refreshed = dict(templates[cid], updated=200, inputMaxSpecNum=1)
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE category_cache SET content=? WHERE key=?",
                             (json.dumps(refreshed), "tpl:" + cid))
            stale = draft(2, {}, **edited)
            assert stale.status == 400 and "模板" in stale.json()["error"]
            legacy = page.request.post("/edit", headers={"Origin": origin},
                                       data=dict(**edited, changes={"规格2值": "800 g"}))
            assert legacy.status == 400 and "规格" in legacy.json()["error"]
            dialog.locator("[data-op=sync]").click()
            expect(dialog.locator("#specLimit")).to_contain_text("1 组")
            expect(field("规格2值")).to_have_value("950 g")
            expect(dialog.locator(".specNote")).to_contain_text("移除")
            page.once("dialog", lambda confirm: confirm.accept())
            dialog.locator('[data-op=removeSpec][data-index="2"]').click()
            expect(inputs).to_have_count(2)
            save.click()
            expect(dialog).to_have_count(0)
            check_stored(db, title, PAIRS[:1])
            seed_templates(db)

            page.locator('nav [data-id="5"]').click()
            page.locator("[data-act=manual]").click()
            expect(inputs).to_have_count(4)
            for limit in (1, 0):
                choose(limit)
                expect(inputs).to_have_count(2 * limit)
                expect(dialog.locator("[data-op=addSpec]:visible:enabled")).to_have_count(0)
            # 同一模板版本下，先发超限数据再发刚好达到上限的数据，排除因版本不匹配误判通过。
            for limit in CATEGORIES:
                details = {"商品标题": f"接口商品{limit}", **spec_fields(PAIRS[:limit])}
                bad = draft(limit, {**details, **spec_fields(PAIRS[:limit + 1])})
                assert bad.status == 400 and "规格" in bad.json()["error"], bad.text()
                good = draft(limit, details)
                assert good.ok, good.text()
                check_stored(db, details["商品标题"], PAIRS[:limit])


if __name__ == "__main__":
    test_spec_limits()
    print("类目规格数量限制、切换保留、重开和接口校验通过")
