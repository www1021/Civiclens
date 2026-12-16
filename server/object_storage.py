"""对象存储（MinIO / S3 兼容）适配层：上传原件、任务产物与导出 ZIP 跨实例共享。

## 启用方式

配置 ``CITY_S3_ENDPOINT``（如 ``minio:9000``）即启用；未配置或
``CITY_STORAGE_BACKEND=local`` 时所有函数都是空操作 / 直接返回本地结果，
保持单机一键启动完全不依赖 MinIO。

环境变量：
- ``CITY_S3_ENDPOINT``：MinIO/S3 端点（``host:port`` 或带 ``http(s)://`` 前缀）；
- ``CITY_S3_ACCESS_KEY`` / ``CITY_S3_SECRET_KEY``；
- ``CITY_S3_BUCKET``：桶名，默认 ``civiclens``；
- ``CITY_S3_SECURE``：``1`` 使用 HTTPS，默认 ``0``；
- ``CITY_S3_REGION``：可选区域；
- ``CITY_S3_PREFIX``：对象 key 前缀，默认 ``civiclens``。

## key 规则

本地 ``UPLOAD_ROOT`` 下的相对路径直接映射为 key：
``<UPLOAD_ROOT>/<job_id>/manifest.json`` → ``<prefix>/<job_id>/manifest.json``。
因此 API 多实例、worker 容器只要挂载同一 ``CITY_UPLOAD_ROOT`` 路径（不必共享磁盘），
就能通过「本地存在直接用，不存在从对象存储拉回」的方式读到同一份文件。
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("civiclens.object_storage")

_client: Any = None
_client_lock = threading.Lock()
_bucket_checked = False


class ObjectStorageError(RuntimeError):
    """对象存储读写失败。"""


def enabled() -> bool:
    backend = os.environ.get("CITY_STORAGE_BACKEND", "").strip().lower()
    if backend in {"local", "filesystem", "0", "off", "false"}:
        return False
    if backend in {"s3", "minio", "object"}:
        return bool(os.environ.get("CITY_S3_ENDPOINT", "").strip())
    return bool(os.environ.get("CITY_S3_ENDPOINT", "").strip())


def bucket_name() -> str:
    return os.environ.get("CITY_S3_BUCKET", "civiclens").strip() or "civiclens"


def _key_prefix() -> str:
    return os.environ.get("CITY_S3_PREFIX", "civiclens").strip().strip("/")


def _parse_endpoint() -> tuple[str, bool]:
    raw = os.environ.get("CITY_S3_ENDPOINT", "").strip()
    secure_raw = os.environ.get("CITY_S3_SECURE", "").strip().lower()
    if raw.startswith("https://"):
        return raw[len("https://"):].rstrip("/"), True
    if raw.startswith("http://"):
        return raw[len("http://"):].rstrip("/"), False
    secure = secure_raw in {"1", "true", "yes", "on"}
    return raw.rstrip("/"), secure


def _get_client():
    global _client
    with _client_lock:
        if _client is None:
            from minio import Minio

            endpoint, secure = _parse_endpoint()
            _client = Minio(
                endpoint,
                access_key=os.environ.get("CITY_S3_ACCESS_KEY", "").strip(),
                secret_key=os.environ.get("CITY_S3_SECRET_KEY", "").strip(),
                secure=secure,
                region=os.environ.get("CITY_S3_REGION", "").strip() or None,
            )
        return _client


def _ensure_bucket(client: Any) -> None:
    global _bucket_checked
    if _bucket_checked:
        return
    name = bucket_name()
    try:
        if not client.bucket_exists(name):
            try:
                client.make_bucket(name)
            except Exception as exc:  # 并发启动时另一个实例已建好
                if "BucketAlreadyOwnedByYou" not in str(exc) and "BucketAlreadyExists" not in str(exc):
                    raise
        _bucket_checked = True
    except ObjectStorageError:
        raise
    except Exception as exc:
        raise ObjectStorageError(f"初始化对象存储桶 {name} 失败: {exc}") from exc


def _reset_for_tests() -> None:
    """测试辅助：清空缓存的客户端与桶检查状态。"""
    global _client, _bucket_checked
    with _client_lock:
        _client = None
        _bucket_checked = False


def key_for(path: str | Path, upload_root: str | Path) -> str:
    """本地路径 → 对象 key（保留 ``UPLOAD_ROOT`` 下的相对路径结构）。"""
    root = Path(upload_root).resolve()
    p = Path(path)
    try:
        rel = p.resolve().relative_to(root)
    except (ValueError, OSError):
        try:
            rel = Path(os.path.relpath(p, root))
            if str(rel).startswith(".."):
                rel = Path(p.name)
        except (ValueError, OSError):
            rel = Path(p.name)
    prefix = _key_prefix()
    rel_posix = rel.as_posix().lstrip("/")
    return f"{prefix}/{rel_posix}" if prefix else rel_posix


def fput(local_path: str | Path, upload_root: str | Path, key_name: Optional[str] = None) -> str:
    """上传单个本地文件到对象存储；返回对象 key。失败抛 ``ObjectStorageError``。"""
    p = Path(local_path)
    if not enabled():
        return ""
    key = key_name or key_for(p, upload_root)
    try:
        client = _get_client()
        _ensure_bucket(client)
        client.fput_object(bucket_name(), key, str(p))
        return key
    except ObjectStorageError:
        raise
    except Exception as exc:
        raise ObjectStorageError(f"上传对象失败 {key}: {exc}") from exc


def fget(key_name: str, local_path: str | Path) -> bool:
    """下载对象到本地路径；对象/桶不存在返回 False，其它错误抛 ``ObjectStorageError``。"""
    if not enabled():
        return False
    target = Path(local_path)
    try:
        client = _get_client()
        target.parent.mkdir(parents=True, exist_ok=True)
        client.fget_object(bucket_name(), key_name, str(target))
        return True
    except ObjectStorageError:
        raise
    except Exception as exc:
        code = getattr(exc, "code", "")
        if code in {"NoSuchKey", "NoSuchObject", "NoSuchBucket", "404"}:
            return False
        raise ObjectStorageError(f"下载对象失败 {key_name}: {exc}") from exc


def ensure_path(local_path: str | Path, upload_root: str | Path) -> bool:
    """本地已有文件直接返回 True；否则按 key 从对象存储拉回本地。"""
    p = Path(local_path)
    if p.exists():
        return True
    if not enabled():
        return False
    try:
        key = key_for(p, upload_root)
        ok = fget(key, p)
        if not ok:
            logger.warning("对象存储中未找到 %s（本地路径 %s）", key, p)
        return ok
    except Exception:
        logger.exception("从对象存储拉取文件失败: %s", p)
        return False


def mirror_file(local_path: str | Path, upload_root: str | Path, *, strict: bool = False) -> str:
    """镜像单个文件；``strict=False`` 时失败只记日志不抛出（用于产物旁路镜像）。"""
    if not enabled():
        return ""
    p = Path(local_path)
    if not p.exists():
        return ""
    try:
        return fput(p, upload_root)
    except Exception:
        if strict:
            raise
        logger.exception("镜像文件到对象存储失败: %s", p)
        return ""


def mirror_tree(local_dir: str | Path, upload_root: str | Path, *, strict: bool = False) -> int:
    """把本地目录下的所有文件镜像到对象存储；返回成功上传数量。"""
    if not enabled():
        return 0
    d = Path(local_dir)
    if not d.exists() or not d.is_dir():
        return 0
    uploaded = 0
    for path in sorted(d.rglob("*")):
        if not path.is_file():
            continue
        try:
            fput(path, upload_root)
            uploaded += 1
        except Exception:
            if strict:
                raise
            logger.exception("镜像目录文件失败: %s", path)
    return uploaded


def ensure_dir(local_dir: str | Path, upload_root: str | Path) -> int:
    """把对象存储中该目录前缀下缺失的文件拉回本地；返回下载数量。"""
    if not enabled():
        return 0
    d = Path(local_dir)
    prefix = key_for(d, upload_root).rstrip("/") + "/"
    try:
        client = _get_client()
        bucket = bucket_name()
        if not client.bucket_exists(bucket):
            return 0
        downloaded = 0
        for obj in client.list_objects(bucket, prefix=prefix, recursive=True):
            name = str(getattr(obj, "object_name", "") or "")
            if not name or name.endswith("/"):
                continue
            rel = name[len(prefix):]
            if not rel:
                continue
            target = d / rel
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            client.fget_object(bucket, name, str(target))
            downloaded += 1
        return downloaded
    except Exception:
        logger.exception("从对象存储拉取目录失败: %s", d)
        return 0
