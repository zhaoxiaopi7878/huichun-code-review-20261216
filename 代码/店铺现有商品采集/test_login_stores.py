"""离线测试。Edge 的全部请求在测试进程内响应，使用虚构登录和临时加密文件。"""
import json
import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import login_stores as login
import temu_sessions as vault


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    path = tmp_path / "sessions.sqlite3"
    monkeypatch.setattr(vault, "pool_path", lambda: path)
    monkeypatch.setattr(login, "pool_path", lambda: path)
    return path


def test_rejection_hides_private_data_and_stops(capsys):
    feedback = login.LoginFeedback()
    response = SimpleNamespace(
        url=login.LOGIN + "?state=PRIVATE", status=200, request=SimpleNamespace(resource_type="xhr"),
        json=lambda: {"errorCode": 40002, "errorMsg": "账号异常，无法登录 test@example.org 13311112222",
                      "result": {"cookie": "PRIVATE"}})
    feedback.observe(response)
    with pytest.raises(login.LoginError, match="40002"):
        feedback.check(None)
    output = capsys.readouterr().out
    assert "HTTP 200" in output and "40002" in output and "账号异常" in output
    assert all(word not in output for word in ("example", "PRIVATE", "13311112222"))


def test_reject_foreign_page_and_unrelated_responses():
    field = Mock()
    page = SimpleNamespace(url=login.LOGIN + ".untrusted")
    with pytest.raises(login.LoginError):
        login.submit(page, field, field, "test@example.org", "dummy")
    field.fill.assert_not_called()
    for url in ("https://invalid.example/login", login.ACCOUNT, login.URL):
        response = SimpleNamespace(url=url, request=SimpleNamespace(resource_type="xhr"), json=Mock())
        login.LoginFeedback().observe(response)
        response.json.assert_not_called()


@pytest.mark.parametrize("rows", [[], [{}], [{"mallId": 10}, {"mallId": "10"}],
                                  [{"mallId": "9; mallid=10"}], [None]])
def test_mall_list_requires_unique_numeric_ids(rows, monkeypatch):
    monkeypatch.setattr(login, "result", lambda *_: {"mallList": rows})
    with pytest.raises(login.LoginError):
        login.identity("mallid=10")


def test_reject_session_changed_mid_verification(monkeypatch):
    monkeypatch.setattr(login, "identity", lambda _: ("new", ["10"]))
    with pytest.raises(login.LoginError, match="账号"):
        login.verify_store("mallid=10", "10", "old", ["10"])
    monkeypatch.setattr(login, "result", Mock(side_effect=[
        {"pageItems": [{"productId": 3}]}, {"supplierId": 20}]))
    with pytest.raises(login.LoginError, match="所属店铺"):
        login.verify_store("mallid=10", "10", "new", ["10"])
    context = SimpleNamespace(cookies=lambda urls: [{"name": "mallid", "value": "20"}])
    with pytest.raises(login.LoginError, match="匹配"):
        login.store_cookie(context, "10")


