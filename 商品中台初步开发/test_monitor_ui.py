"""监控页离线验收。临时数据库、模拟店铺与无头 Chrome，不访问正式服务和平台。"""
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright
from store_health import temu_sessions

BASE = Path(__file__).resolve().parent
ENDPOINT = "/product-monitor"
STREAM = "application/x-ndjson"
SHOPS = {"910000001": "云杉车品", "910000002": "青禾家居", "910000003": "晴野户外", "910000004": "沙洲百货"}


def product(n, name, category, status, today, week, total, stock, price, spec):
    sku = dict(id=str(380000000 + n), code=f"HC-{n:03}", spec=spec, today=today, stock=stock,
               price=price, currency="CNY")
    style = dict(skc=str(620000000 + n), code=f"KS-{n:03}", status=status,
                 secondary=1 if status == 200 else None, week=week, skus=[sku])
    if status == 200:
        style["previous"] = {"status": 100, "secondary": None}
    return dict(id=str(490000000 + n), name=name, category=category, createdAt=1780000000000,
                styles=[style], today=today, week=week, total=total, stock=stock,
                previousTotal=total - (today or 0), todayPartial=False, stockPartial=False)


def seed(db, version):
    sets = [
        [product(1, "汽车后备箱折叠收纳箱", "车载收纳", 100, 17, 128, 1082, 93, 2580, "深灰 / 45 L"),
         product(2, "车窗遮阳帘四件套", "汽车遮阳", 100, 2, 39, 396, 0, 1690, "银色 / 通用款"),
         product(3, "防水防滑后排座椅保护垫", "汽车座垫", 200, 0, 6, 233, 12, 1950, "黑色")],
        [product(4, "棉麻条纹桌布", "桌布", 100, 7, 45, 311, 56, 1390, "蓝白 / 90 × 120 cm"),
         product(5, "竹木分格抽屉收纳盒", "置物盒", 0, None, None, 0, None, 1080, "原木色")],
        [product(6, "轻量户外便携折叠椅", "露营家具", 100, 0, 0, 39, 24, 3650, "军绿"),
         product(7, "加厚双面防潮露营野餐垫", "露营地垫", 100, 11, 91, 578, 108, 2110, "沙色 / 2 m")],
    ]
    stamp = int(time.time() * 1000) - 120_000
    with closing(sqlite3.connect(db)) as con, con:
        for i, shop in enumerate(SHOPS):
            con.execute("INSERT OR REPLACE INTO store_health VALUES(?,?,?,?,?)",
                        (shop, "demo", version, "valid" if i < len(sets) else "expired", stamp))
            if i < len(sets):
                con.execute("INSERT OR REPLACE INTO product_monitor VALUES(?,?,?,?,?,?,?,?)",
                            (shop, "demo", version, "ok", stamp, stamp, stamp - 3600_000,
                             json.dumps(sets[i], ensure_ascii=False)))


def cumulative_progress(panel):
    """全批只有一条确定进度，允许宽度过渡，不允许循环滚动。"""
    section = panel.locator(".pmProgress")
    expect(section.locator("progress")).to_have_count(1)
    expect(section.locator(".pmTrack progress")).to_have_count(0)
    bar = section.locator('.pmMeter progress[max="100"][value]')
    expect(bar).to_be_visible()
    assert bar.evaluate("""el => {
        const meter = el.closest('.pmMeter')
        const tracks = el.closest('.pmProgress').querySelectorAll('.pmLive')
        return !el.matches(':indeterminate') &&
            [...tracks].every(t => t.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING) &&
            meter.getAnimations({subtree:true}).every(a => a.effect.getTiming().iterations !== Infinity)
    }""")
    value = bar.evaluate("el=>el.value")
    label = section.locator(".pmPercent")
    expect(label).to_be_visible()
    expect(label).to_have_text(re.compile(r"^\d+(?:\.\d+)?%$"))
    shown = float(label.inner_text().strip().rstrip("%"))
    assert abs(shown - value) < 1 and (shown == 100) == (value == 100), (shown, value)
    return value


