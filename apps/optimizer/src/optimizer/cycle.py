"""
The 15-minute optimizer cycle, end-to-end.

This module is the only place that orchestrates state-gathering, planning,
applying and persisting. ``main.py`` calls ``run_cycle()``.

Flow
----
  read policy
  └─► read every *connected* source in parallel (no mocks, ever)
       └─► plan the thermostat for the next day (``optimizer.heating``)
            └─► apply the setpoint, if control is on and it is safe
                 └─► persist live view, decision and measurements

Rules that protect the house
----------------------------
* A source without credentials is skipped and reported as ``not_connected``.
  Missing values stay ``None``.
* The thermostat is only written when Roel enabled control, a real reading
  exists, and the thermostat itself is in Heat mode.
* Every setpoint is clamped to the living-room band and carries an expiry, so
  the thermostat falls back to its own schedule if HESM stops.
* A manual change on the thermostat pauses HESM for a few hours.
"""

from __future__ import annotations

import logging
import os
from asyncio import gather
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from src.connectors.base import ConnectorError
from src.connectors.energyzero import EnergyZeroClient
from src.connectors.growatt import growatt_client, is_using_mock_growatt
from src.connectors.homewizard import HomeWizardP1Client, P1MeterReading
from src.connectors.openmeteo import HourlyForecast, OpenMeteoClient
from src.connectors.resideo import ResideoStatus, is_using_mock_resideo, resideo_client
from src.connectors.weheat import is_using_mock_weheat, weheat_client
from src.connectors.zonneplan import ZonneplanStatus, is_using_mock_zonneplan, zonneplan_client
from src.optimizer.dispositie import (
    SITE_CONFIG_DEFAULT,
    TARIFF,
    DispositionAllocation,
    DispositionDecision,
    EngineConfig,
    EngineState,
    decide,
    regime_for,
)
from src.optimizer.dispositie_providers import (
    DEFAULT_P1_MAX_AGE_SECONDS,
    EnergyZeroSpotPriceProvider,
    build_loads_for_interval,
    build_surplus_snapshot,
)
from src.optimizer.heating import (
    HeatingPlan,
    OutdoorPoint,
    PricePoint,
    all_in_price,
    comfort_only_plan,
    plan_heating,
)
from src.optimizer.policy import Policy, Strategy, StrategyWeights
from src.state.firestore import (
    get_cum_ytd_teruglevering,
    get_heating_control,
    get_policy,
    save_decision,
    save_disposition_decision,
    save_heating_control,
    save_live_view,
    save_state_snapshot,
)
from src.state.models import (
    ControlStatus,
    Decision,
    DecisionTag,
    HeatingControl,
    HeatingSlot,
    LiveView,
    SourceStatus,
    SystemState,
)

log = logging.getLogger(__name__)

_LOCAL_TZ = ZoneInfo("Europe/Amsterdam")

SETPOINT_EPSILON_C = 0.15               # smaller differences are not worth an API call
MANUAL_CHANGE_C = 0.3                   # reading differs this much from our command = someone turned it
MANUAL_PAUSE = timedelta(hours=4)
HOLD_DURATION = timedelta(minutes=75)   # survives a few missed cycles, then the schedule returns
HOLD_RENEW_BEFORE = timedelta(minutes=35)
MIN_TIME_BETWEEN_CHANGES = timedelta(minutes=30)
WRITE_SETTLE_TIME = timedelta(minutes=5)
TOMORROW_PUBLISHED_FROM_HOUR = 13


# ---------------------------------------------------------------------------
# Phase 1 — read every connected source in parallel
# ---------------------------------------------------------------------------


async def _read_client(factory: Callable[[], Any]) -> Any:
    client = factory()
    try:
        return await client.get_status()
    finally:
        await client.aclose()


async def _read_homewizard() -> P1MeterReading:
    async with HomeWizardP1Client.from_env() as hw:
        return await hw.get_measurement()


async def _read_weather() -> list[HourlyForecast]:
    async with OpenMeteoClient.from_env() as client:
        return await client.get_forecast(48)


