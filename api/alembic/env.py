"""Migrations run as the schema owner (MIGRATION_DATABASE_URL). After every upgrade on Postgres,
the app role is granted what it needs and no more: SELECT and INSERT everywhere, UPDATE only on the
columns the app changes, DELETE only where the app deletes, and never UPDATE, DELETE or TRUNCATE on
events."""

import re

from alembic import context
from pgvector.sqlalchemy import Vector
from sqlalchemy import text
from sqlalchemy.dialects.postgresql.base import ischema_names

from app import models  # noqa: F401  (registers the tables)
from app.config import get_settings
from app.db import Base, make_engine

# The password reset history (password_reset_log) is append-only too: it is what puts a reset into
# a workspace opened later, so the app must not be able to remove one.
APPEND_ONLY_TABLES = ("events", "password_reset_log")
# Let `alembic check` read pgvector columns back from Postgres.
ischema_names["vector"] = Vector


# The app role may UPDATE only these columns. Nothing that says who owns what (user_id, lab_id,
# course_id, section_id, role, email) is in the list, so the app role cannot move a workspace to
# another student or make anyone a professor. Tables not listed get no UPDATE at all.
APP_UPDATABLE_COLUMNS = {
    "users": ("name", "password_hash", "notice_accepted_at"),
    "login_sessions": ("last_seen_at",),
    "courses": ("name", "term"),
    "enrollments": ("removed_at",),
    "invites": ("accepted_at", "revoked_at"),
    "labs": ("title", "due_at", "archived_at"),
    "sections": ("title", "prompt", "ai_level", "tutor_code_line_limit", "position", "archived_at"),
    "test_cases": ("name", "kind", "stdin", "expected_stdout", "pytest_code"),
    "password_resets": ("used_at",),
    "workspaces": ("files", "last_client_seq", "updated_at", "log_files", "log_seq", "writer_session"),
}
# The app role may DELETE rows only here: logouts, and materials and tests a professor removes.
# A student removed from a course keeps the enrollment row, marked with removed_at.
APP_DELETABLE_TABLES = ("login_sessions", "materials", "material_chunks", "test_cases")
SAFE_NAME = re.compile(r"[a-z_][a-z0-9_]*")


def _name(value: str) -> str:
    if not SAFE_NAME.fullmatch(value):
        raise ValueError(f"Unsafe SQL name: {value}")
    return value


def grant_app_role(connection) -> None:
    role = _name(get_settings().app_db_role)
    exists = connection.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).scalar()
    if not exists:
        print(f"Role {role} does not exist; skipping grants.")
        return
    connection.execute(text(f"GRANT USAGE ON SCHEMA public TO {role}"))
    # Start from nothing, so rights from older migrations (a blanket UPDATE, DELETE) are taken away.
    # Revoking a table privilege also revokes it on every column.
    connection.execute(text(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {role}"))
    connection.execute(text(f"GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA public TO {role}"))
    connection.execute(text(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {role}"))
    for table, columns in APP_UPDATABLE_COLUMNS.items():
        column_list = ", ".join(_name(c) for c in columns)
        connection.execute(text(f"GRANT UPDATE ({column_list}) ON {_name(table)} TO {role}"))
    for table in APP_DELETABLE_TABLES:
        connection.execute(text(f"GRANT DELETE ON {_name(table)} TO {role}"))
    # Never: UPDATE, DELETE or TRUNCATE on events (append-only), or any change to alembic_version.
    for table in APPEND_ONLY_TABLES:
        connection.execute(text(f"REVOKE UPDATE, DELETE, TRUNCATE ON {table} FROM {role}"))
    connection.execute(text(f"REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON alembic_version FROM {role}"))


def run_migrations_online() -> None:
    settings = get_settings()
    url = context.config.attributes.get("url") or settings.migration_database_url or settings.database_url
    engine = make_engine(url)
    with engine.connect() as connection:
        if connection.dialect.name == "postgresql":
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            connection.commit()
        context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()
            if connection.dialect.name == "postgresql":
                grant_app_role(connection)


run_migrations_online()
