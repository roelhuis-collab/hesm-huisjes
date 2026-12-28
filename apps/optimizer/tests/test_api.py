"""Tests for endpoint auth and the policy/override endpoints."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from src import main
from src.state import firestore as fs

from tests.fake_firestore import FakeFirestore

PROTECTED = [
    ("GET", "/policy", None),
    ("PUT", "/policy", {}),
    ("POST", "/chat", {"messages": [{"role": "user", "content": "hoi"}]}),
    ("POST", "/override", {"kind": "manual_off"}),
    ("DELETE", "/override", None),
    ("POST", "/learning/respond", {"accepted": True}),
]
OWNER = {"Authorization": "Bearer owner"}


@pytest.fixture
def client(fake_db: FakeFirestore, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    from firebase_admin import auth

    def verify(token: str) -> dict[str, Any]:
        tokens: dict[str, dict[str, Any]] = {"owner": {"owner": True}, "stranger": {}, "truthy": {"owner": "yes"}}
        if token not in tokens:
            raise ValueError("bad token")
        return tokens[token]

    async def no_cycle() -> str:
        return "applied"

    monkeypatch.setattr(auth, "verify_id_token", verify)
    monkeypatch.setattr(main, "_run_cycle_now", no_cycle)
    monkeypatch.setattr(main, "is_using_mock_resideo", lambda: False)
    yield TestClient(main.app)


@pytest.mark.parametrize(("method", "path", "body"), PROTECTED)
@pytest.mark.parametrize(
    ("header", "expected"),
    [(None, 401), ("Basic x", 401), ("Bearer junk", 401), ("Bearer stranger", 403), ("Bearer truthy", 403)],
)
def test_user_endpoints_reject_everyone_but_the_owner(
    client: TestClient, method: str, path: str, body: Any, header: str | None, expected: int
) -> None:
    headers = {"Authorization": header} if header else {}
    assert client.request(method, path, json=body, headers=headers).status_code == expected


def test_only_known_routes_are_public(client: TestClient) -> None:
    """A new endpoint must be added to PROTECTED or deliberately listed here."""
    routes = {
        (method, route.path)  # type: ignore[attr-defined]
        for route in main.app.routes
        if hasattr(route, "dependant")
        for method in route.methods  # type: ignore[attr-defined]
    }
    scheduler_or_public = {("GET", "/health"), ("POST", "/optimize"), ("POST", "/jobs/learning-check")}
    assert routes - scheduler_or_public == {(m, p) for m, p, _ in PROTECTED}


def test_health_reveals_only_liveness(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok", "service": "hesm-optimizer"}


def test_saving_limits_with_bands_works(client: TestClient) -> None:
    limits = client.get("/policy", headers=OWNER).json()["limits"]
    limits["living_room"] = {"min_c": 19.0, "max_c": 21.5}
    assert client.put("/policy", json={"limits": limits}, headers=OWNER).status_code == 200
    assert fs.get_policy().limits.living_room.min_c == 19.0


def test_comfort_setpoint_must_fit_the_band(client: TestClient) -> None:
    assert client.put("/policy", json={"comfort_setpoint_c": 23}, headers=OWNER).status_code == 400
    assert client.put("/policy", json={"comfort_setpoint_c": 21}, headers=OWNER).status_code == 200
    assert fs.get_policy().comfort_setpoint_c == 21


def test_control_needs_a_connected_thermostat(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    body = {"heating_control_enabled": True}
    monkeypatch.setattr(main, "is_using_mock_resideo", lambda: True)
    assert client.put("/policy", json=body, headers=OWNER).status_code == 409
    monkeypatch.setattr(main, "is_using_mock_resideo", lambda: False)
    assert client.put("/policy", json=body, headers=OWNER).status_code == 200


def test_override_refused_when_it_would_do_nothing(client: TestClient) -> None:
    assert client.post("/override", json={"kind": "holiday"}, headers=OWNER).status_code == 409
    assert client.post("/override", json={"kind": "boost_dhw"}, headers=OWNER).status_code == 422
    assert fs.get_policy().overrides == {}


def test_newest_override_replaces_and_clear_removes(client: TestClient) -> None:
    client.put("/policy", json={"heating_control_enabled": True}, headers=OWNER)
    client.post("/override", json={"kind": "holiday", "duration_hours": 24}, headers=OWNER)
    client.post("/override", json={"kind": "boost_heating", "duration_hours": 2}, headers=OWNER)
    assert list(fs.get_policy().overrides) == ["boost_heating"]
    client.delete("/override", headers=OWNER)
    assert fs.get_policy().overrides == {}