def test_diagnostic_only_and_failure_keep_previous_file(isolated, monkeypatch):
    isolated.write_bytes(b"old")
    monkeypatch.setattr(sys, "argv", ["login_stores.py", "--diagnose"])
    monkeypatch.setattr(login, "login", Mock(return_value=None))
    assert login.main() == 0
    login.login.assert_called_once_with(300, True)
    monkeypatch.setattr(sys, "argv", ["login_stores.py"])
    monkeypatch.setattr(login, "login", Mock(side_effect=login.LoginError("40002")))
    assert login.main() == 1
    assert isolated.read_bytes() == b"old"


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
def test_pool_atomic_encryption(isolated, monkeypatch):
    sample = {"10": "sid=TEST_1; mallid=10", "20": "sid=TEST_2; mallid=20"}
    vault.save_pool(sample)
    original = isolated.read_bytes()
    assert b"TEST" not in original and b"mallid=" not in original
    assert vault.load_pool() == sample
    with pytest.raises(ValueError):
        vault.save_pool({"10": "sid=foo; mallid=10; mallid=11"})
    with monkeypatch.context() as m:
        # Fail after the first row was updated, before the batch can commit.
        real = vault._seal
        def fail_second(row):
            if row[1] == "20":
                raise PermissionError
            return real(row)
        m.setattr(vault, "_seal", fail_second)
        with pytest.raises(PermissionError):
            vault.save_pool({"10": "sid=next; mallid=10", "20": sample["20"]})
    assert isolated.read_bytes() == original and vault.load_pool() == sample
    assert set(isolated.parent.iterdir()) == {isolated, isolated.with_suffix(".lock")}
    isolated.write_bytes(original[:len(original)//2])
    with pytest.raises(ValueError):
        vault.load_pool()


def test_migrate_then_rotate(isolated, monkeypatch):
    old = isolated.with_suffix(".dpapi")
    first = {"pool": {"10": "sid=TEMP_OLD; mallid=10"}, "owner": "u1", "profile": "profile",
             "names": {"10": "旧店"}, "updated": "2026-12-01"}
    old.write_bytes(vault._protect(json.dumps({"version": 2, "accounts": {"a": first}}).encode()))
    with monkeypatch.context() as m:
        m.setattr(Path, "replace", Mock(side_effect=PermissionError))
        with pytest.raises(PermissionError):
            vault.accounts()
    assert old.exists() and not isolated.exists()
    assert vault.accounts() == {"a": first} and not old.exists()
    vault.save_account("b", {"22": "sid=OTHER; mallid=22"}, owner="u2")
    second = {"10": "sid=TEMP_NEW; mallid=10", "90071992547409931": "mallid=90071992547409931"}
    vault.save_account("a", second, owner="u1", names={"10": "新店"}, expected=first["updated"])
    assert vault.load_pool("a") == second
    assert vault.load_pool("b") == {"22": "sid=OTHER; mallid=22"}
    with pytest.raises(ValueError, match="其他任务"):
        vault.save_account("a", first["pool"], owner="u1", expected=first["updated"])
    with pytest.raises(ValueError, match="其他账号"):
        vault.save_account("b", {"22": "mallid=22", "10": "mallid=10"}, owner="u2")
    assert vault.load_pool("a") == second and "OTHER" in vault.load_pool("b")["22"]
    assert b"TEMP_" not in isolated.read_bytes()
    with monkeypatch.context() as m:
        m.setattr(vault, "_unseal", Mock(side_effect=AssertionError))
        view = vault.inventory()
        assert view[0]["stores"] == [{"id": "10", "name": "新店"}, {"id": "90071992547409931", "name": ""}]
        assert "sid=" not in json.dumps(view)
    vault.save_account("a", {"10": "mallid=10"}, owner="u1")
    assert set(vault.load_pool()) == {"10", "22"}
    with sqlite3.connect(isolated) as db:
        assert db.execute("SELECT count(*) FROM store_sessions WHERE mall_id='10'").fetchone() == (1,)
        db.execute("UPDATE store_sessions SET sealed_session=(SELECT sealed_session FROM store_sessions WHERE mall_id='22') WHERE mall_id='10'")
    db.close()
    with pytest.raises(ValueError, match="不匹配"):
        vault.accounts()


def test_legacy_mall_conflict_does_not_remove_old_file(isolated):
    old = isolated.with_suffix(".dpapi")
    record = {"pool": {"10": "mallid=10"}, "owner": "", "names": {}, "updated": ""}
    old.write_bytes(vault._protect(json.dumps({"version": 2, "accounts": {"a": record, "b": record}}).encode()))
    with pytest.raises(ValueError, match="其他账号"):
        vault.accounts()
    assert old.is_file() and not isolated.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
@pytest.mark.parametrize("flags", [[], ["--saved-login"]])
def test_saved_login_works_across_tools(tmp_path, monkeypatch, capsys, flags):
    import collect_stores
    import download_images

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "temu-upload"))
    import save_drafts

    sample = {"10": "sid=MOCK_A; mallid=10", "20": "sid=MOCK_B; mallid=20"}
    vault.save_account("demo", sample)
    assert save_drafts.seller.load_pool() == sample
    monkeypatch.setenv("TEMU_COOKIE", "UNUSED_SENTINEL")
    monkeypatch.setattr(sys, "argv", ["login_stores.py", "--list"])
    assert login.main() == 0

    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(collect_stores.subprocess, "run", run)
    monkeypatch.setattr(sys, "argv", ["collect_stores.py", *flags, "--excel-only",
                                      "--output-dir", str(tmp_path / "work")])
    assert collect_stores.main() == 0
    calls = run.call_args_list
    assert {c.args[0][c.args[0].index("--store-id")+1] for c in calls} == set(sample)
    for c in calls:
        assert c.args[0][c.args[0].index("--account")+1] == "demo"
        assert "TEMU_COOKIE" not in c.kwargs["env"]
        assert "MOCK_" not in str(c.args[0])
        assert not any(value in c.kwargs["env"].values() for value in sample.values())

    for mall in sample:
        (tmp_path / (mall + ".xlsx")).touch()
    reader = Mock(return_value={"待授权": 0, "失败": 0})
    monkeypatch.setattr(download_images, "process_book", reader)
    monkeypatch.setattr(download_images, "excel_python", lambda: sys.executable)
    monkeypatch.setattr(sys, "argv", ["download_images.py", str(tmp_path), *flags,
                                      "--library", str(tmp_path / "images")])
    assert download_images.main() == 0
    assert {c.args[0].stem: c.args[4]["Cookie"] for c in reader.call_args_list} == sample
    assert "MOCK_" not in capsys.readouterr().out