async def _read_prices(now: datetime) -> list[PricePoint]:
    """Quarter prices for today, plus tomorrow once the auction can be published."""
    local = now.astimezone(_LOCAL_TZ)
    async with EnergyZeroClient.from_env() as client:
        quarters = list(await client.get_quarter_prices(local.date()))
        if local.hour >= TOMORROW_PUBLISHED_FROM_HOUR:
            try:
                quarters += await client.get_quarter_prices(local.date() + timedelta(days=1))
            except ConnectorError as exc:
                log.warning("cycle: prices for tomorrow unavailable: %s", exc)
    return [
        PricePoint(
            start=q.start_utc,
            eur_kwh=all_in_price(
                q.spot_eur_kwh,
                TARIFF.inkoopvergoeding_eur_per_kwh,
                TARIFF.energy_tax_eur_per_kwh,
            ),
        )
        for q in quarters
    ]


async def _gather_all(now: datetime) -> tuple[dict[str, Any], dict[str, SourceStatus]]:
    """Return ``(readings, source status)``. A missing reading is ``None``."""
    readers: dict[str, Callable[[], Awaitable[Any]] | None] = {
        "energyzero": lambda: _read_prices(now),
        "openmeteo": _read_weather,
        "resideo": None if is_using_mock_resideo() else lambda: _read_client(resideo_client),
        "zonneplan": None if is_using_mock_zonneplan() else lambda: _read_client(zonneplan_client),
        "weheat": None if is_using_mock_weheat() else lambda: _read_client(weheat_client),
        "growatt": None if is_using_mock_growatt() else lambda: _read_client(growatt_client),
        "homewizard": _read_homewizard if os.environ.get("HOMEWIZARD_BASE_URL", "").strip() else None,
        "shelly": None,  # no real client yet: the immersion heater is not installed
    }

    async def read(name: str) -> tuple[str, Any, SourceStatus]:
        reader = readers[name]
        if reader is None:
            return name, None, SourceStatus(status="not_connected")
        try:
            return name, await reader(), SourceStatus(status="ok")
        except Exception as exc:
            log.warning("cycle: source %s failed: %s", name, exc)
            return name, None, SourceStatus(status="error", detail=type(exc).__name__)

    results = await gather(*(read(name) for name in readers))
    return {n: value for n, value, _ in results}, {n: status for n, _, status in results}


# ---------------------------------------------------------------------------
# Phase 2 — compose state: measured values only
# ---------------------------------------------------------------------------


def _outdoor_now(weather: list[HourlyForecast] | None, now: datetime) -> float | None:
    hour = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    for row in weather or []:
        if row.timestamp_utc.replace(tzinfo=UTC) == hour:
            return row.temperature_c
    return None


def _price_now(prices: list[PricePoint] | None, now: datetime) -> float | None:
    for p in prices or []:
        if p.start <= now < p.start + timedelta(minutes=15):
            return p.eur_kwh
    return None


def _compose_state(gathered: dict[str, Any], now: datetime) -> SystemState:
    """Merge readings. Zonneplan is preferred for PV, grid and tariff."""
    weheat = gathered.get("weheat")
    resideo: ResideoStatus | None = gathered.get("resideo")
    growatt = gathered.get("growatt")
    zonneplan: ZonneplanStatus | None = gathered.get("zonneplan")
    hw: P1MeterReading | None = gathered.get("homewizard")

    pv: float | None = None
    if zonneplan is not None and zonneplan.pv_power_w > 0:
        pv = zonneplan.pv_power_w
    elif growatt is not None:
        pv = growatt.pv_power_w
    elif zonneplan is not None:
        pv = zonneplan.pv_power_w

    grid = zonneplan.active_power_w if zonneplan else hw.active_power_w if hw else None
    hp = weheat.hp_power_w if weheat else None
    # net = house + hp - pv. Without a heat pump reading, hp is part of "house".
    house = max(0.0, grid + pv - (hp or 0.0)) if grid is not None and pv is not None else None

    return SystemState(
        timestamp=now,
        pv_power=pv,
        house_load=house,
        hp_power=hp,
        boiler_temp=weheat.boiler_temp_c if weheat else None,
        buffer_temp=weheat.buffer_temp_c if weheat else None,
        cop=weheat.cop if weheat else None,
        indoor_temp=resideo.indoor_temp_c if resideo else None,
        indoor_setpoint=resideo.setpoint_c if resideo else None,
        indoor_humidity=resideo.humidity_pct if resideo else None,
        outdoor_temp=_outdoor_now(gathered.get("openmeteo"), now),
        grid_import=grid,
        price_eur_kwh=(
            zonneplan.tariff_all_in_eur_kwh if zonneplan else _price_now(gathered.get("energyzero"), now)
        ),
    )


