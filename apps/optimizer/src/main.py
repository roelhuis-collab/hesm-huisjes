"""
Cloud Run service entrypoint.

Endpoints
---------
  POST /optimize              — run a single 15-min optimization cycle (Cloud Scheduler)
  POST /jobs/learning-check   — daily learning-readiness check (Cloud Scheduler)
  POST /chat                  — AI chat (Claude) with full system context
  GET  /policy                — read current policy
  PUT  /policy                — update policy (Layer 1+2)
  POST /learning/respond      — user accepted/dismissed activation prompt
  POST /override              — temporary manual override
  DELETE /override            — end all overrides
  GET  /health                — liveness probe (no auth)

Auth model
----------
* ``/health`` is unauthenticated and reveals nothing but liveness.
* Cloud Scheduler endpoints (``/optimize``, ``/jobs/learning-check``) require
  a Google OIDC ID token from the scheduler service account.
* Every other endpoint requires a Firebase ID token carrying the ``owner``
  custom claim. Only ``scripts/create_owner.py`` can grant that claim, so
  signing up for a Firebase account gives no access.
"""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Literal

import firebase_admin
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from src.connectors.resideo import is_using_mock_resideo
from src.jobs.learning_check import handle_activation_response, run_daily_check
from src.optimizer.policy import Policy, Strategy, StrategyWeights, TempBand
from src.state.firestore import get_heating_control, get_policy, save_heating_control, save_policy

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s — %(message)s")
log = logging.getLogger("hesm")


# ---------------------------------------------------------------------------
# Sentry — initialized at import time so it captures startup errors too.
# ---------------------------------------------------------------------------

_SENTRY_DSN = os.environ.get("SENTRY_DSN", "").strip()
if _SENTRY_DSN:
    import sentry_sdk

    sentry_sdk.init(
        dsn=_SENTRY_DSN,
        traces_sample_rate=0.1,
        environment=os.environ.get("HESM_ENV", "production"),
        send_default_pii=False,
    )
    log.info("sentry: initialized")
else:
    log.info("sentry: SENTRY_DSN not set, error reporting disabled")


# ---------------------------------------------------------------------------
# FastAPI app + Firebase Admin lifecycle
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    if not firebase_admin._apps:
        firebase_admin.initialize_app()
    log.info("hesm-optimizer started")
    yield
    log.info("hesm-optimizer shutting down")


app = FastAPI(title="HESM by Huisjes — optimizer", lifespan=lifespan)

# Browser-clients (PWA op Netlify) doen cross-origin fetches naar Cloud Run.
# Zonder CORS-middleware blokt Safari/Chrome al de preflight (405) en zie je
# in de chat-UI alleen "TypeError: Load failed". DASHBOARD_BASE_URL komt
# uit cloudbuild.yaml en is in productie hesm-huisjes.netlify.app.
_ALLOWED_ORIGINS = [
    o.strip()
    for o in os.environ.get(
        "DASHBOARD_BASE_URL", "https://hesm-huisjes.netlify.app"
    ).split(",")
    if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["authorization", "content-type"],
    expose_headers=["x-cloud-trace-context"],
    max_age=600,
)


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

# Comma-separated list of email addresses (or unique IDs) of service
# accounts allowed to invoke Cloud-Scheduler-only endpoints. Cloud
# Scheduler attaches an OIDC token whose ``email`` claim equals the
# scheduler's runtime SA. We bind that to one specific SA in PR5's
# infra setup.
_SCHEDULER_ALLOWED = {
    s.strip().lower()
    for s in os.environ.get("SCHEDULER_ALLOWED_EMAILS", "").split(",")
    if s.strip()
}


def verify_scheduler_token(authorization: str | None) -> None:
    """Accept only Google OIDC tokens issued to the scheduler SA.

    In production ``SCHEDULER_ALLOWED_EMAILS`` is set to the email of the
    Cloud Scheduler invoker SA. Locally (env unset) the check is skipped
    so developers can curl the endpoint while testing.
    """
    if not _SCHEDULER_ALLOWED:
        return  # dev mode

    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")

    token = authorization.split(None, 1)[1].strip()

    try:
        from google.auth.transport import requests as ga_requests
        from google.oauth2 import id_token

        claims: dict[str, Any] = id_token.verify_oauth2_token(  # type: ignore[no-untyped-call]
            token, ga_requests.Request()
        )
    except Exception as exc:
        log.warning("scheduler auth: token rejected — %s", exc)
        raise HTTPException(status_code=401, detail="invalid token") from exc

    email = str(claims.get("email", "")).lower()
    if email not in _SCHEDULER_ALLOWED:
        log.warning("scheduler auth: email %s not in allow-list", email)
        raise HTTPException(status_code=403, detail="email not allowed")