def check(page, url, db, version):
    errors = []
    page.set_default_timeout(8000)
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(url + "/") else route.abort())

    def post(path, body):
        return page.request.post(url + path, headers={"Origin": url, "Content-Type": "application/json"},
                                 data=json.dumps(body))

    first, second, third, expired = SHOPS
    single = {"storeId": first, "updated": version}
    page.goto(url, wait_until="networkidle")
    for payload in ({}, single, {"targets": [single]}):
        assert post(ENDPOINT, payload).status == 403
    page.fill("[name=account]", "Admin")
    page.fill("[name=pwd]", "TemporaryUI42")
    page.locator("[type=submit]").click()
    nav = page.get_by_role("button", name="店铺商品监控", exact=True)
    expect(nav).to_be_visible()

    # 真实调用临时服务。模拟账号没有 owner，读取应在身份请求之前返回。
    initial = post(ENDPOINT, {})
    assert initial.ok and all(s["state"] == "unread" for s in initial.json()["stores"])
    assert post(ENDPOINT, dict(single, storeId="999")).status == 400
    assert post(ENDPOINT, single).json()["store"]["state"] == "unbound"
    seed(db, version)
    assert post(ENDPOINT, dict(single, storeId=expired)).status == 400
    saved = post(ENDPOINT, {})
    assert saved.ok and "mallid=" not in saved.text()
    snapshots = {s["id"]: s for s in saved.json()["stores"]}
    assert snapshots[expired]["blocked"]

    nav.click()
    panel = page.locator(".monitor")
    rows = panel.locator(".pmProducts tbody tr")
    read_all = page.locator("[data-read-all]")
    expect(rows).to_have_count(7)
    assert page.url == url + "/#product-monitor"
    page.reload(wait_until="networkidle")
    expect(rows).to_have_count(7)
    expect(nav).to_have_class("active")
    panel.get_by_role("button", name="查授权").click()
    expect(page.locator(".health tbody tr")).to_have_count(4)
    assert "#product-monitor" not in page.url
    nav.click()
    expect(rows).to_have_count(7)
    page.locator('[data-act="logout"]').click()
    expect(page.locator("input[name=account]")).to_be_visible()
    page.goto(url + "/#product-monitor", wait_until="networkidle")
    page.fill("[name=account]", "Admin")
    page.fill("[name=pwd]", "TemporaryUI42")
    page.locator("[type=submit]").click()
    expect(rows).to_have_count(7)
    expect(nav).to_have_class("active")
    shots = BASE / "preview"
    shots.mkdir(exist_ok=True)
    for width in (1440, 1120, 390, 320):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_load_state("networkidle")
        if width in (1440, 390):
            page.screenshot(path=shots / f"monitor-{width}.png", full_page=True, animations="disabled")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        expect(read_all).to_be_visible()
    page.set_viewport_size({"width": 1440, "height": 900})
    panel.locator(f'[data-shop="{first}"]').click()
    expect(rows).to_have_count(3)
    panel.locator('[data-status="100"]').click()
    expect(rows).to_have_count(2)
    search = panel.locator("input[type=search]")
    search.fill("不存在的货品")
    expect(rows).to_have_count(0)
    search.fill("后备箱")
    expect(rows).to_have_count(1)
    rows.first.locator("[data-detail]").first.click()
    dialog = page.locator("#dialog")
    expect(dialog).to_be_visible()
    for text in ("汽车后备箱折叠收纳箱", "深灰", "25.80"):
        expect(dialog).to_contain_text(text)
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()
    search.fill("")
    panel.locator('[data-shop=""]').click()
    expect(rows.filter(has_text="折叠椅")).to_have_count(1)
    panel.locator('[data-status=""]').click()
    filters = panel.locator("[data-condition]")
    filters.select_option(label="在售且实库存为零")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("车窗遮阳帘")
    filters.select_option(label="在售且近 7 天无销量")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("折叠椅")
    filters.select_option(label="销售状态有变")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("已下架")
    filters.select_option(label="全部商品")
    panel.locator("[data-order]").select_option("stock")
    expect(rows.first).to_contain_text("车窗遮阳帘")
    expect(rows.last).to_contain_text("竹木分格")
    search.fill("HC-004")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("桌布")
    search.fill("")

    # 暂存正在读取的请求，测试主动放行，不依赖网络快慢或固定时间的延迟。
    calls = []

    def simulate(route):
        payload = route.request.post_data_json
        if not payload:
            route.continue_()
            return
        calls.append(route)

    def wait_for_calls(n):
        deadline = time.monotonic() + 5
        while len(calls) < n and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        assert len(calls) == n, [r.request.post_data_json for r in calls]

    def updated_store(sid):
        store = snapshots[sid]
        products = store["products"].copy()
        products[0] = dict(products[0], name="新商品 " + store["name"])
        return dict(store, products=products, attemptedAt=int(time.time() * 1000))

    page.route(url + ENDPOINT, simulate)
    read_one = panel.locator(f'[data-read="{first}"]')
    # 连续点击三个单店，不等前一店返回。逐店接口仍兼容旧版 JSON。
    for i, sid in enumerate((first, second, third), 1):
        panel.locator(f'[data-read="{sid}"]').click()
        wait_for_calls(i)
        assert calls[-1].request.post_data_json == dict(single, storeId=sid)
        assert calls[-1].request.headers["accept"] == STREAM
    expect(panel.locator(".pmLive")).to_have_count(3)
    previous = cumulative_progress(panel)
    for i, route in enumerate(reversed(calls), 1):
        sid = route.request.post_data_json["storeId"]
        route.fulfill(json={"store": updated_store(sid)})
        expect(rows.filter(has_text="新商品 " + SHOPS[sid])).to_have_count(1)
        expect(panel.locator(".pmLive")).to_have_count(3 - i)
        if i < len(calls):
            current = cumulative_progress(panel)
            assert previous < current < 100
            previous = current
    expect(read_all).to_be_enabled()
    assert cumulative_progress(panel) == 100
    expect(rows.filter(has_text="新商品")).to_have_count(3)
    # 同一网络分块内出现单店错误后，继续接收其他店的结果，出错的店沿用旧数据。
    calls.clear()
    nav.click()
    expect(rows).to_have_count(7)
    read_all.click()
    wait_for_calls(1)
    assert {t["storeId"] for t in calls[0].request.post_data_json["targets"]} == {first, second, third}
    messages = [
        {"store": updated_store(third)}, {"storeId": first, "error": "测试授权变更"},
        {"store": updated_store(second)}, {"complete": True}
    ]
    calls[0].fulfill(content_type=STREAM, body="".join(json.dumps(m) + "\n" for m in messages))
    expect(read_all).to_be_enabled()
    expect(rows.filter(has_text="新商品")).to_have_count(2)
    expect(rows.filter(has_text="后备箱")).to_have_count(1)
    expect(panel.locator(".pmMessages")).to_contain_text(re.compile("测试授权变更|失败"))
    calls.clear()
    nav.click()
    expect(rows).to_have_count(7)
    read_one.click()
    wait_for_calls(1)
    calls[0].fulfill(content_type=STREAM, body=json.dumps({"error": "测试读取中断"}) + "\n")
    expect(panel.locator("[role=alert]")).to_contain_text("测试读取中断")
    expect(read_all).to_be_enabled()
    expect(rows).to_have_count(7)
    page.unroute(url + ENDPOINT, simulate)
    # 跨日快照保留明细但不并入今日，商品翻页与筛选均在本地完成。
    stale = dict(snapshots[first], readAt=int(time.time() * 1000) - 86400000)
    stale["products"] = [
        product(n, f"试用商品 {n}", "家居", 100 if n > 4 else 200, 5, n, 500, n, 1200, "蓝色")
        for n in range(1, 47)]
    def more(route):
        assert not route.request.post_data_json
        route.fulfill(json={"stores": [stale]})
    page.route(url + ENDPOINT, more)
    nav.click()
    pager = panel.locator(".pmResults .pager")
    size = pager.locator("select[data-page-size]")
    jump = pager.locator("[data-jump]")

    def check_pager_alignment(stacked):
        # 量实际文本与控件，避免整行容器靠右但内部控件分散在两端。
        assert pager.evaluate("""(el, stacked) => {
            const rect = selector => el.querySelector(selector).getBoundingClientRect()
            const right = el.getBoundingClientRect().right - parseFloat(getComputedStyle(el).paddingRight)
            const count = document.createRange()
            count.selectNodeContents(el.querySelector('.inline').firstChild)
            const size = rect('[data-page-size]'), prev = rect('[data-page="-1"]'), next = rect('[data-page="1"]')
            if (Math.abs(next.right - right) > 1 || size.left - count.getBoundingClientRect().right > 24 ||
                next.left - prev.right - rect('[data-jump]').width > 48) return false
            return stacked ? size.bottom <= prev.top && Math.abs(size.right - right) <= 1 :
                Math.abs(size.top - prev.top) <= 1 && prev.left >= size.right && prev.left - size.right <= 24
        }""", stacked)

    expect(size).to_have_value("20")
    check_pager_alignment(stacked=False)
    assert size.evaluate("s=>Array.from(s.options, o=>o.value)") == ["10", "20", "50", "100", "200"]
    expect(rows).to_have_count(20)
    expect(rows.first).to_contain_text("试用商品 46")
    expect(rows.first.locator('[data-label="今日销量"]')).to_have_text("—")
    panel.locator('[data-page="1"]').click()
    expect(rows.first).to_contain_text("试用商品 26")
    jump.select_option("3")
    expect(rows).to_have_count(6)
    # 末页缩小每页数量，回到第一页，跳页选项随总页数变化。
    size.select_option("10")
    expect(jump).to_have_value("1")
    expect(jump.locator("option")).to_have_count(5)
    expect(rows).to_have_count(10)
    expect(rows.first).to_contain_text("试用商品 46")
    search.fill("试用商品")
    panel.locator('[data-status="100"]').click()
    panel.locator("[data-order]").select_option("stock")
    jump.select_option("5")
    expect(rows).to_have_count(2)
    size.select_option("20")
    expect(jump).to_have_value("1")
    expect(search).to_have_value("试用商品")
    expect(panel.locator('[data-status="100"]')).to_have_attribute("aria-pressed", "true")
    expect(panel.locator("[data-order]")).to_have_value("stock")
    expect(rows).to_have_count(20)
    expect(rows.first.locator(".pmName")).to_have_text("试用商品 5")
    for limit in ("50", "100", "200"):
        size.select_option(limit)
        expect(size).to_have_value(limit)
        expect(rows).to_have_count(42)
        expect(pager.locator('[data-page="-1"]')).to_be_disabled()
        expect(pager.locator('[data-page="1"]')).to_be_disabled()
    size.select_option("10")
    page.reload(wait_until="networkidle")
    expect(size).to_have_value("10")
    expect(rows).to_have_count(10)
    page.set_viewport_size({"width": 390, "height": 900})
    expect(jump).to_be_visible()
    check_pager_alignment(stacked=True)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert pager.evaluate("e=>e.scrollWidth <= e.clientWidth")
    pager.screenshot(path=shots / "monitor-pager-390.png", animations="disabled")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.unroute(url + ENDPOINT, more)
    staff = {"name": "Staff", "password": "TemporaryUser42"}
    assert post("/user", staff).ok
    assert post("/logout", {}).ok and post("/login", staff).ok
    for payload in ({}, single, {"targets": [single]}):
        assert post(ENDPOINT, payload).status == 403
    assert not errors, errors


