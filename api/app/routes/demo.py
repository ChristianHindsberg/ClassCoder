"""One-click demo logins. Registered only when DEMO_MODE is on (app/main.py), so with it off these
paths do not exist (404). See app/demo.py for the safety rules."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import limits
from app.auth import start_session
from app.db import get_db
from app.demo import DEMO_DOMAIN, is_local_request
from app.models import User, Workspace
from app.routes.auth import _client_address, user_json
from app.seed import DEMO_ACCOUNTS, DEMO_EMAILS

router = APIRouter(prefix="/api/demo")

DEMO_LOGINS_PER_MINUTE = 120
NOT_LOCAL = "Demo logins work only on http://localhost, straight from this machine (no proxy or tunnel)."
NOT_DEMO = "That is not a demo account."


def require_local(request: Request) -> None:
    if not is_local_request(request):
        raise HTTPException(403, NOT_LOCAL)


def is_demo_user(user: User | None) -> bool:
    """Only the fixed demo accounts the seed makes; never a user someone else created."""
    return user is not None and user.email in DEMO_EMAILS and user.email.endswith("@" + DEMO_DOMAIN)


class DemoLoginBody(BaseModel):
    user_id: int


@router.get("/accounts", dependencies=[Depends(require_local)])
def demo_accounts(db: Session = Depends(get_db)):
    """The demo accounts in DEMO_ACCOUNTS order. status: "has work" or "fresh" for students (a
    student who opened the lab has work from then on), None for staff."""
    users = {user.email: user for user in db.scalars(select(User).where(User.email.in_(DEMO_EMAILS)))}
    started = set(
        db.scalars(select(Workspace.user_id).where(Workspace.user_id.in_([u.id for u in users.values()])))
    )
    accounts = []
    for account in DEMO_ACCOUNTS:
        user = users.get(account["email"])
        if not is_demo_user(user):
            continue
        status = None
        if user.role == "student":
            status = "has work" if user.id in started else "fresh"
        accounts.append(
            {
                "user_id": user.id,
                "key": account["key"],
                "label": account.get("label", user.name),
                "name": user.name,
                "email": user.email,
                "role": user.role,
                "status": status,
            }
        )
    return accounts


@router.post("/login", dependencies=[Depends(require_local)])
def demo_login(body: DemoLoginBody, request: Request, response: Response, db: Session = Depends(get_db)):
    """Logs in as a demo account without a password: a normal session, like /api/auth/login.
    404 for any user that is not one of the demo accounts; 429 over DEMO_LOGINS_PER_MINUTE."""
    address = _client_address(request)
    if not limits.demo_logins.allow(address, limit=DEMO_LOGINS_PER_MINUTE):
        raise HTTPException(429, "Too many demo logins. Wait a minute and try again.")
    user = db.get(User, body.user_id)
    if not is_demo_user(user):
        raise HTTPException(404, NOT_DEMO)
    start_session(db, user, response)
    return user_json(user)
