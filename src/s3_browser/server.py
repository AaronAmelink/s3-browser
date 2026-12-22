import argparse
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

import uvicorn
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import AfterValidator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import preview, storage
from .connections import (
    Connection,
    ConnectionForm,
    ConnectionStore,
    ConnectionStoreError,
    MissingSecretError,
    PublicConnection,
    UnknownConnectionError,
    default_store_path,
)

ALLOWED_HOSTS = ["127.0.0.1", "localhost"]
MAX_KEY_BYTES = 1024


class InvalidConnectionError(Exception):
    pass


def _check_key(key: str) -> str:
    if len(key.encode()) > MAX_KEY_BYTES:
        raise ValueError(f"must be at most {MAX_KEY_BYTES} bytes")
    if "\0" in key:
        raise ValueError("must not contain null characters")
    return key


def _connection_store(request: Request) -> ConnectionStore:
    return request.app.state.connections


Connections = Annotated[ConnectionStore, Depends(_connection_store)]


def _s3_client(connections: Connections, connection: Annotated[str, Query(min_length=1)]):
    return storage.client_for(connections.get(connection))


def _check_client_settings(form: ConnectionForm) -> None:
    """Reject values that boto3 refuses, such as a malformed region or endpoint."""
    try:
        storage.client_for(
            Connection(
                id="unsaved",
                secret_access_key="unsaved",
                **form.model_dump(exclude={"secret_access_key"}),
            )
        )
    except (BotoCoreError, ValueError) as error:
        raise InvalidConnectionError(str(error)) from error


