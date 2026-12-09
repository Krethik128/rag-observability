import os
from typing import BinaryIO

from minio import Minio


def _client() -> Minio:
    return Minio(
        os.environ.get("MINIO_ENDPOINT", "minio:9000"),
        access_key=os.environ.get("MINIO_ACCESS_KEY", "minioadmin"),
        secret_key=os.environ.get("MINIO_SECRET_KEY", "minioadmin"),
        secure=False,
    )


def upload(doc_key: str, fileobj: BinaryIO, content_type: str | None = None) -> None:
    client = _client()
    bucket = os.environ.get("MINIO_BUCKET", "documents")
    if not client.bucket_exists(bucket):
        client.make_bucket(bucket)
    client.put_object(
        bucket, doc_key, fileobj, length=-1, part_size=10 * 1024 * 1024,
        content_type=content_type or "application/octet-stream",
    )