def fake_seller(opener, req):
    mall = req.get_header("Mallid")
    assert f"mallid={mall}" in req.get_header("Cookie")
    if req.full_url == login.ACCOUNT:
        result = {"accountId": 5, "mallList": [{"mallId": 10}, {"mallId": "20"}]}
    elif req.full_url == login.URL:
        assert json.loads(req.data) == {"page": 1, "pageSize": 1}
        result = {"pageItems": [{"productId": 99}]} if mall == "10" else {"pageItems": [], "total": 0}
    else:
        assert req.full_url == login.DETAIL and mall == "10"
        result = {"supplierId": 10}
    return {"success": True, "result": result}


@pytest.mark.skipif(os.name != "nt", reason="Windows Edge")
@pytest.mark.parametrize("email,blocked", [(True, False), (False, True)])
def test_offline_browser_flow(email, blocked, monkeypatch, capsys):
    from playwright.sync_api import sync_playwright

    monkeypatch.setattr(login, "read_seller_json", fake_seller)
    submissions = []
    authorized = False

    def fixture(route):
        nonlocal authorized
        url = route.request.url
        if url == login.GOODS and not authorized:
            route.fulfill(content_type="text/html; charset=utf-8",
                          body='<script>history.replaceState(null, "", "/auth/test")</script>'
                               f'<div>中国地区</div><a target="_blank" href="{login.LOGIN}">商家中心</a>')
        elif url == login.LOGIN:
            route.fulfill(content_type="text/html; charset=utf-8", body="""
                <button onclick="document.querySelector('input').placeholder='仅支持子账号邮箱登录'">邮箱登录</button>
                <input placeholder="手机号码"><input type="password" placeholder="密码">
                <label><input type="checkbox"><span>您授权您的账号ID和店铺名称在卖家中心各板块共享，并已阅读并同意</span>
                《账号使用须知》《隐私政策》</label>
                <button onclick="fetch('/login', {method:'POST'}).then(r=>r.json()).then(d=>{
                  if (d.success) location.href='""" + login.GOODS + """'
                })">授权登录</button>""")
        elif url.endswith("/login") and route.request.method == "POST":
            submissions.append(1)
            authorized = not blocked
            route.fulfill(json={"success": True} if authorized else
                          {"success": False, "errorCode": 40002, "errorMsg": "账号异常，无法登录"})
        elif url == login.GOODS:
            route.fulfill(content_type="text/html", body="""<script>
              const selected=localStorage.getItem("agentseller-mall-info-id") || '10';
              document.cookie="mallid="+selected+"; path=/";
              document.cookie="sid=mock_"+selected+"; path=/";
            </script>""")
        else:
            route.abort()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        try:
            ctx = browser.new_context(service_workers="block")
            ctx.route("**/*", fixture)
            form = login.open_form(ctx, email)
            login.authorize(form[0])
            feedback = login.LoginFeedback()
            ctx.on("response", feedback.observe)
            login.submit(*form, "test@example.org" if email else "13000000000", "TEST_ONLY")
            if blocked:
                with pytest.raises(login.LoginError, match="40002"):
                    login.diagnose(ctx, feedback)
            else:
                page, mall = login.wait_for_store(ctx, 10, feedback=feedback)
                pool = login.collect_sessions(ctx, page, mall)
                assert list(pool) == ["10", "20"]
                assert all("sid=mock_" + store in value for store, value in pool.items())
                assert all("TEST_ONLY" not in cookie for cookie in pool.values())
        finally:
            browser.close()
    assert submissions == [1]
    log = capsys.readouterr().out
    assert "mock_" not in log and "TEST_ONLY" not in log

