"""从采集工作簿批量下载图片，可在另一时段手动运行。"""
import argparse
import hashlib
import re
import sqlite3
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from itertools import groupby
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import build_opener

from collect import (LoginExpired, StopRedirect, VERIFIED_NAMES, excel_python, fetch_detail,
                     image_extension, image_links, image_name, read_image, seller_headers, store_image)
from import_products import numeric_id, workbook_rows
from temu_sessions import load_pool


def verified(file, digest, checked):
    if not file or not digest or not file.is_file():
        return False
    if file not in checked:
        checked[file] = hashlib.sha256(file.read_bytes()).hexdigest()
    return checked[file] == digest


def download_one(link, address, headers, index):
    content, filename = read_image(build_opener(StopRedirect()), headers, address)
    ext = image_extension(content)
    digest = hashlib.sha256(content).hexdigest()
    # 文件名可能来自工作簿；复用采集器的文件名清洗规则。
    given = link.get("imageName")
    name = (image_name(f"a_b_{given}.img") if given else "") or image_name(filename)
    name = name or image_name(urlsplit(link["url"]).path) or VERIFIED_NAMES.get(digest) or f"图片{index:02d}"
    return content, digest, ext, name


def workbook_images(book, mall):
    from openpyxl import load_workbook

    with closing(load_workbook(book, read_only=True)) as workbook:
        products = {}
        listing = workbook["Products"].iter_rows(values_only=True, max_col=3)
        if next(listing, ()) != ("RecordNumber", "MallId", "ProductId"):
            raise ValueError("Products 表头不匹配")
        for number, store, product in listing:
            if str(store) != mall or number in products:
                raise ValueError("Products 店铺或记录号不匹配")
            products[number] = numeric_id(product)
        rows = iter(workbook["Images"].values)
        labels = next(rows, ())
        required = {"RecordNumber", "ProductId", "Role", "SourceUrl", "FilePath", "SHA256", "ImageName"}
        if not required.issubset(labels):
            raise ValueError("Images 表头不匹配")
        records = (dict(zip(labels, row)) for row in rows)
        found = False
        for product, group in groupby(records, lambda row: numeric_id(row["ProductId"])):
            found = True
            links = []
            for row in group:
                if products.get(row["RecordNumber"]) != product or not row["SourceUrl"]:
                    raise ValueError(f"Images 中商品 {product} 关联或地址无效")
                links.append(dict(url=row["SourceUrl"], role=row["Role"], file=row["FilePath"],
                                  sha256=row["SHA256"], imageName=row["ImageName"]))
            yield str(product), links
        if found or not products:
            return
    # 旧版 --skip-images 会留下空 Images；可从当时保存的原始详情恢复链接。
    for record in workbook_rows(book, int(mall)):
        if str(record.get("mallId", mall)) != mall:
            raise ValueError("原始记录店铺不匹配")
        yield str(numeric_id(record["productId"])), image_links(record["productDetail"])


