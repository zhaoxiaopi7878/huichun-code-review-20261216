"""将单表中的商品保存到指定店铺草稿箱，并从平台回读核验。"""

import argparse
import asyncio
import hashlib
import io
from contextlib import AsyncExitStack
from pathlib import Path

from openpyxl import load_workbook
from PIL import Image
from playwright.async_api import Error as PlaywrightError, async_playwright

import batch_upload as batch
import upload

if __package__:
    from . import seller_client as seller
else:
    import seller_client as seller

SHARED_PACKAGE = "外包装图片.jpg"
DraftClient = seller.SellerClient
DraftUnavailable = seller.DraftUnavailable
SAVE_PATH, QUERY_PATH = seller.SAVE_PATH, seller.QUERY_PATH
check_store_cookie = seller.check_store_cookie


def read_package_image(image_root):
    path = batch.children_path(image_root, SHARED_PACKAGE)
    if not path.is_file():
        raise ValueError(f"缺少草稿共用外包装图：{path}")
    raw = path.read_bytes()
    try:
        with Image.open(io.BytesIO(raw)) as image:
            image.verify()
    except (OSError, ValueError, SyntaxError) as exc:
        raise ValueError(f"外包装图片无法读取：{path}") from exc
    return path.resolve(), hashlib.sha256(raw).hexdigest()


def read_plans(inbox, *, book_name=batch.BOOK_NAME, original=None):
    source = batch.children_path(inbox, book_name) if original is None else io.BytesIO(original)
    book = load_workbook(source)
    try:
        _, rows = batch.workbook_rows(book)
    finally:
        book.close()
    plans = []
    rules = {}
    keys, groups = set(), set()
    for number, row in rows:
        if not batch.text(row["店铺ID"]):
            continue
        key = batch.safe_name(row["商品标识"], "商品标识")
        group = batch.safe_name(row["商品图片标识"], "商品图片标识")
        if key.casefold() in keys or group.casefold() in groups:
            raise ValueError(f"第 {number} 行的商品标识或图片组重复")
        keys.add(key.casefold())
        groups.add(group.casefold())
        try:
            limits = batch.prepare_logistics(row, rules)
            batch.validate(row)
        except ValueError as exc:
            raise ValueError(f"第 {number} 行 {key}：{exc}") from exc
        row["类目属性"] = batch.with_image_brand(row["类目属性"], group)
        plans.append(batch.Plan(number, row, key, group, batch.store_ids(row["店铺ID"]), sensitive_limit=limits))
    return plans


def brand_vid(properties):
    return next((int(p.get("vid") or 0) for p in properties if p["propName"] in batch.BRAND_NAMES), None)


def detail_image_urls(layers):
    return [
        content["imgUrl"]
        for layer in sorted(layers or [], key=lambda item: item.get("priority") or 0)
        if layer.get("type") == "image" and layer.get("lang") in (None, "", "zh")
        for content in layer.get("contentList") or [] if content.get("imgUrl")
    ]


def sensitive_snapshot(attr):
    if not attr:
        return None
    return [attr.get("isSensitive"), sorted(attr.get("sensitiveList") or [])]


def expected_fields(payload):
    skus = [sku for skc in payload["productSkcReqs"] for sku in skc["productSkuReqs"]]
    limits = [(s.get("productSkuWhExtAttrReq") or {}).get("productSkuSensitiveLimitReq") or {} for s in skus]
    return {
        **({"skuLimits": limits} if any(limits) else {}),
        "title": payload["productName"], "main": payload["materialImgUrl"],
        "gallery": payload["carouselImageUrls"],
        "detailImages": detail_image_urls(payload.get("goodsLayerDecorationReqs")),
        "packaging": [x["imageUrl"] for x in payload["productOuterPackageImageReqs"]],
        "outerPackage": payload.get("productOuterPackageReq"),
        "skuSensitivity": [sensitive_snapshot(
            (s.get("productSkuWhExtAttrReq") or {}).get("productSkuSensitiveAttrReq")) for s in skus],
        "skuImages": [s["thumbUrl"] for s in skus], "skuPrices": [s["supplierPrice"] for s in skus],
        "properties": sorted([[p["propName"], p["propValue"]] for p in payload["productPropertyReqs"]]),
        "brandVid": brand_vid(payload["productPropertyReqs"]),
    }