# Looser than the AWS naming rules because other stores and old AWS buckets
# allow uppercase letters and underscores.
BucketName = Annotated[str, Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{1,254}$")]
ObjectKey = Annotated[str, Query(min_length=1), AfterValidator(_check_key)]
KeyPrefix = Annotated[str, Query(), AfterValidator(_check_key)]
ContinuationToken = Annotated[str | None, Query(min_length=1, max_length=4096)]
S3Client = Annotated[object, Depends(_s3_client)]

router = APIRouter(prefix="/api")


@router.get("/connections")
def list_connections(connections: Connections) -> list[PublicConnection]:
    return connections.list_all()


@router.post("/connections")
def add_connection(connections: Connections, form: ConnectionForm) -> PublicConnection:
    _check_client_settings(form)
    return connections.add(form)


@router.put("/connections/{connection_id}")
def update_connection(
    connections: Connections, connection_id: str, form: ConnectionForm
) -> PublicConnection:
    _check_client_settings(form)
    return connections.update(connection_id, form)


@router.delete("/connections/{connection_id}")
def delete_connection(connections: Connections, connection_id: str):
    connections.delete(connection_id)
    return {}


@router.get("/buckets")
def get_buckets(s3: S3Client):
    return {"buckets": storage.list_buckets(s3)}


@router.get("/objects")
def get_objects(
    s3: S3Client,
    bucket: BucketName,
    prefix: KeyPrefix = "",
    continuation_token: ContinuationToken = None,
):
    return storage.list_folder(s3, bucket, prefix, continuation_token)


@router.get("/object")
def get_object_details(s3: S3Client, bucket: BucketName, key: ObjectKey):
    head = s3.head_object(Bucket=bucket, Key=key)
    return {
        "key": key,
        "size": head["ContentLength"],
        "content_type": head.get("ContentType", ""),
        "content_encoding": head.get("ContentEncoding", ""),
        "last_modified": head["LastModified"],
        "etag": head.get("ETag", "").strip('"'),
        "user_metadata": head.get("Metadata", {}),
    }


@router.get("/preview")
def get_preview(s3: S3Client, bucket: BucketName, key: ObjectKey):
    head = s3.head_object(Bucket=bucket, Key=key)
    size = head["ContentLength"]
    if size == 0:
        return {"kind": "empty"}

    content_type = preview.effective_content_type(key, head.get("ContentType", ""))
    kind = preview.preview_kind(content_type, head.get("ContentEncoding", ""))
    if kind == "image":
        return {"kind": "image"}

    limit = preview.TEXT_PREVIEW_BYTES if kind == "text" else preview.HEX_PREVIEW_BYTES
    truncated = size > limit
    content = storage.read_first_bytes(s3, bucket, key, limit)
    text = preview.decode_text(content, truncated) if kind == "text" else preview.hex_dump(content)
    return {"kind": kind, "content": text, "truncated": truncated, "limit": limit}


@router.get("/image")
def get_image(s3: S3Client, bucket: BucketName, key: ObjectKey):
    s3_object = s3.get_object(Bucket=bucket, Key=key)
    content_type = preview.effective_content_type(key, s3_object.get("ContentType", ""))
    if content_type not in preview.IMAGE_TYPES:
        s3_object["Body"].close()
        return _error_response(415, "This object is not an image.")
    # The sandbox stops scripts in an SVG opened directly from reaching this API.
    return _stream(
        s3_object,
        content_type,
        {"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"},
    )


@router.get("/download")
def download_object(s3: S3Client, bucket: BucketName, key: ObjectKey):
    s3_object = s3.get_object(Bucket=bucket, Key=key)
    filename = key.rstrip("/").rpartition("/")[2] or "download"
    return _stream(
        s3_object,
        "application/octet-stream",
        {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}"},
    )


def _stream(s3_object: dict, content_type: str, headers: dict[str, str]) -> StreamingResponse:
    headers = {
        **headers,
        "Content-Length": str(s3_object["ContentLength"]),
        "X-Content-Type-Options": "nosniff",
    }
    content_encoding = s3_object.get("ContentEncoding", "")
    if content_encoding in preview.COMPRESSED_ENCODINGS:
        headers["Content-Encoding"] = content_encoding
    return StreamingResponse(
        storage.iterate_body(s3_object["Body"]), media_type=content_type, headers=headers
    )


def _error_response(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _handle_s3_error(_request: Request, error: ClientError | BotoCoreError) -> JSONResponse:
    return _error_response(*storage.describe_error(error))


def _handle_validation_error(_request: Request, error: RequestValidationError) -> JSONResponse:
    problems = "; ".join(
        f"{issue['loc'][-1]}: {issue['msg'].removeprefix('Value error, ')}"
        for issue in error.errors()
    )
    return _error_response(422, f"Invalid request. {problems}")


def _handle_invalid_connection(_request: Request, error: InvalidConnectionError) -> JSONResponse:
    return _error_response(422, f"These settings cannot be used. {error}")


def _handle_missing_secret(_request: Request, _error: MissingSecretError) -> JSONResponse:
    return _error_response(422, "Enter the secret access key.")


def _handle_unknown_connection(_request: Request, _error: UnknownConnectionError) -> JSONResponse:
    return _error_response(404, "This connection does not exist.")


def _handle_store_error(_request: Request, error: ConnectionStoreError) -> JSONResponse:
    return _error_response(500, str(error))


def create_app(connections: ConnectionStore) -> FastAPI:
    app = FastAPI(title="S3 browser", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.connections = connections
    # Rejecting other Host headers blocks DNS rebinding from websites.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)
    app.add_exception_handler(ClientError, _handle_s3_error)
    app.add_exception_handler(BotoCoreError, _handle_s3_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(InvalidConnectionError, _handle_invalid_connection)
    app.add_exception_handler(MissingSecretError, _handle_missing_secret)
    app.add_exception_handler(UnknownConnectionError, _handle_unknown_connection)
    app.add_exception_handler(ConnectionStoreError, _handle_store_error)
    app.include_router(router)
    app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True))
    return app


def main() -> None:
    parser = argparse.ArgumentParser(prog="s3-browser", description="Browse S3-compatible stores.")
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="address to listen on; anything but the default exposes saved connections",
    )
    parser.add_argument("--port", type=int, default=8090)
    arguments = parser.parse_args()

    app = create_app(ConnectionStore(default_store_path()))
    # Uvicorn's own startup line shows the listen address, which in Docker is
    # 0.0.0.0 and cannot be opened in a browser.
    print(f"Open http://localhost:{arguments.port}", flush=True)
    uvicorn.run(app, host=arguments.host, port=arguments.port, log_level="warning")
