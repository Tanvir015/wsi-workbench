import os
import re
from contextlib import contextmanager
from pathlib import Path


def allowed_roots():
    return [Path(p).resolve() for p in os.environ.get("WSI_LOCAL_ROOTS", "").split(os.pathsep) if p]


def source_path(value, desktop):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Enter a local path.")
    raw = value.strip().strip('"')
    if raw.startswith(("\\\\", "//")) or "://" in raw:
        raise ValueError("Use a local file or the configured S3 source.")
    path = Path(raw).resolve(strict=True)
    roots = allowed_roots()
    if (roots or not desktop) and not any(path.is_relative_to(root) for root in roots):
        raise ValueError("The path is outside the configured local source roots.")
    if not path.is_file():
        raise ValueError("Select a supported whole-slide image file.")
    return path


def filename(value):
    if not isinstance(value, str) or not re.fullmatch(r"[^/\\\x00-\x1f]{1,160}", value):
        raise ValueError("Invalid filename.")
    suffix = Path(value).suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,12}", suffix):
        raise ValueError("The slide needs a supported file extension.")
    return value, suffix


def copy_exact(stream, dest, length):
    remaining = length
    with dest.open("xb") as output:
        while remaining:
            block = stream.read(min(1024**2, remaining))
            if not block:
                raise ValueError("The transfer ended before the complete image arrived.")
            output.write(block)
            remaining -= len(block)


def s3_config():
    return os.environ.get("WSI_S3_BUCKET"), os.environ.get("WSI_S3_PREFIX", "").strip("/")


@contextmanager
def s3_object(key, **options):
    bucket, prefix = s3_config()
    if not bucket:
        raise ValueError("An administrator needs to configure the S3 source.")
    if (not isinstance(key, str) or len(key.encode()) > 1024 or
            any(part in {"", ".", ".."} for part in key.split("/")) or
            (prefix and not key.startswith(prefix + "/"))):
        raise ValueError("Enter an object key inside the configured S3 prefix.")
    import boto3
    from botocore.config import Config
    from botocore.exceptions import BotoCoreError, ClientError
    endpoint = os.environ.get("WSI_S3_ENDPOINT")
    if endpoint and not endpoint.startswith("https://"):
        raise ValueError("The S3 endpoint must use HTTPS.")
    try:
        client = boto3.client("s3", endpoint_url=endpoint,
                              config=Config(connect_timeout=10, read_timeout=60))
        obj = client.get_object(Bucket=bucket, Key=key, **options)
        try:
            yield obj
        finally:
            obj["Body"].close()
    except (BotoCoreError, ClientError) as exc:
        raise ValueError("S3 access failed. Check the object key and server permissions.") from exc


def download(key, dest, maximum):
    with s3_object(key) as obj:
        length = obj["ContentLength"]
        if not 0 < length <= maximum:
            raise ValueError("The object exceeds the configured transfer limit or is empty.")
        copy_exact(obj["Body"], dest, length)


def check_s3(key):
    with s3_object(key, Range="bytes=0-0") as obj:
        if obj.get("ContentLength") != 1 or len(obj["Body"].read(1)) != 1:
            raise ValueError("The S3 test object did not return the requested byte.")
