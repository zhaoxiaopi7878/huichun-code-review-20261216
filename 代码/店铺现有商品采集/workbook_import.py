"""按店铺、商品和款式向五张采集表追加首次出现的完整记录。"""
import json
import os
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryFile
from contextlib import contextmanager

from openpyxl import load_workbook
from catalog_import import append_catalog

HEADERS = {
    "Products": "RecordNumber MallId ProductId ProductName ProductEnName ProductSkcId GoodsId CategoryPath LeafCategoryId MainImageUrl TotalSalesVolume SkcStatus OriginCountry OriginCountryCode OriginRegion OriginRegionId ManufacturingCountryCodes InventoryRegion RestrictedSites RestrictedPgSites",
    "SKUs": "RecordNumber ProductId ProductSkcId ProductSkuId Specifications SupplierPriceMinorUnits Currency ExternalCode ThumbnailUrl PackageLengthMm PackageWidthMm PackageHeightMm GrossWeightG NetWeightG",
    "Attributes": "RecordNumber ProductId AttributeName AttributeValue Unit NumericInput ExtendedValue PropertyId ValueId ReferencePropertyId TemplatePropertyId AttributeSource",
    "Images": "RecordNumber ProductId ImageOrder ImageName Role SaveOrder CarouselOrder FilePath SourceUrl SkcId SkuId SHA256",
    "RawRecords": "RecordNumber ProductId PartNumber RecordJson",
}
TABLES = {
    "Products": "collected_products",
    "SKUs": "collected_skus",
    "Attributes": "collected_attributes",
    "Images": "collected_images",
    "RawRecords": "collected_raw_records",
}


def literal(value):
    if value is None:
        return "NULL"
    if isinstance(value, (int, float)):
        return json.dumps(value, allow_nan=False)
    if not isinstance(value, str):
        raise ValueError(f"不支持的单元格类型 {type(value).__name__}")
    return "CONVERT(X'" + value.encode("utf-8").hex() + "' USING utf8mb4)"


def product_key(value):
    text = str(value)
    if not text.isascii() or not text.isdecimal() or not (0 < int(text) < 2**64):
        raise ValueError(f"商品 ID 无效：{value!r}")
    return int(text)


@contextmanager
def locked_import(client, login_path, mall, product_ids):
    # 领取店铺锁、读取去重键和提交均在同一连接。连接中断会释放锁并回滚。
    cmd = [client, f"--login-path={login_path}", "--batch", "--raw", "--unbuffered",
           "--skip-column-names", "--skip-force", "--skip-reconnect",
           "--default-character-set=utf8mb4", "product_center"]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as db:
        try:
            db.stdin.write(f"""CREATE TEMPORARY TABLE import_guard (ok INT NOT NULL CHECK(ok=1));
INSERT INTO import_guard VALUES (GET_LOCK('product_center.collect.{mall}', 60));
CREATE TEMPORARY TABLE requested (ProductId BIGINT UNSIGNED PRIMARY KEY);
""".encode("ascii"))
            for start in range(0, len(product_ids), 500):
                values = ",".join(f"({p})" for p in product_ids[start:start + 500])
                db.stdin.write(f"INSERT INTO requested VALUES {values};\n".encode("ascii"))
            db.stdin.write(f"""SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
START TRANSACTION;
SELECT p.ProductId,p.RecordNumber,HEX(p.ProductSkcId) FROM requested r
JOIN collected_products p ON p.MallId={mall} AND p.ProductId=r.ProductId;
SELECT 'READY';
""".encode("ascii"))
            db.stdin.flush()
            styles = set()
            last_number = defaultdict(int)
            for line in db.stdout:
                line = line.rstrip(b"\r\n")
                if line == b"READY":
                    break
                product, number, skc = line.split(b"\t")
                pid = int(product)
                styles.add((pid, None if skc == b"NULL" else bytes.fromhex(skc.decode()).decode()))
                last_number[pid] = max(last_number[pid], int(number))
            else:
                raise RuntimeError("读取已有商品键失败，尚未导入")
            yield db.stdin, styles, last_number
            db.stdin.write(b"COMMIT;\n")
            db.stdin.close()
            if db.wait():
                raise RuntimeError("MySQL 未确认商品导入事务")
        finally:
            if not db.stdin.closed:
                db.stdin.close()


