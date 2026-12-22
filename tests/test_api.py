import json

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from s3_browser import storage
from s3_browser.connections import ConnectionStore
from s3_browser.server import create_app

BUCKET = "documents"


CONNECTION_FORM = {"name": "Test", "access_key_id": "test", "secret_access_key": "test-secret"}


@pytest.fixture
def store_path(tmp_path):
    return tmp_path / "s3-browser" / "connections.json"


@pytest.fixture
def app_client(store_path):
    app = create_app(ConnectionStore(store_path))
    return TestClient(app, base_url="http://127.0.0.1")


def add_connection(client: TestClient, **overrides) -> str:
    response = client.post("/api/connections", json={**CONNECTION_FORM, **overrides})
    assert response.status_code == 200, response.text
    return response.json()["id"]


@pytest.fixture
def s3():
    with mock_aws():
        client = boto3.client(
            "s3", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test"
        )
        client.create_bucket(Bucket=BUCKET)
        yield client


@pytest.fixture
def api(s3, app_client):
    app_client.params = {"connection": add_connection(app_client)}
    return app_client


def put(s3, key: str, body: bytes = b"x", **options) -> None:
    s3.put_object(Bucket=BUCKET, Key=key, Body=body, **options)


def list_page(api, **params) -> dict:
    response = api.get("/api/objects", params={"bucket": BUCKET, **params})
    assert response.status_code == 200, response.text
    return response.json()


def get_preview(api, key: str) -> dict:
    response = api.get("/api/preview", params={"bucket": BUCKET, "key": key})
    assert response.status_code == 200, response.text
    return response.json()


def test_lists_buckets(api):
    assert api.get("/api/buckets").json() == {"buckets": [BUCKET]}


def test_listing_separates_folders_from_objects_and_hides_the_folder_marker(s3, api):
    for key in ("reports/", "reports/2024/a.txt", "reports/2025/b.txt", "reports/summary.txt", "top.txt"):
        put(s3, key, b"hello")

    page = list_page(api, prefix="reports/")

    assert page["folders"] == ["reports/2024/", "reports/2025/"]
    assert [entry["key"] for entry in page["objects"]] == ["reports/summary.txt"]
    assert page["objects"][0]["size"] == 5
    assert page["objects"][0]["etag"] == "5d41402abc4b2a76b9719d911017c592"
    assert page["next_token"] is None


def test_listing_filters_by_prefix_within_a_folder(s3, api):
    for key in ("a/invoice-1", "a/invoice-2", "a/letter", "invoice-top"):
        put(s3, key)

    page = list_page(api, prefix="a/inv")

    assert [entry["key"] for entry in page["objects"]] == ["a/invoice-1", "a/invoice-2"]


def test_continuation_tokens_reach_every_object_once(s3, api, monkeypatch):
    monkeypatch.setattr(storage, "LISTING_PAGE_SIZE", 2)
    expected_keys = [f"file-{number}" for number in range(5)]
    for key in expected_keys:
        put(s3, key)

    page = list_page(api)
    pages = [page]
    while page["next_token"]:
        page = list_page(api, continuation_token=page["next_token"])
        pages.append(page)

    assert [len(page["objects"]) for page in pages] == [2, 2, 1]
    assert [entry["key"] for page in pages for entry in page["objects"]] == expected_keys


def test_object_details_include_user_metadata(s3, api):
    put(s3, "a.txt", b"hello", ContentType="text/plain", Metadata={"owner": "finance"})

    details = api.get("/api/object", params={"bucket": BUCKET, "key": "a.txt"}).json()

    assert details["content_type"] == "text/plain"
    assert details["size"] == 5
    assert details["user_metadata"] == {"owner": "finance"}


