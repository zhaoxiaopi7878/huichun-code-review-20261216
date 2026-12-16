#!/usr/bin/env python
"""Cookie 同步服务：把浏览器扩展导出的登录 Cookie 写入 MySQL 与 cookie_pool.py。

设计要点
--------
* 仅监听 127.0.0.1，不对外暴露；只接受扩展来源的跨域请求。
* 文件侧用 ast 定位 ``"cookie"`` 字符串字面量的精确字符区间做替换，
  不会碰到注释、店铺名、空行、BOM 或其它条目。
* 写前备份到 ``_cookie_pool_backup/``，写入走临时文件 + os.replace 原子替换。
* 写后重新解析并校验该店铺的 cookie 取值，不一致就放弃写入。
* 日志只记录长度与哈希前缀，不落 cookie 明文。

用法::

    python cookie_sync_server.py            # 启动服务
    python cookie_sync_server.py --check    # 只做自检（文件/数据库/表）
    python cookie_sync_server.py --port 8766
"""

from __future__ import annotations

import ast
import argparse
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
# 可用 COOKIE_SYNC_CONFIG 指向另一份配置（测试/多环境用）
CONFIG_PATH = Path(os.environ.get("COOKIE_SYNC_CONFIG") or (BASE_DIR / "config.json")).resolve()
LOG_PATH = BASE_DIR / "sync.log"

STORE_ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,64}$")
MALLID_IN_COOKIE_RE = re.compile(r"(?:^|;\s*)mall_?id=(\d{5,})", re.I)
SHOP_NAME_RE = r'"shop_id"\s*:\s*"%s"[^\n]*##\s*店铺名称[：:]\s*([^\n]*)'

log = logging.getLogger("cookie-sync")


# --------------------------------------------------------------------------
# 配置
# --------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "host": "127.0.0.1",
    "port": 8765,
    "cookie_pool_path": "../../temu-upload/商品上架草稿箱代码/cookie_pool.py",
    "auto_append_store": True,
    "backup_keep": 10,
    # 权威落点：采集项目已有的 DPAPI 加密店铺库（%LOCALAPPDATA%\temu-upload\seller-stores.sqlite3）
    "session_db": {
        "enabled": True,
        "module_dir": "../../代码/店铺现有商品采集",
        "default_alias": "temu01",
        "write_file": False,
    },
    "mysql": {
        "client": "C:/Program Files/MySQL/MySQL Server 8.0/bin/mysql.exe",
        "login_path": "product-admin",
        "database": "product_center",
        "table": "shop_session_sync",
    },
}


def load_config() -> dict:
    if CONFIG_PATH.exists():
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    else:
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    merged = json.loads(json.dumps(DEFAULT_CONFIG))
    merged.update(cfg)
    merged["mysql"] = {**DEFAULT_CONFIG["mysql"], **cfg.get("mysql", {})}
    merged["session_db"] = {**DEFAULT_CONFIG["session_db"], **cfg.get("session_db", {})}
    return merged


CFG = load_config()


def pool_path() -> Path:
    raw = Path(str(CFG["cookie_pool_path"]))
    return (raw if raw.is_absolute() else (BASE_DIR / raw)).resolve()


def backup_dir() -> Path:
    return pool_path().parent / "_cookie_pool_backup"


# --------------------------------------------------------------------------
# MySQL（沿用 mysql CLI + login-path，不引入新依赖）
# --------------------------------------------------------------------------

def _mysql_client() -> str:
    configured = str(CFG["mysql"].get("client") or "")
    if configured and Path(configured).exists():
        return configured
    found = shutil.which("mysql")
    if found:
        return found
    raise RuntimeError("找不到 mysql 客户端，请在 config.json 的 mysql.client 里指定完整路径")


def mysql_escape(value: str) -> str:
    """用十六进制字面量传值，彻底绕开引号/反斜杠转义问题。"""
    return "CONVERT(X'%s' USING utf8mb4)" % str(value).encode("utf-8").hex()


def mysql_run(sql: str) -> str:
    m = CFG["mysql"]
    cmd = [
        _mysql_client(),
        f"--login-path={m['login_path']}",
        f"--database={m['database']}",
        "--default-character-set=utf8mb4",
        "--batch", "--raw", "--skip-column-names", "--binary-mode",
        "--connect-timeout=5",
    ]
    proc = subprocess.run(cmd, input=sql.encode("utf-8"), capture_output=True)
    if proc.returncode:
        err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        brief = err[-1] if err else f"exit {proc.returncode}"
        raise RuntimeError(f"MySQL 操作失败：{brief[:200]}")
    return proc.stdout.decode("utf-8", "replace").rstrip("\r\n")