def check_identity(detail, store, draft_id):
    if not isinstance(detail, dict) or str(detail.get("supplierId")) != store:
        raise ValueError(f"草稿 {draft_id} 店铺归属不匹配")
    if detail.get("productDraftId") is not None and str(detail["productDraftId"]) != draft_id:
        raise ValueError(f"草稿 {draft_id} 回读的草稿 ID 不一致")


def check_draft_detail(detail, store, draft_id, expected):
    check_identity(detail, store, draft_id)
    skus = [s for skc in detail.get("productSkcList") or [] for s in skc.get("productSkuList") or []]
    package = (detail.get("productWhExtAttr") or {}).get("productOuterPackage")
    # 平台还会返回低精度副本和其他空字段，只核对本次提交的高精度值。
    limits = []
    for sku, requested in zip(skus, expected.get("skuLimits", [])):
        saved = (sku.get("productSkuWhExtAttr") or {}).get("productSkuSensitiveLimit") or {}
        limits.append({key: saved.get(key) for key in requested})
    actual = {
        "skuLimits": limits,
        "title": detail.get("productName"), "main": detail.get("materialImgUrl"),
        "gallery": detail.get("carouselImageUrls") or [],
        "detailImages": detail_image_urls(detail.get("goodsLayerDecorationVOList")),
        "packaging": [x["imageUrl"] for x in detail.get("outerPackageImages") or []],
        "outerPackage": {k: package.get(k) for k in ("packageType", "packageShape")} if package else None,
        "skuSensitivity": [sensitive_snapshot(
            (s.get("productSkuWhExtAttr") or {}).get("productSkuSensitiveAttr")) for s in skus],
        "skuImages": [s.get("thumbUrl") for s in skus], "skuPrices": [s.get("supplierPrice") for s in skus],
        "properties": sorted([[p["propName"], p["propValue"]] for p in detail.get("productPropertyList") or []]),
        "brandVid": brand_vid(detail.get("productPropertyList") or []),
    }
    if expected.get("brandVid") and expected["brandVid"] != actual["brandVid"]:
        raise ValueError(f"草稿 {draft_id} 回读的品牌缺失或品牌编号不一致")
    if "detailImages" in expected and expected["detailImages"] != actual["detailImages"]:
        raise ValueError(f"草稿 {draft_id} 详情页装修图片回读不一致，预期 {len(expected['detailImages'])} 张，"
                         f"实际 {len(actual['detailImages'])} 张，请核对内容和顺序")
    # 文件摘要用于判断重跑时是否需要上传，平台回读核对实际图片地址。
    differences = [key for key in expected if key != "packageSha256" and actual[key] != expected[key]]
    if differences:
        labels = {"outerPackage": "外包装类型或形状", "skuSensitivity": "敏感属性", "skuLimits": "敏感属性补充值"}
        raise ValueError(f"草稿 {draft_id} 回读不一致：{', '.join(labels.get(k, k) for k in differences)}")


async def query_draft(client, draft_id):
    return await client.result(QUERY_PATH, {"productDraftId": int(draft_id)})


async def locate_draft(client, state, title):
    """只在已校验的店铺内重建失效草稿。普通请求失败必须原样中止。"""
    draft_id = state.get("draftId")
    if draft_id:
        try:
            detail = await query_draft(client, draft_id)
        except DraftUnavailable:
            pass
        else:
            check_identity(detail, client.store, draft_id)
            if detail.get("productName") and detail["productName"] != title:
                raise ValueError(f"草稿 {draft_id} 标题已变更，请核对")
            return draft_id, detail
    elif state.get("status") == "creating":
        raise ValueError("先核对上次新建草稿的结果，以免重复创建")

    rows = await client.draft_list()
    if draft_id and any(str(row["productDraftId"]) == draft_id for row in rows):
        raise ValueError(f"草稿 {draft_id} 仍在列表中但无权访问，请核对权限")
    if any(batch.text(row.get("productName")) == title for row in rows):
        raise ValueError(f"{client.store} 已有同名草稿，请核对后再运行")
    if draft_id:
        print(f"店铺 {client.store} 已查无旧草稿 {draft_id} 和同名草稿，按新草稿创建", flush=True)
    return "", None


