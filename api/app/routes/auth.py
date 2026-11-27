"""Login, logout, password changes, invite acceptance and password-reset links."""

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import limits
from app.auth import (
    check_password,
    close_open_reset_links,
    current_user,
    end_other_sessions,
    end_session,
    find_user_by_email,
    hash_password,
    hash_token,
    is_active_member,
    professor_may_reset,
    session_token,
    start_session,
)
from app.config import get_settings
from app.db import get_db
from app.demo import blocked_demo_email
from app.event_log import append_password_reset
from app.models import Course, Enrollment, Invite, PasswordReset, User

router = APIRouter(prefix="/api")

# Failed logins. The pair limit stops guessing one account from one place; the email limit stops
# a slow guess at one account from many places; the address limit stops one place trying many
# accounts. A classroom behind one address, each student making a few typos, trips none of them.
PAIR_FAILURES_PER_15_MINUTES = 10
EMAIL_FAILURES_PER_HOUR = 100
ADDRESS_FAILURES_PER_15_MINUTES = 300
INVITE_DAYS = 30
# Wrong or used reset links from one address. The tokens cannot be guessed; this stops hammering.
RESET_FAILURES_PER_15_MINUTES = 100
MIN_PASSWORD = 8


class LoginBody(BaseModel):
    email: str
    password: str


class AcceptInviteBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=MIN_PASSWORD, max_length=200)


class ChangePasswordBody(BaseModel):
    current_password: str = Field(max_length=200)
    new_password: str = Field(min_length=MIN_PASSWORD, max_length=200)


class ResetPasswordBody(BaseModel):
    password: str = Field(min_length=MIN_PASSWORD, max_length=200)


def user_json(user: User) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "role": user.role,
        "notice_accepted": user.notice_accepted_at is not None,
        # How long data is kept, for the first-login notice ("... is kept until <this>").
        "retention_notice": get_settings().retention_notice,
    }


def _client_address(request: Request) -> str:
    # Behind the web container's nginx, uvicorn takes this from X-Forwarded-For (see entrypoint.sh).
    return request.client.host if request.client else "unknown"


def _password_checks(address: str, email: str) -> list:
    """The failed-password windows for this address and email, shared by login, change-password and
    accepting an invite with an existing account, so guessing through any of them counts against
    the same limits."""
    return [
        (limits.login_pair_failures, f"{address}|{email}", PAIR_FAILURES_PER_15_MINUTES),
        (limits.login_email_failures, email, EMAIL_FAILURES_PER_HOUR),
        (limits.login_address_failures, address, ADDRESS_FAILURES_PER_15_MINUTES),
    ]


@router.post("/auth/login")
def login(body: LoginBody, request: Request, response: Response, db: Session = Depends(get_db)):
    """429 after too many failures for this address and email together, for this email from
    anywhere, or from this address for any email (limits above)."""
    email, address = body.email.strip().lower(), _client_address(request)
    checks = _password_checks(address, email)
    if not all(window.would_allow(key, limit=limit) for window, key, limit in checks):
        raise HTTPException(429, "Too many failed logins. Wait a while and try again.")
    user = find_user_by_email(db, body.email)
    if blocked_demo_email(body.email):
        user = None  # demo accounts work only in demo mode; answered exactly like a wrong password
    # An unknown email still costs one password check, so timing does not reveal who has an account.
    password_ok = check_password(user.password_hash if user else None, body.password)
    if user is None or not password_ok:
        for window, key, _ in checks:
            window.record(key)
        raise HTTPException(401, "Wrong email or password.")
    start_session(db, user, response)
    return user_json(user)