def test_text_preview_stops_at_256_kb_without_splitting_a_character(s3, api):
    put(s3, "long.txt", b"a" + "é".encode() * 200_000, ContentType="text/plain")

    preview = get_preview(api, "long.txt")

    assert preview["kind"] == "text"
    assert preview["truncated"] is True
    assert preview["content"] == "a" + "é" * (256 * 1024 // 2 - 1)


def test_json_with_a_generic_content_type_previews_as_text(s3, api):
    put(s3, "data.json", b'{"a": 1}', ContentType="binary/octet-stream")

    preview = get_preview(api, "data.json")

    assert (preview["kind"], preview["content"]) == ("text", '{"a": 1}')


def test_binary_preview_is_a_hex_dump_of_the_first_kilobyte(s3, api):
    put(s3, "blob.bin", b"\x00\x01AB" + b"\xff" * 2000)

    preview = get_preview(api, "blob.bin")
    lines = preview["content"].splitlines()

    assert (preview["kind"], preview["truncated"], len(lines)) == ("hex", True, 64)
    assert lines[0] == "00000000  00 01 41 42" + " ff" * 12 + "  ..AB" + "." * 12


def test_empty_object_preview(s3, api):
    put(s3, "empty.txt", b"")

    assert get_preview(api, "empty.txt") == {"kind": "empty"}


def test_images_are_served_inline_and_other_types_are_refused(s3, api):
    put(s3, "logo.svg", b"<svg/>", ContentType="image/svg+xml")
    put(s3, "page.html", b"<script></script>", ContentType="text/html")

    image = api.get("/api/image", params={"bucket": BUCKET, "key": "logo.svg"})
    page = api.get("/api/image", params={"bucket": BUCKET, "key": "page.html"})

    assert get_preview(api, "logo.svg") == {"kind": "image"}
    assert image.content == b"<svg/>"
    assert "sandbox" in image.headers["content-security-policy"]
    assert page.status_code == 415


def test_download_returns_the_whole_object_with_its_file_name(s3, api):
    content = bytes(range(256)) * 4096
    put(s3, "folder/résumé 1.bin", content)

    response = api.get("/api/download", params={"bucket": BUCKET, "key": "folder/résumé 1.bin"})

    assert response.content == content
    assert response.headers["content-disposition"] == (
        "attachment; filename*=UTF-8''r%C3%A9sum%C3%A9%201.bin"
    )


@pytest.mark.parametrize(
    ("endpoint", "params"),
    [
        ("objects", {"bucket": "../etc"}),
        ("objects", {"bucket": "arn:aws:s3:::documents"}),
        ("objects", {"bucket": BUCKET, "prefix": "a" * 1025}),
        ("preview", {"bucket": BUCKET, "key": ""}),
        ("preview", {"bucket": BUCKET, "key": "é" * 513}),
        ("preview", {"bucket": BUCKET, "key": "a\0b"}),
    ],
)
def test_invalid_names_are_rejected(api, endpoint, params):
    response = api.get(f"/api/{endpoint}", params=params)

    assert response.status_code == 422
    assert response.json()["error"].startswith("Invalid request.")


def test_missing_bucket_and_object_are_explained(api):
    missing_bucket = api.get("/api/objects", params={"bucket": "nowhere"})
    missing_object = api.get("/api/preview", params={"bucket": BUCKET, "key": "nothing"})

    assert (missing_bucket.status_code, missing_bucket.json()["error"]) == (
        404,
        "This bucket does not exist.",
    )
    assert missing_object.status_code == 404
    assert "does not exist" in missing_object.json()["error"]


def test_unreachable_endpoint_is_explained(app_client):
    connection = add_connection(app_client, endpoint_url="http://127.0.0.1:1")

    response = app_client.get("/api/buckets", params={"connection": connection})

    assert response.status_code == 502
    assert response.json()["error"].startswith("Cannot reach the S3 endpoint.")


def test_foreign_host_header_is_rejected(api):
    assert api.get("/api/buckets", headers={"Host": "evil.example"}).status_code == 400


def test_secret_key_is_saved_privately_and_never_returned(app_client, store_path):
    connection = add_connection(app_client)

    update = app_client.put(
        f"/api/connections/{connection}",
        json={"name": "Renamed", "access_key_id": "test", "secret_access_key": ""},
    )
    listing = app_client.get("/api/connections")

    assert [entry["name"] for entry in listing.json()] == ["Renamed"]
    assert "secret" not in update.text + listing.text
    assert ConnectionStore(store_path).get(connection).secret_access_key == "test-secret"
    assert store_path.stat().st_mode & 0o777 == 0o600


def test_each_connection_uses_its_own_settings(app_client, s3):
    working = add_connection(app_client)
    unreachable = add_connection(app_client, endpoint_url="http://127.0.0.1:1")

    statuses = [
        app_client.get("/api/buckets", params={"connection": connection}).status_code
        for connection in (working, unreachable, "unknown")
    ]

    assert statuses == [200, 502, 404]


def test_editing_a_connection_takes_effect_immediately(app_client, s3):
    connection = add_connection(app_client, endpoint_url="http://127.0.0.1:1")

    app_client.put(f"/api/connections/{connection}", json={**CONNECTION_FORM, "endpoint_url": ""})

    response = app_client.get("/api/buckets", params={"connection": connection})
    assert response.json() == {"buckets": [BUCKET]}


def test_deleted_connection_is_gone(app_client):
    kept, deleted = add_connection(app_client), add_connection(app_client)

    assert app_client.delete(f"/api/connections/{deleted}").status_code == 200

    assert [entry["id"] for entry in app_client.get("/api/connections").json()] == [kept]
    assert app_client.delete(f"/api/connections/{deleted}").status_code == 404


@pytest.mark.parametrize(
    "overrides",
    [
        {"name": " "},
        {"secret_access_key": ""},
        {"endpoint_url": "localhost:8333"},
        {"endpoint_url": "http://not a host"},
        {"region": "not a region"},
    ],
)
def test_unusable_connections_are_not_saved(app_client, overrides):
    response = app_client.post("/api/connections", json={**CONNECTION_FORM, **overrides})

    assert response.status_code == 422
    assert response.json()["error"]
    assert app_client.get("/api/connections").json() == []


def test_cross_site_form_posts_cannot_add_a_connection(app_client):
    response = app_client.post(
        "/api/connections",
        content=json.dumps(CONNECTION_FORM),
        headers={"Content-Type": "text/plain"},
    )

    assert response.status_code == 422
    assert app_client.get("/api/connections").json() == []


def test_damaged_connections_file_is_reported_and_left_alone(app_client, store_path):
    store_path.parent.mkdir()
    store_path.write_text("{broken")

    listing = app_client.get("/api/connections")
    addition = app_client.post("/api/connections", json=CONNECTION_FORM)

    assert (listing.status_code, addition.status_code) == (500, 500)
    assert "not a valid connections file" in listing.json()["error"]
    assert store_path.read_text() == "{broken"
