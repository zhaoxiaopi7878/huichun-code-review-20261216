"""中台草稿原图归档。文件按内容共享，清单随各店草稿单独保存。"""
from contextlib import ExitStack
import hashlib
from io import BytesIO
import os
from pathlib import Path, PureWindowsPath
import re
import stat
from tempfile import NamedTemporaryFile
from time import sleep

from PIL import Image


ROOT = Path(__file__).resolve().parent / "draft-media"
MAX_BYTES = 32 * 1024**2
MAX_IMAGES = 200
GROUP_LIMIT = 160 * 1024**2
MIMES = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}


def _name(value):
    # SQLite 用 /，历史摘要使用上传机的本地路径分隔符。
    parts = re.split(r"[/\\]", os.fspath(value))
    for part in parts:
        if (not part or part.endswith((" ", ".")) or re.search(r'[<>:"|?*\x00-\x1f]', part)
                or PureWindowsPath(part).is_reserved()):
            raise ValueError("商品原图路径无效")
    return Path(*parts)


def _check(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (stat.S_ISLNK(info.st_mode) or
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("原图归档不允许链接或重解析点")
    return info


def blob_path(digest, *, root=ROOT):
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("原图 SHA256 无效")
    root = Path(root)
    _check(root)
    _check(root / digest[:2])
    path = root / digest[:2] / digest
    _check(path)
    return path


def _read(path):
    info = _check(path)
    if not info or not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_BYTES:
        raise ValueError("原图缺失、为空或超过 32 MB")
    with path.open("rb") as stream:
        data = stream.read(info.st_size + 1)
    if len(data) != info.st_size:
        raise ValueError("归档时原图已变动")
    return data


def _entry(name, role, data):
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_BYTES:
        raise ValueError("原图为空或超过 32 MB")
    try:
        with Image.open(BytesIO(data), formats=tuple(MIMES)) as image:
            if Image.MAX_IMAGE_PIXELS and image.width * image.height > Image.MAX_IMAGE_PIXELS:
                raise ValueError("原图像素过多")
            mime = MIMES[image.format]
            image.verify()
        # verify() 不会实际解码 JPEG，另检查截断等数据损坏。
        with Image.open(BytesIO(data), formats=tuple(MIMES)) as image:
            image.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ValueError(f"无法归档图片「{name}」，请核对原图") from exc
    return dict(name=name, role=role, sha256=hashlib.sha256(data).hexdigest(), mime=mime, size=len(data))


def _check_existing(path, size):
    # Windows 并发重命名时，文件名可能在写入进程关闭句柄前已可见。
    for attempt in range(5):
        try:
            info = _check(path)
            if not info:
                return False
            if stat.S_ISREG(info.st_mode) and info.st_size == size:
                with path.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() == path.name:
                        return True
            break
        except PermissionError as exc:
            # io.open 在 Windows 上可能只传回 errno.EACCES，不带 winerror。
            if os.name != "nt" or getattr(exc, "winerror", None) not in (None, 32) or attempt == 4:
                raise
            sleep(.005 * 2**attempt)
    raise ValueError("已有草稿原图损坏，已停止写入，请检查归档")


def _archive(entries, root):
    manifest, pending, seen = [], [], set()
    with ExitStack() as cleanup:
        for entry, data in entries:
            manifest.append(entry)
            path = blob_path(entry["sha256"], root=root)
            if path in seen or _check_existing(path, len(data)):
                continue
            seen.add(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
                temp = Path(stream.name)
                cleanup.callback(temp.unlink, missing_ok=True)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            pending.append((temp, path, len(data)))
        # 全组核验后才发布。并发任务只能复用已完整写入且摘要一致的文件。
        for temp, path, size in pending:
            try:
                if os.name == "nt":
                    os.rename(temp, path)  # Windows 的 rename 遇到已有目标会失败
                else:
                    os.link(temp, path)
            except FileExistsError:
                if not _check_existing(path, size):
                    raise
    return manifest


def _package(package, package_digest):
    package = Path(package)
    data = _read(package)
    if hashlib.sha256(data).hexdigest() != package_digest:
        raise ValueError("共用外包装图与本次草稿摘要不一致")
    name = "外包装图片.jpg" if package.name.startswith(".pack-") else package.name
    return _entry(name, "外包装图", data), data


def archive_package(package, package_digest, *, root=ROOT):
    """历史回填仅允许使用与当时记录相符的包装图。"""
    if not package_digest:
        return []
    try:
        item = _package(package, package_digest)
    except (OSError, TypeError, ValueError):
        return []
    return _archive([item], root)


def archive_media(folder, images, sku_name, package, package_digest, *, root=ROOT):
    """按实际投递清单归档输入原件，保留同一文件承担的多种用途。"""
    folder = Path(folder)
    _check(folder)
    roles = {}
    for image in images:
        role = image["用途"]
        if role not in ("主图", "轮播图"):
            raise ValueError("商品原图用途无效")
        roles.setdefault(_name(image["文件名"]), {})[role] = None
    if not any("主图" in value for value in roles.values()):
        raise ValueError("商品缺少主图")
    roles.setdefault(_name(sku_name), {})["SKU图"] = None
    if len(roles) > MAX_IMAGES:
        raise ValueError("每组商品原图最多 200 张")

    def entries():
        size = 0
        for name, uses in roles.items():
            path = folder
            for part in name.parts[:-1]:
                path = path / part
                _check(path)
            data = _read(path / name.name)
            size += len(data)
            if size >= GROUP_LIMIT:
                raise ValueError("商品原图合计需小于 160 MB")
            yield _entry(name.as_posix(), "、".join(uses), data), data
        yield _package(package, package_digest)

    return _archive(entries(), root)


def archive_previous(files, image_digest, *, root=ROOT):
    """核对 batch.image_digest 的整组摘要。旧摘要不含各图片用途。"""
    if not image_digest:
        return []
    originals = {}
    size = 0
    try:
        for name, data in files:
            path = _name(name)
            if path in originals or not isinstance(data, bytes) or not 0 < len(data) <= MAX_BYTES:
                return []
            originals[path] = data
            size += len(data)
            if len(originals) > MAX_IMAGES or size >= GROUP_LIMIT:
                return []
        digest = hashlib.sha256()
        for path in sorted(originals, key=str):
            digest.update(str(path).encode("utf-8") + b"\0" + hashlib.sha256(originals[path]).digest())
        if not originals or digest.hexdigest() != image_digest:
            return []
        entries = [(_entry(path.as_posix(), "商品原图", data), data) for path, data in originals.items()]
    except (TypeError, ValueError):
        return []
    return _archive(entries, root)