def ensure_table() -> None:
    table = CFG["mysql"]["table"]
    mysql_run(f"""
CREATE TABLE IF NOT EXISTS `{table}` (
  store_id      VARCHAR(64)  NOT NULL COMMENT '店铺 ID（mallid）',
  alias         VARCHAR(64)  NULL     COMMENT '加密店铺库中的账号别名',
  cookie_len    INT UNSIGNED NOT NULL,
  cookie_sha256 CHAR(64)     NOT NULL COMMENT '只用于判断是否变化',
  source        VARCHAR(24)  NOT NULL DEFAULT 'extension',
  synced_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (store_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
  COMMENT='Cookie 同步留痕；不含 Cookie 原文，原文只在本机 DPAPI 加密库'
""")


def db_rows() -> dict:
    """{store_id: {shop_name, cookie_len, sha, synced_at}}"""
    table = CFG["mysql"]["table"]
    out = mysql_run(
        f"SELECT store_id, IFNULL(alias,''), cookie_len, cookie_sha256, "
        f"DATE_FORMAT(synced_at,'%Y-%m-%d %H:%i:%s') FROM `{table}`"
    )
    rows = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 5:
            continue
        rows[parts[0]] = {
            "alias": parts[1],
            "cookie_len": int(parts[2] or 0),
            "sha": parts[3],
            "synced_at": parts[4],
        }
    return rows


def db_upsert(store_id: str, alias: str | None, cookie: str, sha: str, source: str) -> None:
    """只记录长度与哈希，不写 Cookie 原文。"""
    table = CFG["mysql"]["table"]
    mysql_run(f"""
INSERT INTO `{table}` (store_id, alias, cookie_len, cookie_sha256, source, synced_at)
VALUES ({mysql_escape(store_id)}, {mysql_escape(alias or '')}, {len(cookie)},
        {mysql_escape(sha)}, {mysql_escape(source)}, NOW())
ON DUPLICATE KEY UPDATE alias = VALUES(alias), cookie_len = VALUES(cookie_len),
  cookie_sha256 = VALUES(cookie_sha256), source = VALUES(source), synced_at = NOW()
""")


# --------------------------------------------------------------------------
# DPAPI 加密店铺库（复用采集项目自己的实现，加密格式与校验完全一致）
# --------------------------------------------------------------------------

_SESS = None


def sessions_mod():
    """惰性导入 temu_sessions。未启用时返回 None。"""
    global _SESS
    if _SESS is not None:
        return _SESS or None
    cfg = CFG.get("session_db") or {}
    if not cfg.get("enabled"):
        _SESS = False
        return None
    raw = Path(str(cfg.get("module_dir") or ""))
    mod_dir = (raw if raw.is_absolute() else (BASE_DIR / raw)).resolve()
    if not (mod_dir / "temu_sessions.py").is_file():
        raise RuntimeError(f"session db module not found: {mod_dir}")
    if str(mod_dir) not in sys.path:
        sys.path.insert(0, str(mod_dir))
    import temu_sessions  # noqa: PLC0415

    _SESS = temu_sessions
    return _SESS


def session_path():
    mod = sessions_mod()
    if mod is None:
        return None
    path = mod.pool_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def session_accounts() -> dict:
    """{alias: {owner, names, profile, updated, pool{mall: cookie}}}，只在内存中解密。"""
    mod = sessions_mod()
    if mod is None:
        return {}
    session_path()
    try:
        return mod.accounts()
    except ValueError as exc:
        log.warning("read session db failed: %s", exc)
        return {}


def session_store_map() -> dict:
    """{mall: {alias, cookie, name}}，供模板与状态使用，不外泄明文。"""
    out = {}
    for alias, rec in session_accounts().items():
        names = rec.get("names") or {}
        for mall, cookie in (rec.get("pool") or {}).items():
            out[mall] = {"alias": alias, "cookie": cookie, "name": names.get(mall, "")}
    return out


def session_alias_for(store_ids) -> tuple[str, dict]:
    """沿用店铺已绑定的别名；都没有时用 default_alias。"""
    directory = session_accounts()
    owners = {m: a for a, rec in directory.items() for m in (rec.get("pool") or {})}
    hits = {owners[m] for m in store_ids if m in owners}
    if len(hits) > 1:
        raise ValueError("目标店铺分属多个账号别名：" + ", ".join(sorted(hits)))
    if hits:
        return hits.pop(), directory
    return str((CFG.get("session_db") or {}).get("default_alias") or "browser"), directory


