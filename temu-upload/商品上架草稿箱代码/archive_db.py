"""商品、逐店执行状态和平台回执共用本机 MySQL。"""

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path


DATABASE = "product_center"
LOGIN_PATH = "product-admin"
SCHEMA = Path(__file__).with_name("archive_schema.sql")


def execute(sql):
    client = shutil.which("mysql") or str(
        Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "MySQL/MySQL Server 8.0/bin/mysql.exe"
    )
    command = [client, f"--login-path={LOGIN_PATH}", f"--database={DATABASE}", "--default-character-set=utf8mb4",
               "--batch", "--raw", "--skip-column-names", "--binary-mode", "--skip-reconnect", "--connect-timeout=5"]
    result = subprocess.run(command, input=sql.encode("utf-8"), capture_output=True)
    if result.returncode:
        # 不把 mysql 回显的请求数据写到控制台。
        error = re.search(rb"ERROR (\d+)", result.stderr)
        code = error[1].decode() if error else str(result.returncode)
        raise OSError(f"归档库 {DATABASE} 操作失败（MySQL {code}），请检查连接、表结构和账号权限")
    return result.stdout.decode("utf-8").rstrip("\r\n")


def sensitive_rules():
    """每批一次读取类型码和补填规则，防止两次查询之间字典发生变化。"""
    data = execute("""
        SELECT JSON_OBJECT('name',敏感属性,'code',敏感类型码,'field',字段名称,
                           'unit',输入单位,'path',接口字段,'factor',换算倍率,
                           'required',填写要求,'precision',最多小数位,'max',参考上限)
          FROM 敏感属性填写字典 WHERE 是否敏感=1 ORDER BY 敏感类型码,字段名称
    """)
    if not data:
        raise ValueError("敏感类型码字典为空，请检查数据库")
    rules = {}
    for line in data.splitlines():
        item = json.loads(line)
        name, code = item.pop("name"), item.pop("code")
        rule = rules.setdefault(name, {"code": code, "fields": []})
        if item["field"]:
            rule["fields"].append(item)
    return rules


def sensitive_codes():
    return {name: rule["code"] for name, rule in sensitive_rules().items()}


def literal(value):
    if value is None:
        return "NULL"
    return "_utf8mb4 X'" + str(value).encode("utf-8").hex() + "'"


def json_text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def scope_hash(folder):
    normalized = os.path.normcase(str(folder.resolve())).encode("utf-8")
    return "X'" + hashlib.sha256(normalized).hexdigest() + "'"


def read(folder, key):
    sql = f"""
        START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY;
        SET @item = (SELECT id FROM listing_archive_item
                     WHERE scope_hash={scope_hash(folder)} AND 商品标识={literal(key)});
        SELECT JSON_OBJECT('archive',stage,'digest',source_digest,'images',image_digest,'targets',target_stores,
                           'sourceProperties',类目属性,'sourcePackage',JSON_ARRAY(包装类型,包装形状))
          FROM listing_archive_item WHERE id=@item;
        SELECT JSON_OBJECT('store',store_id,'status',status,'draftId',draft_id,
                           'productId',product_id,'expected',verification_snapshot)
          FROM listing_archive_store WHERE item_id=@item;
        SELECT JSON_OBJECT('store',store_id,'endpoint',endpoint,'httpStatus',http_status,
                           'request',request_body,'body',response_body)
          FROM listing_archive_response WHERE item_id=@item;
        COMMIT;
    """
    output = execute(sql)
    if not output:
        return None
    meta, *records = (json.loads(line) for line in output.split("\n"))
    data = {k: v for k, v in meta.items() if v is not None}
    if "targets" in data:
        data["targets"] = data["targets"].split(",")
    data["stores"] = {}
    for record in records:
        state = data["stores"].setdefault(record.pop("store"), {})
        if "endpoint" in record:
            endpoint = record.pop("endpoint")
            state.setdefault("responses", {})[endpoint] = record
        else:
            state.update({k: v for k, v in record.items() if v is not None})
    return data


