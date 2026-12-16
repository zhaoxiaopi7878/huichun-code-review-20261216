"""单表批量创建商品，按商品和店铺保存回执，全部成功后归档。"""

import hashlib
import io
import json
import ntpath
import os
import re
import shutil
import stat
from collections import Counter
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

if __package__:
    from . import archive_db
else:
    import archive_db

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.cell_range import CellRange

HERE = Path(__file__).resolve().parent.parent  # 原项目中的入参模板与上架设置
SETTINGS = HERE / "上架设置.json"
BOOK_NAME = "上架入参表.xlsx"
ARCHIVE = "已上架商品"
BRAND_NAMES = ("品牌", "品牌名")
BRAND_LINE = re.compile(r"(?m)^([ \t]*)品牌名?(?=[ \t]*[=＝])")
PACKAGE_TYPE = 1   # 软包装+硬物
PACKAGE_SHAPE = 0  # 其他不规则形状
HEADERS = (
    "商品标识 商品图片标识 店铺ID 商品标题 类目路径 类目属性 规格1名称 规格1值 规格2名称 规格2值 SKU编码 "
    "供应商价格(元) 币种 SKU价格(元) 建议售价(USD) 库存 产地国家 产地地区ID 毛重(g) 净重(g) "
    "长(mm) 宽(mm) 高(mm) 是否敏感(0/1) 敏感属性 净含量数值(g) 净含量单位码 "
    "件数 件数单位码 合规协议版本 合规协议URL"
).split()
LEGACY_HEADERS = ["敏感类型码" if k == "敏感属性" else k for k in HEADERS]
LIMIT_COLUMNS = ("液体容量(mL)", "储电容量(Wh)", "刀具长度(cm)", "刀尖角度(度)")


def outer_package():
    return {"packageType": PACKAGE_TYPE, "packageShape": PACKAGE_SHAPE}


def text(value):
    return "" if value is None else str(value).strip()


def configured_folder():
    raw = text(json.loads(SETTINGS.read_text(encoding="utf-8-sig")).get("入口目录"))
    if not raw:
        raise ValueError(f"请先在 {SETTINGS} 填写入口目录的绝对路径。")
    path = Path(raw)
    if not path.is_absolute() or not path.is_dir():
        raise ValueError(f"入口目录须为已存在的绝对路径：{raw}")
    path = path.resolve()
    if path == path.parent or path.name.casefold() == ARCHIVE.casefold():
        raise ValueError("入口目录不能是磁盘根目录或归档目录。")
    return path


def safe_name(value, label):
    name = text(value)
    if (
        not name
        or name in (".", "..")
        or name.endswith((".", " "))
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
        or (ntpath.isreserved(name) if hasattr(ntpath, "isreserved") else PureWindowsPath(name).is_reserved())
    ):
        raise ValueError(f"{label}须为合法的单个文件夹名称：{name!r}")
    return name


