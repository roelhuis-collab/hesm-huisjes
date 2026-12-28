"""
Firestore data layer.

This module is the only place that touches Firestore directly. The rest of
the codebase (optimizer cycle, learning check, push notifications, FastAPI
endpoints) calls these helpers and stays decoupled from the SDK.

Collections
-----------
``policy/current``           — singleton, the live ``Policy`` (Layer 1+2)
``activation/status_v2``     — singleton, the user-facing Layer 3 activation flag
``learned_profile/current``  — singleton, the trained ``LearnedProfile``
``live/current``             — singleton, what the dashboard shows now
``control/heating``          — singleton, last thermostat command
``state_snapshots_v2/{id}``  — quarter-hourly ``SystemState`` (measured only)
``decisions_v2/{id}``        — every optimizer cycle's persisted ``Decision``
``fcm_tokens/{token}``       — registered push targets (doc id == token)

Datetime handling
-----------------
We serialize via ``model_dump(mode="json")`` so all timestamps are written as
ISO 8601 strings. ISO 8601 sorts lexicographically when using a fixed
timezone, so range queries on ``timestamp`` work correctly. This trades
native Firestore Timestamp typing for portability and easier mocking.

Cost
----
Quarter-hourly snapshots = ~35k docs/year, well under €5/month at Firestore's
free-tier overage rates. Revisit only if the bill spikes after 6 months
(see roadmap notes in CLAUDE.md).

Auth
----
In production: credentials come from Workload Identity Federation, the
service account's IAM permissions are sufficient, and ``initialize_app``
in ``main.py`` finds them automatically.
Locally: Application Default Credentials (``gcloud auth application-default
login``) work the same way.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from src.optimizer.dispositie import DispositionDecision
from src.optimizer.learning import ActivationStatus, LearnedProfile
from src.optimizer.policy import Policy, default_policy
from src.state.models import (
    ActivationStatusDTO,
    Decision,
    DispositionDecisionDTO,
    FCMToken,
    HeatingControl,
    LearnedProfileDTO,
    LiveView,
    SystemState,
)

if TYPE_CHECKING:
    pass

# Collection / document paths -------------------------------------------------

POLICY_COLLECTION = "policy"
POLICY_DOC = "current"

ACTIVATION_COLLECTION = "activation"
ACTIVATION_DOC = "status_v2"

LEARNED_PROFILE_COLLECTION = "learned_profile"
LEARNED_PROFILE_DOC = "current"

# v2: the original collections hold synthetic mock data from before 2027 and must
# never feed the dashboard, the chat or the learning layer again.
STATE_SNAPSHOTS_COLLECTION = "state_snapshots_v2"
DECISIONS_COLLECTION = "decisions_v2"
LIVE_COLLECTION = "live"
LIVE_DOC = "current"
CONTROL_COLLECTION = "control"
HEATING_CONTROL_DOC = "heating"
FCM_TOKENS_COLLECTION = "fcm_tokens"

DISPOSITION_DECISIONS_COLLECTION = "disposition_decisions_v2"
DISPOSITIE_COLLECTION = "dispositie"
CUM_TERUGLEVERING_DOC = "cum_teruglevering"


# Client management -----------------------------------------------------------

# Tests substitute an in-memory fake here; production reads it as None and
# falls back to the real Firestore client.
_db_override: Any = None


def _db() -> Any:
    """Return the active Firestore client, allowing test substitution."""
    if _db_override is not None:
        return _db_override
    # Imported lazily so unit tests don't need google-cloud-firestore on path
    from firebase_admin import firestore

    return firestore.client()


def set_client_for_testing(fake: Any | None) -> None:
    """Inject a fake Firestore client. Pass ``None`` to revert."""
    global _db_override
    _db_override = fake


# Policy ----------------------------------------------------------------------


def get_policy() -> Policy:
    """Load the live policy. Returns ``default_policy()`` if none is stored yet."""
    snap = _db().collection(POLICY_COLLECTION).document(POLICY_DOC).get()
    if not snap.exists:
        return default_policy()
    data = snap.to_dict() or {}
    return Policy.from_firestore(data)


def save_policy(policy: Policy) -> None:
    """Overwrite the live policy."""
    policy.updated_at = datetime.now()
    _db().collection(POLICY_COLLECTION).document(POLICY_DOC).set(policy.to_firestore())


# Activation status -----------------------------------------------------------


def get_activation_status() -> ActivationStatus:
    """Load the user's Layer-3 activation status. Defaults to dormant."""
    snap = _db().collection(ACTIVATION_COLLECTION).document(ACTIVATION_DOC).get()
    if not snap.exists:
        return ActivationStatus()
    return ActivationStatusDTO.model_validate(snap.to_dict() or {}).to_dataclass()


