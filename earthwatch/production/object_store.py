import hashlib
import os
import re

from .contracts import identifier


class S3ObjectStore:
    def __init__(self, bucket, tenant, *, client=None, max_bytes=256 * 1024 * 1024):
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
            raise ValueError("Invalid bucket")
        self.bucket = bucket
        self.tenant = identifier(tenant)
        self.max_bytes = max_bytes
        if client is None:
            try:
                import boto3
            except ImportError as error:
                raise RuntimeError("S3 adapter requires the optional boto3 driver") from error
            endpoint_url = os.environ.get("EARTHWATCH_S3_ENDPOINT_URL") or None
            client = boto3.client("s3", endpoint_url=endpoint_url)
        self.client = client

    def _key(self, digest):
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("Invalid content checksum")
        return f"tenants/{self.tenant}/objects/{digest[:2]}/{digest}"

    def put(self, content, *, content_type="application/octet-stream"):
        if not isinstance(content, bytes) or not 0 < len(content) <= self.max_bytes:
            raise ValueError("Object exceeds byte budget or is empty")
        digest = hashlib.sha256(content).hexdigest()
        key = self._key(digest)
        try:
            self.client.put_object(Bucket=self.bucket, Key=key, Body=content, ContentType=content_type,
                                   Metadata={"sha256": digest}, IfNoneMatch="*")
        except Exception as error:
            code = getattr(error, "response", {}).get("Error", {}).get("Code")
            if code not in {"PreconditionFailed", "412"}:
                raise
            if self.get(digest) != content:
                raise ValueError("Immutable object checksum conflict") from error
        return {"storage_uri": self.uri(digest), "checksum": digest, "bytes": len(content)}

    def uri(self, checksum):
        return f"s3://{self.bucket}/{self._key(checksum)}"

    def get(self, digest):
        result = self.client.get_object(Bucket=self.bucket, Key=self._key(digest))
        body = result["Body"]
        try:
            if result.get("ContentLength", self.max_bytes + 1) > self.max_bytes:
                raise ValueError("Object exceeds byte budget")
            content = body.read(self.max_bytes + 1)
        finally:
            body.close()
        if len(content) > self.max_bytes or hashlib.sha256(content).hexdigest() != digest:
            raise ValueError("Object checksum mismatch or oversized object")
        return content