def offline_site(tmp):
    """复制到测试目录，仅在副本替换采集器。真实 Node 服务、授权清单和浏览器参与传输。"""
    site = tmp / "site"
    site.mkdir()
    for pattern in ("*.mjs", "*.css", "app.js", "index.html", "catalog.json",
                    "platform-templates.json", "store_health.py"):
        for src in BASE.glob(pattern):
            shutil.copyfile(src, site / src.name)
    shutil.copytree(BASE / "assets", site / "assets")
    # 通过文件逐阶段放行，确保只有收到真实流式进度才能触发下一条，避免短暂停留造成误判。
    (site / "product_monitor.py").write_text('''
import json, os, sys, time
from pathlib import Path
from threading import Event, Thread

root = Path(__file__).parent
mode = (root / "mode").read_text() if (root / "mode").exists() else "single"
mall = sys.argv[1]
key = mode + "-" + mall
committing = Event()

def watch_input():
    try:
        os.read(0, 1)
    except OSError:
        pass
    if not committing.is_set():
        (root / (key + "-cancelled")).touch()
        os._exit(130)

if "--watch-input" in sys.argv:
    Thread(target=watch_input, daemon=True).start()

def emit(stage, signal, page=0, done=0, total=None, received=0, size=None):
    event = dict(stage=stage, page=page, done=done, total=total,
                 received=received, bytes=size, extra="PRIVATE_TEST_FIELD")
    print(json.dumps(event), file=sys.stderr, flush=True)
    gate = Path(__file__).with_name(signal)
    end = time.monotonic() + 15
    while not gate.exists():
        if time.monotonic() > end:
            raise TimeoutError
        time.sleep(.02)

print("PRIVATE_TEST_WARNING", file=sys.stderr, flush=True)
if mode != "single":
    # 每店独立等待放行，标记 stdin 关闭，检查前端中止是否真的到达后台采集进程。
    n = int(mall[-1])
    emit("identity", key + "-page")
    emit("page", key + "-finish", 1, 0, n, 1024*n, 4096)
    rows = [dict(id=str(730000+i), skc=str(740000+i), name="批次新品 "+mall,
                 category="配件", status=100, week=n, total=n, skus=[]) for i in range(n)]
    committing.set()
    print(json.dumps(dict(state="limited") if mode == "limited" and n == 2 else dict(state="ok", rows=rows)))
    sys.exit(0)

emit("identity", "start")
emit("page", "second", 1, 0, None, 65536)
emit("page", "restart", 2, 500, 900, 524288, 1048576)
emit("restart", "retry")
emit("page", "verify", 1, 0, None, 65536)
emit("verify", "save", 2, 900, 900)
emit("saving", "finish", 2, 900, 900)
rows = [dict(id=str(710000+n), skc=str(720000+n), name="实时商品 "+str(n),
             category="车饰", status=100, week=n, total=3*n, skus=[]) for n in range(1, 901)]
committing.set()
print(json.dumps(dict(state="ok", rows=rows)))
''', encoding="utf-8")
    return site


