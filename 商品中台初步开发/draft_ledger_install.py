"""增量建表和补录。每条只取原回执中能核实的内容，不用现有商品覆盖历史字段。"""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from draft_ledger import PROJECT, read, db
from draft_journal import insert_sql, lit, as_json, batch, event_kind, ADD, SAVE, QUERY
from draft_media import archive_previous, archive_package

HERE = Path(__file__).resolve().parent


def candidates():
    # 商品汇总会合并同款的不同任务，必须先按店铺和草稿 ID 找原始任务。
    columns = [k for k in batch.LEGACY_HEADERS if k not in ("商品标识","店铺ID")] + ["包装类型","包装形状"]
    fields = ",".join(f"'{k}',i.`{k}`" for k in columns)
    return read(f"""
        SELECT JSON_OBJECT(
          'code',i.商品标识,'title',i.商品标题,'group',i.商品图片标识,'listing',l.商品独立编码,
          'store',r.店铺ID,'draft',r.草稿ID,'time',r.记录时间,'timeSource',r.时间来源,
          'snapshot',s.verification_snapshot,'fields',JSON_OBJECT({fields},'敏感属性',m.敏感属性),
          'folder',i.image_folder,'scope',i.scope_path,'digest',i.image_digest,'sourceDigest',i.source_digest,
          'matched',s.item_id IS NOT NULL,
          'responses',(SELECT JSON_ARRAYAGG(JSON_OBJECT('path',a.endpoint,'request',a.request_body,
                                        'body',a.response_body,'status',a.http_status))
                        FROM listing_archive_response a WHERE a.store_id=s.store_id AND a.item_id=s.item_id))
        FROM 已上架商品回执 r JOIN 已上架商品 l ON l.商品档案ID=r.商品档案ID
        LEFT JOIN listing_archive_store s ON s.store_id=r.店铺ID AND s.draft_id=r.草稿ID
        JOIN listing_archive_item i ON i.id=COALESCE(s.item_id,r.商品档案ID)
        LEFT JOIN 敏感类型码字典 m ON m.敏感类型码=i.敏感类型码
        WHERE r.结果='verified' AND r.草稿ID<>'' AND NOT EXISTS (
            SELECT 1 FROM 草稿上架明细 d WHERE d.店铺ID=r.店铺ID AND d.草稿ID=r.草稿ID)
        ORDER BY r.记录时间,l.商品档案ID,r.店铺ID;
    """)


def requests(row):
    order = (ADD,SAVE+"#product",SAVE,QUERY)
    for r in sorted(row.get("responses") or [], key=lambda x: order.index(x["path"]) if x["path"] in order else 4):
        path, req = r["path"], r["request"]
        if path not in order or not isinstance(req, dict):
            continue
        if path == ADD:
            try:
                draft = json.loads(r["body"])["result"]["productDraftId"]
            except (ValueError, TypeError, KeyError):
                continue
        else:
            draft = req.get("productDraftId")
        if str(draft) == row["draft"]:
            yield r


def recover(row, library):
    manifest = []
    origin = "历史回执"
    if row["matched"] and row["code"].startswith("HC-") and not row["folder"]:
        with closing(sqlite3.connect((HERE/"local.sqlite").as_uri()+"?mode=ro",uri=True)) as local:
            local.execute("BEGIN")
            rows = local.execute("SELECT id FROM products WHERE json_extract(data,'$.code')=? "
                                 "AND json_extract(data,'$.group')=?", (row["code"],row["group"])).fetchall()
            if len(rows)==1:
                files = local.execute("SELECT path,bytes FROM media WHERE owner=? ORDER BY id",rows[0])
                manifest = archive_previous(files,row["digest"])
                if manifest and Path(row["scope"]) in (PROJECT/"草稿回执",PROJECT/"草稿回执"/("hub-"+row["store"])):
                    origin = "中台历史"
    elif row["folder"] and row["digest"]:
        # 只尝试原任务指向的图库路径，拒绝任意外部目录。整组摘要相符才允许补图。
        folder = Path(row["folder"])
        allowed = (PROJECT/"草稿箱实测",library)
        try:
            if (folder.name==row["group"] and ".." not in folder.parts
                    and any(folder.is_relative_to(p) for p in allowed)
                    and any(folder.resolve().is_relative_to(p.resolve()) for p in allowed)):
                batch.check_link(folder)
                rows, sku = batch.image_rows(folder)
                names = {r["文件名"] for r in rows if r["用途"]!="外包装图"} | {sku}
                packaging = {r["文件名"] for r in rows if r["用途"]=="外包装图"}
                # 共用包装上线前的旧版整组摘要还包括目录内的包装图。
                for files in [names] + ([names | packaging] if packaging else []):
                    if len(files)>200 or sum((folder/n).stat().st_size for n in files)>=160*1024**2:
                        continue
                    manifest = archive_previous(((n,(folder/n).read_bytes()) for n in sorted(files)),row["digest"])
                    if manifest:
                        for item in manifest:
                            if str(Path(item["name"])) in packaging:
                                item["role"] = "外包装图"
                        break
        except (ValueError,OSError):
            manifest = []
    package = (row.get("snapshot") or {}).get("packageSha256")
    if package:
        for file in (PROJECT.parent/"外包装图片.jpg",library/"外包装图片.jpg"):
            found = archive_package(file,package)
            if found:
                manifest.extend(found)
                break
    return origin, manifest


