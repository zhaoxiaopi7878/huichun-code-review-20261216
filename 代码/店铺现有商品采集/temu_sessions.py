"""当前 Windows 用户的 Temu 店铺会话。只在内存中解密。"""
import ctypes
import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile


def pool_path():
    if os.name != "nt" or not os.environ.get("LOCALAPPDATA"):
        raise ValueError("请在 Windows 当前用户下运行店铺登录工具")
    return Path(os.environ["LOCALAPPDATA"]) / "temu-upload" / "seller-stores.sqlite3"


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _protect(data, *, decrypt=False):
    """使用用户级 DPAPI，不使用计算机范围的密钥。"""
    if os.name != "nt":
        raise ValueError("此登录文件需要 Windows DPAPI")
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    free = ctypes.WinDLL("kernel32").LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    api = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    api.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                    ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    api.restype = wintypes.BOOL
    buffer = ctypes.create_string_buffer(data)
    source = _Blob(len(data), ctypes.addressof(buffer))
    result = _Blob()
    try:
        if not api(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
            raise ValueError("登录文件无法解密，请在当前 Windows 用户下重新登录" if decrypt
                             else "Windows 加密失败，未保存登录文件")
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(source.data, 0, source.size)
        if result.data:
            ctypes.memset(result.data, 0, result.size)
            free(result.data)


def _validate(pool):
    if not isinstance(pool, dict) or not pool:
        raise ValueError("店铺登录清单为空或格式错误")
    for mall, cookie in pool.items():
        if (not isinstance(mall, str) or not re.fullmatch(r"[1-9][0-9]*", mall)
                or not isinstance(cookie, str) or not cookie.isascii() or not cookie.isprintable()
                or re.findall(r"(?:^|;\s*)mallid=([^;]*)", cookie) != [mall]):
            raise ValueError("店铺登录信息缺失或店铺编号不一致")
    return pool


def _unseal(payload):
    try:
        return json.loads(_protect(payload, decrypt=True))
    except (UnicodeError, json.JSONDecodeError, TypeError):
        raise ValueError("店铺登录文件损坏，请重新登录") from None


def _seal(data):
    payload = _protect(json.dumps(data, ensure_ascii=False).encode("utf-8"))
    if _unseal(payload) != data:
        raise ValueError("加密记录回读失败")
    return payload

def check_alias(alias):
    if not isinstance(alias, str) or not re.fullmatch(r"[\w-]{1,36}", alias):
        raise ValueError("账号别名限 1 至 36 个中文、字母、数字、下划线或短横线。")
    return alias


def _legacy(path):
    data = _unseal(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError("账号目录格式异常。")
    if "version" not in data:
        return {"legacy": {"pool": _validate(data), "names": {}, "owner": "", "updated": ""}}
    if data["version"] != 2 or not isinstance(data.get("accounts"), dict):
        raise ValueError("账号目录版本不兼容。")
    for alias, record in data["accounts"].items():
        check_alias(alias)
        if not isinstance(record, dict) or not isinstance(record.get("names"), dict):
            raise ValueError("账号记录格式异常。")
        _validate(record.get("pool"))
    return data["accounts"]


_SCHEMA = """
CREATE TABLE seller_accounts (
    alias TEXT PRIMARY KEY NOT NULL, updated_at TEXT NOT NULL, metadata BLOB NOT NULL
);
CREATE TABLE store_sessions (
    mall_id TEXT PRIMARY KEY NOT NULL,
    alias TEXT NOT NULL REFERENCES seller_accounts(alias),
    store_name TEXT NOT NULL, updated_at TEXT NOT NULL, sealed_session BLOB NOT NULL
);
PRAGMA user_version = 1;
"""


def _write_account(db, alias, entry):
    # Only called with the complete, verified list from one seller account.
    metadata = {k: v for k, v in entry.items() if k != "pool"}
    updated = entry["updated"]
    db.execute("""INSERT INTO seller_accounts VALUES(?,?,?)
                  ON CONFLICT(alias) DO UPDATE SET updated_at=excluded.updated_at,
                  metadata=excluded.metadata""",
               (alias, updated, _seal([alias, metadata, list(entry["pool"])])))
    previous = {row[0] for row in db.execute(
        "SELECT mall_id FROM store_sessions WHERE alias=?", (alias,))}
    for mall, session in entry["pool"].items():
        name = entry["names"].get(mall, "")
        cursor = db.execute("""INSERT INTO store_sessions VALUES(?,?,?,?,?)
            ON CONFLICT(mall_id) DO UPDATE SET store_name=excluded.store_name,
                updated_at=excluded.updated_at, sealed_session=excluded.sealed_session
            WHERE store_sessions.alias=excluded.alias""",
            (mall, alias, name, updated, _seal([alias, mall, updated, session])))
        if cursor.rowcount != 1:
            raise ValueError("该店铺 ID 已绑定其他账号，未覆盖其登录。")
    db.executemany("DELETE FROM store_sessions WHERE alias=? AND mall_id=?",
                   ((alias, mall) for mall in previous - entry["pool"].keys()))


def _read_accounts(db, *, account=None, targets=None):
    directory = {}
    owners = None if targets is None else {
        owner for mall, owner in db.execute("SELECT mall_id,alias FROM store_sessions") if mall in targets
    }
    for alias, updated, blob in db.execute("SELECT alias,updated_at,metadata FROM seller_accounts"):
        if (account is not None and alias != account) or (owners is not None and alias not in owners):
            continue
        check_alias(alias)
        key, metadata, ids = _unseal(blob)
        if key != alias or metadata.get("updated") != updated:
            raise ValueError("账号记录不匹配。")
        selected = [mall for mall in ids if targets is None or mall in targets]
        if selected or targets is None:
            directory[alias] = {**metadata, "pool": dict.fromkeys(selected)}
    for mall, alias, name, updated, blob in db.execute(
            "SELECT mall_id,alias,store_name,updated_at,sealed_session FROM store_sessions"):
        if (account is not None and alias != account) or (targets is not None and mall not in targets):
            continue
        entry = directory.get(alias)
        key, target, saved, session = _unseal(blob)
        if (not entry or mall not in entry["pool"] or (key, target, saved) != (alias, mall, updated)
                or updated != entry["updated"] or name != entry["names"].get(mall, "")):
            raise ValueError("店铺记录与账号不匹配。")
        entry["pool"][mall] = session
    for entry in directory.values():
        _validate(entry["pool"])
    return directory


def _connect(path, *, write=False):
    mode = "rw" if write else "ro"
    db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=10)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            raise ValueError("店铺数据库版本不兼容。")
        if write:
            db.execute("PRAGMA secure_delete=ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        return db
    except Exception:
        db.close()
        raise


def _initialize(path, directory):
    """Build and check the replacement before publishing it, even on first use."""
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        pending = Path(tmp.name)
    try:
        with closing(sqlite3.connect(pending)) as db, db:
            db.executescript(_SCHEMA)
            for alias, entry in directory.items():
                _write_account(db, alias, entry)
        with closing(_connect(pending)) as db:
            if db.execute("PRAGMA integrity_check").fetchone() != ("ok",) or _read_accounts(db) != directory:
                raise ValueError("迁移核验失败，已保留原文件。")
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def _prepare_locked(path):
    legacy = path.with_suffix(".dpapi")
    if legacy != path and legacy.is_file():
        directory = _legacy(legacy)
        if not path.exists():
            _initialize(path, directory)
        # Also handles interruption between the atomic rename and cleanup.
        with closing(_connect(path)) as db:
            if _read_accounts(db) != directory:
                raise ValueError("旧文件与数据库内容不同，已停止自动迁移。")
        legacy.unlink()
    elif not path.exists():
        _initialize(path, {})


def _ready():
    path = pool_path()
    legacy = path.with_suffix(".dpapi")
    if legacy != path and legacy.exists():
        from collection_state import file_lock
        with file_lock(path.with_suffix(".lock")):
            _prepare_locked(path)
    return path


def accounts():
    try:
        path = _ready()
        if not path.is_file():
            return {}
        with closing(_connect(path)) as db:
            return _read_accounts(db)
    except sqlite3.Error:
        raise ValueError("店铺数据库读取失败，请检查文件完整性。") from None


def inventory():
    """Display-only view for the local UI. Never read the encrypted columns."""
    path = _ready()
    if not path.is_file():
        return []
    with closing(_connect(path)) as db:
        return [dict(alias=alias, updated=updated, stores=[
            dict(id=mall, name=name) for mall, name in db.execute(
                "SELECT mall_id,store_name FROM store_sessions WHERE alias=? ORDER BY rowid", (alias,))])
            for alias, updated in db.execute("SELECT alias,updated_at FROM seller_accounts ORDER BY rowid")]


def save_account(alias, pool, *, owner="", names=None, profile="", expected=None, remember=None):
    from collection_state import file_lock

    check_alias(alias)
    _validate(pool)
    path = pool_path()
    with file_lock(path.with_suffix(".lock")):
        _prepare_locked(path)
        with closing(_connect(path)) as db:
            directory = _read_accounts(db)
        before = directory.get(alias, {})
        if expected is not None and before.get("updated", "") != expected:
            raise ValueError("此账号正在被其他任务更新，请重新读取。")
        if before.get("owner") and before["owner"] != owner:
            raise ValueError("线上账号与此别名绑定的原账号不一致，已停止。")
        if before and not before.get("owner") and set(before["pool"]).isdisjoint(pool):
            raise ValueError("新旧店铺没有交集且缺少账号标识，请使用新别名。")
        if owner and any(r.get("owner") == owner for key, r in directory.items() if key != alias):
            raise ValueError("此平台账号已经绑定其他别名，请在原别名下刷新。")
        entry = {"owner": owner, "names": names or {}, "pool": pool,
                 "profile": profile, "updated": datetime.now().astimezone().isoformat()}
        # 只有经授权且通过全部线上核验的账号，才能启用后续的凭据登录。
        if remember:
            if not owner:
                raise ValueError("缺少平台账号标识，不能绑定密码。")
            entry["login"] = _protect(json.dumps([owner, *remember]).encode()).hex()
        elif remember is None and before.get("login"):
            entry["login"] = before["login"]
        with closing(_connect(path, write=True)) as db, db:
            _write_account(db, alias, entry)
            if _read_accounts(db)[alias] != entry:
                raise ValueError("新登录核验失败，已回滚。")
        return path


def registered_login(record):
    if not record.get("owner") or not record.get("login"):
        raise ValueError("账号尚未启用后台密码登录。")
    try:
        owner, account, password = json.loads(_protect(bytes.fromhex(record["login"]), decrypt=True))
    except (ValueError, TypeError):
        raise ValueError("本机加密凭据无法使用，请重新绑定。") from None
    if owner != record["owner"] or not account or not password:
        raise ValueError("本机凭据与平台账号不一致。")
    return account, password


def forget_password(alias):
    from collection_state import file_lock

    path = pool_path()
    with file_lock(path.with_suffix(".lock")):
        _prepare_locked(path)
        with closing(_connect(path, write=True)) as db, db:
            directory = _read_accounts(db)
            if alias not in directory:
                raise ValueError("账号别名不存在。")
            directory[alias].pop("login", None)
            _write_account(db, alias, directory[alias])


def save_pool(pool):
    return save_account("legacy", pool)


@contextmanager
def _business_db():
    """业务只读 SQLite。初始化及旧版文件迁移仅由账号管理工具负责。"""
    path = pool_path()
    if not path.is_file():
        raise ValueError("未找到加密店铺数据库，请先在本机完成店铺授权。")
    try:
        with closing(_connect(path)) as db:
            yield db
    except sqlite3.Error:
        raise ValueError("店铺数据库读取失败，请检查文件完整性。") from None


def store_index(alias=None):
    """按绑定顺序列出店铺与所属账号，不读取登录凭据。"""
    if alias is not None:
        check_alias(alias)
    with _business_db() as db:
        rows = db.execute("""SELECT s.mall_id, s.alias FROM seller_accounts a
                          JOIN store_sessions s ON a.alias=s.alias
                          WHERE (? IS NULL OR s.alias=?) ORDER BY a.rowid,s.rowid""", (alias, alias))
        stores = dict(rows)
    if not stores:
        raise ValueError("没有匹配的已授权店铺，请核对账号。")
    for mall, owner in stores.items():
        check_alias(owner)
        if not re.fullmatch(r"[1-9][0-9]*", mall):
            raise ValueError("店铺数据库的店铺编号异常。")
    return stores


def load_pool(alias=None, targets=None):
    """业务共用的只读授权接口，指定店铺时仅打开目标店铺的会话。"""
    if alias is not None:
        check_alias(alias)
    if targets is not None:
        targets = set(targets)
        if not targets:
            return {}
    with _business_db() as db:
        directory = _read_accounts(db, account=alias, targets=targets)
    if not directory and targets is None:
        raise ValueError("没有匹配的已授权店铺，请核对账号。")
    result = {}
    for key, entry in directory.items():
        if alias and key != alias:
            continue
        for mall, cookie in entry["pool"].items():
            if targets is not None and mall not in targets:
                continue
            if mall in result:
                raise ValueError(f"店铺 {mall} 归属多个账号，请用 --account 指定一个账号。")
            result[mall] = cookie
    if targets is not None and set(targets) - result.keys():
        raise ValueError("登录清单未覆盖全部目标店铺，已停止，请先核对账号和入参表。")
    return result
