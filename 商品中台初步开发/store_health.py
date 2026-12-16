"""中台管理员查看本机已绑定店铺的只读授权状态。"""
import json
import os
import sys
from pathlib import Path

base = Path(os.environ.get("TEMU_UPLOAD", "E:/ai工作区/temu-upload")).parent
sys.path.insert(0, str(base / "代码/店铺现有商品采集"))
import temu_sessions


def stores():
    if not temu_sessions.pool_path().is_file():
        return []
    with temu_sessions._business_db() as db:
        return [dict(id=mall, name=name, alias=alias, updated=updated)
                for mall, name, alias, updated in db.execute(
                    """SELECT s.mall_id,s.store_name,s.alias,s.updated_at
                       FROM store_sessions s JOIN seller_accounts a ON a.alias=s.alias
                       ORDER BY a.rowid,s.rowid""")]


def run(args):
    if not args:
        return {"stores": stores()}
    if len(args) != 2:
        return {"error": "invalid"}
    import login_stores
    mall, updated = args
    try:
        state = login_stores.verify_bound_store(mall, updated)
    except (ValueError, OSError, KeyError, TypeError):
        state = "local_error"
    return {"state": state}


if __name__ == "__main__":
    try:
        print(json.dumps(run(sys.argv[1:])))
    except Exception:
        # 原始错误和平台响应仅留在进程内。
        print(json.dumps({"error": "unavailable"}))
