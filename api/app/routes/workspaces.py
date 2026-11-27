"""A student's workspace: autosaved files, the event log, sandboxed runs, tests, submission and the tutor."""

import asyncio
import logging
import secrets
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import limits
from app.access import (
    SECTION_NOT_IN_LAB,
    lab_sections,
    refusal,
    require_lab_page,
    section_in_lab,
    section_of_lab,
    workspace_for_professor,
    workspace_for_viewing,
    workspace_for_working,
)
from app.apply_check import FILE_EVENT_TYPES, EventDoesNotApply, apply_checked
from app.auth import current_user, websocket_user
from app.chain import MAX_SAFE_INTEGER, canonical_json, check_json_safe
from app.db import get_db, new_session
from app.event_log import (
    CLIENT_EVENT_TYPES,
    append_event,
    append_events,
    current_files,
    event_to_dict,
    last_file_change_time,
    last_seq,
    list_events,
    lock_workspace,
)
from app.files import STARTER_FILES, check_file_text, is_allowed_name, validate_entry, validate_files
from app.grading import not_run_result, result_summary, run_tests, store_test_runs
from app.models import Course, Event, Lab, Run, Submission, TestCase, TutorMessage, User, Workspace, utcnow
from app.routes.labs import tutor_message_json
from app.runner_client import RunnerClient, RunnerUnavailable, get_runner
from app.text_safety import clean_text, clean_value
from app.tutor.embeddings import Embedder, get_embedder
from app.tutor.provider import ModelProvider, get_provider
from app.tutor.service import ask

router = APIRouter(prefix="/api")
log = logging.getLogger(__name__)

MAX_STORED_OUTPUT = 64_000
MAX_EVENT_BYTES = 300_000
MAX_BATCH = 500
EVENT_BATCHES_PER_MINUTE = 120
EVENT_BYTES_PER_MINUTE = 5 * 1024 * 1024
TUTOR_QUESTIONS_PER_MINUTE = 10
TUTOR_QUESTIONS_PER_DAY = 200
MAX_QUESTION_CHARS = 2000
TOO_MANY_RUNS = "Too many runs at once, try again in a moment."
CLOSE_TOO_MANY_RUNS = 4429
STALE_RUN = (
    "This lab is open in another tab or on another device, so this one is read-only. Reload to continue here."
)


class ClientEvent(BaseModel):
    # No upper bound here: a value far ahead is a client_seq_gap (409), like any other gap.
    client_seq: int = Field(ge=1)
    type: str
    payload: dict
    client_ts: int | None = Field(default=None, ge=0, le=MAX_SAFE_INTEGER)
    section_id: int | None = None


class EventBatch(BaseModel):
    # Required, but checked in the route so that a missing value is a 400, not a 422.
    writer_session: str | None = None
    events: list[ClientEvent] = Field(max_length=MAX_BATCH)


class FilesBody(BaseModel):
    writer_session: str | None = None
    files: dict[str, str]


class SectionRef(BaseModel):
    section_id: int
    entry: str = "main.py"


class SubmitBody(BaseModel):
    entry: str = "main.py"


class ProfessorTestRun(BaseModel):
    """section_id None runs every section's tests; submission_id None uses the current files."""

    section_id: int | None = None
    submission_id: int | None = None
    entry: str = "main.py"


class TutorQuestion(BaseModel):
    section_id: int
    question: str


def is_late(submission: Submission, due_at: datetime | None) -> bool:
    """Late submissions are accepted; they are only marked."""
    return due_at is not None and _as_utc(submission.submitted_at) > _as_utc(due_at)


def submission_json(submission: Submission, due_at: datetime | None = None) -> dict:
    """due_at is the lab's due date; without it a submission is never marked late."""
    return {
        "id": submission.id,
        "submitted_at": submission.submitted_at.isoformat(),
        "late": is_late(submission, due_at),
        "last_event_seq": submission.last_event_seq,
        # Receipt: the hash of the submit event. Whoever keeps it can later check that an exported
        # log still contains this exact submission.
        "chain_head": submission.chain_head,
        "replay_matches": submission.replay_matches,
        "test_results": submission.test_results,
        "snapshot": submission.snapshot,
    }