def test_business_reads_fail_closed_without_database(isolated, monkeypatch):
    monkeypatch.setenv("TEMU_COOKIE", "mallid=10")
    previous = isolated.with_suffix(".dpapi")
    previous.write_bytes(b"untouched")
    for read in (vault.store_index, vault.load_pool):
        with pytest.raises(ValueError, match="加密店铺数据库"):
            read()
    assert not isolated.exists() and previous.read_bytes() == b"untouched"


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
def test_business_reads_only_required_stores(isolated, monkeypatch):
    vault.save_account("a", {"10": "mallid=10", "11": "mallid=11"})
    vault.save_account("b", {"20": "mallid=20"})
    original = isolated.read_bytes()
    spy = Mock(wraps=vault._unseal)
    monkeypatch.setattr(vault, "_unseal", spy)
    assert vault.store_index("a") == {"10": "a", "11": "a"}
    assert not spy.called
    assert vault.load_pool(targets={"11"}) == {"11": "mallid=11"}
    assert spy.call_count == 2  # One account record and just the requested store.
    with pytest.raises(ValueError, match="目标店铺"):
        vault.load_pool("a", {"20"})
    with pytest.raises(ValueError, match="目标店铺"):
        vault.load_pool("a", {"10", "99"})
    assert isolated.read_bytes() == original


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
def test_single_store_ignores_plaintext_and_requires_unambiguous_target(isolated, tmp_path, monkeypatch):
    import collect
    vault.save_account("team", {"10": "mallid=10", "20": "mallid=20"})
    monkeypatch.setenv("TEMU_COOKIE", "mallid=99")
    collect_store = Mock()
    monkeypatch.setattr(collect, "collect_store", collect_store)
    args = ["collect.py", "--excel-only", "--account", "team", "--output-dir", str(tmp_path / "work")]
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit):
        collect.main()
    collect_store.assert_not_called()
    monkeypatch.setattr(sys, "argv", args + ["--store-id", "20"])
    collect.main()
    assert collect_store.call_args.args[2]["mallid"] == "20"
    monkeypatch.setattr(sys, "argv", args + ["--store-id", "99"])
    with pytest.raises(ValueError, match="目标店铺"):
        collect.main()
    assert collect_store.call_count == 1


def test_public_images_skip_db_and_retired_inputs_are_rejected(tmp_path, monkeypatch):
    import collect_stores
    import download_images
    for entry, argv in [
        (collect_stores.main, ["collect_stores.py", "old.txt"]),
        (download_images.main, ["download_images.py", str(tmp_path), "--cookie-file", "old.txt"]),
    ]:
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as exc:
            entry()
        assert exc.value.code == 2
    reader = Mock(return_value={"待授权": 0, "失败": 0})
    monkeypatch.setattr(download_images, "process_book", reader)
    monkeypatch.setattr(download_images, "excel_python", lambda: sys.executable)
    monkeypatch.setattr(download_images, "load_pool", Mock(side_effect=AssertionError))
    (tmp_path / "20.xlsx").touch()
    monkeypatch.setattr(sys, "argv", ["download_images.py", str(tmp_path), "--public-only",
                                      "--library", str(tmp_path / "images")])
    assert download_images.main() == 0 and reader.call_args.args[4] == {}
