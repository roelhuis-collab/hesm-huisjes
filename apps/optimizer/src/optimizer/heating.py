"""
Heating planner — decide the thermostat setpoint for the coming day.

The house is a slow battery: warming it 1 °C while power is cheap means the
heat pump can idle while power is expensive. This module picks a setpoint
per hour that minimises electricity cost plus a discomfort penalty, using
dynamic programming over a one-node thermal model.

    C * dT/dt = Q_heatpump - UA * (T_in - gains - T_out)

Pure functions only: no I/O, no clock, no Firestore. ``cycle.py`` supplies the
inputs and decides whether the result may be sent to the thermostat.

The thermal parameters are ESTIMATES (see ``ThermalModel``), so
``expected_saving_eur`` is a model estimate and never a measurement.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

from src.optimizer.policy import StrategyWeights, TempBand

HeatingTag = Literal["BOOST", "COAST", "NORMAL"]

MAX_HORIZON_HOURS = 36
MIN_HORIZON_HOURS = 3.0
SETPOINT_STEP_C = 0.5
MAX_DEVIATION_C = 1.5

VAT_RATE = 0.21

_GRID_MIN_C = 14.0
_GRID_MAX_C = 26.0
_GRID_STEP_C = 0.05
_GRID_N = round((_GRID_MAX_C - _GRID_MIN_C) / _GRID_STEP_C) + 1

# EUR per K² per hour at equal cost/comfort weights. Tuned so MAX_SAVING
# shifts on a normal day-ahead spread and COMFORT_FIRST practically doesn't.
_COMFORT_EUR_PER_K2H = 0.12
# Too warm is less of a nuisance than too cold.
_OVERHEAT_FACTOR = 0.5
# Tie-breaker: prefer the setpoint nearest the comfort temperature.
_TIE_EUR_PER_K = 1e-5


@dataclass(frozen=True)
class ThermalModel:
    """Estimated house + heat pump behaviour. Replace once measured.

    ``ua_kw_per_k`` follows from ~15.800 kWh/yr heat demand (site.config.ts)
    minus hot water, over ~2.700 degree days. ``capacity_kwh_per_k`` assumes a
    masonry house with underfloor heating.
    """

    ua_kw_per_k: float = 0.20
    capacity_kwh_per_k: float = 9.0
    gains_k: float = 2.5
    max_thermal_kw: float = 8.0

    def loss_kw(self, indoor_c: float, outdoor_c: float) -> float:
        return self.ua_kw_per_k * (indoor_c - self.gains_k - outdoor_c)

    def cop(self, outdoor_c: float, thermal_kw: float) -> float:
        """COP falls when it is cold outside and when the pump works harder."""
        seasonal = min(5.5, max(2.0, 4.2 + 0.08 * (outdoor_c - 7.0)))
        return seasonal * (1.0 - 0.15 * thermal_kw / self.max_thermal_kw)

    def step(
        self, indoor_c: float, setpoint_c: float, outdoor_c: float, hours: float
    ) -> tuple[float, float]:
        """Simulate one slot. Returns ``(indoor at end, electric kWh)``."""
        loss = self.loss_kw(indoor_c, outdoor_c)
        wanted = self.capacity_kwh_per_k * (setpoint_c - indoor_c) / hours + loss
        thermal = min(self.max_thermal_kw, max(0.0, wanted))
        end = indoor_c + (thermal - loss) * hours / self.capacity_kwh_per_k
        return end, thermal * hours / self.cop(outdoor_c, thermal)


@dataclass(frozen=True)
class PricePoint:
    """All-in import price for one quarter. ``start`` is timezone-aware."""

    start: datetime
    eur_kwh: float


@dataclass(frozen=True)
class OutdoorPoint:
    start: datetime
    temperature_c: float


@dataclass(frozen=True)
class PlanSlot:
    start: datetime
    hours: float
    price_eur_kwh: float
    outdoor_c: float
    setpoint_c: float
    expected_indoor_c: float


@dataclass(frozen=True)
class HeatingPlan:
    tag: HeatingTag
    setpoint_c: float
    comfort_setpoint_c: float
    slots: list[PlanSlot] = field(default_factory=list)
    expected_saving_eur: float | None = None


def all_in_price(spot_ex_vat: float, markup_incl_vat: float, tax_incl_vat: float) -> float:
    """Consumer price: day-ahead spot plus VAT, supplier markup and energy tax."""
    return spot_ex_vat * (1.0 + VAT_RATE) + markup_incl_vat + tax_incl_vat


def comfort_only_plan(comfort_setpoint_c: float, band: TempBand) -> HeatingPlan:
    """Fallback without usable prices or weather: simply hold the comfort temperature."""
    base = band.clamp(comfort_setpoint_c)
    return HeatingPlan(tag="NORMAL", setpoint_c=base, comfort_setpoint_c=base)


def plan_heating(
    *,
    now: datetime,
    indoor_c: float,
    comfort_setpoint_c: float,
    band: TempBand,
    weights: StrategyWeights,
    prices: list[PricePoint],
    outdoor: list[OutdoorPoint],
    model: ThermalModel | None = None,
) -> HeatingPlan:
    """Return the cheapest acceptable setpoint schedule from ``now`` onwards."""
    model = model or ThermalModel()
    base = band.clamp(comfort_setpoint_c)
    slots = _build_slots(now, prices, outdoor)
    if sum(s[1] for s in slots) < MIN_HORIZON_HOURS:
        return comfort_only_plan(comfort_setpoint_c, band)

    options = _setpoint_options(base, band)
    comfort_eur = _COMFORT_EUR_PER_K2H * weights.comfort / max(weights.cost, 0.01)

    total_hours = sum(hours for _, hours, _, _ in slots)
    mean_price = sum(price * hours for _, hours, price, _ in slots) / total_hours
    mean_outdoor = sum(out * hours for _, hours, _, out in slots) / total_hours
    # Heat left in the house at the end is worth what it costs to replace.
    # No heating demand means leftover heat has no value.
    demand_kw = max(0.0, model.loss_kw(base, mean_outdoor))
    eur_per_k = (
        model.capacity_kwh_per_k * max(0.0, mean_price) / model.cop(mean_outdoor, demand_kw)
        if demand_kw > 0
        else 0.0
    )

    # What one hour at 1 K below comfort saves purely through lower heat loss.
    # Charged back below, so the planner shifts heat in time instead of just
    # quietly running the house colder.
    colder_eur_per_kh = eur_per_k * model.ua_kw_per_k / model.capacity_kwh_per_k

    def terminal(temp: float) -> float:
        return eur_per_k * (base - temp)

    def discomfort(temp: float, hours: float) -> float:
        delta = temp - base
        factor = _OVERHEAT_FACTOR if delta > 0 else 1.0
        return (comfort_eur * factor * delta * delta + colder_eur_per_kh * max(0.0, -delta)) * hours

    value = [terminal(_GRID_MIN_C + i * _GRID_STEP_C) for i in range(_GRID_N)]
    values = [value]
    for _, hours, price, out in reversed(slots):
        following = value
        value = [
            min(
                _slot_cost(model, _GRID_MIN_C + i * _GRID_STEP_C, sp, out, hours, price, base,
                           discomfort, following)
                for sp in options
            )
            for i in range(_GRID_N)
        ]
        values.append(value)
    values.reverse()  # values[k] = cost-to-go at the start of slot k

    temp = indoor_c
    cost = 0.0
    planned: list[PlanSlot] = []
    for k, (start, hours, price, out) in enumerate(slots):
        best = min(
            options,
            key=lambda sp, t=temp, h=hours, p=price, o=out, nxt=values[k + 1]: _slot_cost(  # type: ignore[misc]
                model, t, sp, o, h, p, base, discomfort, nxt
            ),
        )
        temp, kwh = model.step(temp, best, out, hours)
        cost += kwh * price
        planned.append(PlanSlot(start, hours, price, out, best, temp))
    cost += terminal(temp)

    reference_temp = indoor_c
    reference = 0.0
    for _, hours, price, out in slots:
        reference_temp, kwh = model.step(reference_temp, base, out, hours)
        reference += kwh * price
    reference += terminal(reference_temp)

    first = planned[0].setpoint_c
    tag: HeatingTag = "BOOST" if first > base else "COAST" if first < base else "NORMAL"
    return HeatingPlan(
        tag=tag,
        setpoint_c=first,
        comfort_setpoint_c=base,
        slots=planned,
        expected_saving_eur=round(max(0.0, reference - cost), 2),
    )


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _slot_cost(  # type: ignore[no-untyped-def]
    model: ThermalModel,
    temp: float,
    setpoint: float,
    outdoor: float,
    hours: float,
    price: float,
    base: float,
    discomfort,
    following: list[float],
) -> float:
    end, kwh = model.step(temp, setpoint, outdoor, hours)
    return float(
        kwh * price
        + discomfort(end, hours)
        + abs(setpoint - base) * _TIE_EUR_PER_K
        + _interpolate(following, end)
    )


def _interpolate(values: list[float], temp: float) -> float:
    pos = min(_GRID_N - 1.0, max(0.0, (temp - _GRID_MIN_C) / _GRID_STEP_C))
    low = min(int(pos), _GRID_N - 2)
    frac = pos - low
    return values[low] * (1.0 - frac) + values[low + 1] * frac


def _setpoint_options(base: float, band: TempBand) -> list[float]:
    steps = round(MAX_DEVIATION_C / SETPOINT_STEP_C)
    return [
        sp
        for i in range(-steps, steps + 1)
        if band.contains(sp := round(base + i * SETPOINT_STEP_C, 2))
    ]


def _build_slots(
    now: datetime, prices: list[PricePoint], outdoor: list[OutdoorPoint]
) -> list[tuple[datetime, float, float, float]]:
    """Merge quarter prices into clock-hour slots; the first slot starts at ``now``.

    Stops at the first gap so a hole in the feed never becomes an invented price.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    now = now.astimezone(UTC)
    by_start = {p.start.astimezone(UTC): p.eur_kwh for p in prices}
    temps = {o.start.astimezone(UTC): o.temperature_c for o in outdoor}

    quarter = now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0)
    hour = now.replace(minute=0, second=0, microsecond=0)
    slots: list[tuple[datetime, float, float, float]] = []
    for _ in range(MAX_HORIZON_HOURS):
        end = hour + timedelta(hours=1)
        found: list[float] = []
        while quarter < end and quarter in by_start:
            found.append(by_start[quarter])
            quarter += timedelta(minutes=15)
        temp = temps.get(hour)
        if quarter < end or not found or temp is None or not math.isfinite(temp):
            break
        slots.append((end - timedelta(minutes=15 * len(found)), len(found) / 4, sum(found) / len(found), temp))
        hour = end
    return slots
