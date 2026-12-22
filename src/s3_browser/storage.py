from collections.abc import Iterator
from contextlib import closing
from functools import lru_cache

import boto3
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)

from .connections import Connection

LISTING_PAGE_SIZE = 200
DOWNLOAD_CHUNK_BYTES = 256 * 1024

ERROR_MESSAGES = {
    "InvalidAccessKeyId": "S3 does not recognise the access key. Check the access key ID.",
    "SignatureDoesNotMatch": "S3 rejected the credentials. Check the secret access key.",
    "AccessDenied": "Access denied. These credentials do not allow this request.",
    "NoSuchBucket": "This bucket does not exist.",
    "NoSuchKey": "This object does not exist.",
    # HEAD responses have no body, so S3 reports only the HTTP status.
    "403": "Access denied. These credentials do not allow this request.",
    "404": "This object or its bucket does not exist.",
}


@lru_cache(maxsize=32)
def client_for(connection: Connection):
    # boto3's shared default session is not safe to use from several threads.
    return boto3.Session().client(
        "s3",
        endpoint_url=connection.endpoint_url,
        aws_access_key_id=connection.access_key_id,
        aws_secret_access_key=connection.secret_access_key,
        region_name=connection.region,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path" if connection.force_path_style else "virtual"},
            connect_timeout=5,
            read_timeout=30,
            retries={"mode": "standard", "total_max_attempts": 2},
            # Keeps AWS_ENDPOINT_URL and ~/.aws/config from redirecting requests.
            ignore_configured_endpoint_urls=True,
            # Not every S3-compatible store implements response checksums.
            response_checksum_validation="when_required",
        ),
    )


def list_buckets(s3) -> list[str]:
    return [bucket["Name"] for bucket in s3.list_buckets().get("Buckets", [])]


def list_folder(s3, bucket: str, prefix: str, continuation_token: str | None) -> dict:
    request = {
        "Bucket": bucket,
        "Prefix": prefix,
        "Delimiter": "/",
        "MaxKeys": LISTING_PAGE_SIZE,
    }
    if continuation_token:
        request["ContinuationToken"] = continuation_token
    page = s3.list_objects_v2(**request)

    return {
        "folders": [folder["Prefix"] for folder in page.get("CommonPrefixes", [])],
        "objects": [
            {
                "key": entry["Key"],
                "size": entry["Size"],
                "last_modified": entry["LastModified"],
                "etag": entry.get("ETag", "").strip('"'),
            }
            for entry in page.get("Contents", [])
            if not _is_folder_marker(entry["Key"], prefix)
        ],
        "next_token": page.get("NextContinuationToken") if page.get("IsTruncated") else None,
    }


def _is_folder_marker(key: str, prefix: str) -> bool:
    return key == prefix and key.endswith("/")


def read_first_bytes(s3, bucket: str, key: str, byte_count: int) -> bytes:
    response = s3.get_object(Bucket=bucket, Key=key, Range=f"bytes=0-{byte_count - 1}")
    with closing(response["Body"]) as body:
        # The explicit limit covers stores that ignore Range and send everything.
        return body.read(byte_count)


def iterate_body(body) -> Iterator[bytes]:
    with closing(body):
        yield from body.iter_chunks(DOWNLOAD_CHUNK_BYTES)


def describe_error(error: ClientError | BotoCoreError) -> tuple[int, str]:
    if isinstance(error, ClientError):
        details = error.response.get("Error", {})
        code = details.get("Code", "Unknown")
        upstream_status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 502)
        status = upstream_status if 400 <= upstream_status < 500 else 502
        fallback = f"S3 returned {code}: {details.get('Message', 'no details given')}"
        return status, ERROR_MESSAGES.get(code, fallback)
    if isinstance(error, (EndpointConnectionError, ConnectTimeoutError)):
        return 502, (
            "Cannot reach the S3 endpoint. Check the endpoint URL and that the store is running. "
            "If S3 browser runs in Docker, use host.docker.internal instead of localhost."
        )
    if isinstance(error, ReadTimeoutError):
        return 504, "The S3 endpoint took too long to respond."
    return 502, f"The request to S3 failed: {error}"
