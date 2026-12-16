"""按店采集商品详情和图片链接，导出英文列名 Excel 后追加到数据库。"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from importlib.util import find_spec
from itertools import count
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.error import HTTPError
from urllib.error import URLError
from http.client import IncompleteRead, RemoteDisconnected
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from temu_sessions import load_pool, store_index
from collection_state import BatchRateLimit, RateLimitPaused, file_lock, save_json

ORIGIN = "https://agentseller.temu.com"
URL = ORIGIN + "/visage-agent-seller/product/skc/pageQuery"
PAGE_SIZE = 500

IMAGE_ORDER = ("主图1", "尺寸图", "对比图1", "对比图2", "主图2", "主图3", "产品详情图", "使用方法图")

# 平台仅返回 CDN 编号时，已人工核对过的素材仍可通过内容识别。
VERIFIED_NAMES = {
    "ba3f8149e0cabb241d0a703cd3fc59f9f19a683a7a81f1a6489dbddef0756d72": "主图1",
    "85be0afe1405b49a806c84f6586b554b6c05460314608acb5340b8a946f9b8fb": "主图2",
    "9006c7dd720817d9bbb1b8734835c5ee4be0f16abc67205494e15e6f9f842154": "主图3",
    "fef3e43872816361be1d9fcb951f58ad154f176f06b17ede455a706cab55a489": "产品详情图",
    "f488626c08f031a831e9bfb370e4722703d4da5c99ed8f6a465ed59a6a596229": "对比图1",
    "8aba25151465d9a2ec32abbf664804411a77da1047056fd0ef4a2bd95df4d2f8": "对比图2",
    "c5e7f16cfcac7739263927aac8d07621462a3bc71d40837725f9d1953d6fef8b": "尺寸图",
    "175d8b493fc5b1f4a06b6f48857e2822563ba3bf408bc7228104f5ce9b266a23": "使用方法图",
}


def image_name(filename):
    stem = Path(unquote(filename or "").replace("\\", "/").rsplit("/", 1)[-1]).stem
    parts = stem.split("_", 2)
    if len(parts) < 3:
        return ""
    name = parts[2].strip().rstrip(". ")
    if (not name or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or re.match(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", name, re.I)
            or len(name.encode("utf-16-le")) > 300):
        return ""
    return name


def store_image(directory, content, digest, ext, name):
    directory.mkdir(parents=True, exist_ok=True)
    # 同一商品重采时，同序号可能已换图。保留历史记录引用的文件。
    with NamedTemporaryFile(dir=directory, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        tmp.write_bytes(content)
        for stem in (name, f"{name}-{digest}"):
            dest = directory / (stem + ext)
            try:
                os.link(tmp, dest)
            except FileExistsError:
                if dest.read_bytes() != content:
                    continue
            return dest
        raise ValueError(f"图片文件名冲突：{dest}")
    finally:
        tmp.unlink(missing_ok=True)


class StopRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def extract(document, path):
    for key in path.split("."):
        if not isinstance(document, dict) or key not in document:
            raise ValueError(f"响应中缺少 {path}，请核对 Response 正文")
        document = document[key]
    return document


def request_content(opener, request, *, timeout=45, attempts=4, gzip_reader=None):
    # 仅在调用方提供兼容 gzip 和未压缩响应的读取器时协商压缩。
    if gzip_reader is not None:
        request.add_header("Accept-Encoding", "gzip")

    def send():
        with opener.open(request, timeout=timeout) as response:
            content = response.read() if gzip_reader is None else gzip_reader(response)
            return content, response.headers.get_filename()

    gate = getattr(opener, "batch_limit", None)
    for attempt in range(attempts):
        try:
            if gate is not None and request.full_url.startswith(ORIGIN + "/"):
                return gate.request(send)
            return send()
        except HTTPError as exc:
            if exc.code not in (500, 502, 503, 504) or attempt+1 == attempts:
                raise
            exc.close()
        except (TimeoutError, URLError, IncompleteRead, RemoteDisconnected, ConnectionError):
            if attempt+1 == attempts:
                raise
        time.sleep(2 ** attempt)


class LoginExpired(ValueError):
    pass


class IncompleteDetail(ValueError):
    pass


def read_seller_json(opener, request, **request_options):
    try:
        content, _ = request_content(opener, request, **request_options)
        data = json.loads(content)
    except HTTPError as exc:
        if exc.code != 401:
            raise
        exc.close()
        raise LoginExpired("卖家接口返回 HTTP 401") from exc
    if isinstance(data, dict) and data.get("success") is False:
        message = str(data.get("errorMsg") or data.get("errorMessage") or "").lower()
        if any(reason in message for reason in
               ("未登录", "登录已过期", "登录已失效", "请重新登录", "session expired", "not logged in")):
            raise LoginExpired("卖家接口要求重新登录")
    return data


def fetch(opener, headers, page_field, page):
    body = json.dumps({page_field: page, "pageSize": PAGE_SIZE}, separators=(",", ":"))
    request = Request(URL, data=body.encode(), headers=headers, method="POST")
    return read_seller_json(opener, request)


def fetch_detail(opener, headers, product_id):
    request = Request(ORIGIN + "/visage-agent-seller/product/query",
                      data=json.dumps({"productId": int(product_id), "productEditTaskUid": ""}).encode(),
                      headers=headers)
    data = read_seller_json(opener, request)
    detail = data.get("result") or {}
    if not data.get("success"):
        message = str(data.get("errorMsg") or data.get("errorMessage") or "").lower()
        if any(reason in message for reason in ("商品不存在", "商品已删除", "product not found")):
            raise IncompleteDetail(f"平台未找到商品 {product_id}")
        raise ValueError(f"无法读取商品 {product_id} 的详情")
    if str(detail.get("productId")) != str(product_id):
        raise IncompleteDetail(f"商品 {product_id} 的详情缺失或编号不匹配")
    return detail


def region_names(config):
    def names(key, identifier):
        return {str(item[identifier]): item.get("chineseName") or item.get("name")
                for item in config.get(key) or [] if item.get(identifier) is not None}
    return names("productOriginRegions", "shortName"), names("productOriginZhRegion2List", "code")


def fetch_regions(opener, headers):
    request = Request(ORIGIN + "/visage-agent-seller/config/common/region/query",
                      headers=headers, data=b'{"configItems":[1,3,4]}')
    config = read_seller_json(opener, request)
    if not config.get("success"):
        raise ValueError("无法读取平台产地字典")
    return region_names(config["result"])


def origin_labels(detail, countries, provinces):
    origin = (detail.get("productWhExtAttr") or {}).get("productOrigin") or {}
    code = origin.get("countryShortName")
    return {"country": countries.get(code) or origin.get("countryName"),
            "region": provinces.get(str(origin.get("region2Id"))) if code == "CN" else None}


def collect_images(opener, headers, product_id, folder, detail=None, previous=None, image_workers=1):
    if detail is None:
        detail = fetch_detail(opener, headers, product_id)
    directory = folder / "images" / headers["mallid"] / str(product_id)
    with TemporaryDirectory() as staging:
        return save_detail_images(opener, headers, detail, folder, directory, Path(staging), previous, image_workers)


def sort_images(images):
    """同一文件的多条用途引用共享一个排序号，未知名称排在最后。"""
    ranks = {name: i for i, name in enumerate(IMAGE_ORDER)}
    images.sort(key=lambda row: (ranks.get(row["imageName"], len(ranks)), row["saveOrder"]))
    orders = {}
    for row in images:
        row["imageOrder"] = orders.setdefault(row["file"], len(orders) + 1)


def image_sources(detail):
    refs = []

    def add(role, url, access_url=None, filename=None, **ids):
        if url:
            refs.append((role, url, access_url, filename, ids))

    add("主图", detail.get("materialImgUrl"))
    for position, url in enumerate(detail.get("carouselImageUrls") or [], 1):
        add("轮播图", url, carouselOrder=position)
    for image in detail.get("outerPackageImages") or []:
        add("外包装图", image["imageUrl"], image.get("signedImageUrl"), image.get("fileName"))
    for skc in detail.get("productSkcList") or []:
        for url in skc.get("previewImgUrls") or []:
            add("SKC预览图", url, skcId=skc["productSkcId"])
        add("颜色图", skc.get("colorImageUrl"), skcId=skc["productSkcId"])
        for sku in skc.get("productSkuList") or []:
            add("SKU图", sku.get("thumbUrl"), skcId=skc["productSkcId"], skuId=sku["productSkuId"])
    return refs


def image_links(detail):
    links = []
    order = {}
    for role, url, _, filename, ids in image_sources(detail):
        index = order.setdefault(url, len(order) + 1)
        name = image_name(filename) or image_name(urlsplit(url).path)
        links.append(dict(role=role, url=url, imageOrder=index, imageName=name or None, **ids))
    return links


def read_image(opener, headers, address):
    parsed = urlsplit(address)
    if parsed.scheme != "https" or not (parsed.hostname or "").endswith((".temu.com", ".kwcdn.com")):
        raise ValueError("图片域名不受支持")
    auth = headers if parsed.netloc == "agentseller.temu.com" else {}
    return request_content(opener, Request(address, headers=auth))


def image_extension(content):
    if content.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return ".webp"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    raise ValueError("图片响应格式不受支持")


def save_detail_images(opener, headers, detail, folder, directory, staging, previous=None, image_workers=1):
    product_id = detail["productId"]
    refs = image_sources(detail)
    downloads = {}
    for role, url, access_url, _, _ in refs:
        if url not in downloads:
            downloads[url] = (url, access_url, role, len(downloads))

    def download(job):
        url, access_url, role, index = job
        download_opener = opener if image_workers == 1 else build_opener(StopRedirect())
        address = access_url or url
        parsed = urlsplit(address)
        cached = (previous or {}).get(url)
        content = None
        header_name = None
        saved_name = ""
        if cached:
            path = (folder / cached["file"]).resolve()
            if path.parent == directory.resolve() and path.is_file():
                candidate = path.read_bytes()
                if hashlib.sha256(candidate).hexdigest() == cached["sha256"]:
                    content = candidate
                    saved_name = cached["imageName"]
        if content is None:
            content, header_name = read_image(download_opener, headers, address)
        ext = image_extension(content)
        digest = hashlib.sha256(content).hexdigest()
        staged = staging / str(index)
        staged.write_bytes(content)
        inferred_name = saved_name or image_name(header_name) or image_name(urlsplit(url).path) or image_name(parsed.path)
        return digest, ext, staged, inferred_name

    if image_workers == 1:
        fetched = dict(zip(downloads, map(download, downloads.values())))
    else:
        with ThreadPoolExecutor(max_workers=image_workers) as pool:
            fetched = dict(zip(downloads, pool.map(download, downloads.values())))

    # 按原始引用顺序编号，下载完成顺序不会改变图片排序或主图选择。
    by_digest = {}
    images = []
    seen_urls = set()
    for role, url, _, filename, ids in refs:
        digest, ext, staged, inferred_name = fetched[url]
        if digest not in by_digest:
            by_digest[digest] = dict(saveOrder=len(by_digest) + 1, ext=ext, staged=staged, imageName="")
        info = by_digest[digest]
        if not info["imageName"]:
            info["imageName"] = image_name(filename) or (inferred_name if url not in seen_urls else "")
        seen_urls.add(url)
        images.append(dict(role=role, url=url, sha256=digest, **ids))
    for digest, info in by_digest.items():
        name = info["imageName"] or VERIFIED_NAMES.get(digest) or f"图片{info['saveOrder']:02d}"
        dest = store_image(directory, info.pop("staged").read_bytes(), digest, info.pop("ext"), name)
        info.update(imageName=name, file=dest.relative_to(folder).as_posix())
    for row in images:
        row.update(by_digest[row["sha256"]])
    sort_images(images)
    return images


def write_excel(source, target, mall_id):
    selector = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/selected-framework"
    node = "node"
    if selector.is_file():
        bundled = Path(selector.read_text(encoding="utf-8-sig").strip()) / "dependencies/node/bin/node.exe"
        if bundled.is_file():
            node = str(bundled)
    builder = Path(__file__).with_name("export_excel.mjs")
    with TemporaryDirectory(dir=target.parent) as work:
        staged = Path(work) / target.name
        subprocess.run([node, str(builder), str(source), str(staged), str(mall_id)], check=True)
        staged.replace(target)


def batch_listing(args, opener, headers, state):
    """完整且校验通过的列表决定本轮导出顺序。半页或半个列表均不作为清单。"""
    path = state / "listing.json"
    query = [headers["mallid"], args.page_field, args.items_path, args.total_path, PAGE_SIZE]
    if path.is_file():
        listing = json.loads(path.read_bytes())
        if listing["query"] != query or len(listing["rows"]) != listing["total"]:
            raise ValueError("批次清单与本次参数或记录数不符，请核对批次目录")
        return listing["rows"]
    records = []
    styles = set()
    expected = None
    for page in count(1):
        save_json(state / "progress.json", {"stage": "核对商品列表", "mallId": headers["mallid"],
                                            "page": page, "listed": len(records), "total": expected})
        data = fetch(opener, headers, args.page_field, page)
        if not isinstance(data, dict) or data.get("success") is False:
            raise ValueError("商品列表接口返回失败")
        rows = extract(data, args.items_path)
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("商品字段应为对象列表，请核对 --items-path")
        if args.total_path:
            total = int(extract(data, args.total_path))
            if expected is not None and total != expected:
                raise ValueError("采集期间商品总数变化，请重新运行")
            expected = total
        for row in rows:
            if str(row.get("mallId", headers["mallid"])) != headers["mallid"]:
                raise ValueError("商品列表的店铺 ID 不匹配")
            style = str(int(row["productId"])), str(row.get("productSkcId"))
            if style in styles:
                raise ValueError("列表重复返回同一商品款式，请重新读取清单")
            styles.add(style)
        records.extend(rows)
        print(f"第 {page} 页 {len(rows)} 条，累计 {len(records)} 条", flush=True)
        if expected is not None and (len(records) > expected or not rows and len(records) != expected):
            raise ValueError("列表记录数与接口总数不符")
        if not rows or len(records) == expected:
            break
    from collect_status import capture

    def status_request(endpoint, body):
        url = ORIGIN + "/visage-agent-seller/product/skc/" + endpoint
        response = read_seller_json(opener, Request(url, data=json.dumps(body).encode(), headers=headers))
        if not response.get("success") or not isinstance(response.get("result"), dict):
            raise ValueError("无法获取平台状态分组")
        return response["result"]

    try:
        capture(records, headers["mallid"], status_request, PAGE_SIZE)
    except (LoginExpired, RateLimitPaused):
        raise
    except (URLError, TimeoutError, ConnectionError, IncompleteRead, ValueError, KeyError, TypeError) as exc:
        print(f"店铺 {headers['mallid']} 状态分组未完全核实（{type(exc).__name__}），保留已读取的状态码。", flush=True)
    save_json(path, {"query": query, "total": len(records), "rows": records})
    return records


def default_batch(resume_for=()):
    root = Path(__file__).resolve().parent / "采集结果"
    if resume_for:
        for folder in [*sorted(root.glob("批次_*"), reverse=True), root]:
            if any((folder / "checkpoints" / mall).is_dir() for mall in resume_for):
                return folder
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    return root / f"批次_{stamp}"


def excel_python():
    if find_spec("openpyxl") is not None:
        return sys.executable
    selector = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/selected-framework"
    if selector.is_file():
        python = Path(selector.read_text(encoding="utf-8-sig").strip()) / "dependencies/python/python.exe"
        if python.is_file() and python.resolve() != Path(sys.executable).resolve():
            return str(python)
    raise RuntimeError("需要安装 openpyxl 或使用配套的 Python 运行环境")


def seller_headers(cookie):
    mall = re.search(r"(?:^|;\s*)mallid=([0-9]+)(?:;|$)", cookie)
    if not mall:
        raise ValueError("Cookie 缺少数字 mallid")
    headers = {"Cookie": cookie, "mallid": mall[1], "Origin": ORIGIN,
               "Referer": ORIGIN + "/goods/list", "Content-Type": "application/json",
               "Accept": "application/json"}
    anti = os.environ.get("TEMU_ANTI_CONTENT")
    if anti:
        headers["anti-content"] = anti
    return headers


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--saved-login", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--account", help="限定本机授权账号别名")
    parser.add_argument("--store-id", help="目标店铺 ID，多店时必填")
    parser.add_argument("--page-field", default="page")
    parser.add_argument("--items-path", default="result.pageItems")
    parser.add_argument("--total-path", default="result.total")
    parser.add_argument("--output-dir", type=Path, default=None)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--download-images-now", action="store_true", help="采集时立即下载图片")
    mode.add_argument("--skip-images", dest="download_images_now", action="store_false", help="仅保存图片链接（默认）")
    parser.set_defaults(download_images_now=False)
    parser.add_argument("--excel-only", action="store_true", help="只导出 Excel，跳过自动入库")
    parser.add_argument("--resume", action="store_true", help="未指定目录时选择最近匹配批次；同一目录自动续采")
    parser.add_argument("--image-workers", type=int, choices=range(1, 5), default=1,
                        help="单商品图片同时下载数（默认 1，最多 4）")
    args = parser.parse_args()
    if args.page_field == "pageSize":
        parser.error("页码字段不能与 pageSize 相同")
    mall = args.store_id
    account = args.account
    if mall is None:
        stores = store_index(account)
        if len(stores) != 1:
            parser.error("存在多家店铺，请用 --store-id 指定本次采集的店铺 ID")
        mall, account = next(iter(stores.items()))
    headers = seller_headers(load_pool(account, {mall})[mall])
    args.output_dir = args.output_dir or default_batch([mall] if args.resume else ())
    importer_python = None if args.excel_only else excel_python()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    print(f"批次目录：{args.output_dir.resolve()}", flush=True)
    target = args.output_dir / f"{mall}.xlsx"
    marker = args.output_dir / "登录失效" / f"{mall}.expired"
    with file_lock(args.output_dir / "checkpoints" / mall / "store.lock", wait=False):
        if not os.environ.get("TEMU_BATCH_WORKER"):
            BatchRateLimit(args.output_dir).start()
        try:
            collect_store(args, target, headers)
        except LoginExpired as exc:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
            raise LoginExpired(f"店铺 {mall} 登录失效，已标记：{marker}") from exc
        marker.unlink(missing_ok=True)
        if importer_python:
            subprocess.run([importer_python, str(Path(__file__).with_name("import_products.py")), str(target)], check=True)


def collect_store(args, target, headers):
    opener = build_opener(StopRedirect())
    opener.batch_limit = BatchRateLimit(args.output_dir)
    mall = headers["mallid"]
    checkpoint = args.output_dir / "checkpoints" / mall
    state = checkpoint / "state"
    rows = batch_listing(args, opener, headers, state)
    jobs = [(row, checkpoint / (checkpoint_key(row) + ".json")) for row in rows]
    failures_file = state / "pending.json"
    failures = json.loads(failures_file.read_bytes()) if failures_file.exists() else {}
    cache = {}
    prior_images = {}
    if args.download_images_now:
        for saved_path in checkpoint.glob("*.json"):
            saved = read_checkpoint(saved_path)
            if saved and saved.get("productId") and isinstance(saved.get("collectedImages"), list):
                images = prior_images.setdefault(int(saved["productId"]), {})
                images.update((img["url"], img) for img in saved["collectedImages"]
                              if isinstance(img, dict) and img.get("url") and img.get("file") and img.get("sha256"))

    def collect_missing(row, path):
        product = int(row["productId"])
        if product not in cache:
            detail = fetch_detail(opener, headers, product)
            extra = {"productDetail": detail, "originLabels": origin_labels(detail, *regions)}
            if args.download_images_now:
                extra["collectedImages"] = collect_images(opener, headers, product, args.output_dir,
                                                         detail, prior_images.get(product), args.image_workers)
            else:
                extra["collectedImages"] = image_links(detail)
            for image in detail.get("outerPackageImages") or []:
                image.pop("signedImageUrl", None)
            cache[product] = extra
        save_json(path, {**row, **cache[product]})

    missing = []
    for row, path in jobs:
        saved = read_checkpoint(path)
        if saved is None or not valid_checkpoint(row, saved, target, not args.download_images_now):
            missing.append((row, path))
        elif "collectedImages" not in saved:
            saved["collectedImages"] = image_links(saved["productDetail"])
            save_json(path, saved)
    missing_keys = {path.stem for _, path in missing}
    failures = {key: item for key, item in failures.items() if key in missing_keys}
    save_json(failures_file, failures)
    completed = len(jobs) - len(missing)
    progress = state / "progress.json"

    def record_progress(stage, product=None):
        save_json(progress, {"stage": stage, "mallId": mall, "total": len(jobs), "saved": completed,
                             "remaining": len(jobs) - completed, "productId": product,
                             "updatedAt": datetime.now().astimezone().isoformat(timespec="seconds")})

    print(f"店铺 {mall} 清单 {len(jobs)} 条，已保存 {completed} 条，待采 {len(missing)} 条", flush=True)
    if missing:
        record_progress("读取产地字典")
        regions = fetch_regions(opener, headers)
    for attempt in range(2):
        retry = []
        for row, path in missing:
            product = str(row["productId"])
            record_progress("补抓详情" if attempt else "采集详情", product)
            opener.batch_limit.activity = f"店铺 {mall} 已保存 {completed}/{len(jobs)}，商品 {product}"
            try:
                collect_missing(row, path)
            except RateLimitPaused:
                record_progress("限流暂停", product)
                raise
            except (URLError, TimeoutError, ConnectionError, IncompleteRead, IncompleteDetail) as exc:
                if isinstance(exc, HTTPError) and exc.code not in (404, 500, 502, 503, 504):
                    raise
                reason = f"HTTP {exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__
                if isinstance(exc, HTTPError):
                    exc.close()
                failures[path.stem] = {"productId": str(row["productId"]), "skcId": str(row.get("productSkcId", "")),
                                       "reason": reason}
                save_json(failures_file, failures)
                retry.append((row, path))
                continue
            if path.stem in failures:
                del failures[path.stem]
                save_json(failures_file, failures)
            completed += 1
            if completed % 50 == 0:
                print(f"店铺 {mall} 已保存 {completed}/{len(jobs)} 条", flush=True)
        missing = retry
        if not missing:
            break
        if attempt == 0:
            print(f"店铺 {mall} 开始补抓 {len(missing)} 条失败记录", flush=True)
    if missing:
        record_progress("等待补抓")
        raise ValueError(f"店铺 {mall} 尚缺 {len(missing)} 条，重跑原批次补抓；明细：{failures_file}")

    record_progress("等待导出")
    with TemporaryDirectory(dir=target.parent) as work:
        source = Path(work) / "records.jsonl"
        with source.open("wb") as output:
            for _, path in jobs:
                raw = path.read_bytes().strip()
                if b"\n" in raw or b"\r" in raw:
                    raw = json.dumps(json.loads(raw), ensure_ascii=False).encode("utf-8")
                output.write(raw + b"\n")
        write_excel(source, target, mall)
    record_progress("已导出 Excel")
    print(f"已保存 {completed} 条商品记录到 {target}")


def read_checkpoint(path):
    try:
        saved = json.loads(path.read_bytes())
    except (FileNotFoundError, UnicodeError, json.JSONDecodeError):
        return None
    return saved if isinstance(saved, dict) else None


def checkpoint_key(row):
    encoded = json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def valid_checkpoint(row, saved, target, skip_images=False):
    extras = {"collectedImages", "productDetail", "originLabels"}
    if {k: v for k, v in saved.items() if k not in extras} != row:
        return False
    detail = saved.get("productDetail")
    if not isinstance(detail, dict) or str(detail.get("productId")) != str(row["productId"]):
        return False
    images = saved.get("collectedImages", [])
    if not isinstance(images, list) or not all(isinstance(img, dict) and img.get("url") for img in images):
        return False
    if skip_images:
        return True
    if not isinstance(saved.get("collectedImages"), list):
        return False
    root = (target.parent / "images" / target.stem / str(int(row["productId"]))).resolve()
    hashes = {}
    for image in saved["collectedImages"]:
        if not image.get("file") or not image.get("sha256"):
            return False
        path = (target.parent / image["file"]).resolve()
        if path.parent != root or not path.is_file():
            return False
        if path not in hashes:
            hashes[path] = hashlib.sha256(path.read_bytes()).hexdigest()
        if hashes[path] != image["sha256"]:
            return False
    return True


if __name__ == "__main__":
    try:
        main()
    except RateLimitPaused as exc:
        print(exc, file=sys.stderr)
        sys.exit(75)
    except KeyboardInterrupt:
        print("采集已中断。在原批次目录重跑即可续采。", file=sys.stderr)
        sys.exit(130)
    except (OSError, ValueError, TypeError) as exc:
        sys.exit(f"采集失败：{exc}")
