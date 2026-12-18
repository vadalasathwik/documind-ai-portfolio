"""Local account and session endpoints."""

import asyncio
import re
import uuid

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/auth", tags=["authentication"])
USERNAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{2,39}$")
COOKIE_NAME = "documind_session"
COOKIE_MAX_AGE = 12 * 60 * 60


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=40)
    password: str = Field(min_length=12, max_length=128)


class LoginCredentials(BaseModel):
    username: str = Field(min_length=1, max_length=40)
    password: str = Field(min_length=1, max_length=128)


def _set_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(COOKIE_NAME, token, max_age=COOKIE_MAX_AGE, httponly=True,
                        secure=bool(request.app.state.settings.auth_cookie_secure), samesite="strict", path="/")


def _principal(request: Request) -> dict[str, str]:
    return {"id": request.state.user_id, "username": request.state.username}


@router.get("/setup")
def setup_status(request: Request) -> dict[str, bool]:
    return {"registration_open": True, "account_count_nonzero": request.app.state.auth_repository.account_count() > 0}


@router.get("/session")
def current_session(request: Request, response: Response) -> dict[str, object]:
    principal = getattr(request.state, "principal", None)
    if principal is None:
        return {"authenticated": False, "user": None, "csrf_token": None}
    return {"authenticated": True, "user": {"id": principal.user_id, "username": principal.username}, "csrf_token": principal.csrf_token}


@router.post("/register")
async def register(body: Credentials, request: Request, response: Response) -> dict[str, object]:
    if not USERNAME.fullmatch(body.username):
        raise HTTPException(422, "Username must be 3–40 letters, numbers, periods, underscores or hyphens.")
    auth = request.app.state.auth_repository
    service = request.app.state.auth_service
    normalized = auth.normalize_username(body.username)
    user_id = str(uuid.uuid4())
    encoded = await asyncio.to_thread(service.hash_password, body.password)
    try:
        auth.create_account(user_id, body.username, normalized, encoded)
    except Exception as exc:
        # Keep registration conflicts generic; never disclose another account's existence.
        raise HTTPException(409, "Account could not be created. Check the details and try again.") from exc
    try:
        request.app.state.conversation_repository.ensure_owner(user_id, body.username)
    except Exception as exc:
        auth.delete_account(user_id)
        raise HTTPException(503, "Account setup could not be completed. Try again.") from exc
    token, csrf = auth.create_session(user_id)
    _set_cookie(response, request, token)
    return {"authenticated": True, "user": {"id": user_id, "username": body.username}, "csrf_token": csrf}


@router.post("/login")
async def login(body: LoginCredentials, request: Request, response: Response) -> dict[str, object]:
    auth = request.app.state.auth_repository
    service = request.app.state.auth_service
    normalized = auth.normalize_username(body.username)
    if auth.blocked(normalized):
        raise HTTPException(429, "Sign-in is temporarily unavailable. Try again shortly.")
    row = auth.account_by_username(normalized)
    encoded = row["password_hash"] if row else service.dummy_hash
    valid = await asyncio.to_thread(service.verify_password, encoded, body.password)
    if not row or not valid:
        auth.failed_login(normalized)
        raise HTTPException(401, "Username or password is incorrect.")
    auth.clear_login_failures(normalized)
    token, csrf = auth.create_session(row["id"])
    _set_cookie(response, request, token)
    return {"authenticated": True, "user": {"id": row["id"], "username": row["username"]}, "csrf_token": csrf}


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response) -> None:
    token = request.cookies.get(COOKIE_NAME)
    if token:
        request.app.state.auth_repository.revoke(token)
    response.delete_cookie(COOKIE_NAME, path="/", secure=bool(request.app.state.settings.auth_cookie_secure), httponly=True, samesite="strict")


@router.post("/sessions/revoke-all", status_code=204)
def revoke_all_sessions(request: Request, response: Response) -> None:
    request.app.state.auth_repository.revoke_all(request.state.user_id)
    response.delete_cookie(COOKIE_NAME, path="/", secure=bool(request.app.state.settings.auth_cookie_secure), httponly=True, samesite="strict")