def saved_payload(state):
    draft_id = state["draftId"]
    records = state.get("responses", {})
    payload = records.get(SAVE_PATH, {}).get("request")
    if state.get("status") == "product_saved" and not state["expected"].get("detailImages"):
        # 装修请求可能退回或超时，优先用第一次保存的完整商品数据重组装修。
        base = records.get(SAVE_PATH + "#product", {}).get("request")
        if base and str(base.get("productDraftId")) == draft_id:
            payload = base
    if not payload or str(payload.get("productDraftId")) != draft_id:
        raise ValueError(f"草稿 {draft_id} 缺少对应的原保存请求，无法更新")
    return payload


async def update_product(client, state, detail, brand_rows, package_path, *, on_brand_conflict=print):
    """补齐旧版草稿缺失的商品字段，保留已核验的图片和规格。"""
    draft_id = state["draftId"]
    payload = saved_payload(state)
    updated = dict(payload)
    previous = dict(state["expected"])
    if detail.get("goodsLayerDecorationVOList") and not previous.get("detailImages"):
        raise ValueError(f"草稿 {draft_id} 已有未核验的详情装修，请核对后再更新商品信息")
    need_save = bool(package_path)
    if brand_rows:
        leaf = next((payload[f"cat{i}Id"] for i in range(10, 0, -1) if payload.get(f"cat{i}Id")), None)
        if not leaf:
            raise ValueError(f"草稿 {draft_id} 的原保存请求缺少类目")
        template = await upload.fetch_template(client, leaf)
        brand, = await upload.resolve_properties(client, template["properties"], brand_rows,
                                                 on_brand_conflict=on_brand_conflict)
        others = [p for p in payload["productPropertyReqs"] if p["propName"] not in batch.BRAND_NAMES]
        updated["productPropertyReqs"] = [*others, brand]
        if brand_vid(detail.get("productPropertyList") or []):
            previous.update(properties=expected_fields(updated)["properties"], brandVid=brand["vid"])
        else:
            need_save = True
    check_draft_detail(detail, client.store, draft_id, previous)
    if package_path:
        url, _ = await upload.upload_one(client, package_path, upload.PRIV_TAG)
        updated["productOuterPackageImageReqs"] = [{"imageUrl": url}]
    if need_save:
        updated["productOuterPackageReq"] = batch.outer_package()
        print(f"更新草稿 {draft_id} 商品信息（1/2）", flush=True)
        response = await client.post(SAVE_PATH, updated)
        if response.get("success") is not True:
            raise ValueError(f"草稿 {draft_id} 更新商品信息失败：{response.get('errorMsg')}")
    return updated


async def save_decoration(client, draft_id, payload, detail, folder, images, sku):
    """第二次保存仍需携带完整商品信息，以免平台覆盖第一步的字段。"""
    layers = upload.draft_decoration(payload, folder, images, [sku])
    if not layers:
        raise ValueError(f"草稿 {draft_id} 缺少详情页装修图片")
    decorated = dict(payload, goodsLayerDecorationReqs=layers)
    if not detail.get("goodsLayerDecorationVOList"):
        # 第一阶段或上次装修失败后的重试。先核对商品，再写入装修。
        check_draft_detail(detail, client.store, draft_id, dict(expected_fields(payload), detailImages=[]))
        decorated["productOuterPackageReq"] = batch.outer_package()
        print(f"保存草稿 {draft_id} 详情页装修（2/2），共 {len(layers)} 张", flush=True)
        response = await client.post(SAVE_PATH, decorated)
        if response.get("success") is not True:
            raise ValueError(f"草稿 {draft_id} 保存详情页装修失败：{response.get('errorCode')} {response.get('errorMsg')}")
        detail = await query_draft(client, draft_id)
    # 若上次保存成功但响应丢失，直接验证已存在的装修，不重复追加或覆盖。
    expected = expected_fields(decorated)
    check_draft_detail(detail, client.store, draft_id, expected)
    return expected