def check_stream(page, url, site):
    panel = page.locator(".monitor")
    live = panel.locator(".pmLive")
    first = next(iter(SHOPS))
    with page.expect_response(lambda r: r.url == url + ENDPOINT and
                              r.request.post_data_json.get("storeId") == first) as pending:
        panel.locator(f'[data-read="{first}"]').click()
    response = pending.value
    assert response.request.headers["accept"] == STREAM
    assert response.headers["content-type"].startswith(STREAM)
    expect(live).to_contain_text(SHOPS[first])
    expect(live).to_contain_text("授权")
    assert cumulative_progress(panel) == 0
    (site / "start").touch()
    expect(live).to_contain_text(re.compile(r"第\s*1\s*页"))
    first_page = cumulative_progress(panel)
    assert 0 < first_page < 100
    (site / "second").touch()
    expect(live).to_contain_text(re.compile(r"第\s*2\s*页"))
    expect(live).to_contain_text(re.compile(r"500\s*/\s*900\s*款"))
    expect(live).to_contain_text(re.compile(r"(?:KB|KiB|MB|MiB)", re.I))
    expect(live).to_contain_text(re.compile(r"[1-9]\d*\s*秒"))
    second_page = cumulative_progress(panel)
    assert first_page < second_page < 100
    page.screenshot(path=BASE / "preview" / "monitor-reading.png", full_page=True, animations="disabled")
    page.set_viewport_size({"width": 390, "height": 900})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.set_viewport_size({"width": 1440, "height": 900})
    (site / "restart").touch()
    expect(live).to_contain_text("重新读取")
    assert cumulative_progress(panel) == second_page
    (site / "retry").touch()
    expect(live).to_contain_text("第 1 页")
    assert cumulative_progress(panel) == second_page
    (site / "verify").touch()
    expect(live).to_contain_text(re.compile("归属|核验商品|核对商品|校验商品"))
    verifying = cumulative_progress(panel)
    assert second_page < verifying < 100
    (site / "save").touch()
    expect(live).to_contain_text("保存")
    assert verifying < cumulative_progress(panel) < 100
    expect(panel.locator(".pmProducts tbody tr")).to_have_count(7)
    (site / "finish").touch()
    expect(panel.locator("[data-read-all]")).to_be_enabled()
    expect(panel.locator(".pmProducts tbody tr").first).to_contain_text("实时商品 900")
    expect(live).to_be_hidden()
    assert cumulative_progress(panel) == 100
    text = response.text()
    assert "PRIVATE_TEST" not in text
    events = [json.loads(line) for line in text.splitlines()]
    assert [e["progress"]["stage"] for e in events[:-1]] == [
        "identity", "page", "page", "restart", "page", "verify", "saving"]
    assert len(events[-1]["store"]["products"]) == 900
    page.reload(wait_until="networkidle")
    expect(panel.locator(".pmProducts tbody tr").first).to_contain_text("实时商品 900")


