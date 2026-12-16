"""从 product_center 的一致性只读快照生成各叶子类目的示例工作簿。"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from zipfile import ZipFile
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import load_workbook

HERE = Path(__file__).resolve().parent
COLLECT = HERE.parent / "代码" / "店铺现有商品采集"
sys.path.insert(0, str(COLLECT))
from workbook_import import HEADERS, TABLES

MAIN = "商品标识 类目路径 商品标题 供应商价格(元) 币种 建议售价(USD) 库存 毛重(g) 净重(g) 长(mm) 宽(mm) 高(mm) 产地国家 产地地区ID 是否敏感(0/1) 敏感类型码 包装形状 包装类型 净含量数值(g) 净含量单位码 件数 件数单位码 合规协议版本 合规协议URL 草稿ID(留空自动创建) 来源店铺ID 来源商品ID 目标店铺ID 制造地国家码 叶子类目ID 尺码模板ID 展示尺码模板ID 图文详情模块 英文商品名 来源GoodsID 产地国家名称 产地地区名称 库存地区 受限站点 受限PG站点 易碎标记".split()
SKU = [
    "商品标识",
    "规格1名称",
    "规格1值",
    "规格2名称",
    "规格2值",
    "价格(元)",
    "库存",
    "SKU编码",
    "条码",
    "SKU图文件名",
    "款式标识",
    "SKU行标识",
    "来源SKU ID",
    "币种",
    "建议售价(USD)",
    "美国建议售价(USD)",
    "长(mm)",
    "宽(mm)",
    "高(mm)",
    "毛重(g)",
    "净重(g)",
    "是否敏感(0/1)",
    "敏感类型码",
    "包装分类码",
    "件数",
    "件数单位码",
    "新版件数",
    "新版件数单位码",
    "独立包装码",
    "混合类型码",
    "净含量数值(g)",
    "净含量单位码",
    "净含量原值",
    "总净含量原值",
    "总净含量单位码",
    "最大液体容量原值",
    "最大液体容量高精度原值",
    "供货价最小货币单位",
    "规格原文",
    "配件明细JSON",
    "化妆品信息JSON",
    "特殊建议售价标记",
]
ATTR = (
    "商品标识 属性名 属性值 备注 单位 数值输入 扩展值 属性ID 模板属性ID 引用属性ID 枚举值ID 属性来源".split()
)
IMG = "商品标识 用途 文件名 排序 平台图片URL 款式标识 SKU行标识 采集文件路径 图片名称 图片序号 保存顺序 原轮播顺序 SHA256 来源用途".split()
STYLE = [
    "商品标识",
    "款式标识",
    "来源SKC ID",
    "款式编码",
    "主规格名",
    "主规格值",
    "是否底版",
    "来源记录号",
    "款式状态",
    "总销量",
]
INDEX = "叶子类目ID 类目名称 类目路径 库中商品数 商品标识 来源店铺ID 来源商品ID 示例标题 示例SKU数 示例属性项数 类目属性名数 示例属性名数 示例图片引用数 转上架任务时需核对".split()
MEDIA = "商品标识 资料类型 来源字段 序号 来源数据JSON".split()
COLUMNS = {
    "类目索引": INDEX,
    "商品主表": MAIN,
    "款式": STYLE,
    "SKU": SKU,
    "属性": ATTR,
    "图片": IMG,
    "扩展资料": MEDIA,
    "类目属性覆盖": "叶子类目ID 类目名称 属性名 有值商品数 类目商品数 示例商品有值 库内值举例 来源店铺ID 来源商品ID".split(),
    "导出字段": "导出工作表 字段 模板位置或用途 导出行数 有值行数 空值行数".split(),
    "原始字段": "JSON路径 采集记录出现数 采集记录有值数 旧记录出现数 旧记录有值数 观察到的类型".split(),
    "字段说明": "表 字段 填写条件 说明".split(),
}
# 每个映射与采集器的导出列按名称核对，防止新增导出列被静默忽略。
MAPPING = {
    "Products": "款式·来源记录号 商品主表·来源店铺ID 商品主表·来源商品ID 商品主表·商品标题 商品主表·英文商品名 款式·来源SKCID 商品主表·来源GoodsID 商品主表·类目路径 商品主表·叶子类目ID 图片·主图 款式·总销量 款式·款式状态 商品主表·产地国家名称 商品主表·产地国家 商品主表·产地地区名称 商品主表·产地地区ID 商品主表·制造地国家码 商品主表·库存地区 商品主表·受限站点 商品主表·受限PG站点",
    "SKUs": "款式·来源记录号 商品主表·来源商品ID 款式·来源SKCID SKU·来源SKUID SKU·规格原文 SKU·供货价最小货币单位 SKU·币种 SKU·SKU编码 SKU·SKU图文件名 SKU·长(mm) SKU·宽(mm) SKU·高(mm) SKU·毛重(g) SKU·净重(g)",
    "Attributes": "款式·来源记录号 商品主表·来源商品ID 属性·属性名 属性·属性值 属性·单位 属性·数值输入 属性·扩展值 属性·属性ID 属性·枚举值ID 属性·引用属性ID 属性·模板属性ID 属性·属性来源",
    "Images": "款式·来源记录号 商品主表·来源商品ID 图片·图片序号 图片·图片名称 图片·来源用途 图片·保存顺序 图片·原轮播顺序 图片·采集文件路径 图片·平台图片URL 款式·来源SKCID SKU·来源SKUID 图片·SHA256",
    "RawRecords": "款式·来源记录号 商品主表·来源商品ID 原始分段拼接顺序 原始字段及扩展资料的来源",
}
MATERIAL = {
    "goodsLayerDecorationVOList": "图文详情",
    "carouseVideoVOList": "轮播视频",
    "detailVideoVOList": "详情视频",
    "productGuideFileI18nList": "多语说明书",
    "goodsI18nList": "商品多语名称",
    "productI18nList": "商品多语信息",
    "guideFilePageImages": "说明书页图",
}


def present(v):
    return v is not None and v != "" and v != [] and v != {}


def packed(v):
    return json.dumps(v, ensure_ascii=False, separators=(",", ":")) if present(v) else None


def csv_value(v):
    return ",".join(map(str, v)) if isinstance(v, list) and v else v if not isinstance(v, list) else None


def ident(v):
    return str(v) if present(v) else None


def scale(v, divisor):
    return v / divisor if v is not None else None


def record_key(r):
    return r["MallId"], r["ProductId"], r["RecordNumber"]


def read_snapshot(login_path, folder):
    client = shutil.which("mysql") or str(
        Path(os.environ["ProgramFiles"]) / "MySQL/MySQL Server 8.0/bin/mysql.exe"
    )
    command = [
        client,
        f"--login-path={login_path}",
        "--default-character-set=utf8mb4",
        "--skip-reconnect",
        "--batch",
        "--raw",
        "--quick",
        "--skip-column-names",
        "product_center",
    ]
    query = [
        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ",
        "START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY",
    ]
    selections = {
        TABLES[t]: list(dict.fromkeys(([] if t == "Products" else ["MallId", "SheetRow"]) + h.split()))
        for t, h in HEADERS.items()
    }
    selections.update(
        existing_products=["mall_id", "product_id", "product_records"],
        upload_standards=["标准版本", "入参规则"],
    )
    for table, cols in selections.items():
        expr = ",".join(f"'{c}', `{c}`" for c in cols)
        query.append(f"SELECT '{table}', JSON_OBJECT({expr}) FROM {table}")
    path = folder / "snapshot.tsv"
    with path.open("wb") as output:
        subprocess.run(command + ["-e", ";".join(query + ["COMMIT"])], stdout=output, check=True)
    rows = defaultdict(list)
    with path.open("rb") as f:
        for line in f:
            table, data = line.split(b"\t", 1)
            rows[table.decode()].append(json.loads(data))
    return rows


def raw_paths(value):
    seen = set()
    filled = set()
    types = defaultdict(set)

    def visit(obj, path):
        if path:
            seen.add(path)
            types[path].add(type(obj).__name__)
            if present(obj):
                filled.add(path)
        if isinstance(obj, dict):
            for k, v in obj.items():
                visit(v, f"{path}.{k}" if path else k)
        elif isinstance(obj, list):
            for v in obj:
                visit(v, path + "[]")

    visit(value, "")
    return seen, filled, types


def add_raw_stats(obj, counters, types):
    seen, filled, kinds = raw_paths(obj)
    counters[0].update(seen)
    counters[1].update(filled)
    for path, items in kinds.items():
        types[path].update(items)


def by_record(rows):
    groups = defaultdict(list)
    for r in sorted(rows, key=lambda r: r.get("SheetRow", 0)):
        groups[record_key(r)].append(r)
    return groups


def assemble(rows):
    products = rows[TABLES["Products"]]
    if not products:
        raise ValueError("采集商品表为空")
    groups = {name: by_record(rows[table]) for name, table in TABLES.items() if name != "Products"}
    raw = {}
    current = [Counter(), Counter()]
    old = [Counter(), Counter()]
    types = defaultdict(set)
    for k, parts in groups["RawRecords"].items():
        parts.sort(key=lambda r: r["PartNumber"])
        if [p["PartNumber"] for p in parts] != list(range(1, len(parts) + 1)):
            raise ValueError(f"原始分段不连续 {k}")
        obj = json.loads("".join(p["RecordJson"] for p in parts))
        if str(obj["productId"]) != str(k[1]):
            raise ValueError(f"原始记录与商品不符 {k}")
        raw[k] = obj
        add_raw_stats(obj, current, types)
    if set(raw) != {record_key(p) for p in products}:
        raise ValueError("商品与原始记录键不匹配")
    keys = {k[:2] for k in raw}
    for row in rows["existing_products"]:
        if (row["mall_id"], row["product_id"]) not in keys:
            raise ValueError("旧表包含尚未导入明细表的商品，请先核对其明细")
        for item in row["product_records"]:
            add_raw_stats(item, old, types)
    sheets = {name: [headers] for name, headers in COLUMNS.items()}
    for path in sorted(current[0].keys() | old[0].keys()):
        sheets["原始字段"].append(
            [
                path,
                current[0][path],
                current[1][path],
                old[0][path],
                old[1][path],
                ", ".join(sorted(types[path])),
            ]
        )
    for name, h in HEADERS.items():
        cols = h.split()
        dest = MAPPING[name].split()
        assert len(cols) == len(dest)
        items = rows[TABLES[name]]
        for col, target in zip(cols, dest):
            n = sum(present(r[col]) for r in items)
            sheets["导出字段"].append(
                [
                    name,
                    col,
                    target.replace("SKCID", "SKC ID").replace("SKUID", "SKU ID"),
                    len(items),
                    n,
                    len(items) - n,
                ]
            )
    categories = defaultdict(lambda: defaultdict(list))
    for p in products:
        if not p["LeafCategoryId"]:
            raise ValueError(f"商品缺少叶子类目 {record_key(p)}")
        categories[p["LeafCategoryId"]][record_key(p)[:2]].append(p)
    for cat, items in sorted(categories.items(), key=lambda x: (-len(x[1]), int(x[0]))):
        candidates = []
        observed = defaultdict(dict)
        for pk, recs in sorted(items.items()):
            recs.sort(key=lambda p: p["RecordNumber"])
            ks = [record_key(p) for p in recs]
            attrs = [
                a
                for k in ks
                for a in groups["Attributes"][k]
                if present(a["AttributeName"]) and present(a["AttributeValue"])
            ]
            for a in attrs:
                observed[a["AttributeName"]].setdefault(pk, a["AttributeValue"])
            skurows = [s for k in ks for s in groups["SKUs"][k]]
            score = (
                len({a["AttributeName"] for a in attrs}),
                max((sum(present(v) for v in s.values()) for s in skurows), default=0),
                len(skurows),
                len({i["Role"] for k in ks for i in groups["Images"][k]}),
            )
            candidates.append((score, recs))
        _, chosen = max(candidates, key=lambda x: x[0])
        first = chosen[0]
        leaf = first["CategoryPath"].split(">")[-1].strip()
        pk = record_key(first)[:2]
        for name, matches in sorted(observed.items()):
            source = pk if pk in matches else next(iter(matches))
            sheets["类目属性覆盖"].append(
                [
                    str(cat),
                    leaf,
                    name,
                    len(matches),
                    len(items),
                    "有" if pk in matches else "无",
                    matches[source],
                    str(source[0]),
                    str(source[1]),
                ]
            )
        add_example(sheets, chosen, cat, leaf, groups, raw, len(items), observed)
    standards = max(rows["upload_standards"], key=lambda r: r["标准版本"])
    add_notes(sheets, standards)
    notes = sheets["字段说明"]
    notes.insert(
        1,
        [
            "来源",
            "全库范围",
            "本次快照",
            f"{len({p['MallId'] for p in products})}家店铺、{len(keys)}件商品、{len(categories)}个叶子类目。"
            f"重组{len(raw)}条采集记录。旧表{len(rows['existing_products'])}件商品均已匹配。",
        ],
    )
    notes.insert(
        2,
        [
            "类目索引",
            "商品类型",
            "分类依据",
            "按叶子类目ID区分上架类目，同名末级类目可具有不同的属性模板。完整路径及ID见类目索引。",
        ],
    )
    return sheets


def get_price(sku, field):
    data = sku.get(field) or {}
    if data.get("suggestedPriceCurrencyType") == "USD":
        return scale(data.get("suggestedPrice"), 100)


def sku_example(row, detail, pid, style, line):
    specs = detail.get("productSkuSpecList") or []
    axes = [v for spec in specs[:2] for v in (spec.get("parentSpecName"), spec.get("specName"))]
    if len(specs) > 2:
        raise ValueError(f"{pid} 有超过两根规格轴，需扩展模板")
    axes += [None] * (4 - len(axes))
    wh = detail.get("productSkuWhExtAttr") or {}
    sensitive = wh.get("productSkuSensitiveAttr") or {}
    limits = wh.get("productSkuSensitiveLimit") or {}
    pack = detail.get("productSkuMultiPack") or {}
    net = pack.get("productSkuNetContent") or {}
    total = pack.get("totalNetContent") or {}
    unit = net.get("netContentUnitCode")
    amount = net.get("netContentNumber")
    amounts = [
        scale(row["SupplierPriceMinorUnits"], 100),
        None,
        row["ExternalCode"],
        None,
        row["ThumbnailUrl"],
    ]
    sale = detail.get("productSkuSaleExtAttr") or {}
    codes = sensitive.get("sensitiveList") or []
    sensitive_codes = codes[0] if len(codes) == 1 else csv_value(codes)
    return [
        pid,
        *axes,
        *amounts,
        style,
        line,
        ident(row["ProductSkuId"]),
        row["Currency"],
        get_price(detail, "productSkuSuggestedPrice"),
        get_price(detail, "productSkuUsSuggestedPrice"),
        *[row[c] for c in "PackageLengthMm PackageWidthMm PackageHeightMm GrossWeightG NetWeightG".split()],
        sensitive.get("isSensitive"),
        sensitive_codes,
        *[
            pack.get(k)
            for k in "skuClassification numberOfPieces pieceUnitCode numberOfPiecesNew pieceNewUnitCode individuallyPacked mixedType".split()
        ],
        scale(amount, 1000) if str(unit) == "5" else None,
        unit,
        amount,
        total.get("netContentNumber"),
        total.get("netContentUnitCode"),
        limits.get("maxLiquidCapacity"),
        limits.get("maxLiquidCapacityHp"),
        row["SupplierPriceMinorUnits"],
        row["Specifications"],
        packed((sale.get("productSkuAccessories") or {}).get("productSkuAccessories")),
        packed((detail.get("productSkuNonAuditExtAttr") or {}).get("cosmeticInfo")),
        (detail.get("productSkuSuggestedPrice") or {}).get("specialSuggestedPrice"),
    ]


def add_example(sheets, recs, cat, leaf, groups, raw, count, observed):
    p = recs[0]
    pid = "CAT-" + str(cat)
    detail = raw[record_key(p)]["productDetail"]
    warehouse = detail.get("productWhExtAttr") or {}
    package = warehouse.get("productOuterPackage") or {}
    sku_rows = []
    attr_seen = set()
    image_count = 0
    for index, rec in enumerate(recs, 1):
        k = record_key(rec)
        obj = raw[k]
        styles = {str(s["productSkcId"]): s for s in obj["productDetail"]["productSkcList"]}
        style = styles[str(rec["ProductSkcId"])]
        style_key = f"K{index:02}"
        core = (style.get("productSkcSpecList") or [{}])[0]
        sheets["款式"].append(
            [
                pid,
                style_key,
                ident(rec["ProductSkcId"]),
                style.get("extCode"),
                core.get("parentSpecName"),
                core.get("specName"),
                (style.get("productSkcWhExtAttr") or {}).get("isBasePlate"),
                rec["RecordNumber"],
                rec["SkcStatus"],
                rec["TotalSalesVolume"],
            ]
        )
        detail_skus = {str(s["productSkuId"]): s for s in style["productSkuList"]}
        sales_lines = {}
        for index, row in enumerate(groups["SKUs"][k], 1):
            sid = str(row["ProductSkuId"])
            line = f"{style_key}-S{index:02}"
            if sid in sales_lines:
                raise ValueError(f"SKU ID 重复，需按规格核对 {k} {sid}")
            sales_lines[sid] = line
            sku_rows.append(sku_example(row, detail_skus[sid], pid, style_key, line))
        if sales_lines.keys() != detail_skus.keys():
            raise ValueError(f"SKU 导出与原始详情不匹配 {k}")
        for a in groups["Attributes"][k]:
            vals = [
                pid,
                a["AttributeName"],
                a["AttributeValue"],
                None,
                a["Unit"],
                a["NumericInput"],
                a["ExtendedValue"],
                *[
                    ident(a[v])
                    for v in ("PropertyId", "TemplatePropertyId", "ReferencePropertyId", "ValueId")
                ],
                a["AttributeSource"],
            ]
            if len(recs) == 1 or tuple(vals) not in attr_seen:
                sheets["属性"].append(vals)
            attr_seen.add(tuple(vals))
        by_role = Counter()
        for im in groups["Images"][k]:
            role = im["Role"]
            by_role[role] += 1
            skc = ident(im["SkcId"])
            sid = ident(im["SkuId"])
            if skc and skc != ident(rec["ProductSkcId"]):
                raise ValueError(f"图片款式与主表不符 {k}")
            sheets["图片"].append(
                [
                    pid,
                    {"SKC预览图": "款式预览图"}.get(role, role),
                    im["SourceUrl"],
                    im["CarouselOrder"] if im["CarouselOrder"] is not None else by_role[role],
                    im["SourceUrl"],
                    style_key if skc or sid else None,
                    sales_lines[sid] if sid else None,
                    im["FilePath"],
                    im["ImageName"],
                    im["ImageOrder"],
                    im["SaveOrder"],
                    im["CarouselOrder"],
                    im["SHA256"],
                    role,
                ]
            )
            image_count += 1
    sheets["SKU"].extend(sku_rows)
    common = {}
    differences = []
    for (
        field
    ) in "币种 建议售价(USD) 毛重(g) 净重(g) 长(mm) 宽(mm) 高(mm) 是否敏感(0/1) 敏感类型码 净含量数值(g) 净含量单位码 件数 件数单位码".split() + [
        "价格(元)"
    ]:
        values = {r[SKU.index(field)] for r in sku_rows}
        common[field] = next(iter(values)) if len(values) == 1 else None
        if len(values) > 1:
            differences.append(field)
    main = dict(
        common,
        商品标识=pid,
        类目路径=p["CategoryPath"],
        商品标题=p["ProductName"],
        产地国家=p["OriginCountryCode"],
        产地地区ID=ident(p["OriginRegionId"]),
        包装形状=package.get("packageShape"),
        包装类型=package.get("packageType"),
        来源店铺ID=str(p["MallId"]),
        来源商品ID=str(p["ProductId"]),
        制造地国家码=p["ManufacturingCountryCodes"],
        叶子类目ID=str(cat),
        英文商品名=p["ProductEnName"],
        来源GoodsID=ident(p["GoodsId"]),
        产地国家名称=p["OriginCountry"],
        产地地区名称=p["OriginRegion"],
        库存地区=p["InventoryRegion"],
        受限站点=p["RestrictedSites"],
        受限PG站点=p["RestrictedPgSites"],
        易碎标记=(warehouse.get("productFragileLabelAttr") or {}).get("isFragile"),
    )
    main["供应商价格(元)"] = common["价格(元)"]
    for col, field in [("尺码模板ID", "sizeTemplateIds"), ("展示尺码模板ID", "showSizeTemplateIds")]:
        main[col] = csv_value(detail.get(field) or raw[record_key(p)].get(field))
    for field, label in MATERIAL.items():
        for i, item in enumerate(detail.get(field) or [], 1):
            sheets["扩展资料"].append([pid, label, "productDetail." + field, i, packed(item)])
    if detail.get("goodsLayerDecorationVOList"):
        main["图文详情模块"] = f'见扩展资料（{len(detail["goodsLayerDecorationVOList"])}个模块）'
    sheets["商品主表"].append([main.get(c) for c in MAIN])
    flags = ["确认库存、合规协议"]
    if main.get("建议售价(USD)") is None:
        flags.append("补核美元建议售价")
    if main.get("净重(g)") is None:
        flags.append("核实净重")
    if differences:
        flags.append("SKU间不同：" + "、".join(differences))
    if any(r[SKU.index("净含量原值")] is None for r in sku_rows):
        flags.append("核实净含量和单位")
    if any(r[SKU.index("净含量单位码")] not in (5, None) for r in sku_rows):
        flags.append("非克净含量，需单独映射")
    if any("," in str(r[SKU.index("敏感类型码")]) for r in sku_rows):
        flags.append("多敏感码，需单独映射")
    sheets["类目索引"].append(
        [
            str(cat),
            leaf,
            p["CategoryPath"],
            count,
            pid,
            str(p["MallId"]),
            str(p["ProductId"]),
            p["ProductName"],
            len(sku_rows),
            len(attr_seen),
            len(observed),
            sum(record_key(p)[:2] in matches for matches in observed.values()),
            image_count,
            "；".join(flags),
        ]
    )


def add_notes(sheets, standard):
    notes = sheets["字段说明"]
    notes.extend(
        [
            [
                "类目索引",
                "选例",
                "每类一件",
                "按叶子类目ID分组。优先已填属性名最多的商品，再比较SKU字段完整度、SKU数和图片用途数。同分按来源店铺和商品ID升序取第一件。",
            ],
            [
                "类目属性覆盖",
                "有值商品数",
                "历史覆盖",
                "按店铺ID和商品ID去重。值举例指向右侧标明的真实商品。当前类目必填规则需核对平台模板。",
            ],
            [
                "商品主表",
                "空白",
                "按任务核对",
                "来源缺值或各SKU取值不同则主表留空。明细保留各SKU实际值。目标店铺ID、协议、库存和新草稿ID按本次任务填写。",
            ],
            [
                "使用方式",
                "准备新任务",
                "本地备料",
                "用商品标识筛选各表。upload.py 从 upload_products 读取主表字段及属性、SKU、图片数组。下表按数据库标准列出字段。扩展字段保留历史实值，转任务时单独映射。",
            ],
            [
                "使用方式",
                "适用范围",
                "逐项核对",
                "现有脚本仅构造一个款式，使用主表的建议售价、尺寸、重量、敏感性及件数。存在SKU差异时先解决映射。建议售价空缺会触发供货价数值回退。",
            ],
            [
                "使用方式",
                "合规、库存及条码",
                "按任务确认",
                "库存需符合入库规则，创建报文未提交库存。条码当前传空数组。协议版本及URL应由本次创建任务确认。",
            ],
            [
                "SKU",
                "净含量原值、净含量单位码",
                "配对使用",
                "保留 productSkuMultiPack.productSkuNetContent 原值。仅单位码5按原值÷1000填克数。其他单位在确认含义及换算后使用。总净含量另存。",
            ],
            [
                "SKU",
                "价格和包装量",
                "按来源单位",
                "供货价最小货币单位÷100为本批CNY价格。美元建议售价取带USD币种的数值÷100。重量用克、长宽高用毫米。原值和未填数值分开保存。",
            ],
            [
                "SKU",
                "SKU行标识",
                "每个销售规格",
                "按来源SKU ID关联详情并保留每个真实规格的价格、件数和图片。按商品标识和SKU行标识关联图片表。",
            ],
            [
                "图片",
                "用途、排序",
                "按原始用途",
                "轮播图取 CarouselOrder。其余取该用途的导出顺序。图片可复用平台URL，采集文件路径以原采集批次目录为起点。",
            ],
            [
                "图片",
                "文件名、SKU图文件名",
                "脚本读取",
                "主图、轮播图、外包装图填入图片数组；SKU图由SKU行的SKU图文件名传入，款式预览图需单独映射。",
            ],
            [
                "属性",
                "属性名、属性值",
                "按叶子类目",
                "同名属性的多个值分别占行。现有脚本按名称与枚举重新解析ID；单位、数值输入、扩展值需单独映射。",
            ],
            [
                "扩展资料",
                "来源数据JSON",
                "按商品选用",
                "每个详情模块、视频、语言或说明书记录独立一行，保留原结构和来源顺序。能否复用取决于本次上架模式。",
            ],
            [
                "导出字段",
                "有值行数",
                "按工作表行统计",
                "覆盖五张采集工作表的全部导出列。空字符串、空数组、空对象、NULL视为空，数值0和布尔false均算有值。",
            ],
            [
                "原始字段",
                "JSON路径",
                "按来源记录统计",
                "按店铺、商品、记录号拼接RawRecords。数组用[]归一，同一路径每条记录计一次。旧表单列统计，避免重复计为新商品。",
            ],
            [
                "商品主表、款式",
                "销量、款式状态、库存地区、受限站点",
                "历史参考",
                "保留采集时平台返回的经营和审核信息。创建接口按当前任务和平台规则处理。",
            ],
        ]
    )
    rule = standard["入参规则"]
    for col, prop in rule["properties"].items():
        if col in ("属性", "图片", "SKU"):
            item = prop["items"]
            for sub, subrule in item["properties"].items():
                notes.append(
                    [
                        col,
                        sub,
                        "入库必填" if sub in item.get("required", []) else "入库可选",
                        "upload_standards v" + str(standard["标准版本"]) + "，" + packed(subrule),
                    ]
                )
        else:
            notes.append(
                [
                    "商品主表",
                    col,
                    "入库须含此键" if col in rule["required"] else "入库可选",
                    "upload_standards v" + str(standard["标准版本"]) + "，" + packed(prop),
                ]
            )
    notes.append(
        [
            "来源",
            "product_center",
            "本地MySQL",
            "collected_products、collected_skus、collected_attributes、collected_images、collected_raw_records 及 existing_products 同一只读快照。",
        ]
    )
    notes.extend(
        [
            [
                "商品主表",
                "来源店铺ID、来源商品ID",
                "历史追溯",
                "联合定位原商品。商品标识以CAT-加叶子类目ID标识本示例，新建任务应分配自己的商品标识。ID以文本保存，入库时按标准转换整数类型。",
            ],
            ["商品主表", "目标店铺ID", "任务确认", "现有脚本从登录会话读取目标店铺，历史来源店铺不能代填。"],
            [
                "商品主表",
                "制造地国家码",
                "历史采集",
                "来源为 ManufacturingCountryCodes。现有脚本按产地国家填写制造地，两者需核对。",
            ],
            [
                "商品主表",
                "尺码模板ID、展示尺码模板ID",
                "按类目",
                "来自 sizeTemplateIds、showSizeTemplateIds，脚本固定传空数组。",
            ],
            [
                "商品主表",
                "英文商品名、来源GoodsID",
                "历史采集",
                "分别对应 ProductEnName、GoodsId。多语名称逐条见扩展资料。",
            ],
            [
                "商品主表",
                "易碎标记",
                "原始详情",
                "productWhExtAttr.productFragileLabelAttr.isFragile 的布尔值。",
            ],
            [
                "款式",
                "款式标识、来源SKC ID",
                "每款一行",
                "本表款式标识与商品标识一起关联SKU。来源SKC ID保留为文本，用于追溯后台款式。",
            ],
            [
                "款式",
                "款式编码、主规格名、主规格值、是否底版",
                "原始详情",
                "分别取自款式 extCode、productSkcSpecList 和 productSkcWhExtAttr.isBasePlate。",
            ],
            ["款式", "来源记录号", "导出关联", "采集主表及各明细按店铺ID、商品ID、RecordNumber联合关联。"],
            [
                "SKU",
                "包装分类码、独立包装码、混合类型码",
                "原始详情",
                "取自 productSkuMultiPack 的 skuClassification、individuallyPacked、mixedType，保留含负数在内的源枚举。",
            ],
            [
                "SKU",
                "新版件数、新版件数单位码",
                "原始详情",
                "numberOfPiecesNew、pieceNewUnitCode 与旧版件数分别记录，来源为空时留空。",
            ],
            [
                "SKU",
                "最大液体容量原值、最大液体容量高精度原值",
                "敏感物流",
                "对应 maxLiquidCapacity 及 maxLiquidCapacityHp。保留原精度，现有脚本的敏感限制对象为空。",
            ],
            [
                "SKU",
                "配件明细JSON、化妆品信息JSON",
                "按SKU",
                "保留 productSkuAccessories 列表及 cosmeticInfo 原始条目，包含源数量、单位、语言与枚举ID。",
            ],
            [
                "SKU",
                "美国建议售价、特殊建议售价标记",
                "按SKU",
                "分别取自 productSkuUsSuggestedPrice 和 productSkuSuggestedPrice.specialSuggestedPrice。NA 是源文本，不能用作美元金额。",
            ],
            [
                "SKU",
                "敏感类型码",
                "敏感物流",
                "单码或多个原码，以逗号分隔。现有脚本只读取主表中的一个整数码。",
            ],
            [
                "图片",
                "图片名称、图片序号、保存顺序、SHA256",
                "采集追溯",
                "保留采集命名、去重图序号、首次保存顺序和内容哈希。每个用途独立一行，相同图片可出现多次。",
            ],
            [
                "图片",
                "采集文件路径",
                "历史采集",
                "FilePath 相对原采集批次目录。图片和SKU表中的文件名列填写可复用的平台地址。",
            ],
            [
                "使用方式",
                "扩展字段",
                "转入库记录时",
                "upload_standards 对属性、SKU与图片对象限制额外键。按字段说明中的入库字段投影，再将多规格差异及其他扩展数据单独映射。",
            ],
        ]
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--login-path", default="product-admin")
    parser.add_argument("--output", type=Path, default=HERE / "入参模板.xlsx")
    args = parser.parse_args()
    dest = args.output.resolve()
    with TemporaryDirectory(dir=dest.parent) as work:
        folder = Path(work)
        sheets = assemble(read_snapshot(args.login_path, folder))
        source = folder / "sheets.json"
        source.write_text(json.dumps(sheets, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        selector = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/selected-framework"
        node = "node"
        if selector.is_file():
            node = str(
                Path(selector.read_text(encoding="utf-8-sig").strip()) / "dependencies/node/bin/node.exe"
            )
        base = HERE / "入参模板.xlsx"
        staged = folder / "staged.xlsx"
        subprocess.run(
            [node, str(HERE / "write_template.mjs"), str(source), str(base), str(staged)], check=True
        )
        set_opening_view(staged)
        verify(staged, sheets)
        staged.replace(dest)
        print(f"{len(sheets['类目索引'])-1} 个类目，已生成 {dest}")


def verify(path, sheets):
    wb = load_workbook(path, read_only=True)
    try:
        for name, expected in sheets.items():
            tab = wb[name]
            saved_rows = iter(tab.values)
            for i, values in enumerate(expected, 1):
                saved = next(saved_rows)
                if tuple(None if v == "" else v for v in saved) != tuple(
                    None if v == "" else v for v in values
                ):
                    raise ValueError(f"{name} 第{i}行与快照不一致")
            if any(any(v is not None for v in row) for row in saved_rows):
                raise ValueError(f"{name} 存在多余数据行")
    finally:
        wb.close()


def set_opening_view(path):
    # artifact-tool 的活动表选择作用于编辑会话；在保存文件中也打开类目索引。
    from xml.dom import minidom

    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    other = path.with_suffix(".view.xlsx")
    with ZipFile(path) as src, ZipFile(other, "w") as dst:
        for part in src.infolist():
            data = src.read(part)
            if part.filename == "xl/workbook.xml":
                doc = minidom.parseString(data)
                names = [s.getAttribute("name") for s in doc.getElementsByTagNameNS(ns, "sheet")]
                root = doc.documentElement

                def element(name):
                    return doc.createElementNS(ns, (root.prefix + ":" if root.prefix else "") + name)

                if not doc.getElementsByTagNameNS(ns, "workbookView"):
                    views = element("bookViews")
                    views.appendChild(element("workbookView"))
                    root.insertBefore(views, doc.getElementsByTagNameNS(ns, "sheets")[0])
                for view in doc.getElementsByTagNameNS(ns, "workbookView"):
                    view.setAttribute("activeTab", str(names.index("类目索引")))
                if not doc.getElementsByTagNameNS(ns, "calcPr"):
                    root.appendChild(element("calcPr"))
                for calc in doc.getElementsByTagNameNS(ns, "calcPr"):
                    for k, v in {
                        "calcMode": "autoNoTable",
                        "iterate": "1",
                        "iterateCount": "100",
                        "iterateDelta": "0.001",
                    }.items():
                        calc.setAttribute(k, v)
                data = doc.toxml(encoding="utf-8")
            dst.writestr(part, data)
    other.replace(path)


if __name__ == "__main__":
    main()