def session_write(pairs: dict, names: dict | None = None) -> dict:
    """把 {mall: cookie} 合并写入加密库。

    save_account 是整账号全量覆盖语义，因此必须先取回该别名下已有店铺再合并，
    否则会把未包含的店铺从库里删掉。
    """
    mod = sessions_mod()
    if mod is None:
        return {"enabled": False, "stores": 0}
    if not pairs:
        return {"enabled": True, "stores": 0}
    alias, directory = session_alias_for(list(pairs))
    mod.check_alias(alias)
    entry = directory.get(alias) or {}
    pool = dict(entry.get("pool") or {})
    pool.update(pairs)
    merged = dict(entry.get("names") or {})
    for mall, name in (names or {}).items():
        if name:
            merged[mall] = name
    session_path()
    mod.save_account(
        alias, pool,
        owner=entry.get("owner", ""),
        names=merged,
        profile=entry.get("profile", ""),
        expected=entry.get("updated", ""),
    )
    verify = (mod.accounts().get(alias) or {}).get("pool") or {}
    bad = [m for m, c in pairs.items() if verify.get(m) != c]
    if bad:
        raise ValueError("加密库回读校验失败：" + ", ".join(bad))
    log.info("session db ok alias=%s stores=%d", alias, len(pairs))
    return {"enabled": True, "alias": alias, "stores": len(pairs), "verified": True}


# --------------------------------------------------------------------------
# cookie_pool.py 读写（ast 精确定位）
# --------------------------------------------------------------------------

def read_text(path: Path) -> tuple[str, bool]:
    raw = path.read_bytes()
    has_bom = raw.startswith(b"\xef\xbb\xbf")
    return raw.decode("utf-8-sig"), has_bom


def write_text(path: Path, text: str, has_bom: bool) -> None:
    path.write_bytes(text.encode("utf-8-sig" if has_bom else "utf-8"))


def _pool_assign(tree: ast.Module):
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "COOKIE_POOL":
                    return node
    return None


def _dict_pairs(node: ast.Dict) -> dict:
    out = {}
    for k, v in zip(node.keys, node.values):
        if isinstance(k, ast.Constant) and isinstance(k.value, str):
            out[k.value] = v
    return out


def _find_entry(pool_node, store_id: str):
    for elt in getattr(pool_node.value, "elts", []):
        if not isinstance(elt, ast.Dict):
            continue
        pairs = _dict_pairs(elt)
        sid = pairs.get("shop_id")
        if isinstance(sid, ast.Constant) and str(sid.value) == store_id:
            return elt, pairs
    return None, None


def _char_offset(text: str, lineno: int, col_bytes: int) -> int:
    """ast 的 col_offset 是 UTF-8 字节偏移，换算成字符偏移。"""
    lines = text.splitlines(keepends=True)
    if lineno - 1 >= len(lines):
        raise ValueError(f"位置超出文件范围：第 {lineno} 行")
    prefix = sum(len(x) for x in lines[: lineno - 1])
    head = lines[lineno - 1].encode("utf-8")[:col_bytes]
    return prefix + len(head.decode("utf-8", "strict"))


def file_stores(text: str) -> list[dict]:
    tree = ast.parse(text)
    pool = _pool_assign(tree)
    if pool is None:
        return []
    stores = []
    for elt in getattr(pool.value, "elts", []):
        if not isinstance(elt, ast.Dict):
            continue
        pairs = _dict_pairs(elt)
        sid = pairs.get("shop_id")
        ck = pairs.get("cookie")
        store_id = str(sid.value) if isinstance(sid, ast.Constant) else ""
        cookie = ck.value if isinstance(ck, ast.Constant) and isinstance(ck.value, str) else ""
        name = ""
        if store_id:
            m = re.search(SHOP_NAME_RE % re.escape(store_id), text)
            if m:
                name = m.group(1).strip()
        stores.append({"store_id": store_id, "cookie": cookie, "shop_name": name})
    return stores


def replace_cookie(text: str, store_id: str, cookie: str) -> tuple[str | None, str]:
    """只替换该店铺 cookie 的字符串字面量，返回 (新文本, 动作)。"""
    tree = ast.parse(text)
    pool = _pool_assign(tree)
    if pool is None:
        return None, "no_pool"
    _, pairs = _find_entry(pool, store_id)
    if pairs is None:
        return None, "no_store"
    node = pairs.get("cookie")
    if not isinstance(node, ast.Constant):
        return None, "no_cookie_key"
    start = _char_offset(text, node.lineno, node.col_offset)
    end = _char_offset(text, node.end_lineno, node.end_col_offset)
    literal = json.dumps(cookie)  # JSON 转义是 Python 字符串字面量的安全子集
    return text[:start] + literal + text[end:], "replaced"


def append_store(text: str, store_id: str, cookie: str) -> tuple[str | None, str]:
    tree = ast.parse(text)
    pool = _pool_assign(tree)
    if pool is None:
        return None, "no_pool"
    end = _char_offset(text, pool.value.end_lineno, pool.value.end_col_offset)
    close_pos = end - 1
    nl = "\r\n" if "\r\n" in text else "\n"
    entry = '{"shop_id": "%s", "cookie": %s},  ##店铺名称：' % (store_id, json.dumps(cookie))
    line_start = text.rfind("\n", 0, close_pos) + 1
    if text[line_start:close_pos].strip() == "":
        insert_at, block = line_start, "    " + entry + nl + nl
    else:
        insert_at, block = close_pos, nl + "    " + entry
    return text[:insert_at] + block + text[insert_at:], "appended"


