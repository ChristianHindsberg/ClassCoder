"""Passwords, login sessions and password-reset links. Only hashes of session and reset tokens are stored."""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, Request, Response, WebSocket
from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.demo import blocked_demo_email
from app.models import Enrollment, LoginSession, PasswordReset, User

# With Secure cookies (https) the name has the __Host- prefix: the browser then only accepts it
# from this exact host, with Secure, Path=/ and no Domain, so a sibling subdomain cannot plant one.
SECURE_COOKIE_NAME = "__Host-cc_session"
# Local http development only (COOKIE_SECURE=false).
PLAIN_COOKIE_NAME = "cc_session"
# A session's last_seen_at is written at most this often.
LAST_SEEN_EVERY = timedelta(minutes=1)
# Checked when the email is unknown, so a wrong email takes as long as a wrong password.
DUMMY_PASSWORD_HASH = (
    "$argon2id$v=19$m=65536,t=3,p=4$yeiJY+ciA4O79q6GY1jxdA$GR6Nqypb9OmHJ06WB3qGop6MbqUbO8k7RX7/XLMtf8E"
)
_hasher = PasswordHasher()
# A professor's reset link works once, for this long.
RESET_LINK_HOURS = 72
RESET_PATH = "/reset-password/"


def cookie_name() -> str:
    return SECURE_COOKIE_NAME if get_settings().cookie_secure else PLAIN_COOKIE_NAME


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def check_password(password_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(password_hash or DUMMY_PASSWORD_HASH, password) and bool(password_hash)
    except (VerificationError, InvalidHashError):
        return False


def hash_token(token: str) -> str:
    """SHA-256 of a login session or password reset token; only this is stored for those.
    Invite tokens are stored as they are (Invite.token) so the professor can show a link again."""
    return hashlib.sha256(token.encode()).hexdigest()


def _utc(moment: datetime | None) -> datetime | None:
    if moment is None:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def purge_expired_sessions(db: Session) -> None:
    now = datetime.now(UTC)
    idle_since = now - timedelta(hours=get_settings().session_idle_hours)
    db.execute(
        delete(LoginSession).where(or_(LoginSession.expires_at < now, LoginSession.last_seen_at < idle_since))
    )


def start_session(db: Session, user: User, response: Response) -> None:
    settings = get_settings()
    token = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    expires = now + timedelta(days=settings.session_days)
    purge_expired_sessions(db)
    db.add(LoginSession(token_hash=hash_token(token), user_id=user.id, expires_at=expires, last_seen_at=now))
    db.commit()
    response.set_cookie(
        cookie_name(),
        token,
        max_age=settings.session_days * 86400,
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
        path="/",
    )


def end_session(db: Session, token: str | None, response: Response) -> None:
    if token:
        session = db.get(LoginSession, hash_token(token))
        if session:
            db.delete(session)
            db.commit()
    response.delete_cookie(
        cookie_name(), path="/", secure=get_settings().cookie_secure, httponly=True, samesite="strict"
    )


def end_other_sessions(db: Session, user_id: int, keep_token: str | None = None) -> None:
    """Ends every login of the user except the one with keep_token (all of them if None).
    The caller commits."""
    query = delete(LoginSession).where(LoginSession.user_id == user_id)
    if keep_token:
        query = query.where(LoginSession.token_hash != hash_token(keep_token))
    db.execute(query)


def user_from_token(db: Session, token: str | None) -> User | None:
    """A login lasts at most session_days, and ends after session_idle_hours without a request."""
    if not token:
        return None
    session = db.get(LoginSession, hash_token(token))
    if session is None:
        return None
    now = datetime.now(UTC)
    if _utc(session.expires_at) < now:
        return None
    last_seen = _utc(session.last_seen_at)
    if last_seen is not None and last_seen < now - timedelta(hours=get_settings().session_idle_hours):
        return None
    if last_seen is None or now - last_seen >= LAST_SEEN_EVERY:
        session.last_seen_at = now
        db.commit()
    user = db.get(User, session.user_id)
    if user is not None and blocked_demo_email(user.email):
        return None  # a demo account's session ends when demo mode is off (app/demo.py)
    return user


def session_token(request: Request | WebSocket) -> str | None:
    return request.cookies.get(cookie_name())


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    user = user_from_token(db, session_token(request))
    if user is None:
        raise HTTPException(401, "Please log in.")
    return user


def websocket_user(websocket: WebSocket, db: Session) -> User | None:
    # Browsers send cookies on WebSockets from any site, so the origin must match the host.
    origin = websocket.headers.get("origin")
    host = websocket.headers.get("host")
    if origin and host and origin.split("://", 1)[-1] != host:
        return None
    return user_from_token(db, session_token(websocket))


def require_professor(user: User = Depends(current_user)) -> User:
    if user.role not in ("professor", "admin"):
        raise HTTPException(403, "Only professors can do this.")
    return user


def find_user_by_email(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == email.strip().lower()))


def professor_may_reset(db: Session, user: User) -> bool:
    """A professor's reset link is only for plain students: an account whose own role is student
    and that is not an active professor in any course. Everyone else is reset with the admin CLI,
    so a professor cannot take over a co-professor, a TA or an admin."""
    if user.role != "student":
        return False
    teaches = db.scalar(
        select(Enrollment.course_id)
        .where(
            Enrollment.user_id == user.id,
            Enrollment.role == "professor",
            Enrollment.removed_at.is_(None),
        )
        .limit(1)
    )
    return teaches is None


def is_active_member(db: Session, user_id: int | None, course_id: int | None, role: str) -> bool:
    if user_id is None or course_id is None:
        return False
    enrollment = db.get(Enrollment, (user_id, course_id))
    return enrollment is not None and enrollment.removed_at is None and enrollment.role == role


def close_open_reset_links(db: Session, user_id: int) -> None:
    """Marks every unused reset link of the user as used, so none outlives a password change, a new
    link or a removal from a course. The caller commits."""
    db.execute(
        update(PasswordReset)
        .where(PasswordReset.user_id == user_id, PasswordReset.used_at.is_(None))
        .values(used_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )


def new_reset_link(db: Session, user: User, created_by: User | None, course_id: int | None = None) -> dict:
    """A one-time link that sets a new password for the user. Only the token's hash is stored, so
    the link is shown once. Any older open link of the user stops working. course_id is the course
    whose professor made it (None from the CLI). The caller commits."""
    close_open_reset_links(db, user.id)
    token = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    reset = PasswordReset(
        user_id=user.id,
        created_by=created_by.id if created_by else None,
        course_id=course_id,
        token_hash=hash_token(token),
        created_at=now,
        expires_at=now + timedelta(hours=RESET_LINK_HOURS),
    )
    db.add(reset)
    return {"token": token, "path": RESET_PATH + token, "expires_at": reset.expires_at.isoformat()}
