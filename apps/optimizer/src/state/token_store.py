"""
Persist rotating OAuth refresh tokens in Secret Manager.

Honeywell and Zonneplan hand out a new refresh token on every refresh and may
invalidate the old one. Without writing it back, the integration dies at the
next Cloud Run cold start. Tokens stay in Secret Manager, never in Firestore,
because the dashboard can read Firestore.

The runtime service account needs ``secretAccessor`` and
``secretVersionManager`` on each rotating secret (see infra/SETUP.md).
"""

from __future__ import annotations

import base64
import logging
import os
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

_API = "https://secretmanager.googleapis.com/v1"


def _session() -> Any:
    import google.auth
    from google.auth.transport.requests import AuthorizedSession

    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    return AuthorizedSession(credentials)  # type: ignore[no-untyped-call]


def rotation_saver(secret_id: str) -> Callable[[str], None]:
    """Return a callback that stores a rotated token as the latest version.

    Outside Cloud Run (no ``GCP_PROJECT``) it does nothing. Failures are logged,
    not raised: the running instance still holds a working token.
    """

    def save(token: str) -> None:
        project = os.environ.get("GCP_PROJECT", "").strip()
        if not project:
            return
        try:
            _add_version(_session(), f"projects/{project}/secrets/{secret_id}", token)
        except Exception as exc:
            log.error("token store: could not persist %s (%s)", secret_id, type(exc).__name__)

    return save


def _add_version(session: Any, secret: str, token: str) -> None:
    """Add the new version first, then destroy its predecessor.

    Old versions hold spent tokens, and every live version is billed monthly.
    """
    previous = session.get(f"{_API}/{secret}/versions/latest", timeout=10)
    payload = {"payload": {"data": base64.b64encode(token.encode()).decode("ascii")}}
    added = session.post(f"{_API}/{secret}:addVersion", json=payload, timeout=10)
    added.raise_for_status()
    if previous.status_code == 200:
        name = previous.json().get("name")
        if name and name != added.json().get("name"):
            session.post(f"{_API}/{name}:destroy", json={}, timeout=10)