def workspace_json(db: Session, workspace: Workspace) -> dict:
    """files is the state the client must load as its starting point; the client's next event
    uses client_seq last_client_seq + 1, and every events or files request carries writer_session."""
    submissions = db.scalars(
        select(Submission).where(Submission.workspace_id == workspace.id).order_by(Submission.id.desc())
    )
    due_at = db.get(Lab, workspace.lab_id).due_at
    return {
        "id": workspace.id,
        "lab_id": workspace.lab_id,
        "files": workspace.files,
        "last_client_seq": workspace.last_client_seq,
        "last_seq": last_seq(db, workspace.id),
        "writer_session": workspace.writer_session,
        "submissions": [submission_json(s, due_at) for s in submissions],
    }


def stored_events(db: Session, workspace_id: int) -> list[dict]:
    return [event_to_dict(e) for e in list_events(db, workspace_id)]


def _as_utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _files_are_valid(files) -> bool:
    try:
        validate_files(files)
    except HTTPException:
        return False
    return True


def _file_name(payload: dict, key: str = "file") -> None:
    if not is_allowed_name(payload.get(key)):
        raise HTTPException(400, f"Not an allowed file name: {payload.get(key)!r}")


def _section_ref(value, section_ids: set[int], what: str) -> None:
    if value is None:
        return
    if type(value) is not int or value not in section_ids:
        message = f"section_switch {what} must be a section of this lab or null."
        raise refusal(400, "section_not_in_lab", message)


def _check_section_switch(payload: dict, section_ids: set[int], open_section_ids: set[int]) -> None:
    """from: null or any section of this lab, archived ones too (the student may be leaving one).
    to: null or any section of this lab, archived ones too: a click on a section archived a moment
    later still records what the student did (work there stays refused). When the client moves a
    student off a section that was archived it adds reason "section_archived" and
    archived_section_id, which must be an archived section of this lab; any other reason, or
    archived_section_id alone, is refused."""
    _section_ref(payload.get("from"), section_ids, "from")
    _section_ref(payload.get("to"), section_ids, "to")
    if "reason" not in payload and "archived_section_id" not in payload:
        return
    archived_id = payload.get("archived_section_id")
    if payload.get("reason") != "section_archived" or type(archived_id) is not int:
        raise HTTPException(
            400, 'section_switch reason must be "section_archived" with an archived_section_id.'
        )
    if archived_id not in section_ids:
        raise refusal(400, "section_not_in_lab", "archived_section_id must be a section of this lab.")
    if archived_id in open_section_ids:
        raise HTTPException(400, "archived_section_id must be a section that is archived.")


def check_payload(
    event_type: str, payload: dict, section_ids: set[int], open_section_ids: set[int] | None = None
) -> dict:
    """Checks a client event's payload and returns the payload to store.

    section_ids: every section of the lab, archived ones too; open_section_ids: the ones not
    archived (all of section_ids when not given). Events that change files must have the shape
    replay expects. File text that holds NUL or is not
    valid Unicode is refused (a workspace file never may hold it); other text is cleaned instead.
    """
    if event_type == "edit":
        _file_name(payload)
        changes = payload.get("changes")
        if not isinstance(changes, list):
            raise HTTPException(400, "An edit needs a list of changes.")
        for change in changes:
            if not (
                isinstance(change, dict)
                and type(change.get("offset")) is int
                and type(change.get("length")) is int
                and isinstance(change.get("text"), str)
                and change["offset"] >= 0
                and change["length"] >= 0
            ):
                raise HTTPException(400, "Each change needs an offset, a length and text.")
            check_file_text(payload["file"], change["text"])
        return payload
    if event_type == "file_create":
        _file_name(payload)
        check_file_text(payload["file"], payload.get("content", ""))
        return payload
    if event_type == "file_delete":
        _file_name(payload)
        return payload
    if event_type == "file_rename":
        _file_name(payload)
        _file_name(payload, "new_name")
        return payload
    if event_type == "paste":
        _file_name(payload)
        content = payload.get("content")
        if not isinstance(content, str) or type(payload.get("external")) is not bool:
            raise HTTPException(400, "A paste needs file, content (text) and external (true or false).")
        content = clean_text(content)
        # The server counts the length itself (UTF-16 units, like the browser); a client value is ignored.
        return {
            "file": payload["file"],
            "content": content,
            "external": payload["external"],
            "length": len(content.encode("utf-16-le")) // 2,
        }
    if event_type == "section_switch":
        _check_section_switch(
            payload, section_ids, section_ids if open_section_ids is None else open_section_ids
        )
        return clean_value(payload)
    # focus_lost and focus_gained: any small object, with its text cleaned.
    return clean_value(payload)


