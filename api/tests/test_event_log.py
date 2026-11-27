"""The event log: the server sequences and hash-chains events, refuses events that do not apply, keeps
one writer per workspace, and keeps autosave and the log in step."""

import copy
import statistics
import threading
import time
from datetime import UTC, datetime

import pytest
from conftest import WRITER_SESSIONS, as_writer, edit, open_workspace
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import db as app_db
from app import event_log
from app.chain import GENESIS_HASH, canonical_json, check_json_safe, event_hash, format_ts, verify_chain
from app.event_log import append_events, current_files, event_to_dict, list_events
from app.models import Course, Event, Lab, User, Workspace
from app.replay import replay, replay_from_last_reset
from app.summary import summarize
from app.text_safety import clean_text

HASHED_FIELDS = [
    "workspace_id",
    "seq",
    "section_id",
    "client_ts",
    "server_ts",
    "type",
    "payload",
    "prev_hash",
    "hash",
]


def stored_events(db, workspace_id: int) -> list[dict]:
    db.expire_all()
    return [event_to_dict(e) for e in list_events(db, workspace_id)]


def test_chain_links_and_hashes(world, db):
    workspace = open_workspace(world.alice, world.lab_id)
    section_id = world.sections[0]["id"]
    batch = [edit(1, "main.py", 0, 0, "print(1)", section_id), edit(2, "main.py", 8, 0, "\n", section_id)]
    assert (
        world.alice.post(
            f"/api/workspaces/{workspace['id']}/events", json=as_writer(workspace["id"], {"events": batch})
        ).status_code
        == 200
    )

    events = stored_events(db, workspace["id"])
    assert [e["type"] for e in events] == ["workspace_created", "edit", "edit"]
    assert events[0]["prev_hash"] == GENESIS_HASH
    for previous, current in zip(events, events[1:], strict=False):
        assert current["prev_hash"] == previous["hash"]
    for event in events:
        recomputed = event_hash(**{k: event[k] for k in HASHED_FIELDS if k != "hash"})
        assert recomputed == event["hash"]
    assert verify_chain(events) == (True, None)
    # The client's timestamp is kept, but the server sets server_ts.
    assert events[1]["client_ts"] == 1_700_000_000_001


def test_hash_format_v1_is_stable():
    """The hashed bytes are fixed: changing them breaks every exported bundle and web/src/shared/chain.ts."""
    body = {
        "v": 1,
        "workspace_id": 7,
        "seq": 1,
        "section_id": None,
        "client_ts": None,
        "server_ts": "2026-11-20T10:00:00.000000Z",
        "type": "edit",
        "payload": {"z": "é🎉", "a": [1, True, None]},
        "prev_hash": GENESIS_HASH,
    }
    assert canonical_json(body) == (
        '{"client_ts":null,"payload":{"a":[1,true,null],"z":"é🎉"},"prev_hash":"' + GENESIS_HASH + '",'
        '"section_id":null,"seq":1,"server_ts":"2026-11-20T10:00:00.000000Z","type":"edit","v":1,"workspace_id":7}'
    ).encode("utf-8")
    assert format_ts(datetime(2026, 11, 20, 10, 0, tzinfo=UTC)) == "2026-11-20T10:00:00.000000Z"
    assert format_ts(datetime(2026, 11, 20, 10, 0)) == "2026-11-20T10:00:00.000000Z"  # naive = UTC (SQLite)


@pytest.mark.parametrize("field", HASHED_FIELDS)
def test_editing_any_stored_field_is_detected(world, db, field):
    workspace = open_workspace(world.alice, world.lab_id)
    batch = [edit(n, "main.py", n - 1, 0, "x", world.sections[0]["id"]) for n in range(1, 5)]
    world.alice.post(
        f"/api/workspaces/{workspace['id']}/events", json=as_writer(workspace["id"], {"events": batch})
    )
    events = stored_events(db, workspace["id"])
    assert verify_chain(events) == (True, None)

    tampered = copy.deepcopy(events)
    target = tampered[2]
    changes = {
        "workspace_id": target["workspace_id"] + 1,
        "seq": 99,
        "section_id": world.sections[1]["id"],
        "client_ts": 12345,
        "server_ts": "2020-01-01T00:00:00.000000Z",
        "type": "paste",
        "payload": {**target["payload"], "file": "other.py"},
        "prev_hash": "1" * 64,
        "hash": "2" * 64,
    }
    target[field] = changes[field]
    ok, first_bad = verify_chain(tampered)
    assert ok is False
    assert first_bad in (3, 99)


def test_removed_or_reordered_event_is_detected(world, db):
    workspace = open_workspace(world.alice, world.lab_id)
    batch = [edit(n, "main.py", n - 1, 0, "x") for n in range(1, 5)]
    world.alice.post(
        f"/api/workspaces/{workspace['id']}/events", json=as_writer(workspace["id"], {"events": batch})
    )
    events = stored_events(db, workspace["id"])
    assert verify_chain(events[:2] + events[3:])[0] is False
    assert verify_chain([events[1], events[0]] + events[2:])[0] is False


def test_row_inserted_behind_the_apps_back_shows_in_the_record(world, db):
    """A forged row (written without append_events) breaks the chain the record endpoint reports."""
    workspace = open_workspace(world.alice, world.lab_id)
    stored = stored_events(db, workspace["id"])
    db.add(
        Event(
            workspace_id=workspace["id"],
            seq=2,
            server_ts=datetime.now(UTC),
            type="edit",
            payload={"file": "main.py", "changes": [{"offset": 0, "length": 0, "text": "forged"}]},
            prev_hash=stored[-1]["hash"],
            hash="f" * 64,
        )
    )
    db.commit()
    record = world.alice.get(f"/api/workspaces/{workspace['id']}/record").json()
    assert record["chain"] == {"ok": False, "first_bad_seq": 2}


