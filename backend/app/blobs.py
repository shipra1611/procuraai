"""Object storage for original documents. Local filesystem by default; S3/MinIO when configured."""
from __future__ import annotations

import os
from pathlib import Path


class LocalBlobStore:
    def __init__(self, root: str):
        self.root = Path(root)

    def put(self, key: str, data: bytes) -> None:
        p = self.root / key
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def get(self, key: str) -> bytes:
        return (self.root / key).read_bytes()


class S3BlobStore:  # MinIO / AWS S3 (boto3 imported lazily)
    def __init__(self):
        import boto3
        self.bucket = os.environ.get("S3_BUCKET", "procura")
        self.s3 = boto3.client("s3", endpoint_url=os.environ.get("S3_ENDPOINT"),
                               aws_access_key_id=os.environ.get("S3_ACCESS_KEY"),
                               aws_secret_access_key=os.environ.get("S3_SECRET_KEY"))

    def put(self, key: str, data: bytes) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=data)

    def get(self, key: str) -> bytes:
        return self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()


def get_blobstore():
    return S3BlobStore() if os.environ.get("S3_ENDPOINT") else LocalBlobStore(os.environ.get("BLOB_DIR", "./blobs"))
