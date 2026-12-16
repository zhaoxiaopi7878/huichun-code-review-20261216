"""从采集器生成的 <mallid>.xlsx 或 <mallid>.jsonl 原子导入本店商品。"""
import argparse
import json
import os
import re
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryFile

def numeric_id(value):
    if not re.fullmatch(r"[0-9]{1,20}", str(value)) or not 0 < int(value) < 2**64:
        raise ValueError(f"无效的数字 ID: {value!r}")
    return int(value)

def workbook_rows(path, mall):
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True)
    try:
        listing = book["Products"].iter_rows(values_only=True, max_col=3)
        raw = book["RawRecords"].iter_rows(values_only=True, max_col=4)
        if next(listing, None) != ("RecordNumber", "MallId", "ProductId"):
            raise ValueError("Products 表头与采集格式不符")
        if next(raw, None) != ("RecordNumber", "ProductId", "PartNumber", "RecordJson"):
            raise ValueError("RawRecords 表头与采集格式不符")
        products = {}
        for number, store, product in listing:
            number = numeric_id(number)
            if number in products or numeric_id(store) != mall:
                raise ValueError(f"Products 记录 {number} 重复或店铺 ID 不符")
            products[number] = numeric_id(product)
        parts = defaultdict(dict)
        for number, product, part, chunk in raw:
            number, part = numeric_id(number), numeric_id(part)
            if products.get(number) != numeric_id(product):
                raise ValueError(f"RawRecords 记录 {number} 与 Products 不匹配")
            if part in parts[number] or not isinstance(chunk, str):
                raise ValueError(f"记录 {number} 的分段 {part} 重复或内容无效")
            parts[number][part] = chunk
        for number, product in products.items():
            chunks = parts.pop(number, {})
            if not chunks or max(chunks) != len(chunks):
                raise ValueError(f"记录 {number} 缺少 JSON 分段")
            row = json.loads("".join(chunks[i] for i in range(1, len(chunks) + 1)))
            if not isinstance(row, dict) or numeric_id(row.get("productId")) != product:
                raise ValueError(f"记录 {number} 的原始商品 ID 不符")
            yield row
    finally:
        book.close()


def jsonl_rows(path):
    with path.open(encoding="utf-8-sig") as source:
        for line in source:
            yield json.loads(line)


def import_file(path, login_path):
    mall = numeric_id(path.stem)
    if path.suffix.lower() == ".xlsx":
        from workbook_import import import_workbook
        return import_workbook(path, mall, login_path)
    products = defaultdict(set)
    for line_number, row in enumerate(jsonl_rows(path), 1):
        if not isinstance(row, dict) or "productId" not in row:
            raise ValueError(f"第 {line_number} 条记录缺少 productId")
        if numeric_id(row.get("mallId", mall)) != mall:
            raise ValueError(f"第 {line_number} 条记录店铺与文件名不符")
        product = numeric_id(row["productId"])
        products[product].add(json.dumps(row, sort_keys=True, ensure_ascii=False,
                                         separators=(",", ":"), allow_nan=False))
    client = shutil.which("mysql") or os.path.join(
        os.environ.get("ProgramFiles", ""), "MySQL", "MySQL Server 8.0", "bin", "mysql.exe")
    with TemporaryFile() as sql:
        sql.write(f"""CREATE TEMPORARY TABLE import_guard (ok INT NOT NULL CHECK(ok=1));
INSERT INTO import_guard VALUES (GET_LOCK('product_center.collect.{mall}', 60));
SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
START TRANSACTION;
SET @added = 0;
""".encode("ascii"))
        from catalog_import import append_catalog
        grouped = ((pid, map(json.loads, sorted(records))) for pid, records in sorted(products.items()))
        append_catalog(sql, mall, grouped, path)
        sql.write(b"COMMIT;\nSELECT @added;\n")
        sql.seek(0)
        result = subprocess.run([client, f"--login-path={login_path}", "--batch", "--skip-force",
                                 "--skip-column-names", "--default-character-set=utf8mb4",
                                 "--skip-reconnect", "product_center"], stdin=sql, check=True,
                                stdout=subprocess.PIPE)
    added = int(result.stdout.strip())
    print(f"店铺 {mall} 新增 {added} 个商品，已存在 {len(products)-added} 个")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--login-path", default="product-admin")
    args = parser.parse_args()
    import_file(args.file, args.login_path)