def update_activation_status(status: ActivationStatus) -> None:
    """Persist the activation status (full overwrite, not merge)."""
    payload = ActivationStatusDTO.from_dataclass(status).model_dump(mode="json")
    _db().collection(ACTIVATION_COLLECTION).document(ACTIVATION_DOC).set(payload)


# Learned profile -------------------------------------------------------------


def get_learned_profile() -> LearnedProfile:
    """Load the trained profile. Returns an empty profile if none stored."""
    snap = _db().collection(LEARNED_PROFILE_COLLECTION).document(LEARNED_PROFILE_DOC).get()
    if not snap.exists:
        return LearnedProfile()
    return LearnedProfileDTO.model_validate(snap.to_dict() or {}).to_dataclass()


def save_learned_profile(profile: LearnedProfile) -> None:
    """Overwrite the trained profile (called nightly after training)."""
    payload = LearnedProfileDTO.from_dataclass(profile).model_dump(mode="json")
    _db().collection(LEARNED_PROFILE_COLLECTION).document(LEARNED_PROFILE_DOC).set(payload)


# State snapshots -------------------------------------------------------------


def save_state_snapshot(state: SystemState) -> None:
    """Persist one quarter-hourly snapshot. Doc id is auto-generated."""
    payload = state.model_dump(mode="json")
    _db().collection(STATE_SNAPSHOTS_COLLECTION).add(payload)


def count_state_samples(since: datetime) -> int:
    """Count snapshots with ``timestamp >= since``.

    Used by the daily learning-readiness check to compute data quality.
    """
    cutoff = since.isoformat()
    coll = _db().collection(STATE_SNAPSHOTS_COLLECTION).where("timestamp", ">=", cutoff)
    # Prefer aggregate count when available; fall back to streaming docs for
    # the in-memory fake used in tests.
    if hasattr(coll, "count"):
        agg = coll.count().get()
        # Real Firestore returns [[AggregationResult]] — extract the value.
        if agg and isinstance(agg, list) and agg and isinstance(agg[0], list) and agg[0]:
            return int(agg[0][0].value)
        if isinstance(agg, int):
            return agg
    return sum(1 for _ in coll.stream())


def get_recent_decisions(hours: int = 24) -> list[Decision]:
    """Return decisions from the last N hours, most-recent first."""
    cutoff = (datetime.now() - timedelta(hours=hours)).isoformat()
    coll = _db().collection(DECISIONS_COLLECTION).where("timestamp", ">=", cutoff)
    docs = [d.to_dict() or {} for d in coll.stream()]
    docs.sort(key=lambda d: str(d.get("timestamp", "")), reverse=True)
    return [Decision.model_validate(d) for d in docs]


def get_data_start_date() -> datetime | None:
    """Return the timestamp of the earliest snapshot, or ``None`` if empty."""
    coll = _db().collection(STATE_SNAPSHOTS_COLLECTION).order_by("timestamp").limit(1)
    docs = list(coll.stream())
    if not docs:
        return None
    raw = docs[0].to_dict() or {}
    ts = raw.get("timestamp")
    if isinstance(ts, datetime):
        return ts
    if isinstance(ts, str):
        return datetime.fromisoformat(ts)
    return None


# Decisions -------------------------------------------------------------------


def save_decision(decision: Decision) -> None:
    """Persist one optimizer cycle's decision. Doc id is auto-generated."""
    _db().collection(DECISIONS_COLLECTION).add(decision.model_dump(mode="json"))


# Live view + thermostat control state ----------------------------------------


def save_live_view(view: LiveView) -> None:
    _db().collection(LIVE_COLLECTION).document(LIVE_DOC).set(view.model_dump(mode="json"))


