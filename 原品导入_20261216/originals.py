"""从属性合集导入 MySQL 原品库。默认只试跑。相同原品码有差异时整批拒绝覆盖。"""
import argparse
from collections import Counter
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import sys

from openpyxl import load_workbook

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'temu-upload' / '商品上架草稿箱代码'))
import archive_db as db

SHEET = "属性合集"
HEAD = ("原品编码", "名称", "属性", "敏感属性", "毛重(g)", "净重(g)", "长(mm)", "宽(mm)", "高(mm)")
COLS = ("原品码", "原品名", "类目属性", *HEAD[3:], "来源文件", "来源表", "来源行", "文件摘要")
FIELDS = ",".join(f"\x60{k}\x60" for k in COLS)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def clean_text(value):
    if value is None:
        return None
    require(isinstance(value, str), "文本列含非文本单元格")
    return value.strip(" \t\r\n\u00a0\u3000\ufeff\u200b") or None


def parse_attributes(value):
    lines = []
    seen = set()
    for raw in (clean_text(value) or "").splitlines():
        if not raw.strip():
            continue
        k, sep, v = raw.replace("＝", "=", 1).partition("=")
        k, v = clean_text(k), clean_text(v)
        require(k and sep and v, f"属性缺少名称、等号或值 {raw!r}")
        if (k, v) not in seen:
            lines.append(f"{k}={v}")
            seen.add((k, v))
    return "\n".join(lines) or None


def number(v, dimension):
    if v is None or isinstance(v, str) and not v.strip():
        return None
    require(type(v) in (int, float, str) and re.fullmatch(r"\d+(?:\.\d+)?", str(v).strip()),
            f"非数值的尺寸或重量 {v!r}")
    d = Decimal(str(v).strip())
    require(d > 0 and d < (2**32 if dimension else 10**10), f"尺寸或重量越界 {v!r}")
    require(d == d.quantize(Decimal(1 if dimension else "0.0001")), f"尺寸或重量精度异常 {v!r}")
    return int(d) if d == int(d) else d


def read_source(path, digest, content):
    book = load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)
    cleaned = Counter()
    rows = {}
    try:
        sheet = book[SHEET]
        sheet.reset_dimensions()
        stream = iter(sheet.rows)
        header = tuple(clean_text(c.value) for c in next(stream))
        require(header[:len(HEAD)] == HEAD and not any(header[len(HEAD):]), "属性合集表头有变化，请核对映射")
        for n, cells in enumerate(stream, 2):
            values = [c.value for c in cells]
            if all(v is None for v in values):
                continue
            try:
                require(not any(c.data_type in ('f', 'e') for c in cells), "主表含公式或错误值")
                require(all(v is None for v in values[len(HEAD):]), "有未映射列")
                values.extend([None] * (len(HEAD) - len(values)))
                code, name, attrs, sensitive = map(clean_text, values[:4])
                require(code and re.fullmatch(r"YP-[A-Za-z0-9-]+", code), "原品编码为空或格式异常")
                require(code not in rows, f"原品编码重复 {code}")
                require(name, "缺少名称")
                name = re.sub(r"\s+", " ", name)
                attrs = parse_attributes(attrs)
                cleaned['属性格式整理'] += attrs != values[2]
                cleaned['名称空格整理'] += name != values[1]
                cleaned['编码边缘空格整理'] += code != values[0]
                measures = [number(v, i >= 2) for i, v in enumerate(values[4:9])]
                gross, net = measures[:2]
                require(not (gross and net and net > gross), "净重大于毛重")
                rows[code] = [code, name, attrs, sensitive, *measures, path.name, SHEET, n, digest]
            except ValueError as exc:
                raise ValueError(f"{SHEET}第 {n} 行，{exc}") from exc
        require(rows, "主表为空")
        if "Sheet1" in book:
            ref = list(book["Sheet1"].values)
            require(ref[0][:2] == ("sku", "商品名称"), "Sheet1 不是预期的变动汇总")
            pairs = [(clean_text(c), re.sub(r"\s+", " ", clean_text(t))) for c, t, *_ in ref[1:] if c]
            require(Counter(pairs) == Counter((k, v[1]) for k, v in rows.items()), "变动汇总与主表编码、名称不符")
            cleaned["汇总编码名称匹配"] = len(pairs)
    finally:
        book.close()
    return rows, cleaned


def query(sql):
    return [json.loads(line, parse_float=Decimal) for line in db.execute(sql).splitlines() if line.strip()]


def packed(row):
    return "(" + ",".join(db.literal(v) for v in row[:-1]) + ",X'" + row[-1] + "')"


def readback(table, detail, rows):
    keys = ",".join(map(db.literal, rows))
    cols = FIELDS.rsplit(",", 1)[0]
    return f"""
    SELECT JSON_ARRAY('主表',{cols},lower(hex(文件摘要)),类目ID) FROM {table}
    WHERE 原品码 IN ({keys});
    SELECT JSON_ARRAY('明细',原品码,序号,属性名,属性值) FROM ({detail}) AS expanded
    WHERE 原品码 IN ({keys}) ORDER BY 原品码, 序号;
    """


