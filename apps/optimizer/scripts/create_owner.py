"""
Create (or update) the one HESM login and mark it as owner of the home.

The dashboard signs in with email + password because that works inside an
installed iOS PWA, unlike Google's redirect flow. The server and the Firestore
rules only trust the ``owner`` claim set here.

Prerequisites (once):
  * Firebase console → Authentication → Sign-in method → enable Email/Password
  * gcloud auth application-default login

Usage:
  uv run scripts/create_owner.py
"""

from __future__ import annotations

import getpass
import sys

import firebase_admin
from firebase_admin import auth

PROJECT_ID = "hesm-huisjes"
MIN_PASSWORD_LENGTH = 12


def main() -> int:
    firebase_admin.initialize_app(options={"projectId": PROJECT_ID})
    email = input("E-mailadres: ").strip()
    password = getpass.getpass(f"Wachtwoord (minimaal {MIN_PASSWORD_LENGTH} tekens): ")
    if len(password) < MIN_PASSWORD_LENGTH or password != getpass.getpass("Nogmaals: "):
        print("Wachtwoord te kort of niet gelijk; niets gewijzigd.", file=sys.stderr)
        return 1
    try:
        uid = auth.get_user_by_email(email).uid
        auth.update_user(uid, password=password)
    except auth.UserNotFoundError:
        uid = auth.create_user(email=email, password=password).uid
    auth.set_custom_user_claims(uid, {"owner": True})
    auth.revoke_refresh_tokens(uid)
    print("Klaar. Log in op het dashboard met dit adres.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