def upsert(table, values, keys, *, select_item=False):
    columns = ",".join(f"`{k}`" for k in values)
    args = ",".join(values.values())
    updates = [f"`{k}`=incoming.`{k}`" for k in values if k not in keys]
    if select_item:
        updates.append("id=LAST_INSERT_ID(listing_archive_item.id)")
    return (f"INSERT INTO {table} ({columns}) VALUES ({args}) AS incoming "
            f"ON DUPLICATE KEY UPDATE {','.join(updates)};")


def listing_sql(*, historical=False):
    """Group business fields and image content independently of task keys and target stores."""
    fingerprint = """UNHEX(SHA2(JSON_ARRAY(
        COALESCE(i.image_digest,CONCAT('archive:',i.id)), i.商品图片标识, i.商品标题, i.类目路径, i.类目属性,
        i.规格1名称,i.规格1值,i.规格2名称,i.规格2值,i.SKU编码,i.`供应商价格(元)`,i.币种,i.`SKU价格(元)`,
        i.`建议售价(USD)`,i.库存,i.产地国家,i.产地地区ID,i.`毛重(g)`,i.`净重(g)`,i.`长(mm)`,i.`宽(mm)`,
        i.`高(mm)`,i.`是否敏感(0/1)`,i.敏感类型码,i.包装形状,i.包装类型,i.`净含量数值(g)`,
        i.净含量单位码,i.件数,i.件数单位码,i.合规协议版本,i.合规协议URL,
        (SELECT v.verification_snapshot->'$.skuLimits' FROM listing_archive_store v
          WHERE v.item_id=i.id AND v.verification_snapshot->'$.skuLimits' IS NOT NULL
          ORDER BY v.store_id LIMIT 1)
    ),256))"""
    if historical:
        source = """
            SELECT i.id, COALESCE(h.first_at,i.updated_at) AS first_at,
                   IF(h.first_at IS NULL,'历史档案时间','历史归档时间') AS origin
              FROM listing_archive_item i
              LEFT JOIN (SELECT 商品档案ID, MIN(上架时间) AS first_at FROM 上架商品记录表
                          GROUP BY 商品档案ID) h ON h.商品档案ID=i.id
             WHERE h.first_at IS NOT NULL OR EXISTS (
                SELECT 1 FROM listing_archive_store s WHERE s.item_id=i.id AND
                  ((s.status='verified' AND s.draft_id<>'') OR (s.status='created' AND s.product_id<>'')))
        """
        archived = f"""
            INSERT INTO 已上架商品回执 (商品档案ID,店铺ID,结果,平台编号,草稿ID,记录时间,时间来源)
            SELECT l.商品档案ID,h.店铺ID,'verified',h.草稿ID,h.草稿ID,MIN(h.上架时间),'历史归档时间'
              FROM 上架商品记录表 h JOIN listing_archive_item i ON h.商品档案ID=i.id
              JOIN 已上架商品 l ON l.资料摘要={fingerprint}
             GROUP BY l.商品档案ID,h.店铺ID,h.草稿ID
            ON DUPLICATE KEY UPDATE 记录时间=已上架商品回执.记录时间;
        """
    else:
        source = "SELECT @item AS id, @done AS first_at, '首次成功时间' AS origin"
        archived = ""
    return f"""
        SET @done=UTC_TIMESTAMP(6)+INTERVAL 8 HOUR;
        INSERT INTO 已上架商品 (商品档案ID,资料摘要,商品独立编码,上架时间,时间来源,商品图片标识,商品标识,商品标题)
        SELECT i.id, {fingerprint}, CONCAT(i.商品图片标识,'_',DATE_FORMAT(t.first_at,'%Y%m%d%H%i%s'),'_',
                            LPAD(i.id,GREATEST(6,CHAR_LENGTH(i.id)),'0')),
               t.first_at,t.origin,i.商品图片标识,i.商品标识,COALESCE(i.商品标题,'')
          FROM listing_archive_item i JOIN ({source}) t ON t.id=i.id
         WHERE i.商品图片标识 IS NOT NULL AND i.商品图片标识<>''
         ORDER BY t.first_at,i.id
        ON DUPLICATE KEY UPDATE 商品独立编码=已上架商品.商品独立编码;
        {archived}
        INSERT INTO 已上架商品回执 (商品档案ID,店铺ID,结果,平台编号,草稿ID,记录时间,时间来源)
        SELECT l.商品档案ID,s.store_id,s.status,IF(s.status='created',s.product_id,s.draft_id),
               s.draft_id,{'i.updated_at' if historical else '@done'},'{"历史档案时间" if historical else "首次成功时间"}'
          FROM listing_archive_store s JOIN listing_archive_item i ON i.id=s.item_id
          JOIN 已上架商品 l ON l.资料摘要={fingerprint}
         WHERE {'1' if historical else 's.item_id=@item'} AND
               ((s.status='verified' AND s.draft_id<>'') OR (s.status='created' AND s.product_id<>''))
        ON DUPLICATE KEY UPDATE 记录时间=已上架商品回执.记录时间;
    """


