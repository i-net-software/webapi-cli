"""Plain REST access to the Web API for transfers the MCP endpoint cannot carry.

The MCP endpoint returns response bodies as text, which corrupts binary files, and it
does not expose multipart operations. This client calls ``/api/...`` directly with the
profile's bearer token for binary downloads and multipart uploads.
"""

from __future__ import annotations

import json
import mimetypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

API_PREFIX = "/api"


class RestError(Exception):
    """HTTP error returned by a Web API REST call."""

    def __init__(self, status: int, detail: str) -> None:
        self.status = status
        self.detail = detail
        super().__init__(f"HTTP {status}: {detail}" if detail else f"HTTP {status}")


@dataclass
class Download:
    """Raw response of a download."""

    content: bytes
    content_type: str | None


def api_path(path: str) -> str:
    """Normalize a Web API path to ``/api/<path>``.

    Accepts ``ticket/1/apply``, ``/api/ticket/1/apply`` and attachment URLs as the
    server reports them, such as ``Attachments/ticket/123/456/image.png``.
    """
    clean = path.strip().lstrip("/")
    if clean.lower().startswith("api/"):
        clean = clean[4:]
    first, sep, rest = clean.partition("/")
    if first.lower() == "attachments":
        clean = "attachments" + sep + rest
    if not clean:
        raise ValueError("Empty Web API path")
    return f"{API_PREFIX}/{clean}"


def attachment_description(file: Path, attachment_type: str = "Attachment") -> dict[str, Any]:
    """Build the attachment description that ticket actions expect for an uploaded file."""
    return {
        "name": file.name,
        "lastModified": int(file.stat().st_mtime * 1000),
        "attachmentType": attachment_type,
    }


class RestClient:
    """Minimal REST client for the Web API under ``/api``."""

    def __init__(
        self,
        server_url: str,
        bearer_token: str | None = None,
        *,
        _transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = server_url.rstrip("/")
        self.bearer_token = bearer_token
        self._transport = _transport

    def download(self, path: str) -> Download:
        """GET a Web API resource and return its exact bytes."""
        response = self._request("GET", path)
        return Download(response.content, response.headers.get("content-type"))

    def upload(
        self,
        path: str,
        json_data: Any = None,
        files: list[tuple[str, Path]] | None = None,
        method: str = "POST",
    ) -> httpx.Response:
        """Send a multipart request: an optional ``json`` part plus one part per file.

        Args:
            path: Web API path, e.g. ``ticket/123/apply``.
            json_data: Request data; the server reads it from the part named ``json``.
            files: ``(part name, file)`` pairs, e.g. ``("attachment0", Path("log.txt"))``.
            method: HTTP method, POST by default.
        """
        parts: list[tuple[str, tuple[str | None, bytes, str]]] = []
        if json_data is not None:
            parts.append(("json", (None, json.dumps(json_data).encode("utf-8"), "application/json")))
        for name, file in files or []:
            media = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            parts.append((name, (file.name, file.read_bytes(), media)))
        if not parts:
            raise ValueError("Nothing to upload: pass JSON data or files")
        return self._request(method, path, files=parts)

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.bearer_token}"} if self.bearer_token else {}
        url = f"{self.base_url}{api_path(path)}"
        try:
            if self._transport is not None:
                with httpx.Client(transport=self._transport) as client:
                    response = client.request(method, url, headers=headers, timeout=300, **kwargs)
            else:
                response = httpx.request(method, url, headers=headers, timeout=300, **kwargs)
        except httpx.RequestError as exc:
            raise RestError(-1, f"request failed: {exc}") from exc
        if response.status_code >= 400:
            raise RestError(response.status_code, response.text[:800])
        return response
