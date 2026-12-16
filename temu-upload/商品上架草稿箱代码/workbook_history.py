"""先提交逐店记录，再移动原表；中断时从数据库里的待归档记录继续。"""

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import batch_upload as batch


HISTORY_DIR = "上架记录"
BEIJING = timezone(timedelta(hours=8))
db = batch.archive_db


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def finish_move(source, destination, batch_id, digest):
    if not destination.exists():
        if not source.is_file() or file_digest(source) != digest:
            raise ValueError(f"待归档批次 {batch_id} 的原表缺失或已修改，请恢复该批次原表后重跑")
        if source.with_name("~$" + source.name).exists():
            raise ValueError(f"请关闭 Excel 中的 {source.name}，再运行以完成归档")
        source.rename(destination)
        if file_digest(destination) != digest:
            if not source.exists():
                destination.rename(source)
            raise ValueError("移动期间工作簿内容变化，请核对原表")
    elif file_digest(destination) != digest:
        raise ValueError(f"归档文件与批次摘要不符，请核对 {destination}")
    db.execute(f"UPDATE 上架商品记录表 SET 归档状态='已归档' WHERE 批次号={db.literal(batch_id)};")
    print(f"入参表已归档：{destination}", flush=True)


def resume_pending(source, history):
    result = db.execute(f"""
        SELECT DISTINCT JSON_OBJECT('batch', 批次号, 'file', 归档文件, 'digest', 文件摘要)
        FROM 上架商品记录表 WHERE 源表标记={db.scope_hash(source)} AND 归档状态='待归档';
    """)
    for line in result.splitlines():
        entry = json.loads(line)
        destination = Path(entry["file"])
        if destination != batch.children_path(history, destination.name):
            raise ValueError(f"待归档文件与当前历史目录不一致：{destination}")
        finish_move(source, destination, entry["batch"], entry["digest"])


def record_and_move(source, history, reports, original, verified):
    batch.ensure_same_book(source, original)
    batch_id = uuid.uuid4().hex
    now = datetime.now(BEIJING)
    name = f"{source.stem}_{now:%Y%m%d_%H%M%S}_{batch_id[:8]}{source.suffix}"
    destination = batch.children_path(history, name)
    if destination.exists():
        raise FileExistsError(destination)
    digest = hashlib.sha256(original).hexdigest()
    statements = ["START TRANSACTION;"]
    receipt_scope = db.scope_hash(reports)
    workbook_scope = db.scope_hash(source)
    columns = ("批次号,上架时间,商品档案ID,商品标识,商品标题,商品图片标识,店铺ID,草稿ID,"
               "源表行号,源表标记,文件摘要,归档文件,归档状态")
    for plan, store, draft_id in verified:
        # 按已核验的逐店回执关联主档；回执若不一致，非空外键使整批回滚。
        item = f"""(SELECT i.id FROM listing_archive_item i JOIN listing_archive_store s ON s.item_id=i.id
                    WHERE i.scope_hash={receipt_scope} AND i.商品标识={db.literal(plan.key)}
                      AND s.store_id={db.literal(store)} AND s.draft_id={db.literal(draft_id)}
                      AND s.status='verified')"""
        values = [db.literal(batch_id), db.literal(now.strftime("%Y-%m-%d %H:%M:%S.%f")), item,
                  db.literal(plan.key), db.literal(plan.row["商品标题"]), db.literal(plan.group),
                  db.literal(store), db.literal(draft_id), str(plan.number), workbook_scope,
                  db.literal(digest), db.literal(destination), "'待归档'"]
        statements.append(f"INSERT INTO 上架商品记录表 ({columns}) VALUES ({','.join(values)});")
    statements.append("COMMIT;")
    db.execute("\n".join(statements))
    finish_move(source, destination, batch_id, digest)
