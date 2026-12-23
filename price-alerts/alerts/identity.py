"""Verify the signed-in viewer on hosted API requests."""

from __future__ import annotations

import os
import time
from typing import Any, Optional

import jwt
import requests
from jwt import PyJWKClient

IDENTITY_HEADER = "x-cursor-identity-v2"
PERSON_HEADER = "x-cursor-identity"
DEFAULT_ISSUER = "https://api.cursor.com/apps/identity"
IDENTITY_VERSION = 2
CLOCK_TOLERANCE_SECONDS = 60
JWKS_REFETCH_COOLDOWN_S = 60.0

DEV_VIEWER = {
    "sub": "user:dev",
    "email": "dev@example.com",
    "name": "Dev Viewer",
    "teamId": 1,
    "teamRole": "admin",
}

_jwks_clients: dict[str, PyJWKClient] = {}
_jwks_failed_at: dict[str, float] = {}


class IdentityError(Exception):
    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


def require_identity(headers: Any) -> dict[str, Any]:
    identity = get_identity(headers)
    if identity.get("verified"):
        return identity
    raise IdentityError(401, str(identity.get("reason") or "unauthorized"))


def get_identity(headers: Any) -> dict[str, Any]:
    token = _header(headers, IDENTITY_HEADER)
    if token:
        return _verify_token(token, "v2")
    person = _header(headers, PERSON_HEADER)
    if not person:
        return _dev_viewer()
    return _verify_token(person, "person")


def _dev_viewer() -> dict[str, Any]:
    if _env("CURSOR_APP_ID") or _env("VERCEL"):
        return {"verified": False, "reason": "missing_header"}
    viewer = DEV_VIEWER
    if viewer is None:
        return {"verified": False, "reason": "missing_header"}
    sub = str(viewer.get("sub") or "")
    email = str(viewer.get("email") or "")
    name = str(viewer.get("name") or "")
    if not sub or not isinstance(viewer.get("email"), str):
        return {"verified": False, "reason": "dev_viewer_invalid"}
    identity: dict[str, Any] = {
        "verified": True,
        "simulated": True,
        "token": "",
        "sub": sub,
        "kind": "person",
        "email": email,
        "name": name,
        "stage": "production",
        "appVisibility": "private",
    }
    team_id = viewer.get("teamId")
    team_role = viewer.get("teamRole")
    if isinstance(team_id, int) and team_role in {"admin", "member"}:
        identity["appVisibility"] = "team"
        identity["teamId"] = team_id
        identity["teamRole"] = team_role
    return identity


