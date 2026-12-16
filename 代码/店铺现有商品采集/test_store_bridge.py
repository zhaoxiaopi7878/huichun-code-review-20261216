"""Offline tests for the extension's allowlist and automatic post-login update."""
import json
from pathlib import Path
import runpy

import pytest

import login_stores as login
import temu_sessions as vault


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    vault.save_account("demo", {"12": "sid=BEFORE; mallid=12", "21": "sid=BEFORE; mallid=21"},
                       owner="owner", profile="1" * 32)
    return runpy.run_path(str(Path(__file__).parent / "汇纯店铺同步" / "bridge.py"))["dispatch"]


def test_only_inventories_and_approved_actions(bridge, monkeypatch):
    def reject(*args, **kwargs):
        raise AssertionError("Unexpected login or automated password submission")
    monkeypatch.setattr(login, "manage", reject)
    for request in [
        None, {}, {"op": "login", "alias": "demo"}, {"op": "renew", "alias": "demo"},
        {"op": "bind", "alias": "unknown"}, {"op": "refresh", "alias": "demo", "args": "--renew"},
        {"op": "list", "path": "ignored"}, {"op": "bind", "alias": ["demo"]},
    ]:
        assert bridge(request) == {"state": "invalid"}
    info = bridge({"op": "list"})
    assert info["state"] == "saved"
    assert set(info["accounts"][0]) == {"alias", "stores", "updated"}
    assert set(info["accounts"][0]["stores"][0]) == {"id", "name"}
    assert "sid=" not in json.dumps(info)


def test_login_window_flow_rotates_when_verified(bridge, monkeypatch, capsys):
    calls = []
    def open_browser(profile, *, wait_close):
        assert wait_close
        calls.append("window")
    def sync(profile, metadata, owner, timeout):
        assert owner == "owner" and profile == "1" * 32
        calls.append("sync")
        metadata.update(owner=owner, names={"12": "店铺甲", "21": "店铺乙"})
        print("mock private log")
        return {"12": "sid=AFTER; mallid=12", "21": "sid=AFTER; mallid=21"}
    monkeypatch.setattr(login, "open_account", open_browser)
    monkeypatch.setattr(login, "sync_profile", sync)
    reply = bridge({"op": "bind", "alias": "demo"})
    assert calls == ["window", "sync"] and reply["state"] == "synced"
    assert all("AFTER" in v for v in vault.load_pool().values())
    assert "AFTER" not in json.dumps(reply) and not capsys.readouterr().out
    assert bridge({"op": "refresh", "alias": "demo"})["state"] == "synced"
    assert calls == ["window", "sync", "sync"]


@pytest.mark.parametrize("exc,state", [(login.NeedsLogin("private"), "expired"),
    (login.NeedsUser("private"), "verify"), (login.LoginError("HTTP 403 private"), "denied"),
    (login.LoginError("private"), "failed")])
def test_no_retry_and_no_secret_on_failure(bridge, monkeypatch, exc, state):
    before = vault.pool_path().read_bytes()
    attempts = []
    def fail(*args):
        attempts.append(1)
        raise exc
    monkeypatch.setattr(login, "check_online", fail)
    result = bridge({"op": "check", "alias": "demo"})
    assert result["state"] == state and attempts == [1]
    assert "private" not in json.dumps(result)
    assert vault.pool_path().read_bytes() == before
