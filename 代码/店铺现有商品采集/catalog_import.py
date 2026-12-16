"""商品首次入库，按款式追加状态快照。调用方负责店铺锁和事务。"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import subprocess

CST = timezone(timedelta(hours=8))
STATUS_KEYS = ("skcStatus", "skcTopStatus", "skcSecondaryStatus", "skcSiteStatus", "removeStatus")


def number(value):
    if value is None:
        return "NULL"
    if type(value) is int or (isinstance(value, str) and value.isascii() and value.isdecimal()):
        return str(int(value))
    raise ValueError(f"状态码或款式 ID 非整数：{value!r}")


def literal(obj):
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return "CONVERT(X'" + raw.encode().hex() + "' USING utf8mb4)"


def stamp(date):
    return date.astimezone(CST).strftime("%Y-%m-%d %H:%M:%S.%f")


def append_catalog(sql, mall, grouped, file, *, fallback=None):
    """每次只保留一件商品的完整 JSON。已有正式商品不覆盖，状态快照单独追加。"""
    mall = int(mall)
    default = fallback or datetime.fromtimestamp(file.stat().st_mtime, CST)
    codes, counts, snapshots = set(), {}, []
    for pid, records in grouped:
        pid = int(pid)
        rows = list(records)
        if not rows:
            raise ValueError("商品缺少原始明细")
        for row in rows:
            if int(row["productId"]) != pid or int(row.get("mallId", mall)) != mall:
                raise ValueError(f"原始记录归属错误 {mall}/{pid}")
            status = {k: v for k, v in row.items() if k.endswith("Status") and v is not None}
            if not status:
                continue
            date = default
            if row.get("statusObservedAt"):
                date = datetime.fromisoformat(row["statusObservedAt"])
                if date.tzinfo is None:
                    raise ValueError("状态时间缺少时区")
            observed = stamp(date)
            if row.get("statusCountResult"):
                counts[observed] = row["statusCountResult"]
            for k, v in status.items():
                if k in STATUS_KEYS or (k.isascii() and k.isidentifier() and type(v) is int):
                    codes.add((k, number(v)))
            skc = number(row.get("productSkcId") or 0)
            values = ",".join(number(status.get(k)) for k in STATUS_KEYS)
            snapshots.append(f"({mall},{pid},{skc},'{observed}',{values},{literal(status)})")
        sql.write((f"INSERT INTO existing_products(mall_id,product_id,product_records) "
                   f"SELECT {mall},{pid},{literal(rows)} WHERE NOT EXISTS "
                   f"(SELECT 1 FROM existing_products WHERE mall_id={mall} AND product_id={pid});\n"
                   "SET @added=COALESCE(@added,0)+ROW_COUNT();\n").encode("ascii"))
    for result in counts.values():
        for top in result["skcTopStatusCountList"]:
            codes.add(("skcTopStatus", number(top["skcTopStatus"])))
            for sub in top.get("skcSecondaryStatusCountList") or []:
                codes.add(("skcSecondaryStatus", number(sub["skcSecondaryStatus"])))
    for k, v in sorted(codes):
        sql.write((f"INSERT INTO product_status_dictionary(field_name,status_code,source) "
                   f"VALUES ('{k}',{v},'Temu skc/pageQuery or countStatus') "
                   "ON DUPLICATE KEY UPDATE status_code=status_code;\n").encode("ascii"))
    for observed, result in counts.items():
        sql.write((f"INSERT INTO product_status_counts VALUES({mall},'{observed}',{literal(result)}) "
                   "ON DUPLICATE KEY UPDATE mall_id=mall_id;\n").encode("ascii"))
    for i in range(0, len(snapshots), 300):
        sql.write(("INSERT INTO product_status_history "
                   "(mall_id,product_id,skc_id,observed_at,skc_status,skc_top_status,"
                   "skc_secondary_status,skc_site_status,remove_status,raw_status) VALUES "
                   + ",".join(snapshots[i:i+300]) + " ON DUPLICATE KEY UPDATE mall_id=mall_id;\n").encode("ascii"))


def backfill(batch):
    """从本机五张表还原旧批次。按原工作簿时间标记，核对 ID、款式和分段后才提交。"""
    from tempfile import TemporaryFile
    mysql = ["mysql", "--login-path=product-admin", "--default-character-set=utf8mb4",
             "--batch", "--raw", "--skip-column-names", "--skip-force", "--skip-reconnect",
             "product_center"]
    for path in sorted(batch.glob("*.xlsx")):
        if not path.stem.isdecimal():
            continue
        mall = int(path.stem)
        query = f"""SET SESSION group_concat_max_len=16777216;
          SELECT p.ProductId,p.ProductSkcId,p.SkcStatus,COUNT(r.PartNumber),MAX(r.PartNumber),
                 COUNT(DISTINCT r.PartNumber),MIN(r.PartNumber),
                 GROUP_CONCAT(r.RecordJson ORDER BY r.PartNumber SEPARATOR '')
          FROM collected_products p LEFT JOIN collected_raw_records r USING(MallId,ProductId,RecordNumber)
          WHERE p.MallId={mall} GROUP BY p.MallId,p.ProductId,p.RecordNumber ORDER BY p.ProductId;"""
        data = subprocess.run(mysql, input=query.encode(), capture_output=True, check=True).stdout
        products = defaultdict(list)
        for line in data.split(b"\n"):
            if not line:
                continue
            pid, skc, code, n, last, distinct, first, body = line.split(b"\t", 7)
            row = json.loads(body)
            if (n != last or n != distinct or first != b"1" or int(skc) != int(row["productSkcId"])
                    or int(code) != row["skcStatus"]):
                raise ValueError(f"历史明细校验失败 {mall}/{pid}")
            products[int(pid)].append(row)
        with TemporaryFile() as sql:
            sql.write(f"""CREATE TEMPORARY TABLE import_guard (ok INT NOT NULL CHECK(ok=1));
INSERT INTO import_guard VALUES (GET_LOCK('product_center.collect.{mall}',60));
SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
START TRANSACTION;
SET @added=0;
""".encode())
            append_catalog(sql, mall, products.items(), path)
            sql.write(b"COMMIT; SELECT @added;\n")
            sql.seek(0)
            result = subprocess.run(mysql, stdin=sql, stdout=subprocess.PIPE, check=True)
            print(mall, "checked", len(products), "added", int(result.stdout), flush=True)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="只用于初始历史采集表补录")
    parser.add_argument("batch", type=Path)
    backfill(parser.parse_args().batch)
