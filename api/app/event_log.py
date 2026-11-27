"""Appending to and reading the event log. There is deliberately no update or delete of events here.

Section rules (app/section_rules.py): every workspace_created event gets the lab's rules at that
moment in its payload ("section_rules"), and append_lab_rules writes a section_rules event into
every workspace of a lab when a professor changes them. Both take the lab's rules lock first.

The workspace row also keeps the files the log rebuilds (log_files, as of event log_seq). Every
append updates them under the same lock, so checking a new batch costs only its own events instead
of a replay of the whole log.
"""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import section_rules
from app.chain import GENESIS_HASH, check_json_safe, event_hash, format_ts
from app.models import Event, Lab, PasswordResetRecord, User, Workspace
from app.replay import apply_event, replay_from_last_reset

# Types the browser may send. Runs, tests, tutor messages, submissions, resyncs and material views
# are written by the server itself, so a client cannot fake them.
CLIENT_EVENT_TYPES = {
    "edit",
    "paste",
    "focus_lost",
    "focus_gained",
    "section_switch",
    "file_create",
    "file_delete",
    "file_rename",
}
# Types that change the files (app/replay.py); the first two replace them entirely.
RESET_TYPES = {"workspace_created", "resync"}
FILE_STATE_TYPES = RESET_TYPES | {"edit", "file_create", "file_delete", "file_rename"}
_REPLAY_ERRORS = (ValueError, KeyError, TypeError, AttributeError)


