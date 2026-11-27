"""SQLAlchemy models. Events are append-only: the app role may only INSERT and SELECT them."""

from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.db_types import Embedding


def utcnow() -> datetime:
    return datetime.now(UTC)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20))  # student, professor, admin
    password_hash: Mapped[str | None] = mapped_column(String(200))
    notice_accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LoginSession(Base):
    __tablename__ = "login_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Last request with this login (written at most once a minute), for the idle timeout.
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Course(Base):
    __tablename__ = "courses"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    term: Mapped[str] = mapped_column(String(50))
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Enrollment(Base):
    __tablename__ = "enrollments"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id"), primary_key=True)
    role: Mapped[str] = mapped_column(String(20))  # student or professor
    # Set when a professor removes the student from the course. The row stays (the app role cannot
    # delete enrollments), and so do the student's workspaces and events. A new invite clears it.
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Invite(Base):
    __tablename__ = "invites"
    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id"))
    email: Mapped[str] = mapped_column(String(320))
    token: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The course role the invite gives: student, or professor for a co-professor.
    role: Mapped[str] = mapped_column(String(20), default="student", server_default="student")
    # Set when a professor takes back an unused invite; the link then no longer works.
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PasswordReset(Base):
    """A one-time link that sets a new password. Only the SHA-256 of the token is stored."""

    __tablename__ = "password_resets"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    # The professor who made the link, or null when an admin made it with the CLI.
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    # The course whose professor made the link (null for the CLI). Using the link checks again that
    # the user is still a student there and the maker still a professor there.
    course_id: Mapped[int | None] = mapped_column(ForeignKey("courses.id"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PasswordResetRecord(Base):
    """Every password reset of an account (a link made or used, or an admin reset with the CLI),
    kept per user so a workspace opened later still shows them (app/event_log.py). Only inserted:
    the app role cannot change or delete these rows (alembic/env.py APPEND_ONLY_TABLES)."""

    __tablename__ = "password_reset_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    stage: Mapped[str] = mapped_column(String(20))  # link_created, link_used, admin_reset
    by_role: Mapped[str] = mapped_column(String(20))  # professor or admin
    by_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    course_id: Mapped[int | None] = mapped_column(ForeignKey("courses.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Lab(Base):
    __tablename__ = "labs"
    id: Mapped[int] = mapped_column(primary_key=True)
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id"))
    title: Mapped[str] = mapped_column(String(200))
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Archived labs are hidden from students and take no new work. Never deleted: events refer to them.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Section(Base):
    __tablename__ = "sections"
    id: Mapped[int] = mapped_column(primary_key=True)
    lab_id: Mapped[int] = mapped_column(ForeignKey("labs.id"))
    position: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200))
    prompt: Mapped[str] = mapped_column(Text, default="")
    # 0 closed book, 1 assigned materials, 2 course tutor. 3 and 4 are reserved for later.
    ai_level: Mapped[int] = mapped_column(Integer, default=0)
    tutor_code_line_limit: Mapped[int] = mapped_column(Integer, default=3)
    # Archived sections are hidden from students and take no new work. Never deleted: events refer to them.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Material(Base):
    __tablename__ = "materials"
    id: Mapped[int] = mapped_column(primary_key=True)
    section_id: Mapped[int] = mapped_column(ForeignKey("sections.id"))
    filename: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(20))  # pdf, slides, markdown, text
    storage_path: Mapped[str] = mapped_column(String(500))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MaterialChunk(Base):
    __tablename__ = "material_chunks"
    id: Mapped[int] = mapped_column(primary_key=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id", ondelete="CASCADE"), index=True)
    page_or_slide: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Embedding())


class TestCase(Base):
    __tablename__ = "test_cases"
    __test__ = False  # tell pytest this is not a test class
    id: Mapped[int] = mapped_column(primary_key=True)
    section_id: Mapped[int] = mapped_column(ForeignKey("sections.id"))
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20))  # io or pytest
    stdin: Mapped[str] = mapped_column(Text, default="")
    expected_stdout: Mapped[str] = mapped_column(Text, default="")
    pytest_code: Mapped[str] = mapped_column(Text, default="")


class Workspace(Base):
    __tablename__ = "workspaces"
    __table_args__ = (UniqueConstraint("user_id", "lab_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    lab_id: Mapped[int] = mapped_column(ForeignKey("labs.id"))
    # Latest autosaved code. A cache: the event log is the source of truth.
    files: Mapped[dict] = mapped_column(JSON, default=dict)
    # Highest client_seq accepted, so a resent batch is not stored twice.
    last_client_seq: Mapped[int] = mapped_column(BigInteger, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # The files the event log rebuilds as of event log_seq, kept up to date by append_events so a
    # batch need not replay the whole log. Null with log_seq equal to the last seq means the log
    # cannot be replayed; any other log_seq means "stale, rebuild once" (rows from before 0003).
    log_files: Mapped[dict | None] = mapped_column(JSON)
    log_seq: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # The tab or device that opened the workspace last. Only it may send events and autosaves.
    writer_session: Mapped[str | None] = mapped_column(String(64))


class Event(Base):
    """Append-only. The app never updates or deletes these rows, and its database role cannot."""

    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint("workspace_id", "seq"),
        Index("ix_events_workspace_client_seq", "workspace_id", "client_seq"),
    )
    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id"), index=True)
    section_id: Mapped[int | None] = mapped_column(ForeignKey("sections.id"))
    seq: Mapped[int] = mapped_column(Integer)
    client_ts: Mapped[int | None] = mapped_column(BigInteger)  # milliseconds since epoch, from the browser
    server_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    type: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSON)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))
    # The browser's number for this event, to tell a resend from a conflicting one. Not part of the
    # hash (app/chain.py), and null for events the server writes itself.
    client_seq: Mapped[int | None] = mapped_column(BigInteger)


class Run(Base):
    __tablename__ = "runs"
    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id"), index=True)
    section_id: Mapped[int | None] = mapped_column(ForeignKey("sections.id"))
    kind: Mapped[str] = mapped_column(String(20), default="run")  # run or test
    # For kind "test": which test, and who asked for the run (the student, or a professor). A
    # professor may still delete a test; its runs then keep everything but the test_id.
    test_id: Mapped[int | None] = mapped_column(ForeignKey("test_cases.id", ondelete="SET NULL"))
    requested_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    code_snapshot: Mapped[dict] = mapped_column(JSON)
    stdin: Mapped[str] = mapped_column(Text, default="")
    stdout: Mapped[str] = mapped_column(Text, default="")
    stderr: Mapped[str] = mapped_column(Text, default="")
    exit_code: Mapped[int | None] = mapped_column(Integer)
    timed_out: Mapped[bool] = mapped_column(Boolean, default=False)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TutorMessage(Base):
    __tablename__ = "tutor_messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id"), index=True)
    section_id: Mapped[int] = mapped_column(ForeignKey("sections.id"))
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)
    citations: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20))  # answered or declined
    code_lines_removed: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Submission(Base):
    __tablename__ = "submissions"
    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id"), index=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    snapshot: Mapped[dict] = mapped_column(JSON)
    last_event_seq: Mapped[int] = mapped_column(Integer)
    # Hash of the submit event: a receipt for the student. Empty for submissions made before 0002.
    chain_head: Mapped[str | None] = mapped_column(String(64))
    test_results: Mapped[list] = mapped_column(JSON, default=list)
    # Whether replaying the event log rebuilds exactly the submitted files.
    replay_matches: Mapped[bool] = mapped_column(Boolean)