def test_two_batches_get_consecutive_seqs(world, db):
    workspace = open_workspace(world.alice, world.lab_id)
    url = f"/api/workspaces/{workspace['id']}/events"
    first = world.alice.post(
        url,
        json=as_writer(
            workspace["id"], {"events": [edit(1, "main.py", 0, 0, "a"), edit(2, "main.py", 1, 0, "b")]}
        ),
    )
    second = world.alice.post(
        url, json=as_writer(workspace["id"], {"events": [edit(3, "main.py", 2, 0, "c")]})
    )
    assert first.json() == {"last_client_seq": 2, "stored": 2, "archived_section_ids": []}
    assert second.json() == {"last_client_seq": 3, "stored": 1, "archived_section_ids": []}
    events = stored_events(db, workspace["id"])
    assert [e["seq"] for e in events] == [1, 2, 3, 4]
    assert verify_chain(events) == (True, None)


def test_resent_batch_is_not_stored_twice(world, db):
    workspace = open_workspace(world.alice, world.lab_id)
    url = f"/api/workspaces/{workspace['id']}/events"
    batch = as_writer(
        workspace["id"], {"events": [edit(1, "main.py", 0, 0, "a"), edit(2, "main.py", 1, 0, "b")]}
    )
    assert world.alice.post(url, json=batch).json()["stored"] == 2
    assert world.alice.post(url, json=batch).json() == {
        "last_client_seq": 2,
        "stored": 0,
        "archived_section_ids": [],
    }
    # A resend that overlaps with new events stores only the new ones.
    overlap = as_writer(
        workspace["id"], {"events": [edit(2, "main.py", 1, 0, "b"), edit(3, "main.py", 2, 0, "c")]}
    )
    assert world.alice.post(url, json=overlap).json() == {
        "last_client_seq": 3,
        "stored": 1,
        "archived_section_ids": [],
    }
    events = stored_events(db, workspace["id"])
    assert len(events) == 4
    assert world.alice.get(f"/api/labs/{world.lab_id}/workspace").json()["last_client_seq"] == 3


@pytest.mark.parametrize(
    "event_type",
    ["run", "submit", "test_run", "tutor_question", "tutor_answer", "resync", "workspace_created", "made_up"],
)
def test_clients_cannot_send_server_only_types(world, db, event_type):
    workspace = open_workspace(world.alice, world.lab_id)
    payload = {"files": {"main.py": "print('I wrote this')"}, "exit_code": 0}
    response = world.alice.post(
        f"/api/workspaces/{workspace['id']}/events",
        json=as_writer(
            workspace["id"], {"events": [{"client_seq": 1, "type": event_type, "payload": payload}]}
        ),
    )
    assert response.status_code == 400
    assert [e["type"] for e in stored_events(db, workspace["id"])] == ["workspace_created"]


@pytest.mark.parametrize(
    "payload",
    [
        {"file": "main.py", "content": "x", "length": 1.5, "external": True},
        {"file": "main.py", "content": "x", "length": 1.0, "external": True},
        {"nested": {"deep": [1, 2, 0.1]}},
        {"too_big": 2**53},
        {"é": 1},
    ],
)
def test_payloads_that_would_hash_differently_in_the_browser_are_rejected(world, db, payload):
    workspace = open_workspace(world.alice, world.lab_id)
    response = world.alice.post(
        f"/api/workspaces/{workspace['id']}/events",
        json=as_writer(workspace["id"], {"events": [{"client_seq": 1, "type": "paste", "payload": payload}]}),
    )
    assert response.status_code == 400
    assert len(stored_events(db, workspace["id"])) == 1


def test_half_a_surrogate_pair_is_rejected_not_a_server_error(world, db):
    workspace = open_workspace(world.alice, world.lab_id)
    raw = (
        f'{{"writer_session": "{WRITER_SESSIONS[workspace["id"]]}", '
        '"events": [{"client_seq": 1, "type": "paste", "payload": {"content": "\\ud800 half an emoji"}}]}'
    )
    response = world.alice.post(
        f"/api/workspaces/{workspace['id']}/events", content=raw, headers={"content-type": "application/json"}
    )
    assert response.status_code == 400
    assert len(stored_events(db, workspace["id"])) == 1


def test_check_json_safe():
    check_json_safe({"a": [1, "é🎉", True, None, {"b": -(2**53 - 1)}]})
    for bad in (0.5, {"a": float("nan")}, "\ud800", {"k": 2**60}, {1: "x"}):
        with pytest.raises(ValueError):
            check_json_safe(bad)


@pytest.mark.parametrize(
    "event",
    [
        {
            "type": "edit",
            "payload": {"file": "main.py", "changes": [{"offset": -1, "length": 0, "text": "x"}]},
        },
        {
            "type": "edit",
            "payload": {"file": "main.py", "changes": [{"offset": True, "length": 0, "text": "x"}]},
        },
        {"type": "edit", "payload": {"file": "../etc/passwd", "changes": []}},
        {"type": "edit", "payload": {"file": "main.py"}},
        {"type": "file_create", "payload": {"file": "a b.py"}},
        {"type": "file_rename", "payload": {"file": "main.py"}},
        {"type": "file_delete", "payload": {}},
    ],
)
def test_malformed_file_events_are_rejected(world, db, event):
    workspace = open_workspace(world.alice, world.lab_id)
    response = world.alice.post(
        f"/api/workspaces/{workspace['id']}/events",
        json=as_writer(workspace["id"], {"events": [{"client_seq": 1, **event}]}),
    )
    assert response.status_code == 400


def test_section_must_belong_to_the_lab(world, db):
    workspace = open_workspace(world.alice, world.lab_id)
    response = world.alice.post(
        f"/api/workspaces/{workspace['id']}/events",
        json=as_writer(workspace["id"], {"events": [edit(1, "main.py", 0, 0, "a", 9999)]}),
    )
    assert response.status_code == 400


