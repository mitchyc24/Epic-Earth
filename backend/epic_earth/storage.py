"""Where finished videos are kept: local disk or an S3-compatible bucket."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Protocol

from .config import Settings


class Storage(Protocol):
    def put(self, local_path: Path, key: str, content_type: str) -> None: ...
    def exists(self, key: str) -> bool: ...
    def url(self, key: str) -> str: ...


class LocalStorage:
    """Files under DATA_DIR/media, served by the API at /media/."""

    def __init__(self, root: Path, public_base_url: str):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.public_base_url = public_base_url.rstrip("/")

    def put(self, local_path: Path, key: str, content_type: str) -> None:
        dest = self.root / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        shutil.copyfile(local_path, tmp)
        tmp.replace(dest)

    def exists(self, key: str) -> bool:
        return (self.root / key).is_file()

    def url(self, key: str) -> str:
        return f"{self.public_base_url}/media/{key}"


class S3Storage:
    """Any S3-compatible store. With Cloudflare R2, downloads are free of
    egress fees, which matters for large videos."""

    def __init__(self, settings: Settings):
        import boto3

        if not settings.s3_bucket or not settings.s3_public_base_url:
            raise ValueError("S3_BUCKET and S3_PUBLIC_BASE_URL are required for STORAGE_BACKEND=s3")
        self.bucket = settings.s3_bucket
        self.prefix = settings.s3_prefix
        self.public_base_url = settings.s3_public_base_url.rstrip("/")
        # Credentials come from the usual AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY.
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url or None,
            region_name=settings.s3_region,
        )

    def put(self, local_path: Path, key: str, content_type: str) -> None:
        self.client.upload_file(
            str(local_path),
            self.bucket,
            self.prefix + key,
            ExtraArgs={"ContentType": content_type, "CacheControl": "public, max-age=31536000, immutable"},
        )

    def exists(self, key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket, Key=self.prefix + key)
            return True
        except Exception:
            return False

    def url(self, key: str) -> str:
        return f"{self.public_base_url}/{self.prefix}{key}"


def make_storage(settings: Settings) -> Storage:
    if settings.storage_backend == "s3":
        return S3Storage(settings)
    if settings.storage_backend == "local":
        return LocalStorage(settings.data_dir / "media", settings.public_base_url)
    raise ValueError(f"unknown STORAGE_BACKEND {settings.storage_backend!r}")