async def save_one(client, plan, folder, images, sku, receipt, *, package_path, package_digest,
                   on_brand_conflict=print):
    state = receipt.data["stores"].get(client.store, {})
    draft_id, detail = await locate_draft(client, state, batch.text(plan.row["商品标题"]))
    properties = batch.attrs(plan.row["类目属性"])
    brand_rows = [row for row in properties if row["属性名"] in batch.BRAND_NAMES]
    expected = state.get("expected") if draft_id else None
    payload = None
    if expected:
        missing_brand = brand_rows if not expected.get("brandVid") else []
        same_package = expected.get("packageSha256") == package_digest and len(expected["packaging"]) == 1
        if missing_brand or not same_package:
            payload = await update_product(client, state, detail, missing_brand, None if same_package else package_path,
                                           on_brand_conflict=on_brand_conflict)
    else:
        def event(status, **fields):
            if status == "creating":
                # 直至真正发出 add 才替换本店旧进度，断线后绝不能沿用旧 ID 或重复 add。
                fields.update(draftId=None, expected=None)
            receipt.event(client.store, status, **fields)

        row = dict(plan.row, 草稿ID=draft_id, productSkuSensitiveLimitReq=plan.sensitive_limit)
        with_package = [*images, {"用途": "外包装图", "排序": 1, "文件名": str(package_path)}]
        result = await upload.process_one(client, row, properties, [sku], with_package, False,
                                          image_dir=folder, on_event=event, draft_only=True,
                                          on_brand_conflict=on_brand_conflict)
        draft_id, payload = result["draftId"], result["payload"]

    if payload is not None:
        expected = dict(expected_fields(payload), packageSha256=package_digest)
        receipt.event(client.store, "product_saved", draftId=draft_id, expected=expected)
        detail = await query_draft(client, draft_id)
        check_draft_detail(detail, client.store, draft_id, expected)
        print(f"草稿 {draft_id} 商品信息已回读核验", flush=True)
    if len(expected["packaging"]) != 1:
        raise ValueError(f"草稿 {draft_id} 缺少共用外包装图")
    if brand_rows:
        name = next(name for name, _ in expected["properties"] if name in batch.BRAND_NAMES)
        plan.row["类目属性"] = batch.with_image_brand(plan.row["类目属性"], plan.group, name)
        plan.brand_resolved = True
        receipt.data["digest"] = plan.digest

    if not expected.get("detailImages") or not detail.get("goodsLayerDecorationVOList"):
        expected = await save_decoration(client, draft_id, payload or saved_payload(state), detail, folder, images, sku)
        expected["packageSha256"] = package_digest
        receipt.event(client.store, "saved", draftId=draft_id, expected=expected)
    else:
        check_draft_detail(detail, client.store, draft_id, expected)
    rows = await client.draft_list()
    if not any(str(x["productDraftId"]) == draft_id and x.get("productName") == expected["title"] for x in rows):
        raise ValueError(f"草稿列表暂未显示 {draft_id} 和对应标题")
    receipt.event(client.store, "verified", draftId=draft_id)
    print(f"草稿箱已核验 {client.store} {plan.row['商品标题']} {draft_id}，"
          f"外包装 1 张，详情页 {len(expected['detailImages'])} 张", flush=True)


def print_brand_notices(notices):
    if notices:
        print(f"\n同名商标提醒（共 {len(notices)} 项，优先中国注册，请核对）", flush=True)
        for notice in notices:
            print(f"  {notice}", flush=True)


