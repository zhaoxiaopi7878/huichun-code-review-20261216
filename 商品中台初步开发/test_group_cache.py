"""在独立中台和两个临时图库中验证手动读取、持久化及失败恢复。"""
import base64
import os
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright


BASE = Path(__file__).resolve().parent
# 自制 8 × 8 红色 PNG。运行测试的系统 Python 无需安装 Pillow。
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAAEklEQVR4nGP8z4Ad"
    "MOEQH6QSAM1BAQ/oQeJvAAAAAElFTkSuQmCC")


def make_group(folder, name):
    path = folder / name
    path.mkdir(parents=True)
    (path / "主图.png").write_bytes(PNG)


@contextmanager
def hub(browser, db):
    # 每次使用新进程和浏览器上下文，只有临时库及其目录配置跨重启保留。
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    tmp = str(db.parent)
    env = dict(os.environ, PORT=str(port), TEST_DB=db.as_uri(), LOCALAPPDATA=tmp, TEMP=tmp, TMP=tmp)
    server = subprocess.Popen(["node", "server.mjs"], cwd=BASE, env=env)
    try:
        for _ in range(80):
            if server.poll() is not None:
                raise RuntimeError("临时中台启动失败")
            try:
                urlopen(url, timeout=.5).close()
                break
            except OSError:
                time.sleep(.1)
        else:
            raise TimeoutError("临时中台启动超时")
        with browser.new_context(base_url=url) as context:
            page = context.new_page()
            page.set_default_timeout(12000)
            actions, errors = [], []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("request", lambda r: actions.append(r.post_data_json["action"])
                    if r.url == url + "/image-groups" else None)
            page.goto("/", wait_until="networkidle")
            page.fill("[name=account]", "Admin")
            page.fill("[name=pwd]", "TemporaryTest42")
            page.click("button[type=submit]")
            expect(page.locator("#rescan")).to_be_enabled()
            page.wait_for_load_state("networkidle")
            assert "scan" not in actions
            yield page, actions
            assert "preview" not in actions, actions
            assert not errors, errors
    finally:
        server.terminate()
        server.wait(timeout=10)


def cached(page):
    response = page.request.post("/image-groups", headers={"Origin": page.url.rstrip("/")},
                                 data={"action": "cached"})
    assert response.ok, response.text()
    return response.json()


def read_groups(page, success=True):
    with page.expect_response(lambda r: r.url.endswith("/image-groups") and
                              r.request.post_data_json["action"] == "scan") as result:
        page.get_by_role("button", name="读取文件夹图片组", exact=True).click()
    assert result.value.ok == success, result.value.text()
    expect(page.locator("#rescan")).to_be_enabled()
    return result.value.json()


def check_list(page, names):
    expect(page.locator(".groupIdentity b")).to_have_text(names)
    images = page.locator(".miniPhoto img")
    expect(images).to_have_count(len(names))
    page.wait_for_load_state("networkidle")
    assert images.evaluate_all("imgs => imgs.every(i => i.naturalWidth > 0)")
    return images.evaluate_all("imgs => imgs.map(i => i.src)")


def change_folder(page, folder):
    page.click('nav [data-id="4"]')
    page.fill("#folderPath", str(folder))
    page.get_by_role("button", name="保存目录").click()
    expect(page.locator("#pathStatus")).to_contain_text("已保存")
    page.click('nav [data-id="5"]')
    expect(page.locator("#sourcePath")).to_have_text(str(folder))
    page.wait_for_load_state("networkidle")


def test_group_cache():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        db = Path(tmp) / "test.sqlite"
        folder, other = Path(tmp) / "图库甲", Path(tmp) / "图库乙"
        first, second, third = "A_测试甲", "B_测试乙", "C_测试丙"
        make_group(folder, first)
        (folder / "空文件夹").mkdir()
        make_group(other, third)
        Path(str(db) + ".images.txt").write_text(str(folder), encoding="utf-8")
        with pw.chromium.launch(channel="chrome", headless=True) as browser:
            with hub(browser, db) as (page, actions):
                assert cached(page)["readAt"] is None
                expect(page.locator("#scanList")).to_contain_text("尚未读取图片组")
                check_list(page, [])
                saved = read_groups(page)
                assert saved["readAt"] and cached(page)["readAt"] == saved["readAt"]
                expect(page.locator("#scanInfo time")).to_contain_text("上次读取")
                thumbs = check_list(page, [first])
                make_group(folder, second)
                page.click('nav [data-id="0"]')
                page.click('nav [data-id="5"]')
                assert check_list(page, [first]) == thumbs
                page.reload(wait_until="networkidle")
                assert check_list(page, [first]) == thumbs
                assert actions.count("scan") == 1

            offline = folder.rename(Path(tmp) / "暂时离线")
            with hub(browser, db) as (page, actions):
                assert check_list(page, [first]) == thumbs
                expect(page.locator("#skipped")).to_contain_text("空文件夹")
                read_groups(page, success=False)
                expect(page.locator("#scanNotice")).to_contain_text("读取失败")
                assert check_list(page, [first]) == thumbs
                assert cached(page)["readAt"] == saved["readAt"]
                offline.rename(folder)
                updated = read_groups(page)
                assert updated["readAt"] != saved["readAt"]
                expect(page.locator("#scanNotice")).to_be_empty()
                check_list(page, [first, second])
                change_folder(page, other)
                expect(page.locator("#scanList")).to_contain_text("尚未读取图片组")
                check_list(page, [])
                assert cached(page)["readAt"] is None
                read_groups(page)
                check_list(page, [third])
                change_folder(page, folder)
                check_list(page, [first, second])
                folder.rename(offline)
                folder.mkdir()
                empty = read_groups(page)
                assert empty["readAt"] and not empty["rows"] and not empty["skipped"]
                page.reload(wait_until="networkidle")
                expect(page.locator("#scanList")).to_contain_text("暂无商品图片")
                expect(page.locator("#skipped")).to_be_empty()
                check_list(page, [])
                assert cached(page)["readAt"] == empty["readAt"]
                assert actions.count("scan") == 4


def test_cached_pages_and_changed_files():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        db, folder = Path(tmp) / "test.sqlite", Path(tmp) / "图库"
        Path(str(db) + ".images.txt").write_text(str(folder), encoding="utf-8")
        names = [f"A{i:02d}_测试商品" for i in range(1, 20)]
        for name in names:
            make_group(folder, name)
        with pw.chromium.launch(channel="chrome", headless=True) as browser, hub(browser, db) as (page, actions):
            read_groups(page)
            check_list(page, names[:15])
            (folder / names[-1] / "轮播图1.png").write_bytes(PNG)
            offline = folder.rename(folder.with_name("暂时离线"))
            page.reload(wait_until="networkidle")
            page.locator('[data-turn="1"]').click()
            check_list(page, names[15:])
            page.fill("#groupQuery", "A19")
            check_list(page, names[-1:])
            offline.rename(folder)
            page.locator("[data-add]").click()
            expect(page.locator("#toast")).to_contain_text("图片已变动，请重新读取文件夹图片组")
            assert cached(page)["rows"][-1]["count"] == 1
            assert actions.count("scan") == 1
            assert read_groups(page)["rows"][-1]["count"] == 2
            expect(page.locator(".miniPhoto img")).to_have_count(2)
            page.reload(wait_until="networkidle")
            page.fill("#groupQuery", "A19")
            expect(page.locator(".miniPhoto img")).to_have_count(2)
            assert actions.count("scan") == 2


if __name__ == "__main__":
    test_group_cache()
    test_cached_pages_and_changed_files()
    print("图片组手动读取和缓存回归测试通过")
