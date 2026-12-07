from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
from dataclasses import dataclass
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import TOKEN_TTL_SECONDS, jwt_secret

ROLE_RANK = {"viewer": 1, "buyer": 2, "approver": 3, "admin": 4}
_bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}"


def verify_password(password: str, stored: str | None) -> bool:
    # Always burn the same work, even for unknown users, to avoid user enumeration by timing.
    if not stored:
        stored = DUMMY_HASH
        ok_user = False
    else:
        ok_user = True
    try:
        _, salt_b64, hash_b64 = stored.split("$")
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(hash_b64)
    except ValueError:
        return False
    h = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return hmac.compare_digest(h, expected) and ok_user


DUMMY_HASH = hash_password("dummy-password-for-timing")


@dataclass(frozen=True)
class Principal:
    user_id: UUID
    org_id: UUID
    role: str


def issue_token(user_id: UUID, org_id: UUID, role: str) -> str:
    now = int(time.time())
    return jwt.encode({"sub": str(user_id), "org": str(org_id), "role": role,
                       "iat": now, "exp": now + TOKEN_TTL_SECONDS},
                      jwt_secret(), algorithm="HS256")


def current_principal(creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> Principal:
    if creds is None:
        raise HTTPException(401, "missing bearer token")
    try:
        c = jwt.decode(creds.credentials, jwt_secret(), algorithms=["HS256"],
                       options={"require": ["exp", "sub", "org", "role"]})
        if c["role"] not in ROLE_RANK:
            raise ValueError("bad role")
        return Principal(UUID(c["sub"]), UUID(c["org"]), c["role"])
    except (jwt.PyJWTError, ValueError, KeyError):
        raise HTTPException(401, "invalid token")


def require(min_role: str):
    def dep(p: Principal = Depends(current_principal)) -> Principal:
        if ROLE_RANK[p.role] < ROLE_RANK[min_role]:
            raise HTTPException(403, f"requires role {min_role}")
        return p
    return dep
