"""Signed sessions and OAuth state helpers."""
import hashlib
import secrets
import time

import jwt
from fastapi import HTTPException, Request

from . import config

DEMO_USER = {
    "id": "demo-user",
    "email": "demo@auraai.app",
    "name": "Demo User",
    "picture": "",
}



def make_session_token(user: dict) -> str:
    now = int(time.time())
    return jwt.encode(
        {"sub": user["id"], "email": user["email"], "name": user.get("name", ""),
         "picture": user.get("picture", ""), "iat": now, "exp": now + config.SESSION_MAX_AGE},
        config.SECRET_KEY, algorithm="HS256",
    )


def decode_session(token: str) -> dict:
    return jwt.decode(token, config.SECRET_KEY, algorithms=["HS256"])


def get_current_user(request: Request) -> dict | None:
    token = request.cookies.get("session")
    if not token:
        return None
    try:
        payload = decode_session(token)
        return {"id": payload["sub"], "email": payload.get("email", ""),
                "name": payload.get("name", ""), "picture": payload.get("picture", "")}
    except (jwt.PyJWTError, KeyError, TypeError):
        return None


def get_current_user_or_401(request: Request) -> dict:
    user = get_current_user(request)
    if not user:
        raise HTTPException(status_code=401, detail="Please sign in with Gmail first.")
    return user


def random_id(prefix: str = "id") -> str:
    return f"{prefix}-{secrets.token_hex(8)}"


def make_oauth_state(user_id: str, plugin: str = "", purpose: str = "login") -> str:
    now = int(time.time())
    return jwt.encode(
        {"sub": user_id, "plugin": plugin, "purpose": purpose, "nonce": secrets.token_hex(8),
         "iat": now, "exp": now + 600},
        config.SECRET_KEY, algorithm="HS256",
    )


def decode_oauth_state(token: str) -> dict:
    try:
        return jwt.decode(token, config.SECRET_KEY, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise HTTPException(status_code=400, detail="OAuth state is invalid or expired.") from exc


def gravatar(email: str) -> str:
    digest = hashlib.md5(email.strip().lower().encode()).hexdigest()
    return f"https://www.gravatar.com/avatar/{digest}?d=identicon"