def lock_workspace(db: Session, workspace_id: int) -> Workspace:
    """Takes the per-workspace row lock and reads the row again under it. SQLite has no row locks;
    there every transaction holds the database's write lock instead (app/db.py)."""
    return db.execute(
        select(Workspace)
        .where(Workspace.id == workspace_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()


def lock_lab_rules(db: Session, lab_id: int) -> Lab:
    """Takes the lab row's lock, held while its section rules change or a workspace records them, so
    a workspace created during a change cannot miss it. FOR NO KEY UPDATE does not block the key
    locks Postgres takes for inserts that refer to the lab (a new workspace)."""
    return db.execute(
        select(Lab)
        .where(Lab.id == lab_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    ).scalar_one()


def append_lab_rules(db: Session, lab_id: int, reason: str) -> int:
    """Appends a section_rules event to every workspace of the lab, each under its own lock with the
    normal chain. The caller holds lock_lab_rules, has made the change, and commits. Workspaces are
    locked in id order, so two changes to one lab cannot deadlock. Returns how many were written."""
    lab = db.get(Lab, lab_id)
    db.flush()
    payload = section_rules.rules_payload(db, lab, reason)
    workspace_ids = db.scalars(select(Workspace.id).where(Workspace.lab_id == lab_id).order_by(Workspace.id))
    count = 0
    for workspace_id in list(workspace_ids):
        append_events(db, workspace_id, [{"type": section_rules.EVENT_TYPE, "payload": payload}])
        count += 1
    return count


# Password resets in the record. When a reset link is made or used, or an admin resets the password
# with the CLI, the reset is kept per user (password_reset_log) and a password_reset event goes
# into every workspace the user has. A workspace created later carries the user's whole reset
# history in its workspace_created payload under "password_resets", so a lab opened after a reset
# shows it too. Both name no one: only roles and ids.
PASSWORD_RESET_TYPE = "password_reset"
PASSWORD_RESET_STAGES = ("link_created", "link_used", "admin_reset")
PASSWORD_RESETS_KEY = "password_resets"  # in workspace_created payloads


def lock_user(db: Session, user_id: int) -> None:
    """The user row's lock, held while a reset is recorded or a workspace of the user is created,
    so a workspace created during a reset either gets the event or has the reset in its history.
    FOR NO KEY UPDATE does not block the key lock a new workspace's insert takes on the user."""
    db.execute(select(User.id).where(User.id == user_id).with_for_update(key_share=True))


def password_reset_history(db: Session, user_id: int) -> list[dict]:
    """Every recorded reset of the user, oldest first:
    [{"stage", "by_role", "by_user_id", "course_id", "at"}], "at" in the server_ts format."""
    rows = db.scalars(
        select(PasswordResetRecord)
        .where(PasswordResetRecord.user_id == user_id)
        .order_by(PasswordResetRecord.id)
    )
    return [
        {
            "stage": row.stage,
            "by_role": row.by_role,
            "by_user_id": row.by_user_id,
            "course_id": row.course_id,
            "at": format_ts(row.created_at),
        }
        for row in rows
    ]


def append_password_reset(
    db: Session, user_id: int, stage: str, by_role: str, by_user_id: int | None, course_id: int | None
) -> int:
    """Records the reset in password_reset_log and appends a password_reset event, payload
    {"stage", "by_role", "by_user_id", "course_id"} and section_id null, to every workspace of the
    user in every course, each under its own lock with the normal chain. Takes the user's lock
    first, then the workspaces in id order (like append_lab_rules), so nothing can deadlock.
    by_user_id and course_id say who made the link (None for the admin CLI); for "link_used" that
    is the link's maker, not whoever opened it. The caller commits."""
    if stage not in PASSWORD_RESET_STAGES or by_role not in ("professor", "admin"):
        raise ValueError(f"Unknown password reset stage or role: {stage}, {by_role}")
    lock_user(db, user_id)
    db.add(
        PasswordResetRecord(
            user_id=user_id,
            stage=stage,
            by_role=by_role,
            by_user_id=by_user_id,
            course_id=course_id,
            created_at=datetime.now(UTC),
        )
    )
    db.flush()
    payload = {"stage": stage, "by_role": by_role, "by_user_id": by_user_id, "course_id": course_id}
    query = select(Workspace.id).where(Workspace.user_id == user_id).order_by(Workspace.id)
    count = 0
    for workspace_id in list(db.scalars(query)):
        append_events(db, workspace_id, [{"type": PASSWORD_RESET_TYPE, "payload": dict(payload)}])
        count += 1
    return count


def _with_rules_at_creation(db: Session, lab_id: int, entries: list[dict]) -> list[dict]:
    """Copies of the entries where each workspace_created payload also holds the lab's section
    rules at that moment, under "section_rules". The caller's dicts are not changed."""
    lab = lock_lab_rules(db, lab_id)
    rules = section_rules.rules_payload(db, lab, "workspace_created")
    result = []
    for entry in entries:
        if entry["type"] == "workspace_created":
            entry = {**entry, "payload": {**entry["payload"], section_rules.PAYLOAD_KEY: rules}}
        result.append(entry)
    return result


def _advance(files: dict | None, event_type: str, payload: dict) -> dict | None:
    if event_type in RESET_TYPES:
        try:
            return dict(payload["files"])
        except _REPLAY_ERRORS:
            return None
    if files is None:
        return None  # the log is already broken; only a reset makes the files known again
    try:
        return apply_event(files, event_type, payload)
    except _REPLAY_ERRORS:
        return None


def _log_state(db: Session, workspace: Workspace, last: int) -> dict | None:
    """The files as of event `last`, rebuilt from the log once if the stored state is stale."""
    if workspace.log_seq != last:
        events = [event_to_dict(e) for e in list_events(db, workspace.id)]
        try:
            workspace.log_files = replay_from_last_reset(events)
        except _REPLAY_ERRORS:
            workspace.log_files = None
        workspace.log_seq = last
    return workspace.log_files


def current_files(db: Session, workspace: Workspace) -> dict | None:
    """The files the stored log rebuilds, or None if it cannot be replayed (an old broken log).
    The caller holds the workspace lock."""
    return _log_state(db, workspace, last_seq(db, workspace.id))


def append_events(
    db: Session, workspace_id: int, entries: list[dict], now: datetime | None = None
) -> list[Event]:
    """entries: dicts with type, payload, and optionally section_id, client_ts and client_seq.
    A workspace_created payload gets the lab's section rules added (_with_rules_at_creation) and the
    owner's password reset history (password_reset_history) when the owner has any.

    Locks the workspace row so two batches for the same workspace cannot fork the chain, and keeps
    the workspace's log_files and log_seq in step. The caller commits.
    """
    if any(entry["type"] == "workspace_created" for entry in entries):
        owner_id, lab_id = db.execute(
            select(Workspace.user_id, Workspace.lab_id).where(Workspace.id == workspace_id)
        ).one()
        lock_user(db, owner_id)  # before the lab's lock, the same order as append_password_reset
        history = password_reset_history(db, owner_id)
        if history:  # left out when there is none, so the payload of most workspaces is unchanged
            entries = [
                {**e, "payload": {**e["payload"], PASSWORD_RESETS_KEY: history}}
                if e["type"] == "workspace_created"
                else e
                for e in entries
            ]
        entries = _with_rules_at_creation(db, lab_id, entries)
    workspace = lock_workspace(db, workspace_id)
    last = db.scalar(
        select(Event).where(Event.workspace_id == workspace_id).order_by(Event.seq.desc()).limit(1)
    )
    prev_hash = last.hash if last else GENESIS_HASH
    seq = last.seq if last else 0
    changes_files = any(entry["type"] in FILE_STATE_TYPES for entry in entries)
    state_is_current = workspace.log_seq == seq
    files = _log_state(db, workspace, seq) if changes_files else None
    server_ts = (now or datetime.now(UTC)).astimezone(UTC)
    created = []
    for entry in entries:
        check_json_safe(entry["payload"])
        seq += 1
        event = Event(
            workspace_id=workspace_id,
            section_id=entry.get("section_id"),
            seq=seq,
            client_ts=entry.get("client_ts"),
            client_seq=entry.get("client_seq"),
            server_ts=server_ts,
            type=entry["type"],
            payload=entry["payload"],
            prev_hash=prev_hash,
        )
        event.hash = event_hash(
            workspace_id=workspace_id,
            seq=seq,
            section_id=event.section_id,
            client_ts=event.client_ts,
            server_ts=format_ts(server_ts),
            type=event.type,
            payload=event.payload,
            prev_hash=prev_hash,
        )
        prev_hash = event.hash
        db.add(event)
        created.append(event)
        if changes_files and entry["type"] in FILE_STATE_TYPES:
            files = _advance(files, entry["type"], entry["payload"])
    if changes_files:
        workspace.log_files, workspace.log_seq = files, seq
    elif state_is_current:
        workspace.log_seq = seq  # nothing here changes files, so the stored state stays right
    db.flush()
    return created


def append_event(
    db: Session, workspace_id: int, type: str, payload: dict, section_id: int | None = None
) -> Event:
    return append_events(db, workspace_id, [{"type": type, "payload": payload, "section_id": section_id}])[0]


def list_events(db: Session, workspace_id: int, up_to_seq: int | None = None) -> list[Event]:
    query = select(Event).where(Event.workspace_id == workspace_id)
    if up_to_seq is not None:
        query = query.where(Event.seq <= up_to_seq)
    return list(db.scalars(query.order_by(Event.seq)))


def event_to_dict(event: Event) -> dict:
    """The hashed fields plus prev_hash and hash. client_seq is not part of it."""
    return {
        "workspace_id": event.workspace_id,
        "seq": event.seq,
        "section_id": event.section_id,
        "client_ts": event.client_ts,
        "server_ts": format_ts(event.server_ts),
        "type": event.type,
        "payload": event.payload,
        "prev_hash": event.prev_hash,
        "hash": event.hash,
    }


def last_seq(db: Session, workspace_id: int) -> int:
    last = db.scalar(
        select(Event.seq).where(Event.workspace_id == workspace_id).order_by(Event.seq.desc()).limit(1)
    )
    return last or 0


def last_file_change_time(db: Session, workspace_id: int) -> datetime | None:
    """server_ts of the last event that changed the files, or None if there is none."""
    moment = db.scalar(
        select(Event.server_ts)
        .where(Event.workspace_id == workspace_id, Event.type.in_(FILE_STATE_TYPES))
        .order_by(Event.seq.desc())
        .limit(1)
    )
    if moment is not None and moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment
