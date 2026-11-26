from base64 import b64encode
from hashlib import md5, sha256
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from .storage import ObjectStat, VerifiedStorage, validate_key

MAX_OBJECT_BYTES = 16 * 1024 * 1024


class PrivateR2Storage(VerifiedStorage):
    def __init__(self):
        endpoint = urlsplit(settings.R2_ENDPOINT_URL)
        if (
            endpoint.scheme != "https"
            or not endpoint.hostname
            or not endpoint.hostname.endswith(".r2.cloudflarestorage.com")
            or endpoint.username is not None
            or endpoint.query
            or endpoint.fragment
            or endpoint.path not in ("", "/")
        ):
            raise ImproperlyConfigured("A valid HTTPS R2 account endpoint is required.")
        self.bucket = settings.R2_BUCKET
        if not self.bucket or not settings.R2_ACCESS_KEY_ID or not settings.R2_SECRET_ACCESS_KEY:
            raise ImproperlyConfigured("R2 bucket and credentials are required.")
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.R2_ENDPOINT_URL,
            region_name="auto",
            aws_access_key_id=settings.R2_ACCESS_KEY_ID,
            aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY,
            config=Config(
                connect_timeout=3,
                read_timeout=10,
                retries={"mode": "standard", "total_max_attempts": 3},
                s3={"addressing_style": "path"},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )

    def _call(self, operation, key, **kwargs):
        validate_key(key)
        try:
            return getattr(self.client, operation)(Bucket=self.bucket, Key=key, **kwargs)
        except ClientError as exc:
            status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if status == 404:
                raise FileNotFoundError("Media object missing.") from None
            if status == 412 and operation == "put_object":
                raise FileExistsError("Media object already exists.") from None
            raise OSError("R2 media operation failed.") from None
        except BotoCoreError:
            raise OSError("R2 media operation failed.") from None

    def put_stream(self, key, source):
        data = bytearray()
        for chunk in iter(lambda: source.read(65536), b""):
            if len(data) + len(chunk) > MAX_OBJECT_BYTES:
                raise ValueError("Invalid media object size.")
            data.extend(chunk)
        if not data:
            raise ValueError("Invalid media object size.")
        self._call(
            "put_object",
            key,
            Body=bytes(data),
            ContentType="image/png",
            IfNoneMatch="*",
            ContentMD5=b64encode(md5(data, usedforsecurity=False).digest()).decode("ascii"),
        )
        return ObjectStat(len(data), sha256(data).hexdigest())

    def get_stream(self, key):
        return self._call("get_object", key)["Body"]

    def delete(self, key):
        self._call("delete_object", key)

    def exists(self, key):
        try:
            self._call("head_object", key)
        except FileNotFoundError:
            return False
        return True

    def stat(self, key):
        try:
            return super().stat(key)
        except BotoCoreError:
            raise OSError("R2 media read failed.") from None

    def iter_objects(self):
        try:
            paginator = self.client.get_paginator("list_objects_v2")
            for prefix in ("avatar/", "attachment/"):
                for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
                    for entry in page.get("Contents", []):
                        key = entry["Key"]
                        try:
                            validate_key(key)
                        except ValueError:
                            continue
                        yield key, entry["LastModified"]
        except (BotoCoreError, ClientError):
            raise OSError("Cannot list R2 media objects.") from None
