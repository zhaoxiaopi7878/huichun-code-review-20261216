"""独立临时中台和未绑定的模拟店铺，测试过程不连 Temu。"""
import json
import os
import socket
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright
from store_health import temu_sessions

BASE = Path(__file__).resolve().parent


def run(tmp):
    db = tmp / "test.sqlite"
    Path(str(db)+".images.txt").write_text(str(tmp),encoding="utf-8")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    with patch.dict(os.environ, LOCALAPPDATA=str(tmp)):
        shops = {str(634418000000001+i): name for i, name in enumerate(
            ["汽车用品旗舰店", "春日家居", "北辰配件", "雨林户外", "云端家纺", "星河百货"])}
        temu_sessions.save_account("test", {k: "mallid="+k for k in shops}, names=shops)
        version = temu_sessions.inventory()[0]["updated"]
    server = subprocess.Popen(["node", "server.mjs"], cwd=BASE,
                              env=dict(os.environ, TEST_DB=db.as_uri(), PORT=str(port), LOCALAPPDATA=str(tmp)))
    try:
        for _ in range(80):
            try:
                urlopen(url, timeout=.5).close()
                break
            except OSError:
                time.sleep(.1)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.set_default_timeout(8000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(url, wait_until="networkidle")
                def api(path, args):
                    return page.request.post(url+path, headers={"Origin": url, "Content-Type": "application/json"},
                                             data=json.dumps(args))
                assert api("/store-health", {}).status == 403
                page.fill("[name=account]", "Admin")
                page.fill("[name=pwd]", "TemporaryUI42")
                page.locator("[type=submit]").click()
                page.wait_for_selector("#scanInfo")
                page.get_by_role("button", name="店铺授权检测").click()
                rows = page.locator(".health tbody tr")
                expect(rows).to_have_count(6)
                expect(page.locator(".health .neutral")).to_have_count(6)
                assert api("/store-health", {"token": "invalid"}).status == 400
                assert api("/store-health", {"storeId": "123", "updated": version}).status == 400
                page.locator("[data-store]").first.click()
                expect(rows.first).to_contain_text("待绑定")
                page.locator("[data-view='1']").click()
                expect(rows).to_have_count(1)
                page.locator("[data-view='2']").click()
                expect(rows).to_have_count(5)
                page.locator("[data-view='0']").click()
                page.get_by_role("button", name="刷新清单").click()
                expect(page.get_by_role("button", name="刷新清单")).to_be_enabled()
                expect(rows.first).to_contain_text("待绑定")
                with sqlite3.connect(db) as con:
                    con.executemany("INSERT OR REPLACE INTO store_health VALUES(?,?,?,?,?)",
                                    [(mall,"test",version,state,int(time.time()*1000)) for mall,state in
                                     zip(shops,["valid","denied","valid","expired","network"])])
                con.close()
                page.get_by_role("button", name="刷新清单").click()
                expect(rows.first).to_contain_text("登录失效")
                expect(rows.nth(1)).to_contain_text("有效")
                expect(rows.nth(2)).to_contain_text("访问受限")
                assert "mallid=" not in api("/store-health", {}).text()
                expect(page.locator("#toast")).to_be_hidden()
                shots = BASE/"preview"
                shots.mkdir(exist_ok=True)
                for width in [1440, 1120, 390, 320]:
                    page.set_viewport_size({"width":width,"height":900})
                    page.wait_for_load_state("networkidle")
                    if width in [1440,390]:
                        page.screenshot(path=shots/f"health-{width}.png", full_page=True, animations="disabled")
                    assert page.locator(".health .panel").evaluate("e=>e.scrollWidth<=e.clientWidth+1"), width
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), width
                page.set_viewport_size({"width":1440,"height":900})
                with sqlite3.connect(db) as con:
                    con.execute("UPDATE store_health SET checked_at=checked_at-60000")
                con.close()
                # 即使只显示一行，「检测全部」也应核对整个本机清单。
                page.locator("[data-view='2']").click()
                expect(rows).to_have_count(1)
                requests = []
                def record(request):
                    if request.url == url+"/store-health" and request.method == "POST":
                        if request.post_data_json:
                            requests.append(request.post_data_json)
                page.on("request", record)
                run_all = page.get_by_role("button", name="检测全部店铺", exact=True)
                progress = page.locator(".healthProgress")
                run_all.click()
                expect(run_all).to_be_disabled()
                expect(rows).to_have_count(6)
                expect(progress).to_contain_text("检测完成",timeout=25000)
                expect(progress).to_contain_text("6 / 6")
                expect(page.locator(".health .outcome",has_text="待绑定")).to_have_count(6)
                assert len(requests)==6 and {r["storeId"] for r in requests}==set(shops)
                assert all(set(r)=={"storeId","updated"} for r in requests)
                assert requests[0]["storeId"]==list(shops)[3]
                expect(run_all).to_be_enabled()
                # 模拟多店状态在检测期间变化。没有调用实际平台，复用界面收到的脱敏数据。
                simulated=api("/store-health",{}).json()["stores"]
                for store in simulated:
                    store.update(state="unchecked",checkedAt=None)
                sequence=["denied","expired","valid","network","expired","valid"]
                def mock_results(route):
                    body=route.request.post_data_json
                    if body:
                        index=list(shops).index(body["storeId"])
                        simulated[index].update(state=sequence[index],checkedAt=int(time.time()*1000))
                    route.fulfill(json={"stores":simulated})
                page.route("**/store-health", mock_results)
                requests.clear()
                run_all.click()
                expect(progress).to_contain_text("登录失效 2 家")
                expect(progress).to_contain_text("检测完成")
                assert [r["storeId"] for r in requests]==list(shops)
                assert page.locator(".account b").all_text_contents()==[
                    "春日家居","云端家纺","汽车用品旗舰店","北辰配件","雨林户外","星河百货"]
                page.locator("[data-view='1']").click()
                expect(rows).to_have_count(4)
                expect(rows.first).to_contain_text("登录失效")
                requests.clear()
                run_all.click()
                expect(progress).to_contain_text("沿用近期结果 6 家")
                assert not requests
                # 单店复核恢复有效后，自动移出需处理，另一家失效店仍置顶。
                page.locator("[data-view='1']").click()
                sequence[1]="valid"
                rows.first.locator("[data-store]").click()
                expect(rows).to_have_count(3)
                expect(rows.first).to_contain_text("云端家纺")
                expect(rows.first).to_contain_text("登录失效")
                assert "春日家居" not in page.locator(".account b").all_text_contents()
                requests.clear()
                for store in simulated:
                    store.update(state="unchecked",checkedAt=None)
                sequence[1]="limited"
                run_all.click()
                expect(progress).to_contain_text("检测已停止")
                expect(progress).to_contain_text("2 / 6")
                assert len(requests)==2
                page.unroute("**/store-health",mock_results)
                requests.clear()
                # 等待第一家返回时点击停止，不启动下一家。
                def stop_after_one(route):
                    if route.request.post_data_json:
                        page.locator("[data-stop]").click()
                    mock_results(route)
                for store in simulated:
                    store.update(state="unchecked",checkedAt=None)
                page.route("**/store-health",stop_after_one)
                run_all.click()
                expect(progress).to_contain_text("1 / 6")
                expect(progress).to_contain_text("检测已停止")
                assert len(requests)==1
                page.unroute("**/store-health",stop_after_one)
                assert not errors, errors
                creds = {"name":"Staff", "password":"TempUser123"}
                assert api("/user", creds).ok
                assert api("/logout", {}).ok and api("/login", creds).ok
                assert api("/store-health", {}).status == 403
                assert api("/store-health", {"storeId":next(iter(shops)), "updated":version}).status == 403
                print("PASS: admin-only, single store, batch, expiry priority, cooldown, rate limit, filters, layout")
            finally:
                browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        run(Path(directory))