def verify_owner(authorization: str | None = Header(default=None)) -> None:
    """Accept only Firebase ID tokens with the ``owner`` claim. Fails closed."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")

    from firebase_admin import auth as fb_auth

    try:
        claims: dict[str, Any] = fb_auth.verify_id_token(authorization.split(None, 1)[1].strip())
    except Exception as exc:
        log.warning("owner auth: token rejected (%s)", type(exc).__name__)
        raise HTTPException(status_code=401, detail="invalid token") from exc
    if claims.get("owner") is not True:
        raise HTTPException(status_code=403, detail="not the owner of this home")


OWNER_ONLY = [Depends(verify_owner)]


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


@app.get("/health")
async def health() -> dict[str, str]:
    """Liveness probe. Source status lives in Firestore ``live/current``."""
    return {"status": "ok", "service": "hesm-optimizer"}


# ---------------------------------------------------------------------------
# Optimization loop
# ---------------------------------------------------------------------------


@app.post("/optimize")
async def optimize(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    """Run one 15-min optimization cycle. Triggered by Cloud Scheduler.

    See ``optimizer/cycle.py`` for the steps and safety rules.
    """
    verify_scheduler_token(authorization)

    from src.optimizer.cycle import run_cycle

    decision = await run_cycle()
    log.info("optimize: [%s] %s — %s", decision.status, decision.tag, decision.reason)
    return {"status": "ok", "tag": decision.tag, "control": decision.status}


# ---------------------------------------------------------------------------
# Daily learning check — fully wired
# ---------------------------------------------------------------------------


@app.post("/jobs/learning-check")
async def learning_check(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    verify_scheduler_token(authorization)
    return run_daily_check()


# ---------------------------------------------------------------------------
# AI chat
# ---------------------------------------------------------------------------


class ChatRequest(BaseModel):
    messages: list[dict[str, Any]]


@app.post("/chat", dependencies=OWNER_ONLY)
async def chat(req: ChatRequest) -> StreamingResponse:
    """Stream a Claude-backed reply as Server-Sent Events.

    Body: ``{"messages": [{"role": "user"|"assistant", "content": "..."}]}``
    Response: ``text/event-stream`` with ``data: {...}`` frames carrying
    incremental text deltas, terminated by ``{"type": "done"}``.
    """
    from src.ai.claude import answer_with_context

    if not req.messages:
        raise HTTPException(status_code=400, detail="messages must not be empty")

    return StreamingResponse(
        answer_with_context(req.messages),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
        },
    )


async def _run_cycle_now() -> str | None:
    """Carry out a user's instruction right away instead of at the next quarter.

    An explicit instruction outranks a pause after a manual thermostat change
    and the minimum time between changes, so both are cleared first.
    """
    from src.optimizer.cycle import run_cycle

    try:
        control = get_heating_control()
        control.paused_until = None
        control.changed_at = None
        save_heating_control(control)
        return (await run_cycle()).status
    except Exception as exc:
        log.error("user action: immediate cycle failed: %s", exc)
        return None


# ---------------------------------------------------------------------------
# Policy CRUD — fully wired
# ---------------------------------------------------------------------------


@app.get("/policy", dependencies=OWNER_ONLY)
async def policy_get() -> dict[str, Any]:
    return get_policy().to_firestore()


class PolicyUpdate(BaseModel):
    strategy: Literal[
        "max_saving", "comfort_first", "max_self_consumption", "eco_green_hours", "custom"
    ] | None = None
    custom_weights: dict[str, float] | None = None
    limits: dict[str, Any] | None = None
    comfort_setpoint_c: float | None = None
    heating_control_enabled: bool | None = None


@app.put("/policy", dependencies=OWNER_ONLY)
async def policy_put(update: PolicyUpdate) -> dict[str, Any]:
    policy: Policy = get_policy()

    if update.strategy:
        policy.strategy = Strategy(update.strategy)

    if update.custom_weights:
        policy.custom_weights = StrategyWeights(**update.custom_weights)

    if update.limits:
        for key, value in update.limits.items():
            if key in ("living_room", "bedroom", "bathroom"):
                setattr(policy.limits, key, TempBand(float(value["min_c"]), float(value["max_c"])))
            elif hasattr(policy.limits, key):
                setattr(policy.limits, key, value)

    if update.comfort_setpoint_c is not None:
        policy.comfort_setpoint_c = update.comfort_setpoint_c

    if update.heating_control_enabled is not None:
        if update.heating_control_enabled and is_using_mock_resideo():
            raise HTTPException(status_code=409, detail="De thermostaat is nog niet gekoppeld.")
        policy.heating_control_enabled = update.heating_control_enabled

    errors = policy.validate()
    if errors:
        raise HTTPException(status_code=400, detail={"validation_errors": errors})

    save_policy(policy)
    if update.heating_control_enabled is not None:
        await _run_cycle_now()
    return {"status": "ok", "policy": policy.to_firestore()}


# ---------------------------------------------------------------------------
# Learning activation response — fully wired
# ---------------------------------------------------------------------------


class ActivationResponse(BaseModel):
    accepted: bool


@app.post("/learning/respond", dependencies=OWNER_ONLY)
async def learning_respond(resp: ActivationResponse) -> dict[str, Any]:
    return handle_activation_response(resp.accepted)


# ---------------------------------------------------------------------------
# Manual override — takes effect immediately by running a cycle
# ---------------------------------------------------------------------------


class Override(BaseModel):
    # Hot water is absent on purpose: HESM has no way to control it yet.
    kind: Literal["holiday", "guest_mode", "manual_off", "boost_heating"]
    duration_hours: float = Field(default=0, ge=0, le=24 * 60)


@app.post("/override", dependencies=OWNER_ONLY)
async def override(o: Override) -> dict[str, Any]:
    policy = get_policy()
    if o.kind != "manual_off" and (is_using_mock_resideo() or not policy.heating_control_enabled):
        raise HTTPException(
            status_code=409,
            detail="HESM stuurt de thermostaat nog niet aan, dus dit zou niets doen.",
        )
    # One override at a time: the newest instruction wins.
    policy.overrides = {
        o.kind: {"duration_hours": o.duration_hours, "set_at": datetime.now(UTC).isoformat()}
    }
    save_policy(policy)
    log.info("override applied: %s for %sh", o.kind, o.duration_hours)
    return {"status": "ok", "control": await _run_cycle_now()}


@app.delete("/override", dependencies=OWNER_ONLY)
async def override_clear() -> dict[str, Any]:
    policy = get_policy()
    policy.overrides = {}
    save_policy(policy)
    log.info("overrides cleared")
    return {"status": "ok", "control": await _run_cycle_now()}
