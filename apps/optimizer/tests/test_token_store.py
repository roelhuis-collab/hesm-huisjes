"""Tests for writing rotated refresh tokens back."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from src.connectors.resideo import _RealResideoClient
from src.state import token_store


class _Response:
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> dict[str, Any]:
        return self._body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(str(self.status_code))


class _Session:
    def __init__(self, add_status: int = 200) -> None:
        self.add_status = add_status
        self.posts: list[tuple[str, Any]] = []

    def get(self, url: str, timeout: int) -> _Response:
        return _Response(200, {"name": "projects/1/secrets/s/versions/4"})

    def post(self, url: str, json: Any, timeout: int) -> _Response:
        self.posts.append((url, json))
        return _Response(self.add_status, {"name": "projects/1/secrets/s/versions/5"})


def test_adds_new_version_then_destroys_the_old(monkeypatch: pytest.MonkeyPatch) -> None:
    session = _Session()
    monkeypatch.setenv("GCP_PROJECT", "p")
    monkeypatch.setattr(token_store, "_session", lambda: session)
    token_store.rotation_saver("s")("new-token")
    (add_url, add_body), (destroy_url, _) = session.posts
    assert add_url.endswith("projects/p/secrets/s:addVersion")
    assert base64.b64decode(add_body["payload"]["data"]) == b"new-token"
    assert destroy_url.endswith("versions/4:destroy")


def test_keeps_the_old_version_when_adding_fails(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    session = _Session(add_status=403)
    monkeypatch.setenv("GCP_PROJECT", "p")
    monkeypatch.setattr(token_store, "_session", lambda: session)
    token_store.rotation_saver("s")("new-token")  # must not raise
    assert len(session.posts) == 1
    assert "new-token" not in caplog.text


async def test_resideo_reports_only_real_rotations() -> None:
    from tests.test_resideo_connector import _token_handler

    saved: list[str] = []
    client = _RealResideoClient(
        "cid", "sec", "rt", token_transport=_token_handler({}), on_token_rotated=saved.append
    )
    await client._ensure_token()
    await client._ensure_token()
    assert len(saved) == 1 and saved[0] != "rt"