def test_append_events_assigns_seq_and_server_time(world, db):
    workspace = open_workspace(world.alice, world.lab_id)
    moment = datetime(2026, 11, 20, 12, 30, tzinfo=UTC)
    created = append_events(
        db, workspace["id"], [{"type": "focus_lost", "payload": {}, "seq": 500}], now=moment
    )
    db.commit()
    assert created[0].seq == 2
    event = db.scalar(select(Event).where(Event.id == created[0].id))
    assert format_ts(event.server_ts) == "2026-11-20T12:30:00.000000Z"
    assert verify_chain(stored_events(db, workspace["id"])) == (True, None)


def stored(db, workspace_id) -> list[dict]:
    db.expire_all()
    return [event_to_dict(e) for e in list_events(db, workspace_id)]


def event(client_seq, type, payload, section_id=None):
    return {"client_seq": client_seq, "type": type, "payload": payload, "section_id": section_id}


# An event that does not apply to the current files is refused, so the log stays replayable.


def test_edit_outside_the_text_is_refused_and_earlier_events_are_kept(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    response = post_events(
        world.alice,
        workspace_id,
        [edit(1, "main.py", 0, 0, "ab"), edit(2, "main.py", 999, 0, "x"), edit(3, "main.py", 0, 0, "c")],
    )
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {
        "reason": "event_does_not_apply",
        "last_client_seq": 1,
        "client_seq": 2,
    }
    events = stored(db, workspace_id)
    assert [e["type"] for e in events] == ["workspace_created", "edit"]
    assert replay(events) == {"main.py": "ab"}
    # The client can carry on from the stored prefix.
    assert post_events(world.alice, workspace_id, [edit(2, "main.py", 2, 0, "c")]).status_code == 200
    export = world.alice.get(f"/api/workspaces/{workspace_id}/export")
    assert export.status_code == 200
    assert export.json()["final_files"] == {"main.py": "abc"}


@pytest.mark.parametrize(
    "bad",
    [
        edit(2, "main.py", 1, 0, "a"),  # splits the emoji typed in event 1
        edit(2, "main.py", 0, 5, ""),  # length runs past the end
        edit(2, "other.py", 0, 0, "a"),  # file does not exist
        event(2, "file_delete", {"file": "other.py"}),
        event(2, "file_create", {"file": "main.py", "content": ""}),
        event(2, "file_rename", {"file": "other.py", "new_name": "x.py"}),
    ],
    ids=[
        "split_surrogate",
        "past_end",
        "edit_missing",
        "delete_missing",
        "create_existing",
        "rename_missing",
    ],
)
def test_events_that_do_not_apply_get_409(world, db, bad):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    response = post_events(world.alice, workspace_id, [edit(1, "main.py", 0, 0, "\U0001f600"), bad])
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["reason"] == "event_does_not_apply"
    assert response.json()["detail"]["last_client_seq"] == 1
    assert replay(stored(db, workspace_id)) == {"main.py": "\U0001f600"}


def test_rename_onto_an_existing_file_gets_409(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    response = post_events(
        world.alice,
        workspace_id,
        [
            event(1, "file_create", {"file": "util.py", "content": "x"}),
            event(2, "file_rename", {"file": "util.py", "new_name": "main.py"}),
        ],
    )
    assert response.status_code == 409
    assert response.json()["detail"] == {
        "reason": "event_does_not_apply",
        "last_client_seq": 1,
        "client_seq": 2,
    }
    assert replay(stored(db, workspace_id)) == {"main.py": "", "util.py": "x"}


def test_file_operations_that_apply_are_stored(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    response = post_events(
        world.alice,
        workspace_id,
        [
            event(1, "file_create", {"file": "util.py", "content": "x"}),
            edit(2, "util.py", 1, 0, "y"),
            event(3, "file_rename", {"file": "util.py", "new_name": "helpers.py"}),
            event(4, "file_delete", {"file": "main.py"}),
            event(5, "focus_lost", {}),
        ],
    )
    assert response.status_code == 200, response.text
    assert replay(stored(db, workspace_id)) == {"helpers.py": "xy"}


def _insert_broken_edit(db, workspace_id):
    """An old log from before the fix: an edit that cannot be applied was stored."""
    append_events(
        db,
        workspace_id,
        [
            {
                "type": "edit",
                "payload": {"file": "main.py", "changes": [{"offset": 999, "length": 0, "text": "x"}]},
            }
        ],
    )
    db.commit()


def test_old_broken_log_does_not_break_record_export_or_submit(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    _insert_broken_edit(db, workspace_id)
    assert world.professor.get(f"/api/workspaces/{workspace_id}/record").status_code == 200
    export = world.alice.get(f"/api/workspaces/{workspace_id}/export")
    assert export.status_code == 200
    assert export.json()["replay_ok"] is False
    assert export.json()["final_files"] is None
    assert world.alice.post(f"/api/workspaces/{workspace_id}/submit", json={}).status_code == 200
    # Opening the workspace resyncs to the autosave, after which the files are known again.
    opened = open_workspace(world.alice, world.lab_id)
    assert opened["files"] == {"main.py": ""}
    bundle = world.alice.get(f"/api/workspaces/{workspace_id}/export").json()
    assert bundle["replay_ok"] is False
    assert bundle["final_files"] == {"main.py": ""}
    assert world.professor.get(f"/api/labs/{world.lab_id}/dashboard").status_code == 200


def test_events_after_a_broken_log_are_refused_until_reopen(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    _insert_broken_edit(db, workspace_id)
    response = post_events(
        world.alice, workspace_id, [event(1, "focus_lost", {}), edit(2, "main.py", 0, 0, "a")]
    )
    assert response.status_code == 409
    assert response.json()["detail"]["last_client_seq"] == 1
    open_workspace(world.alice, world.lab_id)
    assert post_events(world.alice, workspace_id, [edit(2, "main.py", 0, 0, "a")]).status_code == 200


# Lone surrogates and NUL.


def test_validate_files_refuses_nul_and_lone_surrogates(world):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    url = f"/api/workspaces/{workspace_id}/files"
    assert (
        world.alice.put(url, json=as_writer(workspace_id, {"files": {"main.py": "a\x00b"}})).status_code
        == 400
    )
    raw = f'{{"writer_session": "{WRITER_SESSIONS[workspace_id]}", "files": {{"main.py": "x\\ud800"}}}}'
    response = world.alice.put(url, content=raw, headers={"content-type": "application/json"})
    assert response.status_code == 400
    assert open_workspace(world.alice, world.lab_id)["files"] == {"main.py": ""}


def test_edit_with_nul_is_refused(world):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    assert post_events(world.alice, workspace_id, [edit(1, "main.py", 0, 0, "a\x00")]).status_code == 400


def run_once(world, workspace_id, start: dict, then: list[str] | None = None) -> list[dict]:
    received = []
    with world.alice.websocket_connect(f"/api/workspaces/{workspace_id}/run") as socket:
        socket.send_json(as_writer(workspace_id, start))
        for raw in then or []:
            socket.send_text(raw)
        while True:
            message = socket.receive_json()
            received.append(message)
            if message["type"] in ("exit", "error"):
                break
    return received


START = {"type": "start", "section_id": None, "entry": "main.py", "files": {"main.py": "print(input())"}}


# One helper cleans every user- or program-controlled string before it reaches a TEXT column.


def test_clean_text_replaces_nul_and_lone_surrogates():
    assert clean_text("a\x00b") == "a�b"
    assert clean_text("x\ud800y\udfff") == "x�y�"
    assert clean_text("ok \U0001f600 é") == "ok \U0001f600 é"


# Paste payloads.


def test_paste_length_is_computed_by_the_server(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    paste = event(
        1, "paste", {"file": "main.py", "content": "a\U0001f600", "external": True, "length": -5000}
    )
    assert post_events(world.alice, workspace_id, [paste]).status_code == 200
    payload = stored(db, workspace_id)[-1]["payload"]
    assert payload["length"] == 3
    summary = world.professor.get(f"/api/workspaces/{workspace_id}/record").json()["summary"]
    assert summary["total"]["paste_chars"] == 3


@pytest.mark.parametrize(
    "payload",
    [
        {"content": "x", "external": True},
        {"file": "a.py\n", "content": "x", "external": True},
        {"file": "main.py", "content": 5, "external": True},
        {"file": "main.py", "content": "x", "external": "yes"},
        {"file": "main.py", "external": True},
    ],
)
def test_malformed_paste_payloads_are_refused(world, payload):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    assert post_events(world.alice, workspace_id, [event(1, "paste", payload)]).status_code == 400


def test_summarize_survives_malformed_old_payloads():
    base = {"workspace_id": 1, "section_id": None, "server_ts": "2026-01-01T00:00:00.000000Z"}
    events = [
        {**base, "seq": 1, "type": "paste", "payload": {"external": True, "length": "abc"}},
        {**base, "seq": 2, "type": "paste", "payload": {"external": True, "length": None}},
        {**base, "seq": 3, "type": "paste", "payload": {"external": True, "length": [1]}},
        {**base, "seq": 4, "type": "paste", "payload": {"external": True, "length": -5000}},
        {**base, "seq": 5, "type": "paste", "payload": "not a dict"},
        {**base, "seq": 6, "type": "paste", "payload": {"external": True, "length": 4}},
        {**base, "seq": 7, "type": "run", "payload": {}, "server_ts": "garbage"},
    ]
    summary = summarize(events)
    assert summary["total"]["paste_chars"] == 4
    assert summary["total"]["pastes"] == 5
    assert all(value >= 0 for value in summary["total"].values())


def test_section_switch_must_name_sections_of_the_lab(world):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    first, second = world.sections[0]["id"], world.sections[1]["id"]
    bad = event(1, "section_switch", {"from": first, "to": 99999}, second)
    assert post_events(world.alice, workspace_id, [bad]).status_code == 400
    bad_type = event(1, "section_switch", {"from": "x", "to": second}, second)
    assert post_events(world.alice, workspace_id, [bad_type]).status_code == 400
    good = event(1, "section_switch", {"from": None, "to": second}, second)
    assert post_events(world.alice, workspace_id, [good]).status_code == 200


# File names are checked against the whole string, and prototype keys are refused.


@pytest.mark.parametrize("name", ["a.py\n", "__proto__", "constructor", "prototype"])
def test_bad_file_names_are_refused_everywhere(world, name):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    autosave = world.alice.put(
        f"/api/workspaces/{workspace_id}/files",
        json=as_writer(workspace_id, {"files": {"main.py": "", name: ""}}),
    )
    assert autosave.status_code == 400
    create = event(1, "file_create", {"file": name, "content": ""})
    assert post_events(world.alice, workspace_id, [create]).status_code == 400
    rename = event(1, "file_rename", {"file": "main.py", "new_name": name})
    assert post_events(world.alice, workspace_id, [rename]).status_code == 400
    messages = run_once(world, workspace_id, {**START, "files": {"main.py": "", name: ""}})
    assert messages[-1]["type"] == "error"


# Client_seq must continue exactly where the server is.


def test_a_gap_in_client_seq_gets_409(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    for seq in (5, 2**62):
        response = post_events(world.alice, workspace_id, [event(seq, "focus_lost", {})])
        assert response.status_code == 409
        assert response.json()["detail"] == {"reason": "client_seq_gap", "last_client_seq": 0}
    gap_inside = post_events(
        world.alice, workspace_id, [event(1, "focus_lost", {}), event(3, "focus_gained", {})]
    )
    assert gap_inside.status_code == 409
    assert post_events(world.alice, workspace_id, [event(1, "focus_lost", {})]).json()["last_client_seq"] == 1
    # A resend of stored events is skipped, and the next new one must follow on.
    resend = post_events(
        world.alice, workspace_id, [event(1, "focus_lost", {}), event(2, "focus_gained", {})]
    )
    assert resend.status_code == 200 and resend.json() == {
        "last_client_seq": 2,
        "stored": 1,
        "archived_section_ids": [],
    }


# Opening a workspace.


def test_newer_autosave_that_differs_is_resynced(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    post_events(world.alice, workspace_id, [edit(1, "main.py", 0, 0, "a")])
    world.alice.put(
        f"/api/workspaces/{workspace_id}/files", json=as_writer(workspace_id, {"files": {"main.py": "ab"}})
    )
    opened = open_workspace(world.alice, world.lab_id)
    assert opened["files"] == {"main.py": "ab"}
    assert opened["last_client_seq"] == 1
    assert stored(db, workspace_id)[-1]["type"] == "resync"


def test_older_autosave_gives_way_to_the_log_without_an_event(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    world.alice.put(
        f"/api/workspaces/{workspace_id}/files", json=as_writer(workspace_id, {"files": {"main.py": "stale"}})
    )
    post_events(world.alice, workspace_id, [edit(1, "main.py", 0, 0, "fresh")])
    opened = open_workspace(world.alice, world.lab_id)
    assert opened["files"] == {"main.py": "fresh"}
    assert [e["type"] for e in stored(db, workspace_id)] == ["workspace_created", "edit"]
    db.expire_all()
    assert db.get(Workspace, workspace_id).files == {"main.py": "fresh"}


# SQLite serializes concurrent appends.


def test_concurrent_appends_on_sqlite_do_not_fork_the_chain(engine):
    with app_db.new_session() as db:
        student = User(email="race@example.edu", name="Race", role="student")
        db.add(student)
        db.flush()
        course = Course(name="c", term="t", owner_id=student.id)
        db.add(course)
        db.flush()
        lab = Lab(course_id=course.id, title="l")
        db.add(lab)
        db.flush()
        workspace = Workspace(user_id=student.id, lab_id=lab.id, files={})
        db.add(workspace)
        db.commit()
        workspace_id = workspace.id

    errors = []

    def work():
        for _ in range(15):
            with app_db.new_session() as db:
                try:
                    append_events(db, workspace_id, [{"type": "focus_lost", "payload": {}}])
                    db.commit()
                except Exception as error:  # noqa: BLE001 - the test records any failure
                    errors.append(repr(error))
                    db.rollback()

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    with app_db.new_session() as db:
        events = [event_to_dict(e) for e in list_events(db, workspace_id)]
    assert len(events) == 120
    assert verify_chain(events) == (True, None)


def test_events_table_is_never_updated_by_the_fixes(world, db):
    """Sanity check for the rule that events are append-only: nothing here rewrites a stored event."""
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    post_events(world.alice, workspace_id, [edit(1, "main.py", 0, 0, "a")])
    before = [(e.id, e.hash) for e in db.scalars(select(Event).order_by(Event.id))]
    world.alice.put(
        f"/api/workspaces/{workspace_id}/files", json=as_writer(workspace_id, {"files": {"main.py": "ab"}})
    )
    open_workspace(world.alice, world.lab_id)
    world.alice.post(f"/api/workspaces/{workspace_id}/submit", json={})
    db.expire_all()
    after = [(e.id, e.hash) for e in db.scalars(select(Event).order_by(Event.id))]
    assert after[: len(before)] == before


# Contract with the web client: a 400 stores nothing from the batch; only 409 stores a prefix.


@pytest.mark.parametrize(
    "invalid",
    [
        event(3, "paste", {"file": "main.py", "content": 5, "external": True}),
        event(3, "made_up", {}),
        event(3, "file_create", {"file": "__proto__", "content": ""}),
        edit(3, "main.py", 0, 0, "nul\x00"),
        {**edit(3, "main.py", 0, 0, "x"), "section_id": 99999},
    ],
    ids=["paste_shape", "unknown_type", "bad_name", "nul_text", "foreign_section"],
)
def test_an_invalid_event_stores_nothing_from_its_batch(world, db, invalid):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    assert post_events(world.alice, workspace_id, [event(1, "focus_lost", {})]).status_code == 200
    batch = [event(2, "focus_gained", {}), invalid, edit(4, "main.py", 0, 0, "later")]
    response = post_events(world.alice, workspace_id, batch)
    assert response.status_code == 400, response.text
    assert [e["type"] for e in stored(db, workspace_id)] == ["workspace_created", "focus_lost"]
    db.expire_all()
    assert db.get(Workspace, workspace_id).last_client_seq == 1
    # The client drops the refused event and renumbers the rest.
    fixed = [event(2, "focus_gained", {}), edit(3, "main.py", 0, 0, "later")]
    assert post_events(world.alice, workspace_id, fixed).json() == {
        "last_client_seq": 3,
        "stored": 2,
        "archived_section_ids": [],
    }


def post_events(client, workspace_id, events, writer=None):
    body = {"events": events}
    body = {**body, "writer_session": writer} if writer else as_writer(workspace_id, body)
    return client.post(f"/api/workspaces/{workspace_id}/events", json=body)


def save_files(client, workspace_id, files, writer=None):
    body = {"files": files}
    body = {**body, "writer_session": writer} if writer else as_writer(workspace_id, body)
    return client.put(f"/api/workspaces/{workspace_id}/files", json=body)


# The log's current files are kept on the workspace, so a batch costs O(new events).


def test_log_state_follows_every_file_changing_append(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    post_events(world.alice, workspace_id, [edit(1, "main.py", 0, 0, "ab")])
    save_files(world.alice, workspace_id, {"main.py": "abc", "x.py": ""})
    open_workspace(world.alice, world.lab_id)  # resync, written by the server
    post_events(world.alice, workspace_id, [edit(2, "x.py", 0, 0, "y")])
    save_files(world.alice, workspace_id, {"main.py": "abc", "x.py": "y"})
    world.alice.post(f"/api/workspaces/{workspace_id}/submit", json={})  # a non-file event after
    db.expire_all()
    assert [e["type"] for e in stored(db, workspace_id)][-3:] == ["resync", "edit", "submit"]
    workspace = db.get(Workspace, workspace_id)
    events = stored(db, workspace_id)
    assert workspace.log_seq == events[-1]["seq"]
    assert workspace.log_files == replay_from_last_reset(events) == {"main.py": "abc", "x.py": "y"}


def test_stale_log_state_is_rebuilt_once(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    post_events(world.alice, workspace_id, [edit(1, "main.py", 0, 0, "ab")])
    workspace = db.get(Workspace, workspace_id)
    workspace.log_seq, workspace.log_files = 0, None  # a row from before migration 0003
    db.commit()
    assert post_events(world.alice, workspace_id, [edit(2, "main.py", 2, 0, "c")]).status_code == 200
    db.expire_all()
    workspace = db.get(Workspace, workspace_id)
    assert workspace.log_files == {"main.py": "abc"}
    assert workspace.log_seq == stored(db, workspace_id)[-1]["seq"]


def _workspace_with_events(client, lab_id: int, count: int) -> int:
    """A workspace whose log holds `count` one-character edits (plus workspace_created)."""
    workspace_id = open_workspace(client, lab_id)["id"]
    with app_db.new_session() as session:
        entries = [
            {
                "type": "edit",
                "payload": {"file": "main.py", "changes": [{"offset": n, "length": 0, "text": "x"}]},
                "client_seq": n + 1,
            }
            for n in range(count)
        ]
        append_events(session, workspace_id, entries)
        session.get(Workspace, workspace_id).last_client_seq = count
        session.commit()
    return workspace_id


def _median_batch_ms(client, workspace_id: int, after: int, batches: int = 7) -> float:
    timings = []
    for n in range(batches):
        seq = after + n + 1
        started = time.perf_counter()
        response = post_events(client, workspace_id, [edit(seq, "main.py", seq - 1, 0, "y")])
        timings.append((time.perf_counter() - started) * 1000)
        assert response.status_code == 200, response.text
    return statistics.median(timings)


def test_a_batch_after_10k_events_is_fast(world, monkeypatch):
    """A batch costs its own events, not a replay of the whole log. Checked two ways that do not
    depend on how fast this machine is: no batch reads the stored log back, and a batch after
    10,000 events takes about as long as one after 10 (a full replay would be hundreds of times
    slower)."""
    long_log = _workspace_with_events(world.alice, world.lab_id, 10_000)
    short_log = _workspace_with_events(world.bob, world.lab_id, 10)
    # Warm up both (first request costs, caches) before timing anything.
    _median_batch_ms(world.alice, long_log, after=10_000, batches=1)
    _median_batch_ms(world.bob, short_log, after=10, batches=1)

    log_reads = []
    original_list_events = event_log.list_events

    def counting_list_events(db, workspace_id, up_to_seq=None):
        log_reads.append(workspace_id)
        return original_list_events(db, workspace_id, up_to_seq)

    monkeypatch.setattr(event_log, "list_events", counting_list_events)
    long_ms = _median_batch_ms(world.alice, long_log, after=10_001)
    short_ms = _median_batch_ms(world.bob, short_log, after=11)
    assert log_reads == []
    assert long_ms < 3 * short_ms + 5, (long_ms, short_ms)


def test_current_files_matches_replay(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    post_events(world.alice, workspace_id, [edit(1, "main.py", 0, 0, "hi")])
    with app_db.new_session() as session:
        workspace = session.get(Workspace, workspace_id)
        assert current_files(session, workspace) == {"main.py": "hi"}


# Writer sessions.


def test_every_open_makes_a_new_writer_session(world, db):
    first = open_workspace(world.alice, world.lab_id)
    second = open_workspace(world.alice, world.lab_id)
    assert first["writer_session"] and second["writer_session"]
    assert first["writer_session"] != second["writer_session"]
    db.expire_all()
    assert db.get(Workspace, first["id"]).writer_session == second["writer_session"]


def test_missing_writer_session_is_400(world):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    events = world.alice.post(
        f"/api/workspaces/{workspace_id}/events", json={"events": [edit(1, "main.py", 0, 0, "a")]}
    )
    assert events.status_code == 400
    files = world.alice.put(f"/api/workspaces/{workspace_id}/files", json={"files": {"main.py": "a"}})
    assert files.status_code == 400


def test_a_stale_writer_stores_nothing(world, db):
    old = open_workspace(world.alice, world.lab_id)
    workspace_id = old["id"]
    assert post_events(world.alice, workspace_id, [edit(1, "main.py", 0, 0, "a")]).status_code == 200
    open_workspace(world.alice, world.lab_id)  # another tab or device opens the workspace
    before = stored(db, workspace_id)
    response = post_events(
        world.alice, workspace_id, [edit(2, "main.py", 1, 0, "b")], writer=old["writer_session"]
    )
    assert response.status_code == 409
    assert response.json()["detail"] == {"reason": "stale_writer", "last_client_seq": 1}
    autosave = save_files(world.alice, workspace_id, {"main.py": "stale"}, writer=old["writer_session"])
    assert autosave.status_code == 409 and autosave.json()["detail"]["reason"] == "stale_writer"
    assert stored(db, workspace_id) == before
    db.expire_all()
    assert db.get(Workspace, workspace_id).files == {"main.py": "a"}


def test_stale_queue_after_a_resync_is_not_applied_twice(world, db):
    """The reviewer's T3: a tab's unsent edit is already in the autosave, another open resyncs to
    it, and then the old tab sends the edit late."""
    first = open_workspace(world.alice, world.lab_id)
    workspace_id = first["id"]
    post_events(world.alice, workspace_id, [edit(1, "main.py", 0, 0, "x = 1\n")])
    save_files(world.alice, workspace_id, {"main.py": "x = 1\ny = 2\n"})
    time.sleep(0.01)
    reopened = open_workspace(world.alice, world.lab_id)
    assert reopened["files"] == {"main.py": "x = 1\ny = 2\n"}
    late = post_events(
        world.alice, workspace_id, [edit(2, "main.py", 6, 0, "y = 2\n")], writer=first["writer_session"]
    )
    assert late.status_code == 409 and late.json()["detail"]["reason"] == "stale_writer"
    assert open_workspace(world.alice, world.lab_id)["files"] == {"main.py": "x = 1\ny = 2\n"}


def test_runs_tests_submit_and_tutor_need_no_writer_session(world, runner):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    url = f"/api/workspaces/{workspace_id}"
    assert (
        world.alice.post(f"{url}/tests/run", json={"section_id": world.sections[0]["id"]}).status_code == 200
    )
    assert world.alice.post(f"{url}/submit", json={}).status_code == 200
    tutor = world.alice.post(
        f"{url}/tutor", json={"section_id": world.sections[2]["id"], "question": "What is range?"}
    )
    assert tutor.status_code == 200
    with world.alice.websocket_connect(f"{url}/run") as socket:
        socket.send_json(
            as_writer(
                workspace_id,
                {"type": "start", "section_id": None, "entry": "main.py", "files": {"main.py": ""}},
            )
        )
        while socket.receive_json()["type"] != "exit":
            pass


def test_client_seq_is_stored_outside_the_hash(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    post_events(world.alice, workspace_id, [edit(1, "main.py", 0, 0, "a"), edit(2, "main.py", 1, 0, "b")])
    db.expire_all()
    rows = list(db.scalars(select(Event).where(Event.workspace_id == workspace_id).order_by(Event.seq)))
    assert [r.client_seq for r in rows] == [None, 1, 2]
    assert "client_seq" not in event_to_dict(rows[1])


def test_a_resend_with_different_content_is_a_conflict(world, db):
    """The reviewer's T8: two tabs both used client_seq 1."""
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    assert post_events(world.alice, workspace_id, [edit(1, "main.py", 0, 0, "tabA")]).status_code == 200
    response = post_events(world.alice, workspace_id, [edit(1, "main.py", 0, 0, "tabB")])
    assert response.status_code == 409
    assert response.json()["detail"] == {
        "reason": "conflicting_resend",
        "last_client_seq": 1,
        "client_seq": 1,
    }
    assert replay_from_last_reset(stored(db, workspace_id)) == {"main.py": "tabA"}


def test_an_identical_resend_is_skipped(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    paste = {
        "client_seq": 2,
        "type": "paste",
        "payload": {"file": "main.py", "content": "hi", "external": True},
    }
    batch = [edit(1, "main.py", 0, 0, "a"), paste]
    assert post_events(world.alice, workspace_id, batch).json() == {
        "last_client_seq": 2,
        "stored": 2,
        "archived_section_ids": [],
    }
    # The server set the paste's length itself; a resend with the client's own value still matches.
    resent = [edit(1, "main.py", 0, 0, "a"), {**paste, "payload": {**paste["payload"], "length": 99}}]
    again = post_events(world.alice, workspace_id, resent + [edit(3, "main.py", 1, 0, "b")])
    assert again.json() == {"last_client_seq": 3, "stored": 1, "archived_section_ids": []}


def test_a_resend_with_a_different_type_is_a_conflict(world):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    post_events(world.alice, workspace_id, [{"client_seq": 1, "type": "focus_lost", "payload": {}}])
    response = post_events(
        world.alice, workspace_id, [{"client_seq": 1, "type": "focus_gained", "payload": {}}]
    )
    assert response.status_code == 409 and response.json()["detail"]["reason"] == "conflicting_resend"


# The autosave is compared with the last file-changing event, not the last event.


def test_newer_autosave_survives_later_server_events(world, db):
    """The reviewer's T2: typing reached the autosave but not the log, then a tutor question was
    logged. Reopening must resync to the autosave, not drop it."""
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    post_events(world.alice, workspace_id, [edit(1, "main.py", 0, 0, "print(1)\n")])
    time.sleep(0.01)
    save_files(world.alice, workspace_id, {"main.py": "print(1)\nprint(2)\n"})
    time.sleep(0.01)
    world.alice.post(
        f"/api/workspaces/{workspace_id}/tutor",
        json={"section_id": world.sections[2]["id"], "question": "What is print?"},
    )
    reopened = open_workspace(world.alice, world.lab_id)
    assert reopened["files"] == {"main.py": "print(1)\nprint(2)\n"}
    assert stored(db, workspace_id)[-1]["type"] == "resync"


def test_older_autosave_gives_way_with_no_event(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    save_files(world.alice, workspace_id, {"main.py": "old"})
    time.sleep(0.01)
    post_events(world.alice, workspace_id, [edit(1, "main.py", 0, 0, "new")])
    count = len(stored(db, workspace_id))
    assert open_workspace(world.alice, world.lab_id)["files"] == {"main.py": "new"}
    assert len(stored(db, workspace_id)) == count


def test_writer_sessions_helper_is_reset_between_tests():
    assert WRITER_SESSIONS == {}


def test_two_different_events_with_one_client_seq_in_a_batch_conflict(world):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    response = post_events(
        world.alice, workspace_id, [edit(1, "main.py", 0, 0, "A"), edit(1, "main.py", 0, 0, "B")]
    )
    assert response.status_code == 409
    assert response.json()["detail"] == {
        "reason": "conflicting_resend",
        "last_client_seq": 0,
        "client_seq": 1,
    }
    # The same event twice in one batch is still fine.
    same = post_events(
        world.alice, workspace_id, [edit(1, "main.py", 0, 0, "A"), edit(1, "main.py", 0, 0, "A")]
    )
    assert same.status_code == 200 and same.json()["stored"] == 1


def send(client: TestClient, workspace_id: int, events: list[dict]):
    return client.post(
        f"/api/workspaces/{workspace_id}/events", json=as_writer(workspace_id, {"events": events})
    )


# ---------- Section_switch away from an archived section ----------


def switch(client_seq: int, payload: dict) -> dict:
    return {"client_seq": client_seq, "type": "section_switch", "payload": payload}


def test_section_switch_off_an_archived_section(world, db):
    workspace = open_workspace(world.alice, world.lab_id)["id"]
    first, _, archived = (s["id"] for s in world.sections)
    world.professor.patch(f"/api/sections/{archived}", json={"archived": True})

    moved = {"from": None, "to": first, "reason": "section_archived", "archived_section_id": archived}
    assert send(world.alice, workspace, [switch(1, moved)]).status_code == 200
    assert send(world.alice, workspace, [switch(2, {"from": archived, "to": first})]).status_code == 200
    assert [e["payload"] for e in stored(db, workspace)[-2:]] == [moved, {"from": archived, "to": first}]
    # A click on a section archived a moment before is recorded too (the race); work there is not.
    clicked = send(world.alice, workspace, [switch(3, {"from": first, "to": archived})])
    assert clicked.status_code == 200 and clicked.json()["archived_section_ids"] == [archived]
    tutor = world.alice.post(
        f"/api/workspaces/{workspace}/tutor", json={"section_id": archived, "question": "What is a loop?"}
    )
    assert tutor.status_code == 400 and tutor.json()["detail"]["reason"] == "section_archived"

    other_lab = world.professor.post(f"/api/courses/{world.course_id}/labs", json={"title": "Lab 2"}).json()
    elsewhere = world.professor.post(f"/api/labs/{other_lab['id']}/sections", json={"title": "X"}).json()[
        "id"
    ]
    refused = [
        ({"from": elsewhere, "to": first}, "section_not_in_lab"),
        ({"from": None, "to": elsewhere}, "section_not_in_lab"),
        ({"from": "1", "to": first}, "section_not_in_lab"),
        ({"from": None, "to": first, "reason": "section_archived", "archived_section_id": first}, None),
        (
            {"from": None, "to": first, "reason": "section_archived", "archived_section_id": elsewhere},
            "section_not_in_lab",
        ),
        (
            {"from": None, "to": first, "reason": "section_archived", "archived_section_id": str(archived)},
            None,
        ),
        ({"from": None, "to": first, "reason": "other", "archived_section_id": archived}, None),
        ({"from": None, "to": first, "reason": "section_archived"}, None),
        ({"from": None, "to": first, "archived_section_id": archived}, None),
        ({"from": None, "to": first, "reason": "section_archived", "archived_section_id": True}, None),
    ]
    for payload, reason in refused:
        response = send(world.alice, workspace, [switch(4, payload)])
        assert response.status_code == 400, payload
        detail = response.json()["detail"]
        if reason is not None:
            assert detail["reason"] == reason, payload
    assert send(world.alice, workspace, [switch(4, {"from": first, "to": None})]).status_code == 200


# ---------- Resends, revoke race ----------


def test_resend_of_a_switch_to_a_section_archived_since_is_a_duplicate(world, db):
    workspace = open_workspace(world.alice, world.lab_id)["id"]
    first, _, later_archived = (s["id"] for s in world.sections)
    stored_switch = switch(1, {"from": first, "to": later_archived})
    assert send(world.alice, workspace, [stored_switch]).status_code == 200
    world.professor.patch(f"/api/sections/{later_archived}", json={"archived": True})

    # The client did not see the first answer and resends it with its next keystroke.
    response = send(world.alice, workspace, [stored_switch, edit(2, "main.py", 0, 0, "x")])
    assert response.status_code == 200, response.text
    assert response.json() == {"last_client_seq": 2, "stored": 1, "archived_section_ids": [later_archived]}
    assert [e["type"] for e in stored(db, workspace)].count("section_switch") == 1
    # A resend that differs from what was stored is still a conflict.
    changed = switch(1, {"from": first, "to": None})
    conflict = send(world.alice, workspace, [changed])
    assert conflict.status_code == 409 and conflict.json()["detail"]["reason"] == "conflicting_resend"


def test_autosave_validates_files(world):
    workspace = open_workspace(world.alice, world.lab_id)
    url = f"/api/workspaces/{workspace['id']}/files"
    assert world.alice.put(url, json=as_writer(workspace["id"], {"files": {}})).status_code == 400
    assert (
        world.alice.put(url, json=as_writer(workspace["id"], {"files": {"../x.py": ""}})).status_code == 400
    )
    assert (
        world.alice.put(
            url, json=as_writer(workspace["id"], {"files": {f"f{n}.py": "" for n in range(21)}})
        ).status_code
        == 400
    )
    assert (
        world.alice.put(
            url, json=as_writer(workspace["id"], {"files": {"main.py": "x" * 200_001}})
        ).status_code
        == 400
    )
    assert (
        world.alice.put(
            url, json=as_writer(workspace["id"], {"files": {"main.py": "ok", "helper.py": ""}})
        ).status_code
        == 200
    )