def install_listings():
    schema = SCHEMA.read_text(encoding="utf-8")
    execute(schema[schema.index("CREATE TABLE IF NOT EXISTS 已上架商品"):])
    execute("START TRANSACTION;\n" + listing_sql(historical=True) + "\nCOMMIT;")


def write(folder, key, data, row, image_folder, *, ledger_sql=None):
    # 每次事务同时提交商品状态及各店回执。网络请求始终在事务外进行。
    fields = {"scope_hash": scope_hash(folder), "scope_path": literal(folder.resolve()),
              "商品标识": literal(key), "stage": literal(data.get("archive")),
              "source_digest": literal(data.get("digest")), "image_digest": literal(data.get("images")),
              "target_stores": literal(",".join(data["targets"]) if data.get("targets") else None)}
    if row is not None:
        # 调用方只传入由工作表固定表头选出的字段。
        fields.update({k: literal(None if v == "" else v) for k, v in row.items() if k != "商品标识"})
    if image_folder is not None:
        fields["image_folder"] = literal(image_folder)
    statements = ["START TRANSACTION;", upsert("listing_archive_item", fields, ("scope_hash", "商品标识"),
                                               select_item=True), "SET @item=LAST_INSERT_ID();"]
    stores = data["stores"]
    removed = "DELETE FROM listing_archive_store WHERE item_id=@item"
    if stores:
        removed += " AND store_id NOT IN (" + ",".join(literal(store) for store in stores) + ")"
    statements.append(removed + ";")
    for store, state in stores.items():
        store_key = {"item_id": "@item", "store_id": literal(store)}
        expected = state.get("expected")
        values = dict(store_key, status=literal(state.get("status")), draft_id=literal(state.get("draftId")),
                      product_id=literal(state.get("productId")),
                      verification_snapshot=literal(json_text(expected) if expected is not None else None))
        statements.append(upsert("listing_archive_store", values, store_key))
        for endpoint, response in state.get("responses", {}).items():
            response_key = dict(store_key, endpoint=literal(endpoint))
            values = dict(response_key, http_status=literal(response["httpStatus"]),
                          request_body=literal(json_text(response["request"])), response_body=literal(response["body"]))
            statements.append(upsert("listing_archive_response", values, response_key))
    if any((s.get("status") == "verified" and s.get("draftId")) or
           (s.get("status") == "created" and s.get("productId")) for s in stores.values()):
        statements.append(listing_sql())
    # 中台明细与逐店回执共同提交。普通工作簿任务保持原来的事务内容。
    if ledger_sql:
        statements.append(ledger_sql)
    statements.append("COMMIT;")
    execute("\n".join(statements))


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--install-listings"]:
        install_listings()
    else:
        execute(SCHEMA.read_text(encoding="utf-8"))
        execute("START TRANSACTION;\n" + listing_sql(historical=True) + "\nCOMMIT;")
    print(f"归档表已就绪：{DATABASE}")