def check_batch(page, url, site, db, version):
    """一条批量流控制多家临时店铺，按测试指定的顺序返回结果。限流放在最后。"""
    first, second, third, expired = SHOPS
    panel = page.locator(".monitor")
    rows = panel.locator(".pmProducts tbody tr")
    live = panel.locator(".pmLive")
    read_all = panel.locator("[data-read-all]")
    for mode in ("picked", "all", "stop", "limited"):
        seed(db, version)
        (site / "mode").write_text(mode)
        page.reload(wait_until="networkidle")
        expect(rows).to_have_count(7)
        expect(panel.locator(f'input[data-pick="{expired}"]:enabled')).to_have_count(0)
        targets = (first, third) if mode == "picked" else (first, second, third)
        if mode == "picked":
            for sid in reversed(targets):
                panel.locator(f'input[data-pick="{sid}"]').check()
        with page.expect_response(lambda r: r.url == url + ENDPOINT and
                                  "targets" in r.request.post_data_json) as pending:
            read_all.click()
        response = pending.value
        assert response.request.headers["accept"] == STREAM
        assert response.headers["content-type"].startswith(STREAM)
        payload = response.request.post_data_json
        assert set(payload) == {"targets"}
        assert sorted(payload["targets"], key=lambda t: t["storeId"]) == [
            dict(storeId=sid, updated=version) for sid in targets
        ]
        # 全部进程先进入身份校验，再逐个进入第一页，后启动的店先返回。
        expect(live).to_have_count(len(targets))
        for sid in targets:
            expect(live.filter(has_text=SHOPS[sid])).to_contain_text("授权")
        previous = cumulative_progress(panel)
        assert previous == 0
        for sid in reversed(targets):
            (site / f"{mode}-{sid}-page").touch()
            expect(live.filter(has_text=SHOPS[sid])).to_contain_text(
                re.compile(rf"0\s*/\s*{sid[-1]}\s*款"))
            current = cumulative_progress(panel)
            assert previous <= current < 100
            previous = current
        assert previous > 0
        if mode == "picked":
            # 已选两店开始读页后，再单独追加第三家。扩充分母时，进度应保留原值。
            panel.locator(f'[data-read="{second}"]').click()
            expect(live.filter(has_text=SHOPS[second])).to_contain_text("授权")
            assert cumulative_progress(panel) == previous
            (site / f"{mode}-{second}-page").touch()
            (site / f"{mode}-{second}-finish").touch()
            expect(live).to_have_count(2)
            assert previous < cumulative_progress(panel) < 100
            previous = cumulative_progress(panel)
        finished = [third] if mode in ("stop", "limited") else list(reversed(targets))
        for i, sid in enumerate(finished, 1):
            (site / f"{mode}-{sid}-finish").touch()
            expect(rows.filter(has_text="批次新品 " + sid)).to_have_count(int(sid[-1]))
            expect(live).to_have_count(len(targets) - i)
            if i < len(targets):
                current = cumulative_progress(panel)
                assert previous < current < 100
                previous = current
            if mode == "all" and i == 1:
                page.screenshot(path=BASE / "preview" / "monitor-batch.png", full_page=True, animations="disabled")

        if mode == "stop":
            panel.locator("[data-stop]").click()
        if mode == "limited":
            (site / f"{mode}-{second}-finish").touch()
            expect(panel.locator(".pmShops")).to_contain_text("平台限流")
        expect(live).to_have_count(0)
        expect(read_all).to_be_enabled()
        if mode in ("picked", "all"):
            assert cumulative_progress(panel) == 100
        if mode == "stop":
            assert cumulative_progress(panel) == previous
        if mode != "stop":
            body = response.text()
            assert "PRIVATE_TEST" not in body
            events = [json.loads(line) for line in body.splitlines()]
            assert {e["storeId"] for e in events if "progress" in e} == set(targets)
            assert [e["store"]["id"] for e in events if "store" in e] == (
                finished + ([second] if mode == "limited" else []))
            assert events[-1]["complete"] and bool(events[-1].get("limited")) == (mode == "limited")
        if mode in ("stop", "limited"):
            # 只有已成功完成的第三店替换了本地数据。其他正在读取的子进程必须收到取消信号。
            for sid in ((first, second) if mode == "stop" else (first,)):
                marker = site / f"{mode}-{sid}-cancelled"
                deadline = time.monotonic() + 5
                while not marker.exists() and time.monotonic() < deadline:
                    page.wait_for_timeout(20)
                assert marker.exists(), f"{sid} 未收到取消信号"
            if mode == "stop":
                assert cumulative_progress(panel) == previous
            page.reload(wait_until="networkidle")
            expect(rows.filter(has_text="批次新品 " + third)).to_have_count(3)
            expect(rows.filter(has_text="后备箱")).to_have_count(1)
            expect(rows.filter(has_text="桌布")).to_have_count(1)


