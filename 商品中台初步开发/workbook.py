"""读取本地入参表、核验图片，在扫描和预上架时接入中台的场景匹配库。"""
import base64
import hashlib
import io
from concurrent.futures import ThreadPoolExecutor
import ipaddress
import os
import re
import socket
import json
import sys
from pathlib import Path
from zipfile import ZipFile
import warnings
from openpyxl import load_workbook
from PIL import Image, ImageOps
import scene_db

sys.path.insert(0, str(Path(sys.argv[1]) / "商品上架草稿箱代码"))
import batch_upload as rules

root = Path(sys.argv[2])
required = ("商品标识", "商品图片标识", "商品标题")


def inspect_book():
    path = root / "input.xlsx"
    with ZipFile(path) as z:
        if sum(i.file_size for i in z.infolist()) > 100 * 1024**2:
            raise ValueError("表格解压后超过 100 MB，请分批导入")
    book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        if len(book.worksheets) != 1:
            raise ValueError("请使用单工作表的上架入参表，可下载页面上的模板")
        sheet = book.worksheets[0]
        if (sheet.max_column or 0) > 256 or (sheet.max_row or 0) > 20000:
            raise ValueError("工作表范围过大，请移除多余空行、空列后重试")
        headers, rows, keys, groups, errors = {}, [], {}, {}, []
        for number, cells in enumerate(sheet.iter_rows(), 1):
            values = [rules.text(c.value) for c in cells]
            if not headers:
                if number > 30:
                    break
                if "商品标识" not in values:
                    continue
                missing = set(required) - set(values)
                if missing:
                    raise ValueError("缺少表头 " + "、".join(sorted(missing)))
                headers = {v: i for i, v in enumerate(values) if v}
                if len(headers) != sum(bool(v) for v in values):
                    raise ValueError(f"第 {number} 行有重复列名，请检查表头")
                continue
            if not any(values):
                continue
            row = {name: values[i] if i < len(values) else "" for name, i in headers.items()}
            if not any(row.values()):
                continue
            try:
                if any(c.data_type == "e" for c in cells):
                    raise ValueError("有 Excel 错误值，请修正后再导入")
                for field in required:
                    if not row[field]:
                        raise ValueError(f"请填写{field}")
                for field, seen in zip(required, [keys, groups]):
                    key = rules.safe_name(row[field], field).casefold()
                    if key in seen:
                        raise ValueError(f"{field}「{row[field]}」与第 {seen[key]} 行重复")
                    seen[key] = number
                row["类目属性"] = rules.with_image_brand(row.get("类目属性"), row["商品图片标识"])
                rows.append(dict(number=number, fields=row))
            except ValueError as err:
                errors.append(f"第 {number} 行 · {err}")
            if len(rows) > 1000:
                raise ValueError("每批最多 1000 件商品，请拆分表格")
        if not headers:
            raise ValueError("前 30 行找不到「商品标识」表头，请使用上架入参表")
        if errors:
            raise ValueError("\n".join(errors[:20]) + (f"\n共 {len(errors)} 处错误" if len(errors)>20 else ""))
        if not rows:
            raise ValueError("表格中没有商品，请在表头下填写商品数据")
        return rows
    finally:
        book.close()


