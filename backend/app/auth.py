"""Sign-in with email + password, a signed session cookie, and roles.
  admin     everything, including people and settings
  manager   edit rows; confirm tasks or report issues on them
  developer edit rows; tick Developed, Tested and Live on tasks
  viewer    read only
"""
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, Request

from .config import COOKIE_SECURE, SECRET_KEY, SESSION_DAYS
from .db import SessionLocal, User

COOKIE = "q1t_session"
ph = PasswordHasher()
ROLES = ("admin", "manager", "developer", "viewer")
WRITERS = ("admin", "manager", "developer")


def hash_pw(pw: str) -> str:
    if len(pw) < 10:
        raise ValueError("Password must be at least 10 characters")
    return ph.hash(pw)


def verify_pw(h: str, pw: str) -> bool:
    try:
        return ph.verify(h, pw)
    except (VerifyMismatchError, Exception):
        return False


def make_token(u: User) -> str:
    exp = datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)
    return jwt.encode({"sub": str(u.id), "v": u.session_version, "exp": exp}, SECRET_KEY, algorithm="HS256")


def set_cookie(resp, token: str):
    resp.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, secure=COOKIE_SECURE, samesite="strict", path="/")


# Simple per-IP throttle for sign-in attempts: 10 failures per 15 minutes.
_fails: dict[str, list[float]] = defaultdict(list)


def throttle(ip: str):
    now = time.time()
    _fails[ip] = [t for t in _fails[ip] if now - t < 900]
    if len(_fails[ip]) >= 10:
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")


def note_fail(ip: str):
    _fails[ip].append(time.time())


def current_user(request: Request) -> User:
    tok = request.cookies.get(COOKIE)
    if not tok:
        raise HTTPException(401, "Sign in required")
    try:
        data = jwt.decode(tok, SECRET_KEY, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(401, "Session expired")
    with SessionLocal() as s:
        u = s.get(User, int(data["sub"]))
        if not u or not u.active or u.session_version != data.get("v"):
            raise HTTPException(401, "Session expired")
        return u


def require_write(request: Request, u: User = Depends(current_user)) -> User:
    # Same-site cookie plus this header blocks cross-site form posts.
    if request.headers.get("x-requested-with") != "q1t":
        raise HTTPException(403, "Missing request header")
    if u.role not in WRITERS:
        raise HTTPException(403, "You have view-only access")
    return u


def require_admin(request: Request, u: User = Depends(require_write)) -> User:
    if u.role != "admin":
        raise HTTPException(403, "Admins only")
    return u