def validate_text(text: str, store_id: str, cookie: str) -> str:
    """写回前校验：语法可解析，且该店铺 cookie 取值正确。返回校验等级说明。"""
    tree = ast.parse(text)
    pool = _pool_assign(tree)
    if pool is None:
        raise ValueError("写入后文件缺少 COOKIE_POOL 定义")
    try:
        pool_value = ast.literal_eval(pool.value)
    except (ValueError, SyntaxError):
        return "ast-only"
    for item in pool_value:
        if isinstance(item, dict) and str(item.get("shop_id")) == store_id:
            if item.get("cookie") != cookie:
                raise ValueError("写入后校验失败：cookie 取值不一致")
            return "full"
    raise ValueError("写入后校验失败：未找到该店铺")


def backup_file(path: Path) -> Path:
    d = backup_dir()
    d.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = d / f"{path.stem}.{stamp}{path.suffix}"
    shutil.copy2(path, dst)
    keep = int(CFG.get("backup_keep") or 10)
    olds = sorted(d.glob(f"{path.stem}.*{path.suffix}"))
    for old in olds[:-keep] if len(olds) > keep else []:
        try:
            old.unlink()
        except OSError:
            pass
    return dst


def atomic_write(path: Path, text: str, has_bom: bool) -> None:
    tmp = path.with_name(path.name + ".syncing")
    tmp.write_bytes(text.encode("utf-8-sig" if has_bom else "utf-8"))
    last = None
    for _ in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError as exc:  # 可能正被脚本读取
            last = exc
            time.sleep(0.25)
    tmp.unlink(missing_ok=True)
    raise RuntimeError(f"文件替换失败（可能被其它进程占用）：{last}")


# --------------------------------------------------------------------------
# 同步主流程
# --------------------------------------------------------------------------

_sync_lock = threading.Lock()


def parse_pairs(cookie: str) -> list[tuple[str, str]]:
    """把 "a=1; b=2" 拆成保序的 [(name, value)]。"""
    out = []
    for part in str(cookie).split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        if name:
            out.append((name, value.strip()))
    return out


