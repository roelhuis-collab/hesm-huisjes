"""Tests for the pure heating planner."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from src.optimizer.heating import (
    HeatingPlan,
    OutdoorPoint,
    PricePoint,
    ThermalModel,
    all_in_price,
    plan_heating,
)
from src.optimizer.policy import Strategy, StrategyWeights, TempBand

NOW = datetime(2027, 1, 11, 0, 0, tzinfo=UTC)
BAND = TempBand(19.5, 22.0)


def _prices(hourly: list[float], start: datetime = NOW) -> list[PricePoint]:
    return [
        PricePoint(start + timedelta(hours=h, minutes=15 * q), price)
        for h, price in enumerate(hourly)
        for q in range(4)
    ]


def _plan(
    hourly: list[float],
    *,
    now: datetime = NOW,
    outdoor: float = 3.0,
    strategy: Strategy = Strategy.MAX_SAVING,
    band: TempBand = BAND,
    comfort: float = 20.5,
    indoor: float = 20.5,
) -> HeatingPlan:
    return plan_heating(
        now=now,
        indoor_c=indoor,
        comfort_setpoint_c=comfort,
        band=band,
        weights=StrategyWeights.from_preset(strategy),
        prices=_prices(hourly),
        outdoor=[OutdoorPoint(NOW + timedelta(hours=h), outdoor) for h in range(48)],
    )


CHEAP_THEN_EXPENSIVE = [0.15] * 6 + [0.45] * 6 + [0.25] * 12
EXPENSIVE_THEN_CHEAP = [0.45] * 5 + [0.15] * 7 + [0.25] * 12


def test_preheats_before_an_expensive_block() -> None:
    plan = _plan(CHEAP_THEN_EXPENSIVE)
    before_peak = plan.slots[5]
    assert before_peak.setpoint_c > 20.5
    assert before_peak.expected_indoor_c > 20.7
    assert min(s.setpoint_c for s in plan.slots[6:12]) <= 20.5
    assert plan.expected_saving_eur is not None and plan.expected_saving_eur > 0


def test_coasts_now_when_cheap_hours_are_coming() -> None:
    plan = _plan(EXPENSIVE_THEN_CHEAP)
    assert min(s.setpoint_c for s in plan.slots[:5]) < 20.5
    assert min(s.expected_indoor_c for s in plan.slots[:5]) < 20.4


def test_flat_price_keeps_comfort_temperature() -> None:
    plan = _plan([0.25] * 24)
    assert {s.setpoint_c for s in plan.slots[:18]} == {20.5}
    assert plan.tag == "NORMAL"


def test_comfort_first_shifts_less_than_max_saving() -> None:
    def swing(strategy: Strategy) -> float:
        temps = [s.expected_indoor_c for s in _plan(CHEAP_THEN_EXPENSIVE, strategy=strategy).slots]
        return max(abs(t - 20.5) for t in temps)

    assert swing(Strategy.COMFORT_FIRST) < swing(Strategy.MAX_SAVING)


@pytest.mark.parametrize("hourly", [CHEAP_THEN_EXPENSIVE, EXPENSIVE_THEN_CHEAP, [-0.5] * 12 + [0.9] * 12])
def test_setpoints_never_leave_the_layer1_band(hourly: list[float]) -> None:
    for band in (BAND, TempBand(20.0, 21.0)):
        assert all(band.contains(s.setpoint_c) for s in _plan(hourly, band=band).slots)


def test_comfort_setpoint_outside_band_is_clamped() -> None:
    assert _plan([0.25] * 24, comfort=25.0).comfort_setpoint_c == 22.0


def test_no_saving_when_it_is_warm_outside() -> None:
    plan = _plan(CHEAP_THEN_EXPENSIVE, outdoor=22.0)
    assert plan.tag == "NORMAL"
    assert plan.expected_saving_eur == 0.0


def test_too_few_prices_falls_back_to_comfort() -> None:
    plan = _plan([0.1, 0.5])
    assert (plan.tag, plan.setpoint_c, plan.slots) == ("NORMAL", 20.5, [])


def test_horizon_stops_at_a_gap_instead_of_guessing() -> None:
    prices = [p for p in _prices([0.2] * 24) if p.start != NOW + timedelta(hours=8, minutes=30)]
    plan = plan_heating(
        now=NOW, indoor_c=20.5, comfort_setpoint_c=20.5, band=BAND, weights=StrategyWeights(),
        prices=prices, outdoor=[OutdoorPoint(NOW + timedelta(hours=h), 3.0) for h in range(48)],
    )
    assert len(plan.slots) == 8


def test_first_slot_is_the_rest_of_the_current_hour() -> None:
    plan = _plan([0.2] * 24, now=NOW + timedelta(hours=2, minutes=37))
    assert plan.slots[0].start == NOW + timedelta(hours=2, minutes=30)
    assert plan.slots[0].hours == 0.5
    assert plan.slots[1].start == NOW + timedelta(hours=3)


def test_naive_now_is_rejected() -> None:
    with pytest.raises(ValueError):
        _plan([0.2] * 24, now=datetime(2027, 1, 11))


def test_model_holds_setpoint_and_uses_less_power_when_milder() -> None:
    model = ThermalModel()
    end, cold = model.step(20.5, 20.5, -5.0, 1.0)
    _, mild = model.step(20.5, 20.5, 10.0, 1.0)
    assert end == pytest.approx(20.5)
    assert cold > mild > 0


def test_all_in_price_adds_vat_to_the_spot_only() -> None:
    assert all_in_price(0.10, 0.025, 0.1316) == pytest.approx(0.2776)