def check_monitor_only(page, url, site, db, version):
    page.set_default_timeout(8000)
    page.goto(url, wait_until="networkidle")
    page.fill("[name=account]", "Admin")
    page.fill("[name=pwd]", "TemporaryUI42")
    page.locator("[type=submit]").click()
    expect(page.locator(".pmProducts tbody tr")).to_have_count(7)
    expect(page.locator("nav button")).to_have_count(1)
    expect(page.locator(".monitor [data-act=nav]")).to_have_count(0)
    headers = {"Origin": url, "Content-Type": "application/json"}
    state = page.request.post(url + "/state", headers=headers, data="{}").json()
    assert set(state) == {"ready", "user", "productMonitor", "monitorOnly"}
    for endpoint in ("/store-health", "/listed", "/user", "/setup", "/draft", "/assign"):
        assert page.request.post(url + endpoint, headers=headers, data="{}").status == 404
    assert page.request.get(url + "/template").status == 404
    page.locator('[data-act="help"]').click()
    expect(page.locator("#dialog")).to_contain_text("商品监控数据口径")
    page.keyboard.press("Escape")
    check_stream(page, url, site)
    check_batch(page, url, site, db, version)
    page.locator('[data-act="logout"]').click()
    expect(page.locator("input[name=account]")).to_be_visible()
    assert page.request.post(url + ENDPOINT, headers=headers, data="{}").status == 403


