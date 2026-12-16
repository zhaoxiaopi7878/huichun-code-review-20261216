"""草稿原图离线测试。只使用临时目录和内存生成的小图。"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from io import BytesIO
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image
import draft_media as media

sys.path.insert(0, str(Path(os.environ.get("TEMU_UPLOAD", "E:/ai工作区/temu-upload")) / "商品上架草稿箱代码"))
import batch_upload as batch


def picture(fmt):
    buf = BytesIO()
    Image.new("RGB", (8, 8), "blue").save(buf, format=fmt)
    return buf.getvalue()


def sha(data):
    return hashlib.sha256(data).hexdigest()


class DraftMedia(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "投递"
        self.root = Path(tmp.name) / "归档"
        self.main = self.folder / "主图" / "图1.png"
        self.main.parent.mkdir(parents=True)
        self.photo = picture("PNG")
        self.main.write_bytes(self.photo)
        self.images, self.sku = batch.image_rows(self.folder)
        self.package = self.folder / ".pack-abc.jpg"
        self.pack = picture("JPEG")
        self.package.write_bytes(self.pack)

    def archive(self):
        return media.archive_media(self.folder, self.images, self.sku, self.package, sha(self.pack), root=self.root)

    def files(self):
        return sorted(path for path in self.root.rglob("*") if path.is_file())

    def test_independent_copy_and_roles(self):
        items = self.archive()
        self.assertEqual(items, [
            dict(name="主图/图1.png", role="主图、轮播图、SKU图", sha256=sha(self.photo),
                 size=len(self.photo), mime="image/png"),
            dict(name="外包装图片.jpg", role="外包装图", sha256=sha(self.pack),
                 size=len(self.pack), mime="image/jpeg"),
        ])
        self.main.write_bytes(b"changed")
        self.package.unlink()
        for data in [self.photo, self.pack]:
            path = media.blob_path(sha(data), root=self.root)
            self.assertEqual(path, self.root / sha(data)[:2] / sha(data))
            self.assertEqual(path.read_bytes(), data)

    def test_duplicate_content_and_dedicated_sku(self):
        (self.folder / "相同原图.jpg").write_bytes(self.photo)
        self.images.append({"用途": "轮播图", "文件名": "相同原图.jpg"})
        self.sku = "SKU.webp"
        (self.folder / self.sku).write_bytes(picture("WEBP"))
        items = self.archive()
        self.assertEqual(len(self.files()), 3)
        self.assertEqual([item["role"] for item in items], ["主图、轮播图", "轮播图", "SKU图", "外包装图"])
        self.assertEqual(items[1]["mime"], "image/png")
        self.assertEqual(items[2]["mime"], "image/webp")

    def test_history_matches_real_uploader_algorithm(self):
        sku = self.folder / "sku.jpg"
        sku.write_bytes(self.pack)
        expected = batch.image_digest(self.folder, self.images, sku.name)
        files = [(sku.name, self.pack), ("主图/图1.png", self.photo)]
        for unsuitable in [[], files[:1], files + files, files + [("新.jpg", self.photo)],
                           [(sku.name, self.photo), files[1]], [("更名.jpg", self.pack), files[1]]]:
            self.assertEqual(media.archive_previous(unsuitable, expected, root=self.root), [])
        self.assertFalse(self.root.exists())
        items = media.archive_previous(reversed(files), expected, root=self.root)
        self.assertEqual([item["role"] for item in items], ["商品原图"] * 2)
        self.assertEqual({item["sha256"] for item in items}, {sha(self.photo), sha(self.pack)})
        self.assertEqual(len(self.files()), 2)

    def test_history_bad_image_and_package(self):
        self.main.write_bytes(b"broken")
        expected = batch.image_digest(self.folder, self.images, self.sku)
        self.assertEqual(media.archive_previous([(self.sku, b"broken")], expected, root=self.root), [])
        self.assertEqual(media.archive_package(self.package, sha(self.photo), root=self.root), [])
        self.assertEqual(media.archive_package(self.folder / "missing.jpg", sha(self.pack), root=self.root), [])
        self.assertFalse(self.root.exists())
        items = media.archive_package(self.package, sha(self.pack), root=self.root)
        self.assertEqual(items[0]["role"], "外包装图")

    def test_no_partial_images_or_temps(self):
        self.package.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.archive()
        self.assertFalse(self.files())
        self.package.write_bytes(self.pack)
        with patch.object(media.os, "fsync", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.archive()
        self.assertFalse(self.files())
        with patch.object(media, "MAX_BYTES", len(self.photo)-1), self.assertRaises(ValueError):
            self.archive()
        with patch.object(media, "GROUP_LIMIT", len(self.photo)), self.assertRaises(ValueError):
            self.archive()
        with patch.object(media, "MAX_IMAGES", 0), self.assertRaises(ValueError):
            self.archive()
        for invalid in [b"", b"<svg></svg>", self.photo[:40], self.pack[:-50]]:
            self.main.write_bytes(invalid)
            with self.assertRaises(ValueError):
                self.archive()
        self.assertFalse(self.files())

    def test_paths(self):
        for digest in ["", "../" + "a"*61, "Ａ"*64, "A"*64, "g"*64, "a"*63, "a"*65, None]:
            with self.assertRaises(ValueError):
                media.blob_path(digest, root=self.root)
        for self.sku in ["/a.png", r"..\a.png", "C:a.png", "主图/../a.png", "a.png:stream", "NUL.jpg"]:
            with self.assertRaises(ValueError):
                self.archive()
        self.assertFalse(self.files())

    def test_links_rejected(self):
        def link(target, alias):
            if os.name == "nt":
                # NTFS 目录联接也是重解析点，无需开发者模式。
                import _winapi
                _winapi.CreateJunction(str(target), str(alias))
            else:
                alias.symlink_to(target, target_is_directory=True)

        link(self.main.parent, self.folder / "链接")
        self.sku = "链接/图1.png"
        with self.assertRaises(ValueError):
            self.archive()
        alias = self.root.with_name("归档链接")
        link(self.folder, alias)
        with self.assertRaises(ValueError):
            media.blob_path(sha(self.photo), root=alias)

    def test_parallel_reuse_and_corruption(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: self.archive(), range(32)))
        self.assertTrue(all(value == results[0] for value in results))
        self.assertEqual(len(self.files()), 2)
        path = media.blob_path(sha(self.photo), root=self.root)
        before = path.stat().st_mtime_ns
        self.archive()
        self.assertEqual(before, path.stat().st_mtime_ns)
        path.write_bytes(b"X" * len(self.photo))
        with self.assertRaises(ValueError):
            self.archive()
        self.assertEqual(path.read_bytes(), b"X" * len(self.photo))
        self.assertEqual(len(self.files()), 2)


if __name__ == "__main__":
    unittest.main()