def process_book(book, library, db, pool, headers):
    mall = str(numeric_id(book.stem))
    totals = Counter()
    opener = build_opener(StopRedirect())
    for product, links in workbook_images(book, mall):
        unique = {}
        for link in links:
            unique.setdefault(link["url"], link)
        known = {url: (Path(path), digest) for url, path, digest in db.execute(
            "SELECT url, path, digest FROM assets WHERE mall=? AND product=?", (mall, product))}
        pending = []
        remembered = []
        checked = {}
        by_digest = {}
        for index, (url, link) in enumerate(unique.items(), 1):
            if url in known and verified(*known[url], checked):
                path, digest = known[url]
                by_digest[digest] = path
                totals["复用"] += 1
                continue
            # 旧版 Excel 的文件仍在原批次时直接登记，无需再次下载。
            if link.get("file"):
                path = (book.parent / link["file"]).resolve()
                root = (book.parent / "images" / mall / product).resolve()
                if path.parent == root and verified(path, link.get("sha256"), checked):
                    by_digest[link["sha256"]] = path
                    remembered.append((mall, product, url, str(path), link["sha256"]))
                    totals["复用"] += 1
                    continue
            pending.append((index, url, link))
        signed = {}
        private = {url for _, url, link in pending if link["role"] == "外包装图"
                   and urlsplit(url).hostname == "pfs.file.temu.com"}
        if private and headers:
            try:
                current = fetch_detail(opener, headers, product)
                signed = {img["imageUrl"]: img["signedImageUrl"] for img in current.get("outerPackageImages") or []
                          if img.get("signedImageUrl")}
            except LoginExpired:
                headers = {}
                marker = book.parent / "登录失效" / f"{mall}.expired"
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch()
                print(f"店铺 {mall} 登录失效，本轮继续处理公开图片", flush=True)
            except (OSError, ValueError) as exc:
                if totals["授权刷新失败"] == 0:
                    print(f"店铺 {mall} 商品 {product} 刷新图片授权失败（{type(exc).__name__}）", flush=True)
                totals["授权刷新失败"] += 1
        futures = []
        for index, url, link in pending:
            if url in private and url not in signed:
                totals["待授权"] += 1
                continue
            future = pool.submit(download_one, link, signed.get(url, url), headers, index)
            futures.append((url, future))
        for url, future in futures:
            try:
                content, digest, ext, name = future.result()
                if digest not in by_digest:
                    by_digest[digest] = store_image(library / "images" / mall / product, content, digest, ext, name)
            except (OSError, ValueError) as exc:
                if totals["失败"] < 5:
                    reason = f"HTTP {exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__
                    print(f"店铺 {mall} 商品 {product} 图片下载失败（{reason}）", flush=True)
                totals["失败"] += 1
                continue
            remembered.append((mall, product, url, str(by_digest[digest]), digest))
            totals["下载"] += 1
        if remembered:
            with db:
                db.executemany("""INSERT INTO assets (mall,product,url,path,digest) VALUES (?,?,?,?,?)
                    ON CONFLICT(mall,product,url) DO UPDATE SET path=excluded.path,digest=excluded.digest""",
                               remembered)
    print(f"店铺 {mall}：下载 {totals['下载']}，复用 {totals['复用']}，"
          f"待授权 {totals['待授权']}，失败 {totals['失败']}", flush=True)
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path, help="一个批次目录或一份 <店铺ID>.xlsx")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--public-only", action="store_true", help="仅下载公开图片，不使用店铺授权")
    source.add_argument("--saved-login", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--account", help="限定本机授权账号别名")
    parser.add_argument("--library", type=Path, default=Path(__file__).parent / "采集结果" / "图片库")
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=4)
    args = parser.parse_args()
    if args.account and args.public_only:
        parser.error("--public-only 不读取店铺账号")
    python = excel_python()
    if Path(python).resolve() != Path(sys.executable).resolve():
        return subprocess.call([python, str(Path(__file__).resolve()), *sys.argv[1:]])
    books = sorted(args.batch.glob("*.xlsx")) if args.batch.is_dir() else [args.batch]
    books = [p for p in books if p.is_file() and p.suffix.lower() == ".xlsx" and re.fullmatch(r"[0-9]+", p.stem)]
    if not books:
        parser.error("没有找到已导出的 <店铺ID>.xlsx 工作簿")
    headers = {}
    if not args.public_only:
        try:
            selected = load_pool(args.account, {book.stem for book in books})
            headers = {store: seller_headers(value) for store, value in selected.items()}
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    library = args.library.resolve()
    library.mkdir(parents=True, exist_ok=True)
    failed = False
    with closing(sqlite3.connect(library / "downloads.sqlite3", timeout=30)) as db, ThreadPoolExecutor(args.workers) as pool:
        db.execute("""CREATE TABLE IF NOT EXISTS assets (
            mall TEXT NOT NULL, product TEXT NOT NULL, url TEXT NOT NULL, path TEXT NOT NULL,
            digest TEXT NOT NULL, PRIMARY KEY (mall,product,url)) WITHOUT ROWID""")
        for book in books:
            try:
                counts = process_book(book, library, db, pool, headers.get(book.stem, {}))
                failed |= bool(counts["待授权"] or counts["失败"])
            except (OSError, ValueError, KeyError) as exc:
                print(f"工作簿 {book.name} 处理失败（{type(exc).__name__}）", file=sys.stderr)
                failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
