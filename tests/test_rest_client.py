"""Tests for webapi_cli.rest_client."""

from __future__ import annotations

import json
import os
from email.parser import BytesParser
from email.policy import HTTP

import httpx
import pytest

from webapi_cli.rest_client import RestClient, RestError, api_path, attachment_description

PNG = b"\x89PNG\r\n\x1a\n\x00\xff\xfe binary \x80\x81"


class MockTransport(httpx.BaseTransport):
    def __init__(self, handler):
        self._handler = handler
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.requests.append(request)
        return self._handler(request)


def _client(handler):
    transport = MockTransport(handler)
    return RestClient("https://example.com/", "tok", _transport=transport), transport


def _multipart_parts(request: httpx.Request) -> dict[str, tuple[str | None, str, bytes]]:
    """Return part name -> (filename, content type, payload)."""
    raw = b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n" + request.content
    message = BytesParser(policy=HTTP).parsebytes(raw)
    parts = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        parts[name] = (part.get_filename(), part.get_content_type(), part.get_payload(decode=True))
    return parts


# ------------------------------------------------------------------
# api_path
# ------------------------------------------------------------------

@pytest.mark.parametrize("given, expected", [
    ("ticket/1/apply", "/api/ticket/1/apply"),
    ("/api/ticket/1/apply", "/api/ticket/1/apply"),
    ("Attachments/ticket/123/456/image.png", "/api/attachments/ticket/123/456/image.png"),
    ("/API/attachments/x.png", "/api/attachments/x.png"),
])
def test_api_path_normalizes(given, expected):
    assert api_path(given) == expected


def test_api_path_rejects_empty():
    with pytest.raises(ValueError):
        api_path("/api/")


# ------------------------------------------------------------------
# download
# ------------------------------------------------------------------

def test_download_returns_exact_bytes_with_bearer_token():
    client, transport = _client(lambda request: httpx.Response(200, content=PNG, headers={"content-type": "image/png"}))

    result = client.download("Attachments/ticket/1/2/image.png")

    assert result.content == PNG
    assert result.content_type == "image/png"
    request = transport.requests[0]
    assert request.method == "GET"
    assert request.url == "https://example.com/api/attachments/ticket/1/2/image.png"
    assert request.headers["authorization"] == "Bearer tok"


def test_download_raises_on_http_error():
    client, _ = _client(lambda request: httpx.Response(404, text="not found"))

    with pytest.raises(RestError) as error:
        client.download("attachments/missing.png")

    assert error.value.status == 404
    assert "not found" in error.value.detail


# ------------------------------------------------------------------
# upload
# ------------------------------------------------------------------

def test_upload_sends_json_part_and_files(tmp_path):
    packet = tmp_path / "packet.json"
    packet.write_bytes(b'{"id":"x"}')
    image = tmp_path / "shot.png"
    image.write_bytes(PNG)
    client, transport = _client(lambda request: httpx.Response(200, json=4711))

    data = {"actionId": "8", "text": "Packet", "attachments": [attachment_description(packet), attachment_description(image)]}
    response = client.upload("ticket/123/apply", data, [("attachment0", packet), ("attachment1", image)])

    assert response.json() == 4711
    request = transport.requests[0]
    assert request.method == "POST"
    assert request.url == "https://example.com/api/ticket/123/apply"
    parts = _multipart_parts(request)
    assert json.loads(parts["json"][2]) == data
    assert parts["json"][1] == "application/json"
    assert parts["attachment0"] == ("packet.json", "application/json", b'{"id":"x"}')
    assert parts["attachment1"] == ("shot.png", "image/png", PNG)


def test_upload_requires_content():
    client, _ = _client(lambda request: httpx.Response(200))

    with pytest.raises(ValueError):
        client.upload("ticket/1/apply")


def test_attachment_description_uses_name_and_mtime(tmp_path):
    file = tmp_path / "log.txt"
    file.write_text("x")
    os.utime(file, (1_700_000_000, 1_700_000_000))

    assert attachment_description(file) == {
        "name": "log.txt",
        "lastModified": 1_700_000_000_000,
        "attachmentType": "Attachment",
    }