def do_scan(payload: dict) -> dict:
    """用一次登录的 cookie 生成该账号下全部店铺的 cookie。

    店铺清单与字段模板优先取自 DPAPI 加密库（权威），其次回退 cookie_pool.py。
    只替换 mallid，其余凭证共用；缺任一模板字段时拒绝，避免残缺 cookie 广播。
    """
    cookie = str(payload.get("cookie") or "").strip()
    source = str(payload.get("source") or "extension")[:24]
    if not cookie:
        return {"ok": False, "error": "cookie 为空"}

    pairs = parse_pairs(cookie)
    if not pairs:
        return {"ok": False, "error": "cookie 无法解析"}
    values = {n.lower(): v for n, v in pairs}
    current_mall = str(values.get("mallid") or "").strip()
    if not current_mall.isdigit():
        return {"ok": False, "error": "当前 cookie 里没有 mallid，请先在卖家后台登录"}

    cfg = CFG.get("session_db") or {}
    session_on = bool(cfg.get("enabled"))
    write_file = bool(cfg.get("write_file"))
    path = pool_path()

    with _sync_lock:
        try:
            alias, directory = session_alias_for([current_mall]) if session_on else ("", {})
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        entry = directory.get(alias) or {}
        sess_pool = dict(entry.get("pool") or {})
        sess_names = dict(entry.get("names") or {})

        text, has_bom, file_map = "", False, {}
        if path.exists():
            try:
                text, has_bom = read_text(path)
                file_map = {s["store_id"]: s for s in file_stores(text)}
            except Exception as exc:
                log.warning("read cookie_pool.py failed: %s", exc)

        # 目标店铺：优先加密库里该别名的全部店铺，其次文件
        targets = {m: {"name": sess_names.get(m, ""), "old": o} for m, o in sess_pool.items()}
        if not targets:
            targets = {m: {"name": v["shop_name"], "old": v["cookie"]} for m, v in file_map.items()}
        if not targets:
            targets = {current_mall: {"name": "", "old": ""}}

        template_src = next((v["old"] for v in targets.values() if v["old"]), "")
        if not template_src and file_map:
            template_src = next(iter(file_map.values()))["cookie"]
        ordered = [n for n, _ in parse_pairs(template_src)]
        if not ordered:
            ordered = [n for n, _ in pairs]
        if "mallid" not in [n.lower() for n in ordered]:
            ordered.append("mallid")
        template = [n for n in ordered if n.lower() != "mallid"]

        missing = [n for n in template if n.lower() not in values]
        if missing:
            return {
                "ok": False,
                "error": "当前 cookie 缺少登录字段：%s，请重新登录卖家后台后再扫描" % ", ".join(missing),
            }

        mapping, results = {}, []
        for mall, meta in targets.items():
            new_cookie = "; ".join(
                "%s=%s" % (n, mall if n.lower() == "mallid" else values[n.lower()]) for n in ordered
            )
            if meta["old"] == new_cookie:
                results.append({"store_id": mall, "shop_name": meta["name"], "action": "skipped"})
                continue
            mapping[mall] = new_cookie
            results.append(
                {"store_id": mall, "shop_name": meta["name"], "action": "updated", "cookie_len": len(new_cookie)}
            )

        fields = template + ["mallid"]
        if not mapping:
            return {
                "ok": True, "action": "skipped", "updated": 0, "skipped": len(results),
                "stores": results, "alias": alias, "session_db": session_on,
                "file": "off" if not write_file else "skipped", "login_fields": fields,
            }

        names = {m: meta["name"] for m, meta in targets.items() if meta["name"]}

        # 1) 加密库（权威落点）
        sess_res = {}
        if session_on:
            try:
                sess_res = session_write(mapping, names)
            except Exception as exc:
                return {"ok": False, "error": "写入加密店铺库失败：%s" % exc}

        # 2) cookie_pool.py（可选）
        file_action = "off"
        if write_file:
            if not path.exists():
                return {"ok": False, "error": f"cookie_pool.py not found: {path}", "warning": "加密库已更新"}
            new_text = text
            for mall, new_cookie in mapping.items():
                if mall in file_map:
                    candidate, _how = replace_cookie(new_text, mall, new_cookie)
                elif CFG.get("auto_append_store"):
                    candidate, _how = append_store(new_text, mall, new_cookie)
                else:
                    return {
                        "ok": False,
                        "error": "COOKIE_POOL 里没有店铺 %s（未开启自动追加）" % mall,
                        "warning": "加密库已更新",
                    }
                if candidate is None:
                    return {"ok": False, "error": "无法写入 cookie_pool.py（店铺 %s）" % mall,
                            "warning": "加密库已更新"}
                new_text = candidate
            try:
                for mall, new_cookie in mapping.items():
                    validate_text(new_text, mall, new_cookie)
            except (SyntaxError, ValueError) as exc:
                return {"ok": False, "error": "写入内容校验失败，已放弃：%s" % exc, "warning": "加密库已更新"}
            backup_file(path)
            atomic_write(path, new_text, has_bom)
            file_action = "updated"

        # 3) MySQL 留痕（不含明文）
        db_ok, db_err = True, ""
        alias_name = sess_res.get("alias", alias)
        for mall, new_cookie in mapping.items():
            sha = hashlib.sha256(new_cookie.encode("utf-8")).hexdigest()
            try:
                db_upsert(mall, alias_name, new_cookie, sha, source)
            except Exception as exc:
                db_ok, db_err = False, str(exc)
                log.warning("db upsert failed: %s", exc)
                break

        log.info(
            "scan %s alias=%s updated=%d skipped=%d session=%s file=%s db=%s",
            source, alias_name, len(mapping), len(results) - len(mapping),
            "ok" if session_on else "off", file_action, "ok" if db_ok else "fail",
        )
        out = {
            "ok": True, "action": "scanned", "updated": len(mapping),
            "skipped": len(results) - len(mapping), "failed": 0,
            "stores": results, "alias": alias_name, "db": db_ok,
            "session_db": session_on, "file": file_action, "login_fields": fields,
        }
        if not db_ok:
            out["warning"] = "cookie 已更新，但同步留痕写入失败：%s" % db_err
        return out