def verify(rows, result):
    got, lines = {}, {}
    for kind, code, *data in result:
        if kind == "主表":
            require(code not in got, "数据库存在重复编码")
            require(data[-1] is None, f"{code} 已有类目，停止本批次")
            got[code] = [code] + data[:-1]
        else:
            pos, key, value = data
            seq = lines.setdefault(code, [])
            require(pos == len(seq) + 1, f"{code} 属性序号不连续")
            seq.append((key, value))
    require(got.keys() == rows.keys(), "回读编码集合不一致")
    for code, row in rows.items():
        require(row == got[code], f"{code} 主表逐字段校验未通过")
        expected = [tuple(s.split("=", 1)) for s in (row[2] or "").splitlines()]
        require(lines.get(code, []) == expected, f"{code} 属性明细回读不一致")
    return sum(map(len, lines.values()))


def run(path, apply, expected_hash):
    content = path.read_bytes()
    digest = sha256(content).hexdigest()
    require(not expected_hash or digest == expected_hash.lower(), "文件摘要变化，请重新试跑")
    if apply:
        require(expected_hash, "正式导入需指定试跑显示的 --sha256")
    rows, cleaned = read_source(path, digest, content)
    require(db.execute("SELECT DATABASE()") == "product_center", "连接库错误")
    sens = set(db.execute("SELECT 敏感属性 FROM 敏感类型码字典").splitlines())
    unknown = {r[3] for r in rows.values() if r[3] and r[3] not in sens}
    require(not unknown, f"敏感属性不在字典中 {unknown}")
    schema = (HERE / "originals.sql").read_text(encoding="utf-8")
    table, view = schema.split("CREATE SQL SECURITY", 1)
    view = "CREATE SQL SECURITY" + view
    detail = view.split(" AS\n", 1)[1].strip().rstrip(";")
    temp = table.replace("CREATE TABLE 原品库", "CREATE TEMPORARY TABLE tmp_originals")
    temp = "\n".join(t for t in temp.splitlines() if "FOREIGN KEY" not in t)
    values = ",\n".join(packed(row) for row in rows.values())
    stage = f"{temp}\nINSERT INTO tmp_originals ({FIELDS}) VALUES {values};"
    result = query(stage + readback("tmp_originals", detail.replace("FROM 原品库", "FROM tmp_originals"), rows))
    count = verify(rows, result)
    print("源文件 SHA256", digest)
    print(dict(cleaned))
    print("临时表逐字段核对通过", len(rows), "条，属性明细", count, "条")
    objects = dict(query("""SELECT JSON_ARRAY(table_name, table_type) FROM information_schema.tables
        WHERE table_schema=database() AND table_name IN ('原品库','原品属性明细')"""))
    require(not objects or objects == {"原品库": "BASE TABLE", "原品属性明细": "VIEW"},
            "有同名对象或结构不完整，已停止")
    actual = "SELECT 原品码,序号,属性名,属性值 FROM 原品属性明细"
    existing = 0
    if objects:
        existing_rows = query(readback("原品库", actual, rows))
        keys = {r[1] for r in existing_rows if r[0]=="主表"}
        verify({k:rows[k] for k in keys}, existing_rows)
        existing = len(keys)
    print("已有且相同", existing, "预计新增", len(rows) - existing)
    if not apply:
        return
    require(sha256(path.read_bytes()).hexdigest() == digest, "文件在导入前已改变")
    if not objects:
        db.execute(schema)
    if existing < len(rows):
        # 按原品码插入缺失数据，同码差异或回读不符使 CHECK 失败，连接关闭即回滚。
        same = " AND ".join(f"(BINARY o.\x60{c}\x60 <=> BINARY s.\x60{c}\x60)" for c in COLS)
        selected = ",".join(f"s.\x60{c}\x60" for c in COLS)
        guard = f"""
            CREATE TEMPORARY TABLE tmp_verified (ok INT NOT NULL CHECK (ok = 1));
            START TRANSACTION;
            INSERT INTO 原品库 ({FIELDS})
            SELECT {selected} FROM tmp_originals s LEFT JOIN 原品库 o ON o.原品码=s.原品码
            WHERE o.原品码 IS NULL ORDER BY s.原品码;
            SET @added=ROW_COUNT();
            INSERT INTO tmp_verified SELECT COUNT(*)={len(rows)} FROM 原品库 o
                JOIN tmp_originals s ON o.原品码=s.原品码 WHERE o.类目ID IS NULL AND {same};
            INSERT INTO tmp_verified SELECT COUNT(*)={count}
                FROM 原品属性明细 d JOIN tmp_originals s ON s.原品码=d.原品码;
            COMMIT;
            SELECT @added;"""
        print("事务新增", db.execute(stage + "\n" + guard))
    print("正式库逐条回读通过，属性明细", verify(rows, query(readback("原品库", actual, rows))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--sha256")
    args = parser.parse_args()
    run(args.file, args.apply, args.sha256)