def _verify_token(token: str, source: str) -> dict[str, Any]:
    app_id = _env("CURSOR_APP_ID")
    if not app_id:
        return {"verified": False, "reason": "app_id_unset"}
    issuer = (_env("CURSOR_APP_IDENTITY_ISSUER") or DEFAULT_ISSUER).rstrip("/")
    try:
        key = _signing_key(issuer, token)
        claims = jwt.decode(
            token,
            key=key,
            algorithms=["RS256"],
            audience=app_id,
            issuer=issuer,
            leeway=CLOCK_TOLERANCE_SECONDS,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
    except jwt.ExpiredSignatureError:
        return {"verified": False, "reason": "expired"}
    except jwt.InvalidAudienceError:
        return {"verified": False, "reason": "wrong_audience"}
    except jwt.InvalidIssuerError:
        return {"verified": False, "reason": "wrong_issuer"}
    except jwt.InvalidTokenError:
        return {"verified": False, "reason": "bad_signature"}
    except IdentityError as exc:
        return {"verified": False, "reason": exc.reason}
    except Exception:
        return {"verified": False, "reason": "issuer_unreachable"}
    return _identity_from_claims(token, claims, source)


def _signing_key(issuer: str, token: str) -> Any:
    now = time.monotonic()
    failed = _jwks_failed_at.get(issuer)
    if failed is not None and now - failed < JWKS_REFETCH_COOLDOWN_S and issuer not in _jwks_clients:
        raise IdentityError(401, "issuer_unreachable")
    client = _jwks_clients.get(issuer)
    if client is None:
        try:
            requests.get(issuer + "/keys", timeout=5).raise_for_status()
        except Exception as exc:
            _jwks_failed_at[issuer] = now
            raise IdentityError(401, "issuer_unreachable") from exc
        client = PyJWKClient(issuer + "/keys", cache_keys=True, lifespan=300)
        _jwks_clients[issuer] = client
        _jwks_failed_at.pop(issuer, None)
    try:
        return client.get_signing_key_from_jwt(token).key
    except Exception as exc:
        raise IdentityError(401, "unknown_key") from exc


def _identity_from_claims(token: str, claims: dict[str, Any], source: str) -> dict[str, Any]:
    sub = claims.get("sub")
    email = claims.get("email")
    email_verified = claims.get("email_verified")
    name = claims.get("name")
    idp = claims.get("idp")
    if not (
        isinstance(sub, str)
        and isinstance(email, str)
        and isinstance(email_verified, bool)
        and isinstance(name, str)
        and isinstance(idp, dict)
        and idp.get("provider") == "cursor"
        and isinstance(idp.get("sub"), str)
    ):
        return {"verified": False, "reason": "invalid_claims"}
    stage = "preview" if claims.get("stage") == "preview" else "production"
    identity: dict[str, Any] = {
        "verified": True,
        "simulated": False,
        "token": token,
        "sub": sub,
        "email": email,
        "emailVerified": email_verified,
        "name": name,
        "idp": {"provider": "cursor", "sub": idp["sub"]},
        "stage": stage,
        "claims": claims,
    }
    person_format = source == "person" or (
        source == "forwarded" and claims.get("ver") is None and claims.get("kind") is None
    )
    if person_format:
        if claims.get("kind") not in {None, "person"}:
            return {"verified": False, "reason": "invalid_claims"}
    elif claims.get("ver") != IDENTITY_VERSION:
        return {"verified": False, "reason": "invalid_claims"}
    elif claims.get("kind") == "key":
        return _key_identity(identity, claims)
    elif claims.get("kind") != "person":
        return {"verified": False, "reason": "invalid_claims"}
    if not sub.startswith("user:") or not sub[5:].isdigit():
        return {"verified": False, "reason": "invalid_claims"}
    identity["kind"] = "person"
    identity["userId"] = int(sub[5:])
    visibility = claims.get("app_visibility")
    if visibility == "private":
        identity["appVisibility"] = "private"
        return identity
    team_id = claims.get("team_id")
    team_role = claims.get("team_role")
    if visibility == "team" and isinstance(team_id, int) and team_role in {"admin", "member"}:
        identity["appVisibility"] = "team"
        identity["teamId"] = team_id
        identity["teamRole"] = team_role
        return identity
    return {"verified": False, "reason": "invalid_claims"}


def _key_identity(identity: dict[str, Any], claims: dict[str, Any]) -> dict[str, Any]:
    owner_user = claims.get("owner_user_id")
    owner_team = claims.get("owner_team_id")
    if identity.get("email") != "" or identity.get("emailVerified") is not False:
        return {"verified": False, "reason": "invalid_claims"}
    if isinstance(owner_user, int) and owner_team is None:
        identity["ownerUserId"] = owner_user
    elif isinstance(owner_team, int) and owner_user is None:
        identity["ownerTeamId"] = owner_team
    else:
        return {"verified": False, "reason": "invalid_claims"}
    identity["kind"] = "key"
    identity["email"] = ""
    identity["emailVerified"] = False
    visibility = claims.get("app_visibility")
    team_id = claims.get("team_id")
    team_role = claims.get("team_role")
    if visibility == "team" and isinstance(team_id, int) and team_role == "service":
        identity["appVisibility"] = "team"
        identity["teamId"] = team_id
        identity["teamRole"] = team_role
        return identity
    if visibility in {"private", "public"} and team_id is None and team_role is None:
        identity["appVisibility"] = visibility
        return identity
    return {"verified": False, "reason": "invalid_claims"}


def _header(headers: Any, name: str) -> str:
    if headers is None:
        return ""
    getter = getattr(headers, "get", None)
    if callable(getter):
        value = getter(name)
        if value is None:
            value = getter(name.lower())
        return str(value).strip() if isinstance(value, str) else ""
    return ""


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()