def do_sync(payload: dict) -> dict:
    """同步单个店铺：加密库为主，cookie_pool.py 与 MySQL 留痕为辅。"""
    store_id = str(payload.get("store_id") or "").strip()
    cookie = str(payload.get("cookie") or "").strip()
    source = str(payload.get("source") or "extension")[:24]

    if not cookie:
        return {"ok": False, "error": "cookie 为空"}
    if len(cookie) > 200000:
        return {"ok": False, "error": "cookie 过长（>200000 字符）"}
    if not store_id:
        m = MALLID_IN_COOKIE_RE.search(cookie)
        store_id = m.group(1) if m else ""
    if not STORE_ID_RE.match(store_id):
        return {"ok": False, "error": "无法确定店铺 ID：cookie 里没有 mallid，请手动指定 store_id"}

    sha = hashlib.sha256(cookie.encode("utf-8")).hexdigest()
    cfg = CFG.get("session_db") or {}
    session_on = bool(cfg.get("enabled"))
    write_file = bool(cfg.get("write_file"))
    path = pool_path()

    with _sync_lock:
        sess = session_store_map() if session_on else {}
        sess_cookie = (sess.get(store_id) or {}).get("cookie", "")

        text, has_bom, file_map = "", False, {}
        if path.exists():
            try:
                text, has_bom = read_text(path)
                file_map = {s["store_id"]: s for s in file_stores(text)}
            except Exception as exc:
                log.warning("read cookie_pool.py failed: %s", exc)

        shop_name = (
            (file_map.get(store_id) or {}).get("shop_name")
            or (sess.get(store_id) or {}).get("name")
            or ""
        )

        try:
            db = db_rows()
        except Exception as exc:  # 数据库不可用不应阻止加密库生效
            db = {}
            log.warning("read db failed: %s", exc)

        same_db = (db.get(store_id) or {}).get("sha") == sha
        same_sess = (not session_on) or sess_cookie == cookie
        same_file = (not write_file) or (file_map.get(store_id) or {}).get("cookie", "") == cookie
        if same_db and same_sess and same_file:
            return {
                "ok": True, "action": "skipped", "store_id": store_id,
                "shop_name": shop_name, "reason": "内容未变化",
            }

        # 1) 加密库
        sess_res = {}
        if session_on and sess_cookie != cookie:
            try:
                sess_res = session_write({store_id: cookie}, {store_id: shop_name})
            except Exception as exc:
                return {"ok": False, "error": "写入加密店铺库失败：%s" % exc, "store_id": store_id}

        # 2) cookie_pool.py（可选）
        file_action = "off"
        if write_file:
            if not path.exists():
                return {"ok": False, "error": f"cookie_pool.py not found: {path}",
                        "store_id": store_id, "warning": "加密库已更新"}
            if store_id in file_map:
                new_text, how = replace_cookie(text, store_id, cookie)
                action = "updated"
            elif CFG.get("auto_append_store"):
                new_text, how = append_store(text, store_id, cookie)
                action = "appended"
            else:
                return {"ok": False, "error": "COOKIE_POOL 里没有店铺 %s（未开启自动追加）" % store_id,
                        "store_id": store_id, "warning": "加密库已更新"}
            if new_text is None:
                return {"ok": False, "error": "无法定位写入点（%s）" % how,
                        "store_id": store_id, "warning": "加密库已更新"}
            try:
                validate_text(new_text, store_id, cookie)
            except SyntaxError as exc:
                return {"ok": False, "error": "写入内容语法校验失败：%s" % exc.msg,
                        "store_id": store_id, "warning": "加密库已更新"}
            except ValueError as exc:
                return {"ok": False, "error": str(exc), "store_id": store_id, "warning": "加密库已更新"}
            backup_file(path)
            atomic_write(path, new_text, has_bom)
            file_action = action

        # 3) MySQL 留痕
        db_ok, db_err = True, ""
        try:
            db_upsert(store_id, sess_res.get("alias", ""), cookie, sha, source)
        except Exception as exc:
            db_ok, db_err = False, str(exc)
            log.warning("db upsert failed: %s", exc)

        log.info(
            "sync %s store=%s len=%d sha=%s session=%s file=%s db=%s",
            source, store_id, len(cookie), sha[:8],
            "ok" if session_on else "off", file_action, "ok" if db_ok else "fail",
        )
        out = {
            "ok": True, "action": "updated", "store_id": store_id, "shop_name": shop_name,
            "cookie_len": len(cookie), "sha256": sha, "db": db_ok,
            "session_db": session_on, "alias": sess_res.get("alias", ""), "file": file_action,
        }
        if not db_ok:
            out["warning"] = "cookie 已更新，但同步留痕写入失败：%s" % db_err
        return out