def write_sheet(sql, sheet, mall, products, fragments, styles, last_number, destinations):
    name = sheet.title
    rows = iter(sheet.values)
    headers = HEADERS[name].split()
    if next(rows, None) != tuple(headers):
        raise ValueError(f"{name} 表头不匹配")
    cols = headers if name == "Products" else ["MallId", "SheetRow", *headers]
    prefix = f"INSERT INTO {TABLES[name]} ({','.join(cols)}) VALUES "
    buffer = []
    size = count = 0

    def flush():
        sql.write((prefix + ",".join(buffer) + ";\n").encode("ascii"))
        buffer.clear()

    for sheet_row, row in enumerate(rows, 2):
        if len(row) != len(headers):
            raise ValueError(f"{name} 第 {sheet_row} 行列数不匹配")
        item = dict(zip(headers, row))
        number, product = item["RecordNumber"], item["ProductId"]
        pid = product_key(product)
        if type(number) is not int or number < 1:
            raise ValueError(f"{name} 第 {sheet_row} 行记录号或商品 ID 无效")
        if name == "Products":
            if str(item["MallId"]) != str(mall) or number in products:
                raise ValueError(f"Products 第 {sheet_row} 行店铺或记录号不匹配")
            products[number] = product
            skc = item["ProductSkcId"]
            key = (pid, None if skc is None else str(skc))
            if key not in styles:
                styles.add(key)
                destinations[number] = max(number, last_number[pid] + 1)
                last_number[pid] = destinations[number]
        elif products.get(number) != product:
            raise ValueError(f"{name} 第 {sheet_row} 行关联不到商品")
        if name == "RawRecords":
            part = item["PartNumber"]
            if type(part) is not int or part < 1 or part in fragments[number]:
                raise ValueError(f"RawRecords 第 {sheet_row} 行分段号无效")
            fragments[number][part] = item["RecordJson"]
        if number not in destinations:
            continue
        stored = (destinations[number], *row[1:])
        values = stored if name == "Products" else (mall, sheet_row, *stored)
        encoded = "(" + ",".join(map(literal, values)) + ")"
        buffer.append(encoded)
        size += len(encoded)
        count += 1
        if size >= 512_000 or len(buffer) >= 500:
            flush()
            size = 0
    if buffer:
        flush()
    return count


def import_workbook(path, mall, login_path):
    client = shutil.which("mysql") or str(Path(os.environ["ProgramFiles"]) /
                                         "MySQL/MySQL Server 8.0/bin/mysql.exe")
    book = load_workbook(path, read_only=True)
    try:
        if set(book.sheetnames) != set(TABLES):
            raise ValueError("工作表集合与采集器不匹配")
        ids = sorted({product_key(r[0]) for r in book["Products"].iter_rows(
            min_row=2, min_col=3, max_col=3, values_only=True)})
        with locked_import(client, login_path, mall, ids) as (stream, styles, last_number), TemporaryFile() as sql:
            products = {}
            fragments = defaultdict(dict)
            destinations = {}
            counts = {s: write_sheet(sql, book[s], mall, products, fragments, styles,
                                     last_number, destinations) for s in TABLES}
            grouped = defaultdict(list)
            for number, product in products.items():
                parts = fragments.pop(number, {})
                if not parts or max(parts) != len(parts):
                    raise ValueError(f"记录 {number} 缺少原始分段")
                data = json.loads("".join(parts[i] for i in range(1, len(parts) + 1)))
                if str(data["productId"]) != str(product) or str(data.get("mallId", mall)) != str(mall):
                    raise ValueError(f"记录 {number} 的原始数据归属不匹配")
                grouped[int(product)].append(data)
            append_catalog(sql, mall, sorted(grouped.items()), path)
            sql.seek(0)
            shutil.copyfileobj(sql, stream)
    finally:
        book.close()
    print(f"店铺 {mall} 跳过 {len(products)-counts['Products']} 条已有记录，新增 "
          + ", ".join(f"{s}={n}" for s, n in counts.items()))