def history_sql(row, name, origin, manifest):
    key = "X'" + uuid4().hex + "'"
    notes = ["历史操作人和中台版本未记录。店铺名称按补录时的绑定显示。"]
    if not row["matched"]:
        notes.append("未找到本次投递的原任务，商品资料来自当时的同款汇总档案。")
    if row["timeSource"]=="历史档案时间":
        notes.append("仅有历史档案时间，实际投递及核验时间未知。")
    if manifest:
        notes.append("补录原图已与历史摘要核对。" if row["matched"] else "图片仅能与同款汇总档案核对。")
    if not any(i["role"]=="外包装图" for i in manifest):
        notes.append("未找到可核实的外包装原图。")
    snapshot = dict(fields=row["fields"],imageDigest=row["digest"],sourceDigest=row["sourceDigest"],notes=notes)
    sql = [insert_sql(dict(投递号=key,店铺ID=lit(row["store"]),店铺名称=lit(name),草稿ID=lit(row["draft"]),
             商品标识=lit(row["code"]),商品独立编码=lit(row["listing"]),商品标题=lit(row["title"] or ""),
             图片组=lit(row["group"] or ""),来源=lit(origin),记录时间=lit(row["time"]),
             时间来源=lit(row["timeSource"]),核验时间=lit(row["time"] if row["timeSource"]=="首次成功时间" else None),
             商品快照=as_json(snapshot),
             图片清单=as_json(manifest),核验快照=as_json(row["snapshot"])))]
    for seq, event in enumerate(requests(row),1):
        kind=event_kind(event["path"],event["request"])
        sql.append(f"""INSERT INTO 草稿上架事件(投递号,序号,阶段,响应码,请求,响应) VALUES
                    ({key},{seq},{lit(kind)},{lit(event["status"])},{as_json(event["request"])},{lit(event["body"])});""")
    return "\n".join(sql)


def backfill():
    from store_health import stores
    rows = candidates()
    if not rows:
        return 0
    try:
        names = {s["id"]:s["name"] for s in stores()}
    except (ValueError,OSError):
        names = {}
    library = Path((PROJECT/"图库目录.txt").read_text(encoding="utf-8-sig").strip())
    if not library.is_absolute():
        raise ValueError("请检查图库根目录")
    keys = {(r["store"],r["draft"]) for r in rows}
    if len(keys)!=len(rows):
        raise ValueError("多个任务关联同一店铺草稿，请先核实，未补录")
    for row in rows:
        origin, manifest = recover(row, library)
        sql = history_sql(row,names.get(row["store"]) or "",origin,manifest)
        db.execute("START TRANSACTION;\n"+sql+"\nCOMMIT;")
    return len(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install",action="store_true")
    parser.add_argument("--backfill",action="store_true")
    args = parser.parse_args()
    if os.environ.get("TEST_DB"):
        parser.error("测试环境不能操作正式明细")
    if args.install:
        db.execute((HERE/"draft_ledger.sql").read_text(encoding="utf-8"))
    if args.backfill:
        with batch.batch_lock(PROJECT/"草稿回执"):
            print("新增历史明细",backfill())
    print(db.execute("""SELECT '明细',COUNT(*),'涉及店铺',COUNT(DISTINCT 店铺ID),'原图引用',SUM(JSON_LENGTH(图片清单))
                         FROM 草稿上架明细;
                         SELECT '报文',COUNT(*) FROM 草稿上架事件;"""))
