#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Temu 商家中心 · 商品自动上架

按工作簿的目标店铺 ID 使用本机加密数据库的授权，每店分别核验。
旧 MySQL 商品来源没有目标店铺列，必须显式指定 --store-id。

用法：
  python upload.py --dry-run      # 本地预检文件夹批次，无平台请求
  python upload.py                # 按每行店铺ID批量创建，全部成功后归档
  python upload.py --only P001    # 只处理指定商品标识
"""

import argparse
import asyncio
import hashlib
import json
import mimetypes
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
import sys
import time
from contextlib import AsyncExitStack
from decimal import Decimal
from urllib.parse import quote, urlsplit

from batch_upload import BRAND_NAMES, image_brand, outer_package

if __package__:
    from . import seller_client as seller
else:
    import seller_client as seller

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMG_DIR = os.path.join(ROOT, "images")
SELLER_HOST = seller.SELLER_HOST

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PUB_TAG = "product-material-tag"      # 轮播图/主图
PRIV_TAG = "product-material-private-tag"  # 外包装图

STEP = {"n": 0}


def log(msg, tag="·"):
    print(f"[{time.strftime('%H:%M:%S')}] {tag} {msg}", flush=True)


def step(msg):
    STEP["n"] += 1
    print(f"\n[{STEP['n']}] {msg}", flush=True)


# ---------------------------------------------------------------- 商品字段
def _s(v):
    return "" if v is None else str(v).strip()


def _i(v, default=0):
    if v is None or str(v).strip() == "":
        return default
    return int(Decimal(str(v).strip()))


def _scaled(v, multiplier):
    # 直接放大十进制金额/重量，避免 19.99 元经浮点截断后变为 1998 分。
    return int(Decimal(_s(v) or "0") * multiplier)


def read_products(only, login_path):
    client = shutil.which("mysql") or os.path.join(
        os.environ.get("ProgramFiles", ""), "MySQL", "MySQL Server 8.0", "bin", "mysql.exe")
    query = "SELECT * FROM upload_products"
    if only:
        # Encode the identifier as a UTF-8 hex literal for the mysql CLI.
        query += f" WHERE `商品标识` = _utf8mb4 X'{only.encode('utf-8').hex()}'"
    query += " ORDER BY `商品标识`"
    output = subprocess.check_output([
        client, f"--login-path={login_path}", "--default-character-set=utf8mb4",
        "--xml", "product_center", "-e", query,
    ])
    products = []
    for row in ET.fromstring(output).findall("row"):
        product = {field.attrib["name"]: field.text for field in row.findall("field")}
        for column in ("属性", "SKU", "图片"):
            items = json.loads(product[column])
            if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
                raise ValueError(f"{product['商品标识']} 的 {column} 应为对象数组")
            product[column] = items
        products.append(product)
    return products


# ---------------------------------------------------------------- 业务步骤
async def resolve_category(cli, path_str):
    """按 > 分隔的类目名逐级匹配 catId"""
    names = [x.strip() for x in path_str.replace("＞", ">").split(">") if x.strip()]
    log(f"类目路径: {' > '.join(names)}")
    ids, parent = [], 0
    for depth, name in enumerate(names, 1):
        payload = {"showCatEnName": True, "onlySecondHand": False}
        if parent:
            payload["parentCatId"] = parent
        data = await cli.post("/anniston-agent-seller/category/children/list", payload)
        nodes = ((data.get("result") or {}).get("categoryNodeVOS")) or []
        hit = [n for n in nodes if _s(n.get("catName")) == name or _s(n.get("catEnName")) == name]
        if not hit:
            sample = ", ".join(_s(n.get("catName")) for n in nodes[:8])
            raise RuntimeError(f"第 {depth} 级类目「{name}」未匹配到。当前层可选: {sample}...")
        parent = int(hit[0]["catId"])
        ids.append(parent)
        log(f"  L{depth} {name} -> catId={parent}", "✓")
    if not ids:
        raise RuntimeError("类目路径为空")
    return ids


async def fetch_template(cli, leaf_cat_id):
    data = await cli.post("/anniston-agent-seller/category/template/query", {"catId": leaf_cat_id})
    tpl = data.get("result") or {}
    if not tpl.get("properties"):
        raise RuntimeError(f"类目 {leaf_cat_id} 未返回属性模板")
    return tpl


async def resolve_spec_id(cli, parent_spec_id, spec_name):
    data = await cli.post("/anniston-agent-seller/sku/spec/byName/queryOrAdd",
                          {"parentSpecId": parent_spec_id, "specName": spec_name})
    sid = (data.get("result") or {}).get("specId")
    if not sid:
        raise RuntimeError(f"规格「{spec_name}」未取到 specId: {data}")
    return int(sid)


async def fetch_parent_specs(cli):
    data = await cli.post("/anniston-agent-seller/sku/spec/parent/list", {})
    lst = ((data.get("result") or {}).get("parentSpecVOList")) or []
    return {_s(x.get("parentSpecName")): int(x.get("parentSpecId")) for x in lst}


def registration_country(record):
    return _s(record.get("regCountryName")) or _s(record.get("regCountry"))


def china_registration(record):
    # regCountry 是平台的注册国家编号，与商品产地无关。
    return registration_country(record).casefold() in {
        "中国", "中国大陆", "中国内地", "中华人民共和国", "china", "mainland china",
        "china mainland", "cn", "chn", "43",
    }


def add_brand_match(matches, vid, record):
    # 同一 VID 跨页重复出现时，保留先后顺序，优先保留有注册地、在中国注册的记录。
    if vid <= 0:
        return
    previous = matches.get(vid)
    if (previous is None or (not registration_country(previous) and registration_country(record))
            or (china_registration(record) and not china_registration(previous))):
        matches[vid] = record


def choose_brand(name, matches, on_brand_conflict):
    """matches 以 VID 去重，保留平台跨页返回的先后顺序。"""
    vid, item = next(iter(matches.items()))
    if len(matches) > 1:
        if on_brand_conflict is None:
            raise ValueError(f"店铺内「{name}」对应多个品牌编号，请核对")

        china = [(n, r) for n, r in matches.items() if china_registration(r)]
        if china:
            vid, item = china[0]
            reason = "优先选择中国注册商标" if len(china) == 1 else "有多个中国注册商标，选择其中第一个"
        else:
            reason = "未识别到中国注册商标，按平台顺序选择第一个"

        def describe(number, record):
            country = _s(record.get("regCountryName")) or (
                "中国" if china_registration(record) else _s(record.get("regCountry")) or "注册国家未知")
            serial = _s(record.get("regSerialCode"))
            return " ".join(filter(None, (country, f"VID={number}", f"注册号={serial}" if serial else "")))

        others = "、".join(describe(n, r) for n, r in matches.items() if n != vid)
        on_brand_conflict(f"「{name}」匹配到 {len(matches)} 个同名商标，{reason}"
                          f"（{describe(vid, item)}），其他候选（{others}）")
    return vid, item


def build_properties(tpl_props, prop_rows, image_group=None, *, on_brand_conflict=None,
                     pending_brands=None):
    """按属性名匹配 pid/templatePid，按值匹配 vid"""
    brand = image_brand(image_group)
    if brand and not any(_s(row.get("属性名")) in BRAND_NAMES for row in prop_rows):
        prop_rows = [*prop_rows, {"属性名": "品牌", "属性值": brand}]

    by_name = {_s(p.get("name")): p for p in tpl_props}
    out, missing = [], []
    selected_brand = None
    for row in prop_rows:
        name = _s(row.get("属性名"))
        value = _s(row.get("属性值"))
        if not name:
            continue
        if name in BRAND_NAMES:
            if not value:
                raise ValueError("品牌值为空")
            if selected_brand is not None:
                if selected_brand.casefold() != value.casefold():
                    raise ValueError("类目属性包含多个不同的品牌")
                continue
            selected_brand = value
            if name not in by_name:
                name = next((alias for alias in BRAND_NAMES if alias in by_name), None)
            if not name:
                raise ValueError(f"类目模板中没有品牌属性，无法填写品牌={value}")
        p = by_name.get(name)
        if not p:
            missing.append(name)
            continue
        vid = 0
        matches = {}
        for v in (p.get("values") or []):
            option = _s(v.get("value"))
            if option == value or (name in BRAND_NAMES and option.casefold() == value.casefold()):
                if name in BRAND_NAMES and on_brand_conflict is not None:
                    add_brand_match(matches, _i(v.get("vid")), v)
                    continue
                vid = int(v.get("vid") or 0)
                value = option
                break
        if pending_brands is not None and len(matches) > 1 and any(
                not registration_country(r) for r in matches.values()):
            # 类目枚举可能只给出品牌名和 VID，先从店铺列表补查注册地。
            pending_brands.update(matches)
        elif matches:
            vid, selected = choose_brand(value, matches, on_brand_conflict)
            value = _s(selected["value"])
        if vid == 0 and name not in BRAND_NAMES and p.get("values"):
            # 值不在枚举里，若是自由文本属性允许透传，否则报错
            log(f"  ⚠ 属性「{name}」的值「{value}」不在模板枚举内，按自由文本提交", "!")
        out.append({
            "valueUnit": "",
            "propValue": value,
            "propName": name,
            "refPid": int(p.get("refPid") or 0),
            "vid": vid,
            "numberInputValue": "",
            "controlType": _i(p.get("controlType"), 1) if name in BRAND_NAMES else 1,
            "pid": int(p.get("pid") or 0),
            "templatePid": int(p.get("templatePid") or 0),
            "valueExtendInfo": "",
        })
    if missing:
        log(f"  ⚠ 以下属性名不在类目模板内，已跳过: {', '.join(missing)}", "!")
    return out


async def resolve_brand(cli, prop, *, on_brand_conflict=None, template_matches=None):
    """品牌名通常没有模板枚举，使用当前店铺的品牌列表匹配平台属性值 ID。"""
    name = prop["propValue"]
    matches = dict(template_matches or {})
    page, received = 1, 0
    while True:
        data = await cli.post("/anniston-agent-seller/category/brand/property/value/pageQuery",
                              {"page": page, "pageSize": 50})
        if data.get("success") is False or not data.get("result"):
            raise ValueError(f"查询店铺品牌列表失败：{data.get('errorMsg') or '未返回品牌数据'}")
        result = data["result"]
        items = result.get("pageItems") or []
        for item in items:
            brand = _s(item.get("brandNameEn"))
            vid = _i(item.get("vid"))
            if brand.casefold() != name.casefold() or _i(item.get("pid")) != prop["pid"] or vid <= 0:
                continue
            if template_matches and vid not in template_matches:
                continue
            add_brand_match(matches, vid, item)
        received += len(items)
        if received >= int(result["total"]):
            break
        if not items:
            raise ValueError("店铺品牌列表分页不完整")
        page += 1
    if not matches:
        raise ValueError(f"当前店铺的品牌列表中未匹配到「{name}」，请核对图片标识和店铺品牌")
    prop["vid"], selected = choose_brand(name, matches, on_brand_conflict)
    prop["propValue"] = _s(selected.get("brandNameEn") or selected.get("value"))


async def resolve_properties(cli, tpl_props, prop_rows, image_group=None, *, on_brand_conflict=None):
    pending_brands = {} if cli is not None and on_brand_conflict is not None else None
    properties = build_properties(tpl_props, prop_rows, image_group, on_brand_conflict=on_brand_conflict,
                                  pending_brands=pending_brands)
    for prop in properties:
        if prop["propName"] in BRAND_NAMES:
            if not prop["vid"]:
                await resolve_brand(cli, prop, on_brand_conflict=on_brand_conflict, template_matches=pending_brands)
            log(f"类目属性 {prop['propName']}={prop['propValue']}，vid={prop['vid']}", "✓")
    return properties


MAX_IMAGE_BYTES = 2 * 1024 * 1024   # Temu 轮播图上限
MAX_IMAGE_SIDE = 1400               # 最长边，不低于 800 即可


def load_image_for_upload(filepath, max_bytes=MAX_IMAGE_BYTES):
    """返回 (raw_bytes, filename, mime, 是否压缩过)。超限自动转 JPEG 压到 2MB 内。"""
    with open(filepath, "rb") as f:
        raw = f.read()
    name = os.path.basename(filepath)
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    if len(raw) <= max_bytes:
        return raw, name, mime, False
    try:
        from io import BytesIO

        from PIL import Image
    except ImportError:
        raise RuntimeError(
            f"{name} 为 {len(raw) / 1048576:.2f}MB，超过 2MB 限制，且未安装 Pillow 无法自动压缩"
        )
    img = Image.open(BytesIO(raw))
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        img = bg
    else:
        img = img.convert("RGB")
    if max(img.size) > MAX_IMAGE_SIDE:
        img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE), Image.LANCZOS)
    stem = os.path.splitext(name)[0]
    data = b""
    for q in (94, 92, 90, 88, 86, 84, 82, 80, 78, 76, 74, 72, 68, 64, 60):
        buf = BytesIO()
        img.save(buf, "JPEG", quality=q, optimize=True, progressive=True)
        data = buf.getvalue()
        if len(data) <= max_bytes:
            break
    log(f"    ↳ 压缩 {name} {len(raw)/1048576:.2f}MB -> {len(data)/1024:.0f}KB "
        f"({img.size[0]}x{img.size[1]})", "·")
    return data, stem + ".jpg", "image/jpeg", True


async def upload_one(cli, filepath, tag):
    sig = await cli.post(
        f"/general_auth/get_signature?tag_name={tag}&scene_id=agent-seller",
        {"bucket_tag": tag},
    )
    signature = _s(sig.get("signature"))
    if not signature:
        raise RuntimeError(f"取上传签名失败: {str(sig)[:200]}")
    raw, fname, mime, _compressed = load_image_for_upload(filepath)
    data = await cli.post_multipart(
        f"/api/galerie/v3/store_image?tag_name={quote(tag)}", raw, fname, mime, signature
    )
    url = data.get("url") or (data.get("result") or {}).get("url")
    if not url:
        raise RuntimeError(f"图片上传未返回 url: {str(data)[:200]}")
    etag = data.get("etag") or ""
    md5 = hashlib.md5(raw).hexdigest()
    return url, (etag or md5)


async def create_draft(cli, cat_id):
    data = await cli.post("/visage-agent-seller/product/draft/add", {"catId": cat_id})
    did = (data.get("result") or {}).get("productDraftId")
    if not did:
        raise RuntimeError(f"创建草稿失败: {str(data)[:200]}")
    return int(did)


def build_payload(main_row, prop_reqs, skc_reqs, spec_props, carousel, main_img,
                  outer_imgs, draft_id, cat_ids):
    cats = list(cat_ids) + [0] * (10 - len(cat_ids))
    origin_country = _s(main_row.get("产地国家")) or "CN"
    region2 = _i(main_row.get("产地地区ID"), 43000000000006)
    return {
        "cat1Id": cats[0], "cat2Id": cats[1], "cat3Id": cats[2], "cat4Id": cats[3],
        "cat5Id": cats[4], "cat6Id": cats[5], "cat7Id": cats[6], "cat8Id": cats[7],
        "cat9Id": cats[8], "cat10Id": cats[9],
        "materialMultiLanguages": [],
        "productName": _s(main_row.get("商品标题")),
        "productPropertyReqs": prop_reqs,
        "productSkcReqs": skc_reqs,
        "productSpecPropertyReqs": spec_props,
        "carouselImageUrls": carousel,
        "carouselImageI18nReqs": [],
        "materialImgUrl": main_img,
        "goodsLayerDecorationReqs": [],
        "goodsLayerDecorationCustomizeI18nReqs": [],
        "sizeTemplateIds": [],
        "showSizeTemplateIds": [],
        "goodsModelReqs": [],
        "productWhExtAttrReq": {
            "outerGoodsUrl": "",
            "productOrigin": {"countryShortName": origin_country, "region2Id": region2},
        },
        "productCarouseVideoReqList": [],
        "goodsAdvantageLabelTypes": [],
        "productDetailVideoReqList": [],
        "productOuterPackageImageReqs": [{"imageUrl": u} for u in outer_imgs],
        "productOuterPackageReq": outer_package(),
        "sensitiveTransNormalFileReqs": [],
        "productGuideFileNewReqList": [],
        "productGuideFileI18nReqs": [],
        "productSaleExtAttrReq": {
            "manufacturingLocation": {"region1ShortNames": [origin_country]}
        },
        "productNonAuditExtAttrReq": {"california65WarningInfoReq": {}, "cosmeticInfoReq": {}},
        "personalizationSwitch": 0,
        "productComplianceStatementReq": {
            "protocolVersion": _s(main_row.get("合规协议版本")) or "V2.0",
            "protocolUrl": _s(main_row.get("合规协议URL")),
        },
        "productOriginCertFileReqs": [],
        "descriptionI18nList": None,
        "productDraftId": draft_id,
    }


def draft_decoration(payload, image_dir, img_rows, sku_rows):
    """按草稿轮播顺序复用已上传的图片，独立 SKU 图排在最后。"""
    from io import BytesIO
    from PIL import Image

    gallery = sorted((row for row in img_rows if row["用途"] == "轮播图"),
                     key=lambda row: _i(row.get("排序"), 99))
    names = [row["文件名"] for row in gallery]
    main = next(row["文件名"] for row in img_rows if row["用途"] == "主图")
    if main not in names:
        names.insert(0, main)
    urls = payload["carouselImageUrls"]
    skus = [s for skc in payload["productSkcReqs"] for s in skc["productSkuReqs"]]
    if len(names) != len(urls) or len(sku_rows) != len(skus):
        raise ValueError("草稿图片与当前商品目录不一致，无法匹配详情页图片")
    sources = list(zip(names, urls))
    for row, sku in zip(sku_rows, skus):
        sources.append((row.get("SKU图文件名") or main, sku["thumbUrl"]))

    layers = []
    seen = set()
    for name, url in sources:
        if url in seen:
            continue
        seen.add(url)
        path = os.path.join(image_dir, name)
        # 大图经原上传流程压缩后尺寸可能变化，装修模块使用上传后的宽高。
        source = BytesIO(load_image_for_upload(path)[0]) if os.path.getsize(path) > MAX_IMAGE_BYTES else path
        with Image.open(source) as image:
            width, height = image.size
        layers.append({
            "lang": "zh", "key": "DecImage", "type": "image", "priority": len(layers),
            "contentList": [{"imgUrl": url, "width": width, "height": height}],
        })
    log(f"详情页装修图片 {len(layers)} 张", "✓")
    return layers


async def category_sensitive_limit(cli, leaf, main_row):
    limits = dict(main_row.get("productSkuSensitiveLimitReq") or {})
    if "maxKnifeLengthHp" in limits:
        reply = await cli.post("/visage-agent-seller/config/common/category/query",
                               {"leafCatId": leaf, "configItems": [8]})
        if reply.get("success") is False or not isinstance(reply.get("result"), dict):
            raise ValueError("无法核实该类目的敏感属性补填要求，请重试")
        if reply["result"].get("matchKnifeTipAngleNotRequired") is True:
            limits.pop("knifeTipAngle", None)
        elif "knifeTipAngle" not in limits:
            raise ValueError("该类目未确认免填刀尖角度，请补填「刀尖角度(度)」")
    return limits


async def process_one(cli, main_row, prop_rows, sku_rows, img_rows, dry_run, *, image_dir=None, on_event=None,
                      draft_only=False, on_brand_conflict=print):
    pid = _s(main_row.get("商品标识"))
    title = _s(main_row.get("商品标题"))
    print("\n" + "=" * 68)
    log(f"开始处理商品 {pid} / {title}", "▶")

    # 1 类目
    step("解析类目")
    cat_ids = await resolve_category(cli, _s(main_row.get("类目路径")))
    leaf = cat_ids[-1]
    sensitive_limit = await category_sensitive_limit(cli, leaf, main_row)

    # 2 模板
    step("拉取类目属性模板")
    tpl = await fetch_template(cli, leaf)
    log(f"属性定义 {len(tpl.get('properties') or [])} 个，templateId={tpl.get('templateId')}", "✓")
    prop_reqs = await resolve_properties(cli, tpl["properties"], prop_rows, main_row.get("商品图片标识"),
                                         on_brand_conflict=on_brand_conflict if draft_only else None)
    log(f"有效属性 {len(prop_reqs)} 条", "✓")
    if draft_only:
        supplied = {p["propName"] for p in prop_reqs if p["propValue"]}
        missing = [p["name"] for p in tpl["properties"] if p.get("required") and p["name"] not in supplied]
        if missing:
            log(f"类目模板标为必填但未提供：{'、'.join(missing)}。继续保存草稿，正式提交前请核对。", "!")

    # 3 规格轴
    step("解析规格轴")
    parent_specs = await fetch_parent_specs(cli)
    log(f"可用规格轴: {', '.join(list(parent_specs)[:12])}...")

    sku_payloads, spec_props = [], []
    spec_axes = {}
    for row in sku_rows:
        axes = []
        for k in ("1", "2"):
            n, v = _s(row.get(f"规格{k}名称")), _s(row.get(f"规格{k}值"))
            if n and v:
                axes.append((n, v))
                if n not in spec_axes:
                    spec_axes[n] = []
                if v not in spec_axes[n]:
                    spec_axes[n].append(v)

    resolved = {}
    for axis_name, values in spec_axes.items():
        if axis_name not in parent_specs:
            raise RuntimeError(f"规格轴「{axis_name}」不存在，可选: {', '.join(list(parent_specs)[:20])}")
        psid = parent_specs[axis_name]
        for v in values:
            sid = await resolve_spec_id(cli, psid, v)
            resolved[(axis_name, v)] = (psid, sid)
            log(f"  {axis_name}={v} -> parentSpecId={psid}, specId={sid}", "✓")

    for axis_name, values in spec_axes.items():
        for v in values:
            psid, sid = resolved[(axis_name, v)]
            spec_props.append({
                "parentSpecId": psid, "parentSpecName": axis_name,
                "specId": sid, "specName": v,
                "vid": 0, "specLangSimpleList": [],
                "refPid": 0, "pid": 0, "templatePid": 0,
                "propName": axis_name, "propValue": v,
                "valueUnit": "", "valueGroupId": 0, "valueGroupName": "",
                "valueExtendInfo": "",
            })

    # 4 图片
    step("上传图片")
    def pick(kind, limit=None):
        sel = sorted(
            [r for r in img_rows if _s(r.get("用途")) == kind],
            key=lambda r: _i(r.get("排序"), 99),
        )
        if limit:
            sel = sel[:limit]
        return [_s(r.get("文件名")) for r in sel if _s(r.get("文件名"))]

    main_imgs = pick("主图")
    carousel_names = pick("轮播图")
    outer_names = pick("外包装图")
    if not main_imgs:
        raise RuntimeError("图片表缺少「主图」")
    if len(carousel_names) < 5:
        log(f"  ⚠ 轮播图只有 {len(carousel_names)} 张，Temu 一般要求至少 5 张", "!")

    url_cache = {}

    async def up(name, tag):
        if name.startswith("https://"):
            parsed = urlsplit(name)
            host = "pfs.file.temu.com" if tag == PRIV_TAG else "img.kwcdn.com"
            if parsed.netloc != host or not parsed.path.strip("/"):
                raise ValueError(f"图片用途与平台地址不匹配，应使用 {host}")
            return name
        key = (name, tag)
        if key in url_cache:
            return url_cache[key]
        fp = os.path.join(image_dir or IMG_DIR, name)
        if not os.path.isfile(fp):
            raise RuntimeError(f"图片不存在: {fp}")
        url, _md5 = await upload_one(cli, fp, tag)
        url_cache[key] = url
        log(f"  {name} -> {url}", "✓")
        return url

    main_url = await up(main_imgs[0], PUB_TAG)
    carousel_urls = [await up(n, PUB_TAG) for n in carousel_names]
    outer_urls = [await up(n, PRIV_TAG) for n in outer_names]
    if main_url not in carousel_urls:
        carousel_urls.insert(0, main_url)

    # 5 草稿
    step("创建草稿")
    draft_id = _i(main_row.get("草稿ID(留空自动创建)"), 0) or _i(main_row.get("草稿ID"), 0)
    if not draft_id:
        if draft_only and on_event:
            on_event("creating")
        draft_id = await create_draft(cli, leaf)
        if on_event:
            on_event("draft", draftId=str(draft_id))
    log(f"productDraftId = {draft_id}", "✓")

    # 6 组装 SKU
    step("组装 SKC / SKU")
    default_stock = _i(main_row.get("库存"), 0)
    weight_mg = _scaled(main_row.get("毛重(g)"), 1000)
    net_mg = _scaled(main_row.get("净重(g)"), 1000)
    L, W, H = _i(main_row.get("长(mm)")), _i(main_row.get("宽(mm)")), _i(main_row.get("高(mm)"))
    is_sens = _i(main_row.get("是否敏感(0/1)"), 0)
    sens_code = _i(main_row.get("敏感类型码"), 0)
    net_num = _scaled(main_row.get("净含量数值(g)"), 1000)
    net_unit = _i(main_row.get("净含量单位码"), 5)
    piece_cnt = _i(main_row.get("件数"), 1)
    piece_unit = _i(main_row.get("件数单位码"), 1)
    currency = _s(main_row.get("币种")) or "CNY"
    usd_price = _scaled(main_row.get("建议售价(USD)"), 100)

    for row in sku_rows:
        axes = []
        for k in ("1", "2"):
            n, v = _s(row.get(f"规格{k}名称")), _s(row.get(f"规格{k}值"))
            if n and v:
                psid, sid = resolved[(n, v)]
                axes.append({"parentSpecId": psid, "parentSpecName": n,
                             "specId": sid, "specName": v, "specLangSimpleList": []})
        price = _scaled(_s(row.get("价格(元)")) or main_row.get("供应商价格(元)"), 100)
        stock = _i(row.get("库存"), default_stock)
        sku_img_name = _s(row.get("SKU图文件名")) or main_imgs[0]
        sku_img = await up(sku_img_name, PUB_TAG)
        sku_payloads.append({
            "thumbUrl": sku_img,
            "productSkuThumbUrlI18nReqs": [],
            "extCode": _s(row.get("SKU编码")),
            "supplierPrice": price,
            "currencyType": currency,
            "productSkuSpecReqs": axes,
            "productSkuId": 0,
            "productSkuSuggestedPriceReq": {
                "suggestedPrice": usd_price or price,
                "suggestedPriceCurrencyType": "USD",
            },
            "productSkuUsSuggestedPriceReq": {
                "suggestedPrice": usd_price or price,
                "suggestedPriceCurrencyType": "USD",
            },
            "productSkuWhExtAttrReq": {
                "productSkuVolumeReq": {"len": L, "width": W, "height": H},
                "productSkuWeightReq": {"value": weight_mg},
                "productSkuNetWeightReq": {"value": net_mg},
                "productSkuBarCodeReqs": [],
                "productSkuSensitiveAttrReq": (
                    {"isSensitive": 1, "sensitiveList": [sens_code]} if is_sens else {"isSensitive": 0}
                ),
                "productSkuSensitiveLimitReq": sensitive_limit,
            },
            "productSkuMultiPackReq": {
                "skuClassification": 1,
                "numberOfPieces": piece_cnt,
                "pieceUnitCode": piece_unit,
                "productSkuNetContentReq": {
                    "netContentNumber": net_num,
                    "netContentUnitCode": net_unit,
                },
                "totalNetContent": {},
                "numberOfPiecesNew": piece_cnt,
                "pieceNewUnitCode": piece_unit,
            },
            "productSkuNonAuditExtAttrReq": {},
        })
        log(f"  SKU {'/'.join(a['specName'] for a in axes) or '(无变体)'} 价格{price/100} 库存{stock}", "✓")

    main_axes = [{"parentSpecId": 0, "parentSpecName": "", "specId": 0, "specName": ""}]

    skc_reqs = [{
        "previewImgUrls": [carousel_urls[0] if carousel_urls else main_url],
        "productSkcCarouselImageI18nReqs": [],
        "extCode": "",
        "mainProductSkuSpecReqs": main_axes,
        "productSkuReqs": sku_payloads,
        "productSkcId": 0,
        "isBasePlate": 0,
    }]

    # 7 组装 payload
    step("组装商品信息")
    payload = build_payload(main_row, prop_reqs, skc_reqs, spec_props,
                            carousel_urls, main_url, outer_urls, draft_id, cat_ids)
    body = json.dumps(payload, ensure_ascii=False)
    log(f"payload 大小 {len(body.encode('utf-8'))} 字节", "✓")

    if dry_run:
        print(body)
        return {"ok": True, "dry_run": True}

    if draft_only:
        # 仅保存商品信息。save_drafts 回读核对后再为同一 ID 保存装修。
        step("保存草稿商品信息（1/2）")
        if on_event:
            on_event("saving", draftId=str(draft_id))
        data = await cli.post("/visage-agent-seller/product/draft/save", payload)
        if data.get("success") is not True:
            raise RuntimeError(f"保存草稿商品信息失败 {data.get('errorCode')} {data.get('errorMsg')}")
        return {"ok": True, "draftId": str(draft_id), "payload": payload}

    # 8 提交
    step("提交 product/add")
    if on_event:
        on_event("submitting", draftId=str(draft_id))
    data = await cli.post("/visage-agent-seller/product/add", payload)
    if not data.get("success"):
        if on_event and data.get("success") is False:
            on_event("rejected", draftId=str(draft_id))
        raise RuntimeError(f"创建失败 errorCode={data.get('errorCode')} msg={data.get('errorMsg')}")
    result = data.get("result") or {}
    log(f"创建成功 productId={result.get('productId')}", "★")
    return {"ok": True, "result": result}


async def legacy_main(args):

    global IMG_DIR
    if args.dir:
        work = os.path.abspath(args.dir)
        sub = os.path.join(work, "images")
        IMG_DIR = sub if os.path.isdir(sub) else work
        log(f"工作目录: {work}")
        log(f"图片目录: {IMG_DIR}")

    main_rows = read_products(args.only, args.login_path)
    if not main_rows:
        print("upload_products 中没有匹配的待上架商品")
        return 1
    log(f"待处理商品 {len(main_rows)} 个", "▶")

    async with AsyncExitStack() as stack:
        sessions = StoreSessions(args.account, stack)
        cli = await sessions.get(args.store_id)
        results = []
        for row in main_rows:
            pid = _s(row.get("商品标识"))
            try:
                r = await process_one(
                    cli, row,
                    row["属性"], row["SKU"], row["图片"],
                    args.dry_run,
                )
                results.append((pid, r))
            except Exception as e:
                log(f"商品 {pid} 失败: {e}", "✗")
                results.append((pid, {"ok": False, "error": str(e)}))

        print("\n" + "=" * 68)
        print("执行结果")
        print("=" * 68)
        for pid, r in results:
            if r.get("ok") and r.get("dry_run"):
                print(f"  {pid}: dry-run 完成")
            elif r.get("ok"):
                print(f"  {pid}: 成功 productId={r['result'].get('productId')}")
            else:
                print(f"  {pid}: 失败 {r.get('error')}")
        return int(any(not result.get("ok") for _, result in results))


class StoreSessions:
    """每批次按目标店铺建立已核验的客户端，禁止跨店复用。"""

    def __init__(self, account, stack):
        self.account = account
        self.stack = stack
        self.driver = None
        self.clients = {}

    async def get(self, store):
        if store not in self.clients:
            selected = seller.load_pool(self.account, {store})
            if self.driver is None:
                from playwright.async_api import async_playwright
                self.driver = await self.stack.enter_async_context(async_playwright())
            self.clients[store] = await seller.verified_client(self.driver, self.stack, store, selected[store])
        return self.clients[store]

    async def submit(self, store, row, props, skus, images, folder, event):
        cli = await self.get(store)
        answer = await process_one(cli, row, props, skus, images, False, image_dir=folder, on_event=event)
        return answer["result"]


async def main(argv=None):
    ap = argparse.ArgumentParser(description="按固定目录的单工作表、图片组和目标店铺批量创建商品")
    ap.add_argument("--dry-run", action="store_true", help="文件夹模式只执行本地预检")
    ap.add_argument("--only", default="", help="只处理指定商品标识")
    ap.add_argument("--account", help="限定本机授权账号别名")
    ap.add_argument("--store-id", help="旧 MySQL 模式的目标店铺 ID")
    ap.add_argument("--mysql", action="store_true", help="使用原有 MySQL 上架入口")
    ap.add_argument("--login-path", help="旧 MySQL 模式的登录路径")
    ap.add_argument("--dir", default="", help="旧 MySQL 模式的图片根目录")
    actions = ap.add_mutually_exclusive_group()
    actions.add_argument("--confirm-created", nargs=3, metavar=("商品标识", "店铺ID", "平台商品ID"))
    actions.add_argument("--confirm-not-created", nargs=2, metavar=("商品标识", "店铺ID"))
    args = ap.parse_args(argv)
    if args.store_id is not None and not args.mysql:
        ap.error("文件夹模式以入参表中的店铺 ID 为准，不能用 --store-id 覆盖")
    if args.mysql and not args.store_id:
        ap.error("旧 MySQL 模式必须用 --store-id 指定目标店铺 ID")
    if (args.login_path or args.dir) and not args.mysql:
        ap.error("--login-path 和 --dir 属于旧版入口，请显式指定 --mysql")
    if args.mysql:
        if args.confirm_created or args.confirm_not_created:
            ap.error("核对功能适用于文件夹批次")
        args.login_path = args.login_path or "product-admin"
        return await legacy_main(args)

    from batch_upload import configured_folder, run_batch, reconcile
    inbox = configured_folder()
    if args.confirm_created or args.confirm_not_created:
        reconcile(inbox, *(args.confirm_created or [*args.confirm_not_created, None]))
        return 0
    async with AsyncExitStack() as stack:
        sessions = StoreSessions(args.account, stack)
        return await run_batch(inbox, sessions.submit, only=args.only, preview=args.dry_run)


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except (OSError, ValueError, ImportError) as error:
        sys.exit(str(error))