@router.post("/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    end_session(db, session_token(request), response)
    return {"ok": True}


@router.get("/auth/me")
def me(user: User = Depends(current_user)):
    return user_json(user)


@router.post("/auth/change-password")
def change_password(
    body: ChangePasswordBody,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Needs the current password. Ends every other login of this user; this one stays.
    A wrong current password is 401 and counts like a failed login (429 when over the limits)."""
    checks = _password_checks(_client_address(request), user.email)
    if not all(window.would_allow(key, limit=limit) for window, key, limit in checks):
        raise HTTPException(429, "Too many wrong passwords. Wait a while and try again.")
    user = db.merge(user)
    if blocked_demo_email(user.email) or not check_password(user.password_hash, body.current_password):
        for window, key, _ in checks:
            window.record(key)
        raise HTTPException(401, "The current password is wrong.")
    user.password_hash = hash_password(body.new_password)
    close_open_reset_links(db, user.id)
    end_other_sessions(db, user.id, keep_token=session_token(request))
    db.commit()
    return user_json(user)


def _reset_still_allowed(db: Session, reset: PasswordReset) -> bool:
    """A professor's link works only while the user is still a plain student (professor_may_reset)
    enrolled in the link's course and its maker is still a professor there. CLI links (no maker)
    are the admin's and always allowed."""
    if reset.created_by is None:
        return True
    user = db.get(User, reset.user_id)
    return (
        professor_may_reset(db, user)
        and is_active_member(db, reset.user_id, reset.course_id, "student")
        and is_active_member(db, reset.created_by, reset.course_id, "professor")
    )


def _open_reset(db: Session, token: str, request: Request) -> PasswordReset:
    """Reset links work once, until expires_at, and only while _reset_still_allowed. Failures are
    rate-limited per address."""
    address = _client_address(request)
    if not limits.reset_link_failures.would_allow(address, limit=RESET_FAILURES_PER_15_MINUTES):
        raise HTTPException(429, "Too many invalid reset links. Wait a while and try again.")
    reset = db.scalar(select(PasswordReset).where(PasswordReset.token_hash == hash_token(token)))
    expires = None
    if reset is not None:
        expires = reset.expires_at if reset.expires_at.tzinfo else reset.expires_at.replace(tzinfo=UTC)
    owner = db.get(User, reset.user_id) if reset is not None else None
    if (
        reset is None
        or reset.used_at is not None
        or expires < datetime.now(UTC)
        or (owner is not None and blocked_demo_email(owner.email))
    ):
        limits.reset_link_failures.record(address)
        raise HTTPException(404, "This reset link is not valid, was already used or has expired.")
    if not _reset_still_allowed(db, reset):
        raise HTTPException(404, "This reset link is no longer valid. Ask the admin to reset the password.")
    return reset


@router.get("/password-resets/{token}")
def password_reset_info(token: str, request: Request, db: Session = Depends(get_db)):
    reset = _open_reset(db, token, request)
    user = db.get(User, reset.user_id)
    expires = reset.expires_at if reset.expires_at.tzinfo else reset.expires_at.replace(tzinfo=UTC)
    return {"email": user.email, "expires_at": expires.isoformat()}


@router.post("/password-resets/{token}")
def use_password_reset(
    token: str, body: ResetPasswordBody, request: Request, response: Response, db: Session = Depends(get_db)
):
    """Sets the new password, ends every login of the user, and logs this browser in. Records a
    password_reset event ("link_used") in every workspace of the user."""
    reset = _open_reset(db, token, request)
    claimed = db.execute(
        update(PasswordReset)
        .where(PasswordReset.id == reset.id, PasswordReset.used_at.is_(None))
        .values(used_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    ).rowcount
    if claimed != 1:
        db.rollback()
        raise HTTPException(409, "This reset link was just used in another tab or request.")
    user = db.get(User, reset.user_id)
    user.password_hash = hash_password(body.password)
    close_open_reset_links(db, user.id)
    end_other_sessions(db, user.id)
    by_role = "admin" if reset.created_by is None else "professor"
    append_password_reset(db, user.id, "link_used", by_role, reset.created_by, reset.course_id)
    db.commit()
    start_session(db, user, response)
    return user_json(user)


@router.post("/auth/accept-notice")
def accept_notice(user: User = Depends(current_user), db: Session = Depends(get_db)):
    user = db.merge(user)
    if user.notice_accepted_at is None:
        user.notice_accepted_at = datetime.now(UTC)
        db.commit()
    return user_json(user)


def _open_invite(db: Session, token: str) -> Invite:
    """Invites work once, and for INVITE_DAYS after they were made."""
    invite = db.scalar(select(Invite).where(Invite.token == token))
    if (
        invite is None
        or invite.accepted_at is not None
        or invite.revoked_at is not None
        or blocked_demo_email(invite.email)  # demo accounts only in demo mode (app/demo.py)
    ):
        raise HTTPException(404, "This invite link is not valid or was already used.")
    created = invite.created_at if invite.created_at.tzinfo else invite.created_at.replace(tzinfo=UTC)
    if created < datetime.now(UTC) - timedelta(days=INVITE_DAYS):
        raise HTTPException(404, "This invite link has expired. Ask your professor for a new one.")
    return invite


@router.get("/invites/{token}")
def invite_info(token: str, db: Session = Depends(get_db)):
    invite = _open_invite(db, token)
    course = db.get(Course, invite.course_id)
    return {
        "email": invite.email,
        "course": {"name": course.name, "term": course.term},
        "role": invite.role,
        "has_account": find_user_by_email(db, invite.email) is not None,
    }


@router.post("/invites/{token}/accept")
def accept_invite(
    token: str, body: AcceptInviteBody, request: Request, response: Response, db: Session = Depends(get_db)
):
    """A professor invite makes a new account a professor. An existing account keeps its own role
    and joins the course with the invite's role; a removed student is enrolled again. The password
    of an existing account is checked under the same limits as a login (429 when over them)."""
    invite = _open_invite(db, token)
    user = find_user_by_email(db, invite.email)
    checks = _password_checks(_client_address(request), invite.email.strip().lower())
    if user is not None and not all(window.would_allow(key, limit=limit) for window, key, limit in checks):
        raise HTTPException(429, "Too many wrong passwords. Wait a while and try again.")
    if user is None:
        user = User(
            email=invite.email,
            name=body.name.strip(),
            role="professor" if invite.role == "professor" else "student",
            password_hash=hash_password(body.password),
        )
        db.add(user)
        try:
            db.flush()
        except IntegrityError as error:  # another request created this account a moment ago
            db.rollback()
            raise HTTPException(409, "This invite was just used in another tab or request.") from error
    elif not check_password(user.password_hash, body.password):
        for window, key, _ in checks:
            window.record(key)
        raise HTTPException(401, "You already have an account. Enter its password to join this course.")
    enrollment = db.get(Enrollment, (user.id, invite.course_id))
    if enrollment is None:
        db.add(Enrollment(user_id=user.id, course_id=invite.course_id, role=invite.role))
    elif enrollment.role != invite.role:
        raise HTTPException(409, f"You are already in this course as a {enrollment.role}.")
    elif enrollment.removed_at is not None:
        enrollment.removed_at = None
    try:
        # Claim the invite only if no other request has claimed it in the meantime.
        claimed = db.execute(
            update(Invite)
            .where(Invite.id == invite.id, Invite.accepted_at.is_(None), Invite.revoked_at.is_(None))
            .values(accepted_at=datetime.now(UTC))
            .execution_options(synchronize_session=False)
        ).rowcount
        if claimed != 1:
            raise IntegrityError("invite already accepted", None, Exception())
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(409, "This invite was just used in another tab or request.") from error
    start_session(db, user, response)
    return user_json(user)