@router.get("/labs/{lab_id}/workspace")
def open_workspace(lab_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Returns the files the client must start from, the last_client_seq it continues after, and a
    new writer_session. A student whose work here is closed (removed, or the lab archived) gets
    403 "not_enrolled" / "lab_archived" (app/access.py require_lab_page). Opening makes this
    caller the only writer: an older tab or device gets 409 stale_writer from then on.

    Under the workspace lock the newer of log and autosave wins. "Newer" compares the autosave with
    the last event that changed the files (runs, tutor questions and the like do not count). An
    autosave newer than that which differs from the log is recorded openly as a resync, for example
    when a tab closed before its last batch was sent. An older autosave is a stale cache and is
    replaced by the log's files, with no event. If the log cannot be replayed, it is reset to the
    autosave with a resync.
    """
    lab, _ = require_lab_page(db, user, lab_id, roles=("student",))
    workspace = db.scalar(select(Workspace).where(Workspace.user_id == user.id, Workspace.lab_id == lab_id))
    if workspace is None:
        workspace = _create_workspace(db, user, lab)

    workspace = lock_workspace(db, workspace.id)
    from_log = current_files(db, workspace)
    autosave = workspace.files
    if from_log is None:
        target = autosave if _files_are_valid(autosave) else dict(STARTER_FILES)
        append_event(
            db, workspace.id, "resync", {"files": target, "reason": "event log could not be replayed"}
        )
        workspace.files = target
    elif from_log != autosave:
        last_change = last_file_change_time(db, workspace.id)
        autosave_is_newer = last_change is None or _as_utc(workspace.updated_at) > last_change
        if autosave_is_newer and _files_are_valid(autosave):
            reason = "autosave differs from event log"
            append_event(db, workspace.id, "resync", {"files": autosave, "reason": reason})
        else:
            workspace.files = from_log
            workspace.updated_at = datetime.now(UTC)
    workspace.writer_session = secrets.token_urlsafe(24)
    db.commit()
    return workspace_json(db, workspace)


def _create_workspace(db: Session, user: User, lab) -> Workspace:
    workspace = Workspace(user_id=user.id, lab_id=lab.id, files=dict(STARTER_FILES))
    db.add(workspace)
    try:
        db.flush()
    except IntegrityError:
        # Opened in two tabs at once: the other request created it first.
        db.rollback()
        return db.scalar(select(Workspace).where(Workspace.user_id == user.id, Workspace.lab_id == lab.id))
    sections = lab_sections(db, lab.id)
    course = db.get(Course, lab.course_id)
    # Who and what the log belongs to, so an export can show it was not moved to someone else.
    payload = {"files": dict(STARTER_FILES), "user_id": user.id, "lab_id": lab.id, "course_id": course.id}
    append_event(db, workspace.id, "workspace_created", payload, sections[0].id if sections else None)
    db.commit()
    return workspace


def _conflict(reason: str, last_client_seq: int, **extra) -> HTTPException:
    return HTTPException(409, {"reason": reason, "last_client_seq": last_client_seq, **extra})


def _require_writer(writer_session: str | None) -> str:
    if not writer_session:
        raise HTTPException(400, "writer_session is required. Open the workspace to get one.")
    return writer_session


def _check_writer(workspace: Workspace, writer_session: str) -> None:
    """Under the lock: only the tab that opened the workspace last may write."""
    current = workspace.writer_session
    if current is None or not secrets.compare_digest(
        current.encode(), writer_session.encode("utf-8", "replace")
    ):
        raise _conflict("stale_writer", workspace.last_client_seq)


@router.put("/workspaces/{workspace_id}/files")
def autosave(
    workspace_id: int, body: FilesBody, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    workspace_for_working(db, user, workspace_id)
    writer = _require_writer(body.writer_session)
    files = validate_files(body.files)
    workspace = lock_workspace(db, workspace_id)
    _check_writer(workspace, writer)
    workspace.files = files
    workspace.updated_at = datetime.now(UTC)
    db.commit()
    return {"ok": True, "updated_at": workspace.updated_at.isoformat()}


@router.post("/workspaces/{workspace_id}/events")
def receive_events(
    workspace_id: int, body: EventBatch, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    """Stores a batch of client events from the current writer_session.

    - Another writer_session (an older tab or device): 409 stale_writer, nothing stored.
    - client_seq values the server already has are resends. A resend identical to what was stored
      is skipped; one with a different type or payload is 409 conflicting_resend.
    - The first new client_seq must be exactly last_client_seq + 1 and each next one one more;
      otherwise 409 client_seq_gap.
    - Any invalid event (400) refuses the whole batch: nothing from it is stored.
    - A file-changing event that does not apply to the current files gets 409 event_does_not_apply.
      The events before it are stored, and last_client_seq says how far.
    - The answer is {"last_client_seq", "stored", "archived_section_ids"}: the ids of this lab's
      archived sections, so a tab that is only typing learns soon that its section was archived.
    - Events tagged with an archived section of this lab are stored: they record what happened in
      a tab that was open when the section was archived. A section of another lab is 400
      section_not_in_lab. Runs, tests and tutor questions in an archived section are refused.
    """
    workspace, lab = workspace_for_working(db, user, workspace_id)
    writer = _require_writer(body.writer_session)
    payload_bytes = 0
    for event in body.events:
        try:
            check_json_safe(event.payload)
            payload_bytes += len(canonical_json(event.payload))
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
    key = f"workspace:{workspace.id}"
    if not limits.event_batches.allow(key, limit=EVENT_BATCHES_PER_MINUTE):
        raise HTTPException(429, "Too many event batches; slow down.")
    if not limits.event_bytes.allow(key, limit=EVENT_BYTES_PER_MINUTE, amount=payload_bytes):
        raise HTTPException(429, "Too much event data in the last minute; slow down.")

    workspace = lock_workspace(db, workspace_id)
    _check_writer(workspace, writer)
    last = workspace.last_client_seq
    all_sections = lab_sections(db, lab.id, include_archived=True)
    section_ids = {s.id for s in all_sections}
    open_section_ids = {s.id for s in all_sections if s.archived_at is None}
    resent, new_events, seen = [], [], {}
    for event in sorted(body.events, key=lambda e: e.client_seq):
        first = seen.get(event.client_seq)
        if first is not None:
            # The same event twice in one batch is skipped; two different events with one number
            # are a conflicting resend, as they would be across batches.
            first_entry, entry = _resend_entry(first, section_ids), _resend_entry(event, section_ids)
            if (first_entry["type"], first_entry["payload"]) != (entry["type"], entry["payload"]):
                raise _conflict("conflicting_resend", last, client_seq=event.client_seq)
            continue
        seen[event.client_seq] = event
        (resent if event.client_seq <= last else new_events).append(event)
    for expected, event in enumerate(new_events, start=last + 1):
        if event.client_seq != expected:
            raise _conflict("client_seq_gap", last)

    # Every check that can refuse the batch runs before anything is stored.
    entries = [_entry(event, section_ids, open_section_ids) for event in new_events]
    _check_resends(db, workspace, [_resend_entry(event, section_ids) for event in resent])

    # Apply each file-changing event to the current files, in order.
    files = current_files(db, workspace) if any(e["type"] in FILE_EVENT_TYPES for e in entries) else None
    accepted, refused = [], None
    for entry in entries:
        if entry["type"] in FILE_EVENT_TYPES:
            try:
                if files is None:
                    raise EventDoesNotApply("the stored log cannot be replayed; open the workspace again")
                files = apply_checked(files, entry["type"], entry["payload"])
            except EventDoesNotApply:
                refused = entry
                break
        accepted.append(entry)

    if accepted:
        append_events(db, workspace.id, accepted)
        workspace.last_client_seq = accepted[-1]["client_seq"]
        db.commit()
    if refused is not None:
        raise _conflict("event_does_not_apply", workspace.last_client_seq, client_seq=refused["client_seq"])
    archived_section_ids = sorted(s.id for s in all_sections if s.archived_at is not None)
    return {
        "last_client_seq": workspace.last_client_seq,
        "stored": len(accepted),
        "archived_section_ids": archived_section_ids,
    }


def _entry(event: ClientEvent, section_ids: set[int], open_section_ids: set[int]) -> dict:
    if event.type not in CLIENT_EVENT_TYPES:
        raise HTTPException(400, f"Unknown event type: {event.type}")
    payload = check_payload(event.type, event.payload, section_ids, open_section_ids)
    if len(canonical_json(payload)) > MAX_EVENT_BYTES:
        raise HTTPException(400, "An event is too large.")
    if event.section_id is not None and event.section_id not in section_ids:
        raise refusal(400, "section_not_in_lab", SECTION_NOT_IN_LAB)
    return {
        "client_seq": event.client_seq,
        "type": event.type,
        "payload": payload,
        "client_ts": event.client_ts,
        "section_id": event.section_id,
    }


def _resend_entry(event: ClientEvent, section_ids: set[int]) -> dict:
    """A resent event, normalised the way it was when stored, but not checked against the lab as it
    is now: a section_switch to a section archived since then was valid when it was stored, and
    refusing its resend would make the client drop and renumber pending keystrokes. If it no longer
    normalises at all, the raw payload is compared, so only an exact copy passes."""
    try:
        return _entry(event, section_ids, section_ids)
    except HTTPException:
        return {"client_seq": event.client_seq, "type": event.type, "payload": event.payload}


def _check_resends(db: Session, workspace: Workspace, resent: list[dict]) -> None:
    """A resend must be the event stored under its client_seq, compared after the same normalising
    (so the length a client sent with a paste does not matter). Events stored before client_seq was
    recorded cannot be compared and are skipped as before."""
    if not resent:
        return
    numbers = [entry["client_seq"] for entry in resent]
    query = select(Event).where(Event.workspace_id == workspace.id, Event.client_seq.in_(numbers))
    stored = {event.client_seq: event for event in db.scalars(query)}
    for entry in resent:
        original = stored.get(entry["client_seq"])
        if original is not None and (original.type != entry["type"] or original.payload != entry["payload"]):
            raise _conflict("conflicting_resend", workspace.last_client_seq, client_seq=entry["client_seq"])


def _error_frame(error: HTTPException) -> dict:
    """{"type": "error", "message"} plus "reason" when the refusal has one (app/access.py)."""
    if isinstance(error.detail, dict):
        return {"type": "error", "reason": error.detail.get("reason"), "message": error.detail.get("message")}
    return {"type": "error", "message": error.detail}


async def _safe_send(websocket: WebSocket, message: dict) -> None:
    try:
        await websocket.send_json(message)
    except (WebSocketDisconnect, RuntimeError):
        pass


async def _safe_close(websocket: WebSocket, code: int = 1000) -> None:
    try:
        await websocket.close(code=code)
    except RuntimeError:
        pass


def _store_run(db: Session, workspace_id: int, section_id, files, entry, texts: dict, result: dict) -> Run:
    exit_code = result.get("exit_code")
    duration_ms = result.get("duration_ms")
    run = Run(
        workspace_id=workspace_id,
        section_id=section_id,
        kind="run",
        code_snapshot=files,
        stdin=texts["stdin"],
        stdout=texts["stdout"],
        stderr=texts["stderr"],
        exit_code=exit_code if type(exit_code) is int else None,
        timed_out=bool(result.get("timed_out")),
        duration_ms=duration_ms if type(duration_ms) is int else 0,
    )
    db.add(run)
    db.flush()
    payload = {
        "run_id": run.id,
        "entry": entry,
        "files": files,
        **texts,
        "exit_code": run.exit_code,
        "timed_out": run.timed_out,
        "duration_ms": run.duration_ms,
    }
    if result.get("error"):
        payload["error"] = result["error"]
    append_event(db, workspace_id, "run", payload, section_id)
    db.commit()
    return run


def record_run(
    db: Session, workspace_id: int, section_id, files, entry, texts: dict, result: dict
) -> Run | None:
    """Stores the Run row and its run event. If that fails it tries once more without the output,
    so a run that happened is never silently missing from the log. None only if both attempts fail
    (and then the error is logged and the browser is told)."""
    try:
        return _store_run(db, workspace_id, section_id, files, entry, texts, result)
    except Exception:
        log.exception("Could not store a run for workspace %s; retrying without its output", workspace_id)
        db.rollback()
    try:
        reduced = {**result, "error": "the output of this run could not be stored"}
        empty = {"stdin": "", "stdout": "", "stderr": ""}
        return _store_run(db, workspace_id, section_id, files, entry, empty, reduced)
    except Exception:
        log.exception("Could not store a run for workspace %s at all", workspace_id)
        db.rollback()
        return None


@router.websocket("/workspaces/{workspace_id}/run")
async def run_program(websocket: WebSocket, workspace_id: int, runner: RunnerClient = Depends(get_runner)):
    """Browser protocol: send {"type": "start", "writer_session", "section_id", "entry", "files"},
    then {"type": "stdin", "data"} or {"type": "stop"}. Receives stdout/stderr messages, then an exit
    message. With too many runs at once it gets an error message and then close code 4429.

    The run saves its files as the workspace's autosave, so only the current writer may start one:
    a missing writer_session gets an error message, an older tab's gets
    {"type": "error", "reason": "stale_writer", "message"}. Nothing runs in either case.
    A refusal because of archived or removed state is {"type": "error", "reason", "message"} with
    the same reasons as HTTP (app/access.py: not_enrolled, lab_archived, section_archived,
    section_not_in_lab), then a normal close."""
    db = new_session()
    try:
        user = websocket_user(websocket, db)
        if user is None:
            await websocket.close(code=4401)
            return
        try:
            workspace, lab = workspace_for_working(db, user, workspace_id)
        except HTTPException as error:
            if error.status_code == 404:
                await websocket.close(code=4404)
                return
            db.commit()
            await websocket.accept()
            await _safe_send(websocket, _error_frame(error))
            await _safe_close(websocket)
            return
        user_id, workspace_id = user.id, workspace.id
        db.commit()  # hold no transaction (on SQLite: no write lock) while waiting for the browser
        await websocket.accept()
        try:
            start = await websocket.receive_json()
            if not isinstance(start, dict):
                raise HTTPException(400, "The first message must be a start message.")
            writer = start.get("writer_session")
            if not isinstance(writer, str):
                writer = None
            writer = _require_writer(writer)
            files = validate_files(start.get("files"))
            entry = validate_entry(files, start.get("entry", "main.py"))
            section = section_in_lab(db, lab, start.get("section_id"))
            section_id = section.id if section else None
            db.commit()
        except HTTPException as error:
            await _safe_send(websocket, _error_frame(error))
            await _safe_close(websocket)
            return
        except (WebSocketDisconnect, ValueError, KeyError):
            return
        if not limits.live_jobs.acquire(user_id):
            await _safe_send(websocket, {"type": "error", "message": TOO_MANY_RUNS})
            await _safe_close(websocket, CLOSE_TOO_MANY_RUNS)
            return
        try:
            if not _save_run_files(db, workspace_id, writer, files):
                await _safe_send(websocket, {"type": "error", "reason": "stale_writer", "message": STALE_RUN})
                await _safe_close(websocket)
                return
            await _run_and_record(websocket, db, runner, workspace_id, section_id, files, entry)
        finally:
            limits.live_jobs.release(user_id)
    finally:
        db.close()


def _save_run_files(db: Session, workspace_id: int, writer: str, files: dict) -> bool:
    """Under the workspace lock, like autosave: the run's files become the autosave if this is the
    current writer. False (and nothing saved) for an older tab or device."""
    workspace = lock_workspace(db, workspace_id)
    try:
        _check_writer(workspace, writer)
    except HTTPException:
        db.rollback()
        return False
    workspace.files = files
    workspace.updated_at = datetime.now(UTC)
    db.commit()
    return True


async def _run_and_record(websocket, db, runner, workspace_id, section_id, files, entry) -> None:
    output = {"stdout": [], "stderr": []}
    sizes = {"stdout": 0, "stderr": 0}
    stdin_parts: list[str] = []
    stdin_size = 0
    result = None
    started = False
    failure = None
    try:
        async with runner.interactive(files, entry) as session:
            started = True

            async def from_browser():
                nonlocal stdin_size
                try:
                    while True:
                        message = await websocket.receive_json()
                        if not isinstance(message, dict):
                            continue
                        if message.get("type") == "stdin" and isinstance(message.get("data"), str):
                            data = clean_text(message["data"])
                            if stdin_size < MAX_STORED_OUTPUT:  # keep only what will be stored
                                kept = data[: MAX_STORED_OUTPUT - stdin_size]
                                stdin_parts.append(kept)
                                stdin_size += len(kept)
                            await session.send_stdin(data)
                        elif message.get("type") == "stop":
                            await session.stop()
                except (WebSocketDisconnect, RuntimeError, ValueError):
                    try:
                        await session.stop()
                    except Exception:  # the runner may already be gone
                        pass

            browser_task = asyncio.create_task(from_browser())
            try:
                async for message in session.messages():
                    kind = message.get("type")
                    if kind in output and isinstance(message.get("data"), str):
                        data = clean_text(message["data"])
                        if sizes[kind] < MAX_STORED_OUTPUT:
                            output[kind].append(data)
                            sizes[kind] += len(data)
                        await _safe_send(websocket, {"type": kind, "data": data})
                    elif kind == "exit":
                        result = message
                        break
            finally:
                browser_task.cancel()
    except RunnerUnavailable as error:
        if not started:
            message = "The code runner is not available right now."
            await _safe_send(websocket, {"type": "error", "message": message})
            await _safe_close(websocket)
            return
        failure = error
    except Exception as error:  # the run started, so whatever went wrong it is still recorded
        log.exception("A run for workspace %s failed after it started", workspace_id)
        failure = error
    if started and result is None and failure is None:
        # The runner closed the connection without sending the exit message: the run was cut off.
        failure = RunnerUnavailable("the runner closed the connection before the run ended")

    result = dict(result or {"exit_code": None, "timed_out": False, "duration_ms": 0})
    if failure is not None:
        result["error"] = "the connection to the code runner failed during the run"
    texts = {
        "stdin": "".join(stdin_parts)[:MAX_STORED_OUTPUT],
        "stdout": "".join(output["stdout"])[:MAX_STORED_OUTPUT],
        "stderr": "".join(output["stderr"])[:MAX_STORED_OUTPUT],
    }
    run = record_run(db, workspace_id, section_id, files, entry, texts, result)
    if run is None:
        await _safe_send(websocket, {"type": "error", "message": "The run finished but could not be saved."})
    elif failure is not None:
        await _safe_send(websocket, {"type": "error", "message": "The code runner stopped during the run."})
    else:
        exit_message = {
            "type": "exit",
            "exit_code": run.exit_code,
            "timed_out": run.timed_out,
            "duration_ms": run.duration_ms,
        }
        await _safe_send(websocket, exit_message)
    await _safe_close(websocket)


@router.post("/workspaces/{workspace_id}/tests/run")
async def run_section_tests(
    workspace_id: int,
    body: SectionRef,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    runner: RunnerClient = Depends(get_runner),
):
    workspace, lab = workspace_for_working(db, user, workspace_id)
    section = section_in_lab(db, lab, body.section_id)
    files = validate_files(workspace.files)
    entry = validate_entry(files, body.entry)
    tests = list(db.scalars(select(TestCase).where(TestCase.section_id == section.id).order_by(TestCase.id)))
    db.commit()  # no open transaction while the runner works
    with limits.live_job(user.id):
        try:
            results = await run_tests(runner, files, entry, tests)
        except RunnerUnavailable as error:
            raise HTTPException(503, "The code runner is not available right now.") from error
    store_test_runs(db, workspace.id, files, tests, results, requested_by=user.id)
    append_event(
        db,
        workspace.id,
        "test_run",
        {"files": files, "entry": entry, "results": result_summary(results)},
        section.id,
    )
    db.commit()
    return {"results": results}


def _entry_or_first_python_file(files: dict, wanted: str) -> str | None:
    if wanted in files and wanted.endswith(".py"):
        return wanted
    return next((name for name in files if name.endswith(".py")), None)


@router.post("/workspaces/{workspace_id}/professor-tests")
async def professor_run_tests(
    workspace_id: int,
    body: ProfessorTestRun,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    runner: RunnerClient = Depends(get_runner),
):
    """A professor of the course runs the tests against a student's current files or a submission's
    snapshot. Nothing goes into the student's event log, which records the student's own
    work; each test the runner ran is kept as a Run row with kind "test" instead."""
    workspace, lab = workspace_for_professor(db, user, workspace_id)
    if body.submission_id is None:
        files = validate_files(workspace.files)
    else:
        submission = db.get(Submission, body.submission_id)
        if submission is None or submission.workspace_id != workspace.id:
            raise HTTPException(404, "Submission not found.")
        files = validate_files(submission.snapshot)
    entry = _entry_or_first_python_file(files, body.entry)
    if body.section_id is None:
        section_ids = [s.id for s in lab_sections(db, lab.id)]
    else:
        # A professor may also test work in an archived section; it only has to belong to the lab.
        section_ids = [section_of_lab(db, lab, body.section_id).id]
    tests = list(
        db.scalars(select(TestCase).where(TestCase.section_id.in_(section_ids)).order_by(TestCase.id))
    )
    db.commit()  # no open transaction while the runner works
    with limits.live_job(user.id):
        try:
            results = await run_tests(runner, files, entry, tests)
        except RunnerUnavailable as error:
            raise HTTPException(503, "The code runner is not available right now.") from error
    runs = store_test_runs(db, workspace.id, files, tests, results, requested_by=user.id)
    db.commit()
    return {
        "workspace_id": workspace.id,
        "submission_id": body.submission_id,
        "section_id": body.section_id,
        "entry": entry,
        "results": results,
        "run_ids": [run.id for run in runs],
    }


@router.post("/workspaces/{workspace_id}/submit")
async def submit(
    workspace_id: int,
    body: SubmitBody,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    runner: RunnerClient = Depends(get_runner),
):
    workspace, lab = workspace_for_working(db, user, workspace_id)
    files = validate_files(workspace.files)
    entry = _entry_or_first_python_file(files, body.entry)
    section_ids = [s.id for s in lab_sections(db, lab.id)]
    tests = list(
        db.scalars(select(TestCase).where(TestCase.section_id.in_(section_ids)).order_by(TestCase.id))
    )
    db.commit()  # no open transaction while the runner works
    with limits.live_job(user.id):
        results = []
        if tests:
            try:
                results = await run_tests(runner, files, entry, tests)
            except RunnerUnavailable:
                # No result at all, which is not the same as failing: passed is None.
                results = [not_run_result(test) for test in tests]

    workspace = lock_workspace(db, workspace.id)
    matches = current_files(db, workspace) == files
    if not matches:
        # Record the difference openly, so the submit event's files are exactly what the log rebuilds.
        reason = "submitted files differ from event log"
        append_event(db, workspace.id, "resync", {"files": files, "reason": reason})
    event = append_event(
        db,
        workspace.id,
        "submit",
        {
            "files": files,
            "replay_matches": matches,
            "test_results": result_summary(results) if results else [],
        },
    )
    submission = Submission(
        workspace_id=workspace.id,
        submitted_at=utcnow(),
        snapshot=files,
        last_event_seq=event.seq,
        chain_head=event.hash,
        test_results=results,
        replay_matches=matches,
    )
    db.add(submission)
    store_test_runs(db, workspace.id, files, tests, results, requested_by=user.id)
    db.commit()
    return submission_json(submission, lab.due_at)


@router.get("/workspaces/{workspace_id}/tutor")
def tutor_history(workspace_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    workspace, _ = workspace_for_viewing(db, user, workspace_id)
    messages = db.scalars(
        select(TutorMessage).where(TutorMessage.workspace_id == workspace.id).order_by(TutorMessage.id)
    )
    return [tutor_message_json(db, m) for m in messages]


@router.post("/workspaces/{workspace_id}/tutor")
def ask_tutor(
    workspace_id: int,
    body: TutorQuestion,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    provider: ModelProvider = Depends(get_provider),
    embedder: Embedder = Depends(get_embedder),
):
    workspace, lab = workspace_for_working(db, user, workspace_id)
    section = section_in_lab(db, lab, body.section_id)
    question = clean_text(body.question)
    if not question.strip() or len(question.strip()) > MAX_QUESTION_CHARS:
        raise HTTPException(400, f"Questions must be between 1 and {MAX_QUESTION_CHARS} characters.")
    key = f"user:{user.id}"
    if not limits.tutor_questions_minute.would_allow(key, limit=TUTOR_QUESTIONS_PER_MINUTE):
        raise HTTPException(429, "That is a lot of questions in one minute. Try again shortly.")
    if not limits.tutor_questions_day.would_allow(key, limit=TUTOR_QUESTIONS_PER_DAY):
        raise HTTPException(429, "You have reached today's limit of tutor questions.")
    # The minute limit counts every attempt, so a retry loop cannot hammer a failing model. The
    # daily quota counts only questions the tutor could take: an outage costs the student nothing.
    limits.tutor_questions_minute.record(key)
    message = ask(db, provider, embedder, workspace, lab, section, question)
    if message.status == "unavailable":
        detail = {
            "reason": "tutor_unavailable",
            "message": message.answer,
            "tutor_message": tutor_message_json(db, message),
        }
        raise HTTPException(503, detail)
    limits.tutor_questions_day.record(key)
    return tutor_message_json(db, message)