def check_link(path):
    if path.is_symlink() or (
        path.exists() and getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError(f"目录或文件是重解析点，无法确定素材归属：{path}")


def children_path(parent, name):
    path = parent / name
    check_link(path)
    if path.resolve().parent != parent.resolve():
        raise ValueError(f"路径超出指定目录：{path}")
    return path


def store_ids(value):
    if isinstance(value, (int, float)) and (not isinstance(value, int) or len(str(value)) > 15):
        raise ValueError("请将店铺ID按文本填写，避免 Excel 改变末位数字")
    parts = [part.strip() for part in text(value).split(",")]
    if any(not re.fullmatch(r"[1-9][0-9]*", p) for p in parts):
        raise ValueError("店铺ID须为正整数，多个ID用英文逗号分隔")
    return list(dict.fromkeys(parts))


def sort_image(path):
    return [int(p) if p.isdigit() else p.casefold() for p in re.split(r"([0-9]+)", path.name)]


def image_rows(folder):
    if not folder.is_dir():
        raise ValueError(f"找不到图片文件夹：{folder}")
    groups = {"主图": [], "轮播图": [], "外包装图": [], "SKU图": []}
    files = []
    for base, dirs, names in os.walk(folder):
        for name in dirs + names:
            check_link(Path(base) / name)
        for name in names:
            path = Path(base) / name
            if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
                files.append(path)
    for path in sorted(files, key=lambda p: (sort_image(p), str(p.relative_to(folder)).casefold())):
        parent = path.relative_to(folder).parts[:-1]
        kind = next((k for k in groups if k in parent), None)
        stem = path.stem.casefold()
        if kind is None:
            if stem.startswith(("外包装", "包装")):
                kind = "外包装图"
            elif stem.startswith("sku"):
                kind = "SKU图"
            elif stem.startswith("主图"):
                kind = "主图"
            else:
                kind = "轮播图"
        groups[kind].append(path)
    gallery = groups["主图"] + groups["轮播图"]
    if not gallery:
        raise ValueError(f"{folder.name} 没有可用的主图或轮播图片")
    if len(groups["SKU图"]) > 1:
        raise ValueError("一行一个销售组合，请只保留一张 SKU 专图")
    rows = []
    for kind, paths in (("主图", gallery[:1]), ("轮播图", gallery), ("外包装图", groups["外包装图"])):
        for order, path in enumerate(paths, 1):
            rows.append({"用途": kind, "排序": order, "文件名": str(path.relative_to(folder))})
    sku_image = (groups["SKU图"] or gallery)[0]
    return rows, str(sku_image.relative_to(folder))


def image_digest(folder, images, sku_image):
    digest = hashlib.sha256()
    names = {item["文件名"] for item in images} | {sku_image}
    for name in sorted(names):
        source = folder / name
        with source.open("rb") as stream:
            digest.update(name.encode("utf-8") + b"\x00" + hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def attrs(value):
    result = []
    for line in text(value).splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"\s*([^=＝]+?)\s*[=＝]\s*(.+?)\s*", line)
        if not match or not match[2].strip():
            raise ValueError(f"类目属性须按每行 属性名＝属性值 填写：{line}")
        result.append({"属性名": match[1].strip(), "属性值": match[2].strip()})
    return result


def image_brand(group):
    _, separator, suffix = text(group).rpartition("_")
    return suffix if separator and suffix.isascii() and suffix.isalpha() else ""


def with_image_brand(value, group, name=None):
    if BRAND_LINE.search(text(value)):
        if name:
            return BRAND_LINE.sub(r"\g<1>" + name, str(value))
        return value
    brand = image_brand(group)
    if not brand:
        return value
    original = "" if value is None else str(value)
    separator = "\n" if original and not original.endswith(("\n", "\r")) else ""
    return f"{original}{separator}{name or '品牌'}={brand}"


def write_brand_lines(path, original, plans):
    """仅回填已按平台模板解析的行，归档使用回填后工作簿的摘要。"""
    updates = {p.number: p.row["类目属性"] for p in plans if p.brand_resolved}
    if not updates:
        return original
    book = load_workbook(io.BytesIO(original))
    try:
        header, _ = workbook_rows(book)
        column = next(cell.column for cell in book.active[header] if text(cell.value) == "类目属性")
        changed = False
        for number, value in updates.items():
            cell = book.active.cell(number, column)
            if cell.value != value:
                cell.value = value
                changed = True
        return save_workbook(path, book, original) if changed else original
    finally:
        book.close()


def sensitive_values(name, fields, inputs):
    limits = {}
    for spec in fields:
        column = f"{spec['field']}({spec['unit']})"
        if column not in inputs:
            raise ValueError(f"未支持字典中的补充字段「{column}」，请核对模板和程序版本")
        raw = text(inputs[column])
        if not raw:
            if spec["required"] == "按类目":
                continue  # 在取到具体类目后检查是否免填
            raise ValueError(f"「{name}」需要填写「{column}」，请在入参表补充该列和实际数值")
        try:
            value = Decimal(raw)
        except InvalidOperation:
            raise ValueError(f"「{column}」只填数字，不带单位") from None
        if not value.is_finite() or value <= 0 or value > spec["max"]:
            raise ValueError(f"「{name}」的「{column}」须大于 0 且不超过 {spec['max']}")
        places = spec["precision"]
        if value != value.quantize(Decimal(1).scaleb(-places)):
            msg = f"最多保留 {places} 位小数" if places else "须为整数"
            raise ValueError(f"「{column}」{msg}")
        scaled = value * spec["factor"]
        if scaled != scaled.to_integral_value():
            raise ValueError(f"「{column}」无法无损换算，请核对字典倍率")
        path = spec["path"]
        if path == "knifeTipAngle.degrees":
            limits["knifeTipAngle"] = {"degrees": int(scaled)}
        elif path in ("maxLiquidCapacityHp", "maxBatteryCapacityHp", "maxKnifeLengthHp"):
            limits[path] = int(scaled)
        else:
            raise ValueError(f"未知敏感属性接口字段「{path}」")
    return limits


def prepare_logistics(row, rules):
    """按 W 列选择是否敏感。新旧模板共用补填规则，不读取无关的残留值。"""
    row.update(包装类型=PACKAGE_TYPE, 包装形状=PACKAGE_SHAPE)
    inputs = {col: row.pop(col, None) for col in LIMIT_COLUMNS}
    flag = text(row["是否敏感(0/1)"])
    if flag not in ("0", "1"):
        raise ValueError("是否敏感须填 1（敏感）或 0（不敏感）")
    legacy = "敏感属性" not in row
    name = text(row.pop("敏感属性", ""))
    if not legacy:
        row["是否敏感(0/1)"] = int(flag)
        row["敏感类型码"] = None
    if flag == "0":
        return {}
    if not legacy and not name:
        raise ValueError("是否敏感为 1，请填写敏感属性")
    if not rules:
        rules.update(archive_db.sensitive_rules())
    if legacy:
        code = text(row["敏感类型码"])
        name = next((k for k, v in rules.items() if str(v["code"]) == code), "")
        if not name:
            raise ValueError(f"敏感类型码「{code}」未在字典中找到，请核对")
    if name not in rules:
        raise ValueError(f"敏感属性「{name}」无对应类型码，请填写{'、'.join(rules)}")
    if not legacy:
        row["敏感类型码"] = rules[name]["code"]
    return sensitive_values(name, rules[name]["fields"], inputs)


def validate(row):
    for key in ("商品标题", "类目路径", "产地国家", "币种", "合规协议URL"):
        if not text(row.get(key)):
            raise ValueError(f"{key}为空")
    url = urlsplit(text(row["合规协议URL"]))
    if url.scheme not in ("https", "http") or not url.netloc:
        raise ValueError("合规协议URL须为完整链接")
    numeric = (
        "供应商价格(元) 建议售价(USD) 毛重(g) 净重(g) 净含量数值(g) 产地地区ID 长(mm) 宽(mm) "
        "高(mm) 是否敏感(0/1) 包装形状 包装类型 净含量单位码 件数 件数单位码"
    ).split()
    for key in numeric + ["SKU价格(元)", "库存", "敏感类型码"]:
        val = text(row[key])
        if not val and key in ("SKU价格(元)", "库存", "敏感类型码"):
            continue
        try:
            number = Decimal(val)
            if not number.is_finite() or number < 0:
                raise ValueError
            if (
                key
                not in (
                    "供应商价格(元)",
                    "建议售价(USD)",
                    "SKU价格(元)",
                    "毛重(g)",
                    "净重(g)",
                    "净含量数值(g)",
                )
                and number != number.to_integral_value()
            ):
                raise ValueError
        except (InvalidOperation, ValueError):
            raise ValueError(f"{key}须填写有效的非负数值并符合字段单位") from None
    if Decimal(text(row["是否敏感(0/1)"])) not in (0, 1):
        raise ValueError("是否敏感须为0或1")
    if Decimal(text(row["是否敏感(0/1)"])) and Decimal(text(row["敏感类型码"]) or "0") <= 0:
        raise ValueError("敏感商品缺少敏感类型码")
    for n in (1, 2):
        if bool(text(row[f"规格{n}名称"])) != bool(text(row[f"规格{n}值"])):
            raise ValueError(f"规格{n}名称和值需成对填写")


@dataclass
class Plan:
    number: int
    row: dict
    key: str
    group: str
    stores: list
    brand_resolved: bool = False
    sensitive_limit: dict = field(default_factory=dict)

    @property
    def digest(self):
        return self.digest_with_attrs(self.row["类目属性"])

    def digest_with_attrs(self, value, package=None):
        data = {k: v for k, v in self.row.items() if k != "店铺ID"}
        data["类目属性"] = value
        if self.sensitive_limit:
            data["productSkuSensitiveLimitReq"] = self.sensitive_limit
        if package is not None:
            data["包装类型"], data["包装形状"] = package
        return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    def matches_source(self, receipt):
        if receipt.get("digest") == self.digest:
            return True
        # 升级固定包装后，仍可用旧回执的包装字段验证原商品，其他输入不得变动。
        old = receipt.get("sourceProperties")
        if with_image_brand(self.row["类目属性"], self.group, "品牌") != with_image_brand(old, self.group, "品牌"):
            return False
        return receipt.get("digest") in (self.digest_with_attrs(old),
                                         self.digest_with_attrs(old, receipt.get("sourcePackage")))


def workbook_rows(book):
    sheet = book.active
    if len(book.worksheets) != 1:
        raise ValueError("入参表应只有一个工作表")
    for cells in sheet.iter_rows(max_row=min(30, sheet.max_row)):
        headers = [text(c.value) for c in cells]
        if "商品标识" in headers:
            required = LEGACY_HEADERS if "敏感类型码" in headers and "敏感属性" not in headers else HEADERS
            missing = set(required) - set(headers)
            if missing or any(headers.count(h) != 1 for h in required):
                raise ValueError(f"入参表表头不匹配，缺少或重复字段：{missing or '重复列名'}")
            first = cells[0].row
            indices = {name: headers.index(name) for name in required}
            for col in LIMIT_COLUMNS:
                if headers.count(col) > 1:
                    raise ValueError(f"入参表补充字段重复：{col}")
                if col in headers:
                    indices[col] = headers.index(col)
            rows = []
            for i, values in enumerate(sheet.iter_rows(min_row=first + 1, values_only=True), first + 1):
                row = {k: values[j] for k, j in indices.items()}
                if any(text(v) for v in row.values()):
                    rows.append((i, row))
            return first, rows
    raise ValueError("找不到包含商品标识的表头")


@contextmanager
def batch_lock(archive):
    archive.mkdir(exist_ok=True)
    path = children_path(archive, ".批次锁")
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            if path.stat().st_size == 0:
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise ValueError("另一个批次正在处理这个目录") from None
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class Receipt:
    def __init__(self, archive, key):
        self.folder, self.key = archive, key
        self.row = self.image_folder = None
        self.data = archive_db.read(archive, key)
        self.from_db = self.data is not None
        if not self.from_db:
            legacy = children_path(children_path(archive, ".进度"), key + ".json")
            self.data = json.loads(legacy.read_text(encoding="utf-8")) if legacy.is_file() else {"stores": {}}

    def save(self):
        archive_db.write(self.folder, self.key, self.data, self.row, self.image_folder)
        self.from_db = True

    def event(self, store, status, **fields):
        self.data["stores"].setdefault(store, {}).update(status=status, **fields)
        self.save()


def ensure_same_book(path, original):
    if path.with_name("~$" + path.name).exists():
        raise ValueError("请先保存并关闭入口目录的入参表，再运行批次")
    if path.read_bytes() != original:
        raise ValueError("运行期间入参表已变动，保留当前文件；请重新运行以继续归档")


def archive_product(archive, folder, plan, receipt):
    dest = children_path(archive, plan.key)
    target = children_path(dest, "图片")
    receipt.row = plan.row
    phase = receipt.data.get("archive")
    if not phase:
        if dest.exists():
            raise ValueError(f"归档目录已有同名商品：{dest}")
        receipt.data.update(archive="moving", targets=plan.stores, digest=plan.digest)
        receipt.save()
    elif set(plan.stores) != set(receipt.data["targets"]) or plan.digest != receipt.data["digest"]:
        raise ValueError("已进入归档阶段，商品行与已提交记录不同，请核对")
    dest.mkdir(exist_ok=True)
    if folder.is_dir() and not target.exists():
        # 同一卷原子移动；失败时保留源目录，重跑可续归档。
        folder.rename(target)
    elif folder.exists() or not target.is_dir():
        raise ValueError(f"图片源或归档位置冲突，请核对 {folder} 与 {target}")
    receipt.image_folder = target
    receipt.data["archive"] = "done"
    receipt.save()


def remove_rows(path, book, header, numbers, original):
    ensure_same_book(path, original)
    sheet = book.active
    entry_styles = [cell._style for cell in sheet[header + 1]]
    for i in sorted(numbers, reverse=True):
        sheet.delete_rows(i)
    if sheet.max_row == header:
        for column, style in enumerate(entry_styles, 1):
            sheet.cell(header + 1, column)._style = style
    for cellrow in sheet.iter_rows(min_row=header + 1):
        for cell in cellrow:
            if cell.hyperlink:
                cell.hyperlink.ref = cell.coordinate
    for table in sheet.tables.values():
        rect = CellRange(table.ref)
        rect.max_row = max(header + 1, sheet.max_row)
        table.ref = str(rect)
        if table.autoFilter:
            table.autoFilter.ref = table.ref
    if sheet.auto_filter.ref:
        sheet.auto_filter.ref = (
            f"A{header}:{get_column_letter(sheet.max_column)}{max(header+1,sheet.max_row)}"
        )
    save_workbook(path, book, original)


def save_workbook(path, book, original):
    with NamedTemporaryFile(dir=path.parent, suffix=".xlsx", delete=False) as tmp:
        staged = Path(tmp.name)
    try:
        book.save(staged)
        updated = staged.read_bytes()
        ensure_same_book(path, original)
        staged.replace(path)
        return updated
    finally:
        staged.unlink(missing_ok=True)


async def handle_product(plan, inbox, archive, submit, preview):
    folder = children_path(inbox, plan.group)
    receipt = Receipt(archive, plan.key)
    states = receipt.data["stores"]
    if receipt.data.get("archive") == "done" and folder.exists():
        raise ValueError("商品标识已归档，新的创建任务请使用新的商品标识")
    if receipt.data.get("archive"):
        if set(plan.stores) != set(receipt.data["targets"]) or plan.digest != receipt.data["digest"]:
            raise ValueError("已进入归档阶段，入参行发生变化，请核对归档回执")
        if receipt.data["archive"] == "done":
            dest = children_path(archive, plan.key)
            if not children_path(dest, "图片").is_dir() or (
                not receipt.from_db and not children_path(dest, "商品信息.json").is_file()
            ):
                raise ValueError("已归档的商品信息或图片缺失，请核对归档目录")
        return True
    if children_path(archive, plan.key).exists():
        raise ValueError(f"归档目录已有同名商品：{plan.key}")
    validate(plan.row)
    properties = attrs(plan.row["类目属性"])
    images, sku_image = image_rows(folder)
    sku = {k: plan.row[k] for k in ("规格1名称", "规格1值", "规格2名称", "规格2值", "SKU编码")}
    sku.update({"价格(元)": plan.row["SKU价格(元)"], "SKU图文件名": sku_image})
    previous = receipt.data.get("digest")
    photo_hash = image_digest(folder, images, sku_image)
    if previous and (previous != plan.digest or receipt.data.get("images") != photo_hash):
        if any(item.get("status") in ("created", "submitting") for item in states.values()):
            raise ValueError("已提交过的商品信息或图片发生变更，请核对原任务")
        states.clear()
    if any(s not in plan.stores and v.get("status") == "submitting" for s, v in states.items()):
        raise ValueError("有已移出目标列表的店铺仍待核对提交结果")
    receipt.data["digest"] = plan.digest
    receipt.data["images"] = photo_hash
    receipt.row, receipt.image_folder = plan.row, folder
    if not preview:
        receipt.save()
    print(f"第{plan.number}行 {plan.key}，图片组 {plan.group}，目标店铺 {','.join(plan.stores)}")
    for store in plan.stores:
        state = states.get(store, {})
        if state.get("status") == "created":
            print(f"  {store} 已创建 {state['productId']}，跳过")
            continue
        if state.get("status") == "submitting":
            print(f"  {store} 上次提交结果待核对，草稿 {state.get('draftId')}，跳过")
            continue
        if preview:
            print(f"  {store} 待创建，主图 {images[0]['文件名']}")
            continue
        main = dict(plan.row, productSkuSensitiveLimitReq=plan.sensitive_limit)
        main["草稿ID"] = state.get("draftId")

        def event(status, **fields):
            if status == "submitting" and plan.sensitive_limit:
                fields["expected"] = {"skuLimits": [plan.sensitive_limit]}
            receipt.event(store, status, **fields)

        try:
            result = await submit(store, main, properties, [sku], images, folder, event)
        except Exception as exc:
            print(f"  {store} 未确认创建：{exc}")
            continue
        product_id = text(result.get("productId"))
        if not re.fullmatch(r"[1-9][0-9]*", product_id):
            print(f"  {store} 回执缺少商品ID，请核对提交结果")
            continue
        receipt.event(store, "created", productId=product_id)
        print(f"  {store} 创建成功，商品ID {product_id}")
    if preview:
        return all(states.get(s, {}).get("status") != "submitting" for s in plan.stores)
    completed = all(states.get(s, {}).get("status") == "created" for s in plan.stores)
    if completed:
        final_images, final_sku = image_rows(folder)
        if image_digest(folder, final_images, final_sku) != photo_hash:
            raise ValueError("运行期间图片组已改变，保留待核对")
    return completed


async def run_batch(inbox, submit, *, only="", preview=False):
    path = children_path(inbox, BOOK_NAME)
    archive = children_path(inbox.parent, ARCHIVE)
    if not path.exists():
        template = HERE / BOOK_NAME
        if not template.is_file():
            raise ValueError(f"缺少配套模板 {template}")
        with path.open("xb") as target, template.open("rb") as source:
            shutil.copyfileobj(source, target)
        print(f"已放入模板：{path}。填写店铺ID和商品图片标识后再次运行。")
        return 0
    with nullcontext() if preview else batch_lock(archive):
        original = path.read_bytes()
        if not preview:
            ensure_same_book(path, original)
        book = load_workbook(io.BytesIO(original))
        try:
            header, rows = workbook_rows(book)
            keys = Counter(text(row["商品标识"]).casefold() for _, row in rows)
            groups = Counter(text(row["商品图片标识"]).casefold() for _, row in rows)
            removed = []
            failures = active = 0
            rules = {}
            for i, row in rows:
                key = text(row["商品标识"])
                if only and only != key:
                    continue
                if not text(row["店铺ID"]):
                    print(f"第{i}行 {key} 未分配店铺，保留")
                    continue
                active += 1
                try:
                    safe_name(key, "商品标识")
                    if key.casefold() in (".进度", ".批次锁"):
                        raise ValueError("商品标识与归档管理文件重名")
                    group = safe_name(row["商品图片标识"], "商品图片标识")
                    if keys[key.casefold()] != 1 or groups[group.casefold()] != 1:
                        raise ValueError("商品标识或图片组重复；每行须对应一个独立商品及文件夹")
                    limits = prepare_logistics(row, rules)
                    plan = Plan(i, row, key, group, store_ids(row["店铺ID"]), sensitive_limit=limits)
                    if not await handle_product(plan, inbox, archive, submit, preview):
                        failures += 1
                        continue
                    if not preview:
                        ensure_same_book(path, original)
                        receipt = Receipt(archive, key)
                        if receipt.data.get("archive") != "done" or not receipt.from_db:
                            archive_product(archive, children_path(inbox, group), plan, receipt)
                        removed.append(i)
                except (ValueError, OSError, TypeError) as exc:
                    print(f"第{i}行 {key}：{exc}")
                    failures += 1
            if removed:
                remove_rows(path, book, header, removed, original)
            print(f"处理 {active} 件，待处理异常 {failures} 件，移出待办 {len(removed)} 件")
            if only and not any(text(row["商品标识"]) == only for _, row in rows):
                print(f"找不到商品标识：{only}")
                return 1
            return int(bool(failures))
        finally:
            book.close()


def reconcile(inbox, key, store, product_id):
    archive = children_path(inbox.parent, ARCHIVE)
    with batch_lock(archive):
        receipt = Receipt(archive, safe_name(key, "商品标识"))
        if receipt.data["stores"].get(store, {}).get("status") != "submitting":
            raise ValueError("此商品和店铺没有待核对的提交")
        if product_id is None:
            receipt.event(store, "retry")
        elif re.fullmatch(r"[1-9][0-9]*", product_id):
            receipt.event(store, "created", productId=product_id)
        else:
            raise ValueError("平台商品ID应为正整数")
        print("已记录人工核对结果，再次运行批次即可继续。")