def status() -> dict:
    """服务状态：以 DPAPI 加密库为主，文件与 MySQL 留痕为辅。"""
    path = pool_path()
    cfg = CFG.get("session_db") or {}
    write_file = bool(cfg.get("write_file"))
    info = {
        "ok": True, "service": "cookie-sync", "version": "1.3.0",
        "cookie_pool_path": str(path), "cookie_pool_exists": path.exists(),
        "write_file": write_file,
        "server_time": time.strftime("%Y-%m-%d %H:%M:%S"),
    }

    # 加密库
    sess_map = {}
    sessions = {"enabled": bool(cfg.get("enabled"))}
    if cfg.get("enabled"):
        try:
            sp = session_path()
            directory = session_accounts()
            first_updated = ""
            for alias, rec in directory.items():
                names = rec.get("names") or {}
                first_updated = first_updated or rec.get("updated", "")
                for mall, cookie in (rec.get("pool") or {}).items():
                    sess_map[mall] = {"alias": alias, "cookie": cookie, "name": names.get(mall, "")}
            sessions.update({
                "ok": True,
                "path": str(sp),
                "accounts": len(directory),
                "aliases": list(directory.keys()),
                "stores": len(sess_map),
                "updated": first_updated,
            })
        except Exception as exc:
            sessions.update({"ok": False, "error": str(exc)})
    info["session_db"] = sessions

    # cookie_pool.py
    file_map = {}
    if path.exists():
        try:
            text, _ = read_text(path)
            for row in file_stores(text):
                file_map[row["store_id"]] = row
        except Exception as exc:
            info["file_error"] = f"解析 cookie_pool.py 失败：{exc}"

    # 字段模板：加密库优先，其次文件
    fields = []
    for source in (sess_map, file_map):
        for value in source.values():
            cookie = value.get("cookie") or ""
            if cookie:
                fields = [n for n, _ in parse_pairs(cookie)]
                break
        if fields:
            break
    info["login_fields"] = fields
    info["stores_in_file"] = len(file_map)
    info["stores_in_session_db"] = len(sess_map)

    try:
        db = db_rows()
        info["mysql"] = {"ok": True, "database": CFG["mysql"]["database"], "table": CFG["mysql"]["table"]}
    except Exception as exc:
        db = {}
        info["mysql"] = {"ok": False, "error": str(exc)}

    shops = []
    for sid in sorted(set(file_map) | set(sess_map) | set(db)):
        f = file_map.get(sid)
        d = db.get(sid)
        s0 = sess_map.get(sid)
        cookie = (s0 or {}).get("cookie") or (f or {}).get("cookie") or ""
        sha = hashlib.sha256(cookie.encode("utf-8")).hexdigest() if cookie else ""
        shops.append({
            "store_id": sid,
            "shop_name": (s0 or {}).get("name") or (f or {}).get("shop_name") or "",
            "in_session": bool(s0),
            "session_alias": (s0 or {}).get("alias", ""),
            "in_file": bool(f),
            "in_db": bool(d),
            "file_cookie_len": len((f or {}).get("cookie") or ""),
            "db_cookie_len": (d or {}).get("cookie_len", 0),
            "synced_at": (d or {}).get("synced_at", ""),
            "consistent": bool(d and cookie and sha == d.get("sha")),
        })
    info["shops"] = shops
    return info


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

ALLOWED_ORIGIN_PREFIX = ("chrome-extension://", "edge-extension://", "moz-extension://")
MAX_BODY = 256 * 1024