async def run(inbox, plans, *, account=None, image_root=None, reports=None, preview=False, verified=None,
              brand_notices=None):
    image_root = inbox if image_root is None else image_root
    package_path, package_digest = read_package_image(image_root)
    print(f"草稿共用外包装图：{package_path}", flush=True)
    reports = batch.children_path(inbox.parent, "草稿回执") if reports is None else reports
    errors = 0
    notices = [] if brand_notices is None else brand_notices
    targets = dict.fromkeys(store for plan in plans for store in plan.stores)
    cookies = seller.load_pool(account, set(targets))
    async with AsyncExitStack() as stack:
        sessions = {}
        if not preview:
            reports.mkdir(parents=True, exist_ok=True)
            stack.enter_context(batch.batch_lock(reports))
            pw = await stack.enter_async_context(async_playwright())
        for store in targets:
            try:
                if preview:
                    check_store_cookie(store, cookies[store])
                    continue
                client = await seller.verified_client(pw, stack, store, cookies[store])
                sessions[store] = client.request
            except (OSError, ValueError, KeyError) as exc:
                print(f"跳过店铺 {store}：{exc}", flush=True)
                errors += 1
            except PlaywrightError:
                print(f"跳过店铺 {store}：无法建立请求会话，请核对网络与数据库授权", flush=True)
                errors += 1
        for plan in plans:
            try:
                folder = batch.children_path(image_root, plan.group)
                local_images, sku_name = batch.image_rows(folder)
                images = [item for item in local_images if item["用途"] != "外包装图"]
                properties = batch.attrs(plan.row["类目属性"])
                receipt = batch.Receipt(reports, plan.key)
                digest = batch.image_digest(folder, images, sku_name)
                if receipt.data["stores"]:
                    previous = receipt.data.get("images")
                    # 旧版摘要可能包含商品目录内的包装图，升级时仍要核对其余素材。
                    same_images = previous == digest or (
                        len(images) != len(local_images) and previous == batch.image_digest(folder, local_images, sku_name)
                    )
                    if not plan.matches_source(receipt.data) or not same_images:
                        raise ValueError("原始数据或图片已变更，请核对已有草稿")
            except (OSError, ValueError) as exc:
                print(f"第 {plan.number} 行 {plan.key}：{exc}", flush=True)
                errors += 1
                continue
            print(f"第 {plan.number} 行 {plan.key}，图库 {folder}，目标店铺 {', '.join(plan.stores)}", flush=True)
            if preview:
                detail_names = {item["文件名"] for item in images} | {sku_name}
                code = plan.row["敏感类型码"] if upload._i(plan.row["是否敏感(0/1)"]) else "普货"
                print(f"  物流敏感属性 {code}，外包装 软包装+硬物，形状 其他不规则形状", flush=True)
                if "maxKnifeLengthHp" in plan.sensitive_limit and "knifeTipAngle" not in plan.sensitive_limit:
                    print("  刀尖角度留空，保存前将查询类目是否免填", flush=True)
                print(f"  详情页装修待传 {len(detail_names)} 张商品图", flush=True)
                for prop in properties:
                    if prop["属性名"] in batch.BRAND_NAMES:
                        print(f"  待匹配品牌 {prop['属性值']}", flush=True)
                continue
            receipt.data.update(digest=plan.digest, images=digest)
            receipt.row, receipt.image_folder = plan.row, folder
            sku = dict(plan.row, SKU图文件名=sku_name)
            sku["价格(元)"] = plan.row["SKU价格(元)"]
            for store in plan.stores:
                if store not in sessions:
                    continue
                choices = []
                result = "草稿未核验"
                try:
                    client = DraftClient(sessions[store], store, receipt)
                    await save_one(client, plan, folder, images, sku, receipt,
                                   package_path=package_path, package_digest=package_digest,
                                   on_brand_conflict=choices.append)
                    draft_id = receipt.data["stores"][store]["draftId"]
                    result = f"草稿 {draft_id} 已核验"
                    if verified is not None:
                        verified.append((plan, store, draft_id))
                except Exception as exc:
                    print(f"草稿未核验 {store} {plan.key} {exc}", flush=True)
                    errors += 1
                finally:
                    for choice in choices:
                        notices.append(f"第 {plan.number} 行 {plan.key}，店铺 {store}，{choice}，{result}")
    print(f"{'本地预检' if preview else '草稿批次'}结束，商品 {len(plans)} 件，异常 {errors} 项", flush=True)
    if brand_notices is None:
        print_brand_notices(notices)
    return int(bool(errors))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", type=Path, help="本次待上架绝对目录，默认读取上架设置.json")
    parser.add_argument("--account", help="限定本机授权账号别名")
    args = parser.parse_args()
    inbox = args.inbox or batch.configured_folder()
    if not inbox.is_absolute() or not inbox.is_dir():
        parser.error("入口必须是现有绝对目录")
    path = batch.children_path(inbox, batch.BOOK_NAME)
    original = path.read_bytes()
    plans = read_plans(inbox, original=original)
    batch.ensure_same_book(path, original)
    try:
        status = asyncio.run(run(inbox, plans, account=args.account))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    batch.write_brand_lines(path, original, plans)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
