"""对象存储适配层测试：key 映射、上传/下载/镜像目录、本地回退。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from server import object_storage


class FakeS3Error(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class _FakeObject:
    def __init__(self, object_name: str):
        self.object_name = object_name


class FakeMinio:
    def __init__(self):
        self.buckets: set[str] = set()
        self.objects: dict[str, bytes] = {}

    def bucket_exists(self, name: str) -> bool:
        return name in self.buckets

    def make_bucket(self, name: str) -> None:
        self.buckets.add(name)

    def fput_object(self, bucket: str, key: str, path: str) -> None:
        self.objects[key] = Path(path).read_bytes()

    def fget_object(self, bucket: str, key: str, path: str) -> None:
        if key not in self.objects:
            raise FakeS3Error("NoSuchKey")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(self.objects[key])

    def list_objects(self, bucket: str, prefix: str = "", recursive: bool = True):
        self.last_prefix = prefix
        return [_FakeObject(k) for k in sorted(self.objects) if k.startswith(prefix) and not k.endswith("/")]


class ObjectStorageTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="civiclens-obj-")
        self.root = Path(self._tmp.name) / "upload_jobs"
        self.root.mkdir(parents=True)
        self.env = mock.patch.dict(
            os.environ,
            {
                "CITY_STORAGE_BACKEND": "minio",
                "CITY_S3_ENDPOINT": "minio:9000",
                "CITY_S3_BUCKET": "test-bucket",
                "CITY_S3_PREFIX": "pfx",
                "CITY_S3_ACCESS_KEY": "k",
                "CITY_S3_SECRET_KEY": "s",
                "CITY_S3_SECURE": "0",
            },
        )
        self.env.start()
        object_storage._reset_for_tests()
        self.fake = FakeMinio()
        self.client_patch = mock.patch.object(object_storage, "_get_client", return_value=self.fake)
        self.client_patch.start()

    def tearDown(self):
        self.client_patch.stop()
        self.env.stop()
        object_storage._reset_for_tests()
        self._tmp.cleanup()

    def test_enabled_and_key_mapping(self):
        self.assertTrue(object_storage.enabled())
        job_dir = self.root / "job-1"
        job_dir.mkdir()
        manifest = job_dir / "manifest.json"
        self.assertEqual(object_storage.key_for(manifest, self.root), "pfx/job-1/manifest.json")
        outside = Path(self._tmp.name) / "other.txt"
        self.assertEqual(object_storage.key_for(outside, self.root), "pfx/other.txt")

    def test_fput_and_ensure_path_roundtrip(self):
        src_dir = self.root / "uploads_abc"
        src_dir.mkdir()
        src = src_dir / "材料.pdf"
        src.write_bytes(b"pdf-bytes")
        key = object_storage.fput(src, self.root)
        self.assertEqual(key, "pfx/uploads_abc/材料.pdf")
        self.assertIn("test-bucket", self.fake.buckets)
        self.assertEqual(self.fake.objects[key], b"pdf-bytes")

        # 删除本地文件，模拟另一个实例：ensure_path 会从对象存储拉回
        src.unlink()
        self.assertFalse(src.exists())
        self.assertTrue(object_storage.ensure_path(src, self.root))
        self.assertEqual(src.read_bytes(), b"pdf-bytes")

    def test_ensure_path_missing_returns_false(self):
        missing = self.root / "job-x" / "nope.txt"
        self.assertFalse(object_storage.ensure_path(missing, self.root))
        self.assertFalse(missing.exists())

    def test_mirror_tree_and_ensure_dir(self):
        upload_dir = self.root / "uploads_xyz"
        (upload_dir / "pdf_pages").mkdir(parents=True)
        (upload_dir / "a.txt").write_text("a", encoding="utf-8")
        (upload_dir / "pdf_pages" / "p1.png").write_bytes(b"png")
        count = object_storage.mirror_tree(upload_dir, self.root)
        self.assertEqual(count, 2)
        self.assertIn("pfx/uploads_xyz/a.txt", self.fake.objects)
        self.assertIn("pfx/uploads_xyz/pdf_pages/p1.png", self.fake.objects)

        # 换到一个空的本地根目录（模拟另一容器），ensure_dir 应把整目录拉回
        other_root = Path(self._tmp.name) / "other_root"
        other_root.mkdir()
        target = other_root / "uploads_xyz"
        downloaded = object_storage.ensure_dir(target, other_root)
        self.assertEqual(downloaded, 2)
        self.assertEqual((target / "a.txt").read_text(encoding="utf-8"), "a")
        self.assertEqual((target / "pdf_pages" / "p1.png").read_bytes(), b"png")

    def test_disabled_is_noop(self):
        with mock.patch.dict(os.environ, {"CITY_STORAGE_BACKEND": "local"}):
            self.assertFalse(object_storage.enabled())
            src = self.root / "x.txt"
            src.write_text("x", encoding="utf-8")
            self.assertEqual(object_storage.fput(src, self.root), "")
            self.assertEqual(object_storage.mirror_tree(self.root, self.root), 0)
            self.assertFalse(object_storage.ensure_path(self.root / "missing.txt", self.root))


if __name__ == "__main__":
    unittest.main()