def library_path(value, networks):
    value = value.replace("/", "\\")
    local = re.fullmatch(r"[A-Za-z]:\\.*", value)
    unc = re.fullmatch(r"\\\\([a-zA-Z0-9._-]+)\\([^\\]+)(?:\\.*)?", value)
    if not (local or unc) or any(c in value for c in "\x00\n\r"):
        raise ValueError("请使用中台主机上的绝对路径或局域网共享路径")
    parts = value[3:].split("\\") if local else value[2:].split("\\")
    for part in parts:
        if part and rules.safe_name(part, "目录名") != part:
            raise ValueError("目录名首尾不能有空格")
    if unc:
        private = [ipaddress.ip_network(s) for s in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","fc00::/7","fe80::/10")]
        private.extend(ipaddress.ip_network(n, strict=False) for n in networks if not n.endswith("/0"))
        try:
            addresses = socket.getaddrinfo(unc[1], None, type=socket.SOCK_STREAM)
        except OSError:
            raise ValueError("找不到共享主机，请检查主机名和网络连接") from None
        if not addresses or any(not any(ipaddress.ip_address(a[4][0]) in net for net in private) for a in addresses):
            raise ValueError("共享主机必须在局域网内")
    path = Path(value)
    if not path.is_absolute() or path == Path(path.anchor) and local:
        raise ValueError("请选择具体的商品图片目录")
    try:
        rules.check_link(path)
        with os.scandir(path) as it:
            next(it, None)
    except OSError:
        raise ValueError("中台主机无法读取图片目录，请检查路径、网络和访问权限") from None
    return path


def scan(base, group):
    rules.safe_name(group, "商品图片标识")
    if group.casefold() in ("上架记录", "已上架商品"):
        raise ValueError("不能使用归档文件夹作为图片组")
    folder = rules.children_path(base, group)
    if not folder.is_dir():
        raise ValueError("找不到同名图片文件夹")
    images, sku = rules.image_rows(folder)
    names = dict.fromkeys([image["文件名"] for image in images if image["用途"] != "外包装图"]+[sku])
    if len(names)>200:
        raise ValueError("每组最多 200 张图片")
    digest = hashlib.sha256()
    size = 0
    for name in names:
        source = folder / name
        if not source.resolve(strict=True).is_relative_to(folder.resolve(strict=True)):
            raise ValueError("图片超出所属文件夹")
        st = source.stat()
        if not 0 < st.st_size <= 32*1024**2:
            raise ValueError(f"图片为空或超过 32 MB：{name}")
        size += st.st_size
        digest.update(repr((name, st.st_size, st.st_mtime_ns)).encode())
    if size >= 160*1024**2:
        raise ValueError("每组图片合计需小于 160 MB")
    return folder, names, sku, digest.hexdigest()


def group_info(group):
    code, sep, rest = group.partition("_")
    brand = rules.image_brand(group)
    name = rest.rpartition("_")[0] if brand else rest
    # A sequence is optional. After a valid brand, only a final numeric part
    # of the remaining name is a sequence, not a number inside the title.
    match = re.fullmatch(r"(.+)_([0-9]+)(?:_([^_]*))?", name)
    sequence = ""
    warning = ""
    if not (sep and code.strip() and (name.strip() or brand)):
        warning = "请核对图片组名称"
    elif match and (not brand or match[3] is None):
        name, sequence, suffix = match.groups()
        if suffix is not None:
            warning = "品牌后缀未识别"
    return dict(group=group, originalCode=code.strip() if sep else "",
                title=name.strip() or group, sequence=sequence, brand=brand, warning=warning)


def attach_scenes(base, rows, groups=None):
    # 临时中台仅使用离线测试资料，不连接正式库。
    if os.environ.get("TEST_DB"):
        from scene_category import match_scene
        for row in rows:
            if not row.get("error"):
                row.update(match_scene(row["group"]))
        return
    try:
        import archive_db
        if groups is None:
            scene_db.scan_matches(archive_db, base, rows)
        else:
            matches = scene_db.saved_matches(archive_db, base, groups)
            for row, match in zip(rows, matches, strict=True):
                row.update(match)
    except (ImportError, OSError, json.JSONDecodeError):
        raise ValueError("无法读写主营品类数据，请检查中台的 MySQL 连接与场景表后重试") from None


def discover(base, known):
    warnings.simplefilter("error", Image.DecompressionBombWarning)
    with os.scandir(base) as entries:
        folders = sorted((Path(e.path) for e in entries if e.is_dir(follow_symlinks=False)
                          and e.name not in ("上架记录", "已上架商品")), key=rules.sort_image)

    def inspect(item):
        index, folder = item
        row = group_info(folder.name)
        try:
            path, names, _, signature = scan(base, folder.name)
        except ValueError as exc:
            return dict(**row, error=str(exc))
        except OSError:
            return dict(**row, error="无法读取图片组，请检查共享盘权限")
        row.update(count=len(names), signature=signature)
        if known is not None and known.get(folder.name) != signature:
            try:
                images = [jpeg_preview(path / name, 148) for name in list(names)[:3]]
            except (ValueError, OSError, Image.DecompressionBombWarning, Image.DecompressionBombError):
                row["previewError"] = "无法生成缩略图，请检查图片后重新读取"
            else:
                # 缩略图分组暂存，避免把整个图库的图片放进进程间的 JSON 消息。
                (root / f"{index}.json").write_text(json.dumps(images), encoding="ascii")
                row["thumbIndex"] = index
        return row

    with ThreadPoolExecutor(max_workers=4) as workers:
        return list(workers.map(inspect, enumerate(folders)))


def jpeg_preview(path, size):
    with Image.open(path, formats=["JPEG", "PNG", "WEBP"]) as im:
        im.thumbnail((size, size))
        with io.BytesIO() as out:
            ImageOps.exif_transpose(im).convert("RGB").save(out, format="JPEG", quality=86)
            return base64.b64encode(out.getvalue()).decode("ascii")


def previews(base, groups):
    warnings.simplefilter("error", Image.DecompressionBombWarning)

    def render(group):
        try:
            folder, names, _, signature = scan(base, group["group"])
            if signature != group["signature"]:
                return dict(error="图片已变动，请重新读取文件夹图片组")
            name = list(names)[group["index"]]
            return dict(name=name, image=jpeg_preview(folder / name, 1440))
        except (ValueError, OSError, IndexError, Image.DecompressionBombWarning, Image.DecompressionBombError):
            return dict(error="无法预览，请检查图片或重新读取文件夹图片组")

    with ThreadPoolExecutor(max_workers=4) as workers:
        return list(workers.map(render, groups))


def preview(base, rows):
    groups = []
    for row in rows:
        group = row["fields"]["商品图片标识"]
        try:
            _, names, _, signature = scan(base, group)
            groups.append(dict(group=group, count=len(names), signature=signature))
        except (ValueError, OSError) as exc:
            msg = str(exc) if isinstance(exc,ValueError) else "无法读取图片组，请检查共享盘权限"
            groups.append(dict(group=group, count=0, error=msg))
    return dict(rows=rows, groups=groups)


def validate_images(base, groups, *, identify=False):
    result = []
    warnings.simplefilter("error", Image.DecompressionBombWarning)
    for index, group in enumerate(groups):
        try:
            folder, names, sku, signature = scan(base, group["group"])
            if signature != group["signature"]:
                raise ValueError("图片已变动，请重新读取文件夹图片组" if identify else "图片已变动，请重新匹配后再导入")
            output = []
            for i, name in enumerate(names):
                snapshot = root / f"{index}-{i}.bin"
                source = folder / name
                rules.check_link(source)
                with source.open("rb") as fp:
                    data = fp.read(32*1024**2+1)
                if len(data)>32*1024**2:
                    raise ValueError(f"图片过大：{name}")
                snapshot.write_bytes(data)
                try:
                    with Image.open(snapshot, formats=["JPEG","PNG","WEBP"]) as im:
                        mime = Image.MIME[im.format]
                        im.verify()
                    with Image.open(snapshot) as im:
                        if not output:
                            im.thumbnail((160,160))
                            ImageOps.exif_transpose(im).convert("RGB").save(root / f"{index}.jpg",quality=85)
                        else:
                            im.load()
                except Exception:
                    raise ValueError(f"「{name}」无法读取，请更换为有效的 JPG、PNG 或 WebP 图片") from None
                output.append(dict(path=Path(name).as_posix(),snapshot=snapshot.name,mime=mime,sku=name==sku))
            result.append(dict(**group_info(group["group"]), images=output) if identify else output)
        except ValueError as exc:
            return dict(error=str(exc),index=index)
        except OSError:
            return dict(error="图片读取失败，请检查网络、权限和磁盘空间",index=index)
    return result


try:
    opts = json.load(sys.stdin)
    action = sys.argv[3]
    if action == "preview":
        rows = inspect_book()
    base = library_path(opts["folder"], opts["networks"])
    if action == "probe":
        result = dict(path=str(base), package=(base/"外包装图片.jpg").is_file())
    elif action == "discover":
        result = discover(base, opts.get("known"))
        attach_scenes(base, result)
    elif action == "previews":
        result = previews(base, opts["groups"])
    elif action == "snapshot":
        result = validate_images(base, opts["groups"], identify=True)
        if isinstance(result, list):
            attach_scenes(base, result, opts["groups"])
    elif action == "preview":
        result = preview(base, rows)
    else:
        result = validate_images(base, opts["groups"])
    print(json.dumps(result,ensure_ascii=False))
except ValueError as err:
    print(json.dumps(dict(error=str(err)),ensure_ascii=False))
except Exception:
    print(json.dumps(dict(error="无法读取文件，请检查文件是否损坏、加密或格式不符"),ensure_ascii=False))
