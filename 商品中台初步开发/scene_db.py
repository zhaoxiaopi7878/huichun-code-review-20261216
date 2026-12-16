"""商品场景规则安装、图片组匹配写入与预上架快照读取。"""
import argparse
import hashlib
import json
import ntpath
import os
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from scene_category import SceneIndex, load_index, result

HERE = Path(__file__).resolve().parent
SCHEMA = HERE / "scene_schema.sql"


def digest(text):
    return "X'" + hashlib.sha256(text.lower().encode("utf-8")).hexdigest() + "'"


def scope(folder):
    # 与 groups.mjs 的 win32.normalize、去末尾分隔符、转小写保持一致。
    return digest(ntpath.normpath(str(folder)).rstrip("\\"))


def records(db, sql):
    return [json.loads(line) for line in db.execute(sql).split("\n") if line.strip()]


def read_index(db):
    rows = records(db, "SELECT JSON_ARRAY(场景ID,场景名称,主营品类) FROM 商品场景规则 WHERE 启用=1;")
    return SceneIndex({code: (name, category) for code, name, category in rows})


def batches(values):
    for start in range(0, len(values), 500):
        yield ",".join(values[start:start + 500])


def write_matches(db, folder, rows, *, backfill_ms=None):
    root = scope(folder)
    values = []
    for row in rows:
        if not re.fullmatch("[0-9a-fA-F]{64}", row["signature"]):
            raise ValueError("图片签名无效，请重新读取图片组")
        fields = [root, digest(row["group"]), db.literal(row["group"]), "X'" + row["signature"] + "'",
                  db.literal(row["sceneMatch"]), db.literal(row["sceneId"] or None),
                  db.literal(row["sceneName"] or None), db.literal(row["businessCategory"] or None), "@scan_time"]
        values.append("(" + ",".join(fields) + ")")
    # 首次安装只补缺失数据。之后每次成功扫描都在一个事务内发布该目录的完整清单。
    clock = "NOW(6)" if backfill_ms is None else f"FROM_UNIXTIME({int(backfill_ms)} / 1000)"
    sql = ["START TRANSACTION;", f"SET @scan_time={clock};"]
    update = """图片组名称=new.图片组名称,图片签名=new.图片签名,匹配状态=new.匹配状态,
        场景ID=new.场景ID,场景名称=new.场景名称,主营品类=new.主营品类,在清单=1,扫描时间=@scan_time"""
    if backfill_ms is not None:
        update = "匹配ID=图片组场景匹配.匹配ID"
    for batch in batches(values):
        sql.append(f"""INSERT INTO 图片组场景匹配
            (图库键,图片组键,图片组名称,图片签名,匹配状态,场景ID,场景名称,主营品类,扫描时间)
            VALUES {batch} AS new ON DUPLICATE KEY UPDATE {update};""")
    if backfill_ms is None:
        sql.append(f"""UPDATE 图片组场景匹配 SET 在清单=0
            WHERE 图库键={root} AND 在清单=1 AND 扫描时间<>@scan_time;""")
    sql.append("COMMIT;")
    db.execute("\n".join(sql))


def scan_matches(db, folder, rows):
    index = read_index(db)
    valid = [row for row in rows if not row.get("error")]
    for row in valid:
        row.update(index.match(row["group"]))
    write_matches(db, folder, valid)


def saved_matches(db, folder, groups):
    """加入预上架只取本次扫描的结果，不因扫描后改过规则而静默改类。"""
    if not groups:
        return []
    keys = ",".join(digest(row["group"]) for row in groups)
    matches = records(db, f"""SELECT JSON_ARRAY(图片组名称,HEX(图片签名),匹配状态,场景ID,场景名称,主营品类)
        FROM 图片组场景匹配 WHERE 图库键={scope(folder)} AND 图片组键 IN ({keys}) AND 在清单=1;""")
    by_name = {(group, signature.lower()): result(method, code or "", name or "", category)
               for group, signature, method, code, name, category in matches}
    try:
        return [by_name[row["group"], row["signature"].lower()] for row in groups]
    except KeyError:
        raise ValueError("图片组匹配记录已变动，请重新读取文件夹图片组") from None


def install(db):
    index = load_index()
    if index is None:
        raise ValueError("无法读取初始场景规则")
    categories = sorted({category for _, category in index.by_id.values() if category})
    rules = ["(" + ",".join(db.literal(v) for v in (code, name, category)) + ")"
             for code, (name, category) in index.by_id.items()]
    db.execute(SCHEMA.read_text(encoding="utf-8"))
    sql = ["START TRANSACTION;"]
    for batch in batches(["(" + db.literal(category) + ")" for category in categories]):
        sql.append(f"""INSERT INTO 主营品类 (主营品类) VALUES {batch}
            ON DUPLICATE KEY UPDATE 主营品类=主营品类.主营品类;""")
    for batch in batches(rules):
        sql.append(f"""INSERT INTO 商品场景规则 (场景ID,场景名称,主营品类) VALUES {batch}
            ON DUPLICATE KEY UPDATE 场景ID=商品场景规则.场景ID;""")
    sql.append("COMMIT;")
    db.execute("\n".join(sql))


def backfill(db, path):
    # 只读扫描缓存的字段，不读取账号、运营名单、店铺或商品正文。
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as local:
        for folder, raw in local.execute("SELECT folder,snapshot FROM image_group_scans"):
            snapshot = json.loads(raw)
            rows = snapshot["rows"]
            index = read_index(db)
            for row in rows:
                if not row.get("sceneMatch") or row["sceneMatch"] == "unavailable":
                    row.update(index.match(row["group"]))
            write_matches(db, folder, rows, backfill_ms=snapshot["readAt"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", action="store_true", help="建表并补充未收录的场景，不覆盖数据库已有的规则")
    parser.add_argument("--backfill", action="store_true", help="从当前中台的 SQLite 扫描缓存补录缺失的匹配记录")
    args = parser.parse_args()
    if os.environ.get("TEST_DB"):
        parser.error("测试环境不能安装到正式数据库")
    project = Path(os.environ.get("TEMU_UPLOAD") or r"E:\ai工作区\temu-upload")
    sys.path.insert(0, str(project / "商品上架草稿箱代码"))
    import archive_db as db
    if args.install:
        install(db)
    if args.backfill:
        backfill(db, HERE / "local.sqlite")
    print(db.execute("""SELECT '主营品类', COUNT(*) FROM 主营品类
        UNION ALL SELECT '场景规则',COUNT(*) FROM 商品场景规则
        UNION ALL SELECT '归属待核对',COUNT(*) FROM 商品场景规则 WHERE 主营品类 IS NULL
        UNION ALL SELECT '清单内图片组',COUNT(*) FROM 图片组场景匹配 WHERE 在清单=1
        UNION ALL SELECT '已匹配品类',COUNT(*) FROM 图片组场景匹配 WHERE 在清单=1 AND 主营品类 IS NOT NULL
        UNION ALL SELECT '轮流分配记录',COUNT(*) FROM 上架轮流分配记录;"""))


if __name__ == "__main__":
    main()