def _has_device_measurement(state: SystemState) -> bool:
    return any(
        v is not None for v in (state.pv_power, state.grid_import, state.hp_power, state.indoor_temp)
    )


# ---------------------------------------------------------------------------
# Phase 3 — plan
# ---------------------------------------------------------------------------


def _plan(
    policy: Policy, overrides: dict[str, Any], gathered: dict[str, Any], state: SystemState
) -> HeatingPlan:
    band = policy.limits.living_room
    base = band.clamp(policy.comfort_setpoint_c)
    if "holiday" in overrides:
        return HeatingPlan(tag="COAST", setpoint_c=band.min_c, comfort_setpoint_c=base)
    if "boost_heating" in overrides:
        return HeatingPlan(tag="BOOST", setpoint_c=band.clamp(base + 1.0), comfort_setpoint_c=base)

    prices: list[PricePoint] | None = gathered.get("energyzero")
    weather: list[HourlyForecast] | None = gathered.get("openmeteo")
    if not prices or not weather:
        return comfort_only_plan(base, band)

    weights = policy.weights
    if "guest_mode" in overrides:
        weights = StrategyWeights.from_preset(Strategy.COMFORT_FIRST)
    return plan_heating(
        now=state.timestamp,
        indoor_c=state.indoor_temp if state.indoor_temp is not None else base,
        comfort_setpoint_c=base,
        band=band,
        weights=weights,
        prices=prices,
        outdoor=[OutdoorPoint(w.timestamp_utc.replace(tzinfo=UTC), w.temperature_c) for w in weather],
    )


def _celsius(value: float) -> str:
    return f"{value:.1f}".replace(".", ",") + " °C"


def _euro(value: float) -> str:
    return "€" + f"{value:.2f}".replace(".", ",")


def _reason(plan: HeatingPlan, overrides: dict[str, Any]) -> str:
    """One Dutch sentence about the plan. Never claims that it was carried out."""
    target = _celsius(plan.setpoint_c)
    if "manual_off" in overrides:
        return "HESM staat uit; de thermostaat volgt zijn eigen schema."
    if "holiday" in overrides:
        return f"Vakantie: thermostaat naar {target}."
    if "boost_heating" in overrides:
        return f"Comfort-boost: thermostaat naar {target}."
    if not plan.slots:
        return f"Geen bruikbare prijzen of weerdata: gewoon {target} aanhouden."
    price = _euro(plan.slots[0].price_eur_kwh)
    if plan.tag == "BOOST":
        peak = max(plan.slots, key=lambda s: s.price_eur_kwh)
        at = peak.start.astimezone(_LOCAL_TZ).strftime("%H:%M")
        return (
            f"Voorverwarmen naar {target}: stroom kost nu {price}, "
            f"rond {at} {_euro(peak.price_eur_kwh)} per kWh."
        )
    if plan.tag == "COAST":
        low = min(plan.slots, key=lambda s: s.price_eur_kwh)
        at = low.start.astimezone(_LOCAL_TZ).strftime("%H:%M")
        return (
            f"Terugzakken naar {target}: stroom kost nu {price}, "
            f"rond {at} {_euro(low.price_eur_kwh)} per kWh."
        )
    return f"Normale temperatuur aanhouden: {target}. Verschuiven levert nu niets op."


# ---------------------------------------------------------------------------
# Phase 4 — apply to the thermostat
# ---------------------------------------------------------------------------


