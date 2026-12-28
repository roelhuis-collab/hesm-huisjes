"""Tests for the cycle: honest data in, safe thermostat commands out."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from src.connectors.openmeteo import HourlyForecast
from src.connectors.resideo import ResideoStatus
from src.optimizer import cycle
from src.optimizer.heating import PricePoint
from src.optimizer.policy import Policy
from src.state import firestore as fs
from src.state.models import HeatingControl

from tests.fake_firestore import FakeFirestore

NOW = datetime(2027, 1, 11, 0, 0, tzinfo=UTC)
ENV = (
    "RESIDEO_CLIENT_ID", "RESIDEO_CLIENT_SECRET", "RESIDEO_REFRESH_TOKEN", "ZONNEPLAN_ACCESS_TOKEN",
    "WEHEAT_REFRESH_TOKEN", "GROWATT_USERNAME", "HOMEWIZARD_BASE_URL", "SHELLY_AUTH_KEY",
)


class Thermostat:
    """Stateful stand-in for the real thermostat."""

    def __init__(self) -> None:
        self.setpoint = 20.5
        self.mode = "Heat"
        self.fail = False
        self.writes: list[tuple[float, datetime | None]] = []
        self.released = 0

    async def get_status(self) -> ResideoStatus:
        return ResideoStatus(
            captured_at=NOW, indoor_temp_c=20.5, setpoint_c=self.setpoint,
            humidity_pct=45.0, is_heating=False, mode=self.mode,
        )

    async def set_setpoint(self, target_c: float, hold_until: datetime | None = None) -> None:
        if self.fail:
            raise RuntimeError("honeywell down")
        self.setpoint = target_c
        self.writes.append((target_c, hold_until))

    async def resume_schedule(self) -> None:
        self.released += 1

    async def aclose(self) -> None:
        return None


@pytest.fixture(autouse=True)
def feeds(fake_db: FakeFirestore, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Real-shaped price and weather feeds: expensive now, cheap in five hours."""
    for name in ENV:
        monkeypatch.delenv(name, raising=False)
    hourly = [0.45] * 5 + [0.15] * 7 + [0.25] * 24

    async def prices(_: Any) -> list[PricePoint]:
        return [PricePoint(NOW + timedelta(minutes=15 * i), hourly[i // 4]) for i in range(len(hourly) * 4)]

    async def weather() -> list[HourlyForecast]:
        return [
            HourlyForecast(
                timestamp_utc=(NOW + timedelta(hours=h)).replace(tzinfo=None),
                temperature_c=3.0 + h, cloud_cover_pct=50, pv_estimate_w=0,
            )
            for h in range(48)
        ]

    monkeypatch.setattr(cycle, "_read_prices", prices)
    monkeypatch.setattr(cycle, "_read_weather", weather)
    yield


@pytest.fixture
def thermostat(monkeypatch: pytest.MonkeyPatch) -> Thermostat:
    device = Thermostat()
    monkeypatch.setattr(cycle, "is_using_mock_resideo", lambda: False)
    monkeypatch.setattr(cycle, "resideo_client", lambda: device)
    return device


def _policy(**kwargs: Any) -> None:
    fs.save_policy(Policy(**{"heating_control_enabled": True, **kwargs}))


def _override(kind: str, at: datetime, hours: float) -> dict[str, Any]:
    return {kind: {"duration_hours": hours, "set_at": at.isoformat()}}


# --- honest data -------------------------------------------------------------


async def test_without_devices_nothing_is_invented(fake_db: FakeFirestore) -> None:
    decision = await cycle.run_cycle(NOW)

    view = fs.get_live_view()
    assert view is not None
    s = view.state
    assert [s.pv_power, s.house_load, s.hp_power, s.boiler_temp, s.indoor_temp, s.dompelaar_on] == [None] * 6
    assert s.price_eur_kwh == 0.45
    assert decision.status == "advice_no_thermostat"
    assert view.indoor_assumed is True
    assert view.sources["resideo"].status == "not_connected"
    assert view.sources["energyzero"].status == "ok"
    # No device measured anything: no learning sample and no surplus advice.
    assert fs.count_state_samples(since=NOW - timedelta(days=1)) == 0
    assert fake_db.collection(fs.DISPOSITION_DECISIONS_COLLECTION).stream() == []


async def test_outdoor_temperature_is_for_the_current_hour() -> None:
    await cycle.run_cycle(NOW + timedelta(hours=4, minutes=20))
    view = fs.get_live_view()
    assert view is not None and view.state.outdoor_temp == 7.0


async def test_failing_source_is_reported_not_hidden(
    thermostat: Thermostat, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def boom() -> ResideoStatus:
        raise RuntimeError("secret detail")

    monkeypatch.setattr(thermostat, "get_status", boom)
    _policy()
    decision = await cycle.run_cycle(NOW)
    view = fs.get_live_view()
    assert view is not None
    assert view.sources["resideo"].model_dump() == {"status": "error", "detail": "RuntimeError"}
    assert decision.status == "advice_no_thermostat"
    assert thermostat.writes == []


async def test_missing_prices_hold_comfort_temperature(
    thermostat: Thermostat, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def none(_: Any) -> list[PricePoint]:
        return []

    monkeypatch.setattr(cycle, "_read_prices", none)
    _policy()
    decision = await cycle.run_cycle(NOW)
    assert decision.setpoint_c == 20.5
    assert "Geen bruikbare prijzen" in decision.reason


# --- control -----------------------------------------------------------------


async def test_control_is_off_by_default(thermostat: Thermostat) -> None:
    decision = await cycle.run_cycle(NOW)
    assert decision.status == "advice_disabled"
    assert thermostat.writes == []
    assert fs.count_state_samples(since=NOW - timedelta(days=1)) == 1


async def test_enabled_control_writes_with_expiry(thermostat: Thermostat) -> None:
    _policy()
    decision = await cycle.run_cycle(NOW)
    assert (decision.status, decision.tag) == ("applied", "COAST")
    assert thermostat.writes == [(decision.setpoint_c, NOW + cycle.HOLD_DURATION)]
    assert decision.setpoint_c is not None and 19.5 <= decision.setpoint_c < 20.5


async def test_setpoint_does_not_ratchet_and_hold_is_renewed(thermostat: Thermostat) -> None:
    """The old code added its offset to the current setpoint every cycle."""
    _policy()
    for i in range(6):
        assert (await cycle.run_cycle(NOW + timedelta(minutes=15 * i))).status == "applied"
    targets = [t for t, _ in thermostat.writes]
    assert len(set(targets)) == 1
    assert 2 <= len(targets) <= 3  # first write plus renewals, not one per cycle
    last_expiry = thermostat.writes[-1][1]
    assert last_expiry is not None and last_expiry > NOW + timedelta(minutes=75)


async def test_target_is_clamped_to_layer1(thermostat: Thermostat) -> None:
    _policy()
    policy = fs.get_policy()
    await cycle._apply_heating(30.0, policy=policy, overrides={}, reading=await thermostat.get_status(), now=NOW)
    assert thermostat.writes[0][0] == policy.limits.living_room.max_c


async def test_never_switches_heating_on_when_thermostat_is_off(thermostat: Thermostat) -> None:
    thermostat.mode = "Off"
    _policy()
    assert (await cycle.run_cycle(NOW)).status == "thermostat_not_heating"
    assert thermostat.writes == []


async def test_manual_change_pauses_then_resumes(thermostat: Thermostat) -> None:
    _policy()
    await cycle.run_cycle(NOW)
    thermostat.setpoint = 21.5
    writes = len(thermostat.writes)

    assert (await cycle.run_cycle(NOW + timedelta(minutes=15))).status == "paused_manual"
    assert (await cycle.run_cycle(NOW + timedelta(hours=3))).status == "paused_manual"
    assert len(thermostat.writes) == writes
    assert (await cycle.run_cycle(NOW + timedelta(hours=4, minutes=30))).status == "applied"


async def test_failed_write_is_reported_and_not_seen_as_manual_change(thermostat: Thermostat) -> None:
    _policy()
    thermostat.fail = True
    assert (await cycle.run_cycle(NOW)).status == "write_failed"
    assert fs.get_heating_control() == HeatingControl()
    thermostat.fail = False
    thermostat.setpoint = 19.5
    assert (await cycle.run_cycle(NOW + timedelta(minutes=15))).status == "applied"


async def test_switching_control_off_releases_the_thermostat_once(thermostat: Thermostat) -> None:
    _policy()
    await cycle.run_cycle(NOW)
    _policy(heating_control_enabled=False)
    for i in (1, 2):
        assert (await cycle.run_cycle(NOW + timedelta(minutes=15 * i))).status == "advice_disabled"
    assert thermostat.released == 1


# --- overrides ---------------------------------------------------------------


async def test_boost_applies_and_expires(thermostat: Thermostat) -> None:
    _policy(overrides=_override("boost_heating", NOW, 2))
    boosted = await cycle.run_cycle(NOW + timedelta(minutes=1))
    assert (boosted.tag, thermostat.setpoint) == ("OVERRIDE", 21.5)
    after = await cycle.run_cycle(NOW + timedelta(hours=2, minutes=1))
    assert after.tag != "OVERRIDE"
    assert thermostat.setpoint < 21.5


async def test_holiday_uses_band_minimum(thermostat: Thermostat) -> None:
    _policy(overrides=_override("holiday", NOW, 24 * 7))
    await cycle.run_cycle(NOW)
    assert thermostat.setpoint == 19.5


async def test_manual_off_never_expires_and_releases(thermostat: Thermostat) -> None:
    _policy()
    await cycle.run_cycle(NOW)
    _policy(overrides=_override("manual_off", NOW, 0))
    assert (await cycle.run_cycle(NOW + timedelta(minutes=20))).status == "off_by_user"
    assert (await cycle.run_cycle(NOW + timedelta(days=30))).status == "off_by_user"
    assert thermostat.released == 1