def run(tmp, monitor_only=False):
    db = tmp / "test.sqlite"
    Path(str(db) + ".images.txt").write_text(str(tmp), encoding="utf-8")
    with patch.dict(os.environ, LOCALAPPDATA=str(tmp)):
        if not monitor_only:
            temu_sessions.save_account("demo", {sid: "mallid=" + sid for sid in SHOPS}, names=SHOPS)
        version = temu_sessions.inventory()[0]["updated"]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    env = dict(os.environ, TEST_DB=db.as_uri(), PORT=str(port), LOCALAPPDATA=str(tmp))
    args = ["node", "server.mjs"]
    if monitor_only:
        args.append("--monitor-only")
    site = offline_site(tmp) if monitor_only else BASE
    server = subprocess.Popen(args, cwd=site, env=env)
    try:
        for _ in range(80):
            try:
                urlopen(url, timeout=.5).close()
                break
            except OSError:
                time.sleep(.1)
        else:
            raise RuntimeError("测试服务未启动")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                if monitor_only:
                    check_monitor_only(page, url, site, db, version)
                    print("PASS: monitor-only access, live NDJSON, selection, concurrent shops, abort and rate limit")
                else:
                    check(page, url, db, version)
                    print("PASS: permissions, snapshots, filters, details, layouts, concurrent single reads, partial errors")
            finally:
                browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        run(Path(directory))
        run(Path(directory), monitor_only=True)