async def _apply_heating(
    target_c: float,
    *,
    policy: Policy,
    overrides: dict[str, Any],
    reading: ResideoStatus | None,
    now: datetime,
) -> ControlStatus:
    """Send the setpoint if every safety condition holds. Returns what happened."""
    if reading is None:
        return "advice_no_thermostat"

    control = get_heating_control()
    hold_active = control.hold_until is not None and now < control.hold_until
    # Honeywell can briefly return the old setpoint after a write.
    just_written = (
        control.hold_until is not None and now - (control.hold_until - HOLD_DURATION) < WRITE_SETTLE_TIME
    )

    if not policy.heating_control_enabled or "manual_off" in overrides:
        if hold_active and not await _release():
            return "write_failed"
        if control != HeatingControl():
            save_heating_control(HeatingControl())
        return "off_by_user" if "manual_off" in overrides else "advice_disabled"

    if reading.mode.lower() != "heat":
        return "thermostat_not_heating"

    if control.paused_until is not None and now < control.paused_until:
        return "paused_manual"
    if (
        hold_active
        and not just_written
        and control.last_setpoint_c is not None
        and abs(reading.setpoint_c - control.last_setpoint_c) > MANUAL_CHANGE_C
    ):
        save_heating_control(HeatingControl(paused_until=now + MANUAL_PAUSE))
        log.info("apply: thermostat changed by hand, pausing until %s", now + MANUAL_PAUSE)
        return "paused_manual"

    target = policy.limits.living_room.clamp(target_c)
    recently_changed = (
        control.changed_at is not None and now - control.changed_at < MIN_TIME_BETWEEN_CHANGES
    )
    if hold_active and recently_changed and not overrides and control.last_setpoint_c is not None:
        target = policy.limits.living_room.clamp(control.last_setpoint_c)

    differs = abs(target - reading.setpoint_c) >= SETPOINT_EPSILON_C
    expiring = control.hold_until is None or control.hold_until - now < HOLD_RENEW_BEFORE
    if not differs and not expiring:
        return "applied"

    hold_until = now + HOLD_DURATION
    client = resideo_client()
    try:
        await client.set_setpoint(target, hold_until)
    except Exception as exc:
        # The command may still have landed. Forget what we sent, so the next
        # reading is not mistaken for a manual change.
        save_heating_control(HeatingControl())
        log.error("apply: thermostat write failed: %s", exc)
        return "write_failed"
    finally:
        await client.aclose()

    save_heating_control(
        HeatingControl(
            last_setpoint_c=target,
            hold_until=hold_until,
            changed_at=now if differs else control.changed_at,
        )
    )
    log.info("apply: thermostat set to %.1f°C until %s", target, hold_until)
    return "applied"


async def _release() -> bool:
    """Give the thermostat back to its own schedule."""
    client = resideo_client()
    try:
        await client.resume_schedule()
        return True
    except Exception as exc:
        log.error("apply: could not release the thermostat: %s", exc)
        return False
    finally:
        await client.aclose()


# ---------------------------------------------------------------------------
# Dispositie: advice on PV surplus (unchanged engine, measured input only)
# ---------------------------------------------------------------------------