class Handler(BaseHTTPRequestHandler):
    server_version = "CookieSync/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 静默默认访问日志
        return

    # ---- 公共 ----
    def _cors(self) -> bool:
        origin = self.headers.get("Origin", "")
        if not origin:
            return True
        if origin.startswith(ALLOWED_ORIGIN_PREFIX):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            # Chrome/Edge 对扩展访问 127.0.0.1 的私有网络预检，显式放行更稳
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Access-Control-Max-Age", "600")
            return True
        return False

    def _send(self, code: int, payload: dict) -> None:
        body = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    # ---- 路由 ----
    def do_OPTIONS(self):
        origin = self.headers.get("Origin", "")
        if origin and not origin.startswith(ALLOWED_ORIGIN_PREFIX):
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self._cors()
        self.end_headers()

    def do_GET(self):
        if self.path.split("?")[0] not in ("/status", "/"):
            self._send(404, {"ok": False, "error": "not found"})
            return
        try:
            self._send(200, status())
        except Exception as exc:
            self._send(500, {"ok": False, "error": str(exc)})

    def do_POST(self):
        route = self.path.split("?")[0]
        if route not in ("/sync", "/scan"):
            self._send(404, {"ok": False, "error": "not found"})
            return
        origin = self.headers.get("Origin", "")
        if origin and not origin.startswith(ALLOWED_ORIGIN_PREFIX):
            self._send(403, {"ok": False, "error": "来源不被允许"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY:
            self.close_connection = True
            self._send(413, {"ok": False, "error": "请求体为空或过大"})
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("需要 JSON 对象")
        except Exception as exc:
            self._send(400, {"ok": False, "error": f"解析请求失败：{exc}"})
            return
        try:
            result = do_scan(payload) if route == "/scan" else do_sync(payload)
        except Exception as exc:
            log.exception("sync exception")
            self._send(500, {"ok": False, "error": str(exc)})
            return
        self._send(200 if result.get("ok") else 400, result)


# --------------------------------------------------------------------------
# 启动
# --------------------------------------------------------------------------

class _AsciiConsoleFilter(logging.Filter):
    """控制台只保留纯 ASCII 记录，避免 Windows 代码页把中文/中文路径打成乱码。"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            return record.getMessage().isascii()
        except Exception:
            return False


def setup_logging() -> None:
    """控制台只输出 ASCII，彻底避开 Windows 代码页乱码；完整信息写 sync.log。"""
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = RotatingFileHandler(LOG_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    log.addHandler(fh)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    sh.addFilter(_AsciiConsoleFilter())
    log.addHandler(sh)


def _line(tag: str, name: str, ok: bool, detail: str = "") -> None:
    state = "OK  " if ok else "FAIL"
    print(f"[{state}] {name:<22} {detail}")


def self_check() -> int:
    """ASCII-only 自检输出。失败明细（含中文路径）写到 sync.log。"""
    ok = True
    path = pool_path()
    cfg = CFG.get("session_db") or {}

    if cfg.get("enabled"):
        try:
            sp = session_path()
            directory = session_accounts()
            stores = sum(len(r.get("pool") or {}) for r in directory.values())
            aliases = ", ".join(directory.keys()) or "none"
            _line("", "session db (DPAPI)", True, f"{stores} stores, alias={aliases}")
            log.info("session db: %s (%d stores, aliases=%s)", sp, stores, aliases)
            if not stores:
                _line("", "session db (DPAPI)", False, "EMPTY - sign in once with login_stores.py first")
                ok = False
        except Exception as exc:
            _line("", "session db (DPAPI)", False, "UNAVAILABLE (see sync.log)")
            log.error("session db check failed: %s", exc)
            ok = False
    else:
        _line("", "session db (DPAPI)", True, "disabled in config")

    if cfg.get("write_file") and not path.exists():
        _line("", "cookie_pool.py", False, "NOT FOUND (write_file=true but file missing)")
        log.error("cookie_pool.py not found: %s", path)
        ok = False
    elif not path.exists():
        _line("", "cookie_pool.py", True, "not used (write_file=false)")
    else:
        try:
            text, bom = read_text(path)
            stores = file_stores(text)
            _line("", "cookie_pool.py", True, f"{len(stores)} stores, BOM={'yes' if bom else 'no'}")
            log.info("cookie_pool.py: %s (%d stores)", path, len(stores))
        except Exception as exc:
            _line("", "cookie_pool.py", False, "PARSE ERROR (see sync.log)")
            log.error("parse cookie_pool.py failed: %s", exc)
            ok = False
    try:
        ensure_table()
        rows = db_rows()
        name = f"{CFG['mysql']['database']}.{CFG['mysql']['table']}"
        _line("", "MySQL", True, f"{name}, {len(rows)} rows")
    except Exception as exc:
        _line("", "MySQL", False, "UNAVAILABLE (see sync.log)")
        log.error("mysql check failed: %s", exc)
        ok = False
    print("[INFO] log file         server/sync.log")
    print("[RESULT]", "READY" if ok else "NOT READY - fix the FAIL line above")
    return 0 if ok else 1


def main() -> int:
    global CFG
    parser = argparse.ArgumentParser(description="Temu Cookie 同步服务")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--host", default=None)
    parser.add_argument("--check", action="store_true", help="只做自检后退出")
    args = parser.parse_args()

    if args.port:
        CFG["port"] = args.port
    if args.host:
        CFG["host"] = args.host

    setup_logging()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if args.check:
        return self_check()

    if (CFG.get("session_db") or {}).get("write_file") and not pool_path().exists():
        log.error("cookie_pool.py not found: %s", pool_path())
        print("[FAIL] cookie_pool.py not found. Check cookie_pool_path in config.json")
        return 2
    try:
        ensure_table()
        row_count = len(db_rows())
        log.info("mysql ready: %s.%s (%d rows)", CFG["mysql"]["database"], CFG["mysql"]["table"], row_count)
    except Exception as exc:
        log.error("mysql unavailable: %s", exc)
        print("[FAIL] MySQL unavailable. Check config.json / --login-path=product-admin. See server/sync.log")
        return 2

    try:
        httpd = ThreadingHTTPServer((CFG["host"], int(CFG["port"])), Handler)
    except OSError as exc:
        log.error("bind %s:%s failed: %s", CFG["host"], CFG["port"], exc)
        print(f"[FAIL] cannot listen on {CFG['host']}:{CFG['port']} (port in use?). See server/sync.log")
        return 2

    httpd.daemon_threads = True
    log.info("listening on http://%s:%s  file=%s", CFG["host"], CFG["port"], pool_path())
    print(f"[OK]   listening on http://{CFG['host']}:{CFG['port']}")
    cfg = CFG.get("session_db") or {}
    try:
        if cfg.get("enabled"):
            directory = session_accounts()
            store_count = sum(len(r.get("pool") or {}) for r in directory.values())
            target = "session db (DPAPI)"
        else:
            store_count = len(file_stores(read_text(pool_path())[0]))
            target = "cookie_pool.py"
    except Exception:
        store_count = -1
        target = "unknown"
    print(f"[OK]   target        {target}  ({store_count} stores)")
    if cfg.get("write_file"):
        print("[OK]   also writing  cookie_pool.py")
    else:
        print("[INFO] cookie_pool.py write is OFF (session db is authoritative)")
    print("[INFO] keep this window open; close it to stop syncing")
    print("[INFO] Ctrl+C to stop")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log.info("已停止")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
