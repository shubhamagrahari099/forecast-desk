"""Two fictional users with server-side sessions. Identity always comes from the session cookie.

aws mode requires each user's password (PASSWORD_A / PASSWORD_B); local mode is a passwordless demo.
Production would replace this with OIDC (see docs/ARCHITECTURE.md).
"""
import secrets
import time

from fastapi import APIRouter, Header, HTTPException, Request, Response

from . import config, storage
from . import telemetry as obs

router = APIRouter()


@router.post("/login/{user}")
def login(user: str, response: Response, password: str = Header("")):
    if user not in config.USERS:
        raise HTTPException(400)
    expected = config.password(user)
    if config.aws() and (not password or not expected
                         or not secrets.compare_digest(password.encode(), expected.encode())):
        raise HTTPException(401, "Incorrect password")
    token = secrets.token_urlsafe()
    with storage.connect() as db:
        db.execute("insert into sessions values(?,?,?)", (token, user, time.time() + config.SESSION_SECONDS))
    response.set_cookie("session", token, httponly=True, samesite="strict", max_age=config.SESSION_SECONDS)
    return {"owner": user}


def owner(request: Request):
    """The authenticated user, or 401. Call on every route that reads or writes owned data."""
    row = storage.connect().execute("select owner from sessions where token=? and expires>?",
                                    (request.cookies.get("session"), time.time())).fetchone()
    if not row:
        raise HTTPException(401, "Choose a demo user")
    obs.bind(_owner=row[0])
    return row[0]


def owns_run(user, run):
    return bool(storage.connect().execute("select 1 from runs where id=? and owner=?", (run, user)).fetchone())