def _quarter_interval_start(now: datetime) -> str:
    """Round ``now`` down to a 15-min boundary and return ISO 8601 UTC."""
    floor_minute = (now.minute // 15) * 15
    return now.replace(minute=floor_minute, second=0, microsecond=0).isoformat()


_SPOT_PROVIDER = EnergyZeroSpotPriceProvider()


async def _spot_for_interval(interval_start: str) -> float | None:
    """Kale day-ahead-spot voor dit kwartier via EnergyZero. ``None`` = geen prijs."""
    try:
        return await _SPOT_PROVIDER.forecast(interval_start)
    except Exception as exc:
        log.warning("dispositie: spot provider raised: %s", exc)
        return None


def _empty_safe_mode_decision(
    *,
    interval_start: str,
    regime: str,
    cum_ytd: float,
    spot_kwh: float | None,
    surplus_kwh: float,
    rationale: str,
) -> DispositionDecision:
    """Persistable beslissing voor safe-mode kwartieren — geen allocaties."""
    return DispositionDecision(
        interval_start=interval_start,
        regime=regime,  # type: ignore[arg-type]
        spot_price_eur_per_kwh=round(spot_kwh, 3) if spot_kwh is not None else 0.0,
        forecast_surplus_kwh=round(surplus_kwh, 3),
        cum_ytd_teruglevering_kwh=round(cum_ytd, 3),
        allocations=[],
        expected_saving_eur=0.0,
        rationale=rationale,
        safe_mode=True,
    )


async def _run_dispositie(
    state: SystemState,
    gathered: dict[str, Any],
) -> DispositionDecision | None:
    """Bereken één dispositie-beslissing en persist hem.

    Twee staleness-paden zetten ``safe_mode=True``:
      1. Geen spot-prijs (EnergyZero gat) → schrijft beslissing zonder allocaties.
      2. P1 ouder dan ``DEFAULT_P1_MAX_AGE_SECONDS`` → valt terug op Growatt-
         schatting maar markeert safe_mode zodat een actuatie-laag niet schakelt.
    """
    hw: P1MeterReading | None = gathered.get("homewizard")
    if state.pv_power is None and hw is None and gathered.get("zonneplan") is None:
        return None  # no meter and no inverter: there is nothing to advise on

    pv_power = state.pv_power or 0.0
    house_load = state.house_load or 0.0
    export_register_kwh = float(hw.total_export_kwh) if hw and hw.total_export_kwh is not None else 0.0

    try:
        cum_ytd = get_cum_ytd_teruglevering(export_register_kwh, now=state.timestamp)
    except Exception as exc:
        log.warning("dispositie: cum YTD lookup failed: %s — falling back to 0", exc)
        cum_ytd = 0.0

    interval_start = _quarter_interval_start(state.timestamp)

    # P1 source precedence: HomeWizard (LAN, if tunnel up) → Zonneplan-real
    # (cloud P1 net-power, once bootstrapped) → None (Growatt-fallback + safe_mode).
    # Zonneplan-mock is deliberately not trusted as a P1 source — safe_mode must
    # remain until a real meter reading is available.
    zonneplan: ZonneplanStatus | None = gathered.get("zonneplan")
    if hw and hw.active_power_w is not None:
        p1_power_w: float | None = float(hw.active_power_w)
        p1_captured_at: datetime | None = hw.captured_at
    elif zonneplan is not None and not is_using_mock_zonneplan():
        p1_power_w = float(zonneplan.active_power_w)
        p1_captured_at = zonneplan.captured_at
    else:
        p1_power_w = None
        p1_captured_at = None

    snapshot = build_surplus_snapshot(
        p1_active_power_w=p1_power_w,
        p1_captured_at=p1_captured_at,
        pv_power_w=pv_power,
        house_load_w=house_load,
        now=state.timestamp,
        max_age_seconds=DEFAULT_P1_MAX_AGE_SECONDS,
    )

    # Zonnigheid heuristiek: substantiële PV-output ⇒ buffer-overheat capacity vrijgeven.
    is_sunny = pv_power >= 0.3 * SITE_CONFIG_DEFAULT.pv_kwp * 1000
    loads = build_loads_for_interval(SITE_CONFIG_DEFAULT, state.timestamp, is_sunny=is_sunny)

    cfg = EngineConfig(
        regime=regime_for(state.timestamp),
        site=SITE_CONFIG_DEFAULT,
        tariff=TARIFF,
    )

    spot = await _spot_for_interval(interval_start)

    # SAFE MODE — geen spot-prijs: schrijven met lege allocaties; nooit schakelen.
    if spot is None:
        decision: DispositionDecision = _empty_safe_mode_decision(
            interval_start=interval_start,
            regime=cfg.regime,
            cum_ytd=cum_ytd,
            spot_kwh=None,
            surplus_kwh=snapshot.surplus_kwh,
            rationale=(
                "safe_mode: geen day-ahead-prijs beschikbaar — engine schrijft advies, "
                "schakelt niets."
            ),
        )
    else:
        decision = decide(
            interval_start=interval_start,
            forecast_surplus_kwh=snapshot.surplus_kwh,
            loads=loads,
            state=EngineState(cum_ytd_teruglevering_kwh=cum_ytd),
            cfg=cfg,
            spot_price_eur_per_kwh=spot,
        )
        if snapshot.stale:
            # P1 stale → engine draait advies, maar safe_mode blokkeert toekomstige actuatie.
            decision.safe_mode = True
            stale_note = (
                f" [safe_mode: P1 stale "
                f"({snapshot.p1_age_seconds:.1f}s) — bron={snapshot.source}]"
                if snapshot.p1_age_seconds is not None
                else f" [safe_mode: P1 ontbreekt — bron={snapshot.source}]"
            )
            decision = DispositionDecision(
                interval_start=decision.interval_start,
                regime=decision.regime,
                spot_price_eur_per_kwh=decision.spot_price_eur_per_kwh,
                forecast_surplus_kwh=decision.forecast_surplus_kwh,
                cum_ytd_teruglevering_kwh=decision.cum_ytd_teruglevering_kwh,
                allocations=list[DispositionAllocation](decision.allocations),
                expected_saving_eur=decision.expected_saving_eur,
                rationale=decision.rationale + stale_note,
                safe_mode=True,
            )

    try:
        save_disposition_decision(decision)
    except Exception as exc:
        log.warning("dispositie: persist failed: %s", exc)

    log.info(
        "dispositie [%s%s]: spot=%s surplus=%.3f kWh (%s) cum YTD=%.1f kWh → €%.2f — %s",
        cfg.regime,
        " · SAFE" if decision.safe_mode else "",
        f"{spot:+.3f}" if spot is not None else "—",
        decision.forecast_surplus_kwh,
        snapshot.source,
        decision.cum_ytd_teruglevering_kwh,
        decision.expected_saving_eur,
        decision.rationale,
    )
    return decision


# ---------------------------------------------------------------------------
# Top-level entrypoint
# ---------------------------------------------------------------------------


async def run_cycle(now: datetime | None = None) -> Decision:
    """One end-to-end cycle. Returns the persisted decision."""
    now = now or datetime.now(UTC)
    policy = get_policy()
    overrides = policy.active_overrides(now)
    gathered, sources = await _gather_all(now)
    state = _compose_state(gathered, now)
    plan = _plan(policy, overrides, gathered, state)

    status = await _apply_heating(
        plan.setpoint_c,
        policy=policy,
        overrides=overrides,
        reading=gathered.get("resideo"),
        now=now,
    )

    tag: DecisionTag = "OVERRIDE" if overrides else plan.tag
    decision = Decision(
        timestamp=now,
        tag=tag,
        action=f"setpoint {plan.setpoint_c:.1f}",
        reason=_reason(plan, overrides),
        rationale=(
            f"setpoint={plan.setpoint_c:.1f} comfort={plan.comfort_setpoint_c:.1f} "
            f"indoor={state.indoor_temp} outdoor={state.outdoor_temp} price={state.price_eur_kwh} "
            f"horizon={len(plan.slots)}h status={status} overrides={sorted(overrides)}"
        ),
        setpoint_c=plan.setpoint_c,
        status=status,
        estimated_savings_eur=plan.expected_saving_eur,
        strategy_used=policy.strategy.value,
        learning_active=policy.learning_enabled,
    )

    if _has_device_measurement(state):
        save_state_snapshot(state)
    save_decision(decision)
    save_live_view(
        LiveView(
            captured_at=now,
            state=state,
            sources=sources,
            decision=decision,
            comfort_setpoint_c=plan.comfort_setpoint_c,
            indoor_assumed=state.indoor_temp is None,
            slots=[
                HeatingSlot(
                    start=s.start,
                    price_eur_kwh=round(s.price_eur_kwh, 4),
                    outdoor_c=s.outdoor_c,
                    setpoint_c=s.setpoint_c,
                    expected_indoor_c=round(s.expected_indoor_c, 2),
                )
                for s in plan.slots
            ],
        )
    )

    try:
        await _run_dispositie(state, gathered)
    except Exception as exc:
        log.warning("dispositie: cycle stage failed (non-fatal): %s", exc)

    return decision


__all__ = ["run_cycle"]