def get_live_view() -> LiveView | None:
    snap = _db().collection(LIVE_COLLECTION).document(LIVE_DOC).get()
    return LiveView.model_validate(snap.to_dict()) if snap.exists else None


def get_heating_control() -> HeatingControl:
    snap = _db().collection(CONTROL_COLLECTION).document(HEATING_CONTROL_DOC).get()
    return HeatingControl.model_validate(snap.to_dict() or {}) if snap.exists else HeatingControl()


def save_heating_control(control: HeatingControl) -> None:
    _db().collection(CONTROL_COLLECTION).document(HEATING_CONTROL_DOC).set(
        control.model_dump(mode="json")
    )


# Dispositie-engine: per-kwartier beslissingen + cum YTD teruglevering ---------


def save_disposition_decision(decision: DispositionDecision) -> None:
    """Persist één dispositie-beslissing (auto-id, met interval_start veld)."""
    payload = DispositionDecisionDTO.from_dataclass(decision).model_dump(mode="json")
    _db().collection(DISPOSITION_DECISIONS_COLLECTION).add(payload)


def get_recent_disposition_decisions(hours: int = 24) -> list[DispositionDecision]:
    """Recente dispositie-beslissingen (laatste N uur), nieuwste eerst."""
    cutoff = (datetime.now() - timedelta(hours=hours)).isoformat()
    coll = _db().collection(DISPOSITION_DECISIONS_COLLECTION).where("interval_start", ">=", cutoff)
    docs = [d.to_dict() or {} for d in coll.stream()]
    docs.sort(key=lambda d: str(d.get("interval_start", "")), reverse=True)
    return [DispositionDecisionDTO.model_validate(d).to_dataclass() for d in docs]


def get_cum_ytd_teruglevering(register_kwh: float, *, now: datetime | None = None) -> float:
    """Bepaal cumulatieve teruglevering sinds 1 januari.

    Bron is de ZIV ESMR5 teruglever-register-stand (P1 ``total_export_kwh``),
    NIET de netto-positie. We slaan de jaar-baseline op in
    ``dispositie/cum_teruglevering`` en geven het verschil terug. Bij
    jaarwissel zetten we de baseline opnieuw op de huidige stand.
    """
    moment = now or datetime.now()
    ref = _db().collection(DISPOSITIE_COLLECTION).document(CUM_TERUGLEVERING_DOC)
    snap = ref.get()
    data: dict[str, Any] = (snap.to_dict() if snap.exists else {}) or {}
    stored_year = int(data.get("year") or 0)
    baseline = float(data.get("baseline_register_kwh") or register_kwh)

    if stored_year != moment.year:
        # Nieuwe jaarteller: huidige meterstand wordt de jaar-baseline.
        baseline = register_kwh
        ref.set(
            {
                "year": moment.year,
                "baseline_register_kwh": baseline,
                "last_register_kwh": register_kwh,
                "updated_at": moment.isoformat(),
            }
        )
    else:
        ref.set(
            {
                "year": moment.year,
                "baseline_register_kwh": baseline,
                "last_register_kwh": register_kwh,
                "updated_at": moment.isoformat(),
            }
        )

    return max(0.0, register_kwh - baseline)


# FCM tokens ------------------------------------------------------------------


def get_user_fcm_tokens() -> list[str]:
    """Return all currently-valid FCM tokens (single-user system for now)."""
    coll = _db().collection(FCM_TOKENS_COLLECTION).where("valid", "==", True)
    out: list[str] = []
    for doc in coll.stream():
        data = doc.to_dict() or {}
        token = data.get("token")
        if isinstance(token, str):
            out.append(token)
    return out


def save_fcm_token(record: FCMToken) -> None:
    """Upsert an FCM registration. The token itself is the document id."""
    _db().collection(FCM_TOKENS_COLLECTION).document(record.token).set(
        record.model_dump(mode="json")
    )


def mark_fcm_token_invalid(token: str) -> None:
    """Soft-delete a token after FCM reports it as unregistered."""
    _db().collection(FCM_TOKENS_COLLECTION).document(token).set({"valid": False}, merge=True)
