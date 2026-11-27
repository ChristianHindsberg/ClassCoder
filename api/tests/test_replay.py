"""Replaying the deltas rebuilds the code exactly. The same fixtures in fixtures/sessions/ are
used by the TypeScript replay tests, so both implementations agree."""

import json

import pytest
from conftest import FIXTURES_DIR, as_writer, edit, open_workspace

from app.event_log import event_to_dict, list_events
from app.replay import apply_changes, replay, replay_from_last_reset

SESSION_FILES = sorted((FIXTURES_DIR / "sessions").glob("*.json"))
REQUIRED_SESSIONS = {
    "plain_typing",
    "multi_cursor",
    "undo_redo",
    "paste",
    "delete_across_lines",
    "unicode",
    "file_operations",
    "multiple_files",
    "resync",
}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_all_required_fixture_sessions_exist():
    assert REQUIRED_SESSIONS <= {path.stem for path in SESSION_FILES}


@pytest.mark.parametrize("path", SESSION_FILES, ids=lambda p: p.stem)
def test_fixture_replays_to_expected_files(path):
    fixture = load(path)
    assert set(fixture) >= {"name", "events", "expected_files"}
    assert [e["seq"] for e in fixture["events"]] == list(range(1, len(fixture["events"]) + 1))
    assert replay(fixture["events"]) == fixture["expected_files"]
    assert replay_from_last_reset(fixture["events"]) == fixture["expected_files"]


@pytest.mark.parametrize("path", SESSION_FILES, ids=lambda p: p.stem)
def test_fixture_replays_identically_through_the_api(world, db, path):
    """Sending a fixture's client events through the API and replaying the stored log gives the same files."""
    fixture = load(path)
    events = fixture["events"]
    if fixture.get("api_round_trip") is False:
        pytest.skip("the API refuses this session's events (see the fixture's note)")
    if events[0]["type"] != "workspace_created" or any(e["type"] in ("resync", "run") for e in events):
        pytest.skip("only sessions made of client-sendable events")
    workspace = open_workspace(world.alice, world.lab_id)
    # The workspace starts as {"main.py": ""}; send the fixture's start state as file events first.
    start = events[0]["payload"]["files"]
    batch, number = [], 0
    for name, text in start.items():
        number += 1
        if name == "main.py":
            batch.append(edit(number, "main.py", 0, 0, text))
        else:
            batch.append(
                {"client_seq": number, "type": "file_create", "payload": {"file": name, "content": text}}
            )
    for event in events[1:]:
        number += 1
        batch.append({"client_seq": number, "type": event["type"], "payload": event["payload"]})
    response = world.alice.post(
        f"/api/workspaces/{workspace['id']}/events", json=as_writer(workspace["id"], {"events": batch})
    )
    assert response.status_code == 200, response.text
    db.expire_all()
    stored = [event_to_dict(e) for e in list_events(db, workspace["id"])]
    assert replay(stored) == fixture["expected_files"]


def test_replay_up_to_a_moment():
    fixture = load(FIXTURES_DIR / "sessions" / "plain_typing.json")
    assert replay(fixture["events"], up_to_seq=4) == {"main.py": "print"}
    assert replay(fixture["events"], up_to_seq=8) == {"main.py": 'print("hi")\nx'}


def test_offsets_are_utf16_code_units():
    assert apply_changes("a🎉b", [{"offset": 3, "length": 1, "text": "c"}]) == "a🎉c"
    assert apply_changes("a🎉b", [{"offset": 1, "length": 2, "text": ""}]) == "ab"


@pytest.mark.parametrize(
    "changes",
    [
        [{"offset": 5, "length": 0, "text": "x"}],
        [{"offset": 0, "length": 4, "text": ""}],
        [{"offset": 2, "length": 0, "text": "x"}],  # inside the emoji's surrogate pair
    ],
)
def test_changes_that_do_not_fit_are_errors(changes):
    with pytest.raises(ValueError):
        apply_changes("a🎉", changes)
