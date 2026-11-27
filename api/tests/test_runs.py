"""Runs on the API side: the run WebSocket forwards to the runner (faked here, nothing is executed),
streams output, passes typed input on, and records the run."""

from contextlib import asynccontextmanager

import pytest
from conftest import as_writer, open_workspace
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from starlette.websockets import WebSocketDisconnect

from app import limits
from app.chain import verify_chain
from app.event_log import event_to_dict, list_events
from app.models import Event, Run, Workspace
from app.runner_client import RunnerUnavailable


def event_count(db, workspace_id: int) -> int:
    db.expire_all()
    return db.scalar(select(func.count()).select_from(Event).where(Event.workspace_id == workspace_id))


# Runs and the writer session


def run_messages(client, workspace_id: int, start: dict) -> list[dict]:
    received = []
    with client.websocket_connect(f"/api/workspaces/{workspace_id}/run") as socket:
        socket.send_json(start)
        while True:
            message = socket.receive_json()
            received.append(message)
            if message["type"] in ("exit", "error"):
                return received


START_PRINT = {"type": "start", "section_id": None, "entry": "main.py", "files": {"main.py": "print('new')"}}


def test_run_without_writer_session_is_refused(world, db, runner):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    messages = run_messages(world.alice, workspace_id, START_PRINT)
    assert messages[-1]["type"] == "error"
    assert "writer_session" in messages[-1]["message"]
    assert runner.interactive_calls == []
    assert db.scalar(select(Run)) is None


def test_run_from_a_stale_tab_is_refused_and_saves_nothing(world, db, runner):
    first = open_workspace(world.alice, world.lab_id)
    workspace_id = first["id"]
    old_writer = first["writer_session"]
    open_workspace(world.alice, world.lab_id)  # a second tab becomes the writer
    events_before = event_count(db, workspace_id)
    files_before = db.get(Workspace, workspace_id).files

    messages = run_messages(world.alice, workspace_id, {**START_PRINT, "writer_session": old_writer})
    assert messages == [
        {
            "type": "error",
            "reason": "stale_writer",
            "message": messages[0]["message"],
        }
    ]
    assert "another tab" in messages[0]["message"]
    assert runner.interactive_calls == []
    db.expire_all()
    assert db.get(Workspace, workspace_id).files == files_before
    assert db.scalar(select(Run)) is None
    assert event_count(db, workspace_id) == events_before
    assert limits.live_jobs.count(db.get(Workspace, workspace_id).user_id) == 0


def test_run_from_the_current_writer_saves_its_files(world, db, runner):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    messages = run_messages(world.alice, workspace_id, as_writer(workspace_id, START_PRINT))
    assert messages[-1]["type"] == "exit"
    db.expire_all()
    assert db.get(Workspace, workspace_id).files == START_PRINT["files"]
    assert db.scalar(select(Run)).kind == "run"


def test_non_text_writer_session_is_refused(world, runner):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    messages = run_messages(world.alice, workspace_id, {**START_PRINT, "writer_session": 12})
    assert messages[-1]["type"] == "error"
    assert runner.interactive_calls == []


FILES = {"main.py": "name = input()\nprint('Hi', name)\n"}


def run_url(workspace_id: int) -> str:
    return f"/api/workspaces/{workspace_id}/run"


def test_run_streams_output_and_records_the_run(world, db, runner):
    workspace = open_workspace(world.alice, world.lab_id)
    section_id = world.sections[1]["id"]
    with world.alice.websocket_connect(run_url(workspace["id"])) as socket:
        socket.send_json(
            as_writer(
                workspace["id"],
                {"type": "start", "section_id": section_id, "entry": "main.py", "files": FILES},
            )
        )
        assert socket.receive_json() == {"type": "stdout", "data": "Hello\n"}
        assert socket.receive_json() == {
            "type": "exit",
            "exit_code": 0,
            "timed_out": False,
            "duration_ms": 12,
        }

    assert runner.interactive_calls == [{"files": FILES, "entry": "main.py"}]
    db.expire_all()
    run = db.scalar(select(Run).where(Run.workspace_id == workspace["id"]))
    assert (run.stdout, run.exit_code, run.code_snapshot, run.section_id) == ("Hello\n", 0, FILES, section_id)
    record = world.professor.get(f"/api/workspaces/{workspace['id']}/record").json()
    run_event = record["events"][-1]
    assert run_event["type"] == "run"
    assert run_event["section_id"] == section_id
    assert run_event["payload"]["run_id"] == run.id
    assert run_event["payload"]["files"] == FILES
    assert run_event["payload"]["stdout"] == "Hello\n"
    assert record["summary"]["total"]["runs"] == 1
    assert record["chain"]["ok"] is True
    # The run's files are autosaved too.
    assert record["workspace"]["files"] == FILES


def test_typed_input_reaches_the_program(world, db, runner):
    runner.script = [
        {"type": "stdout", "data": "Name? "},
        "echo_stdin",
        {"type": "exit", "exit_code": 0, "timed_out": False, "duration_ms": 30},
    ]
    workspace = open_workspace(world.alice, world.lab_id)
    with world.alice.websocket_connect(run_url(workspace["id"])) as socket:
        socket.send_json(as_writer(workspace["id"], {"type": "start", "entry": "main.py", "files": FILES}))
        assert socket.receive_json()["data"] == "Name? "
        socket.send_json({"type": "stdin", "data": "Ada\n"})
        assert socket.receive_json() == {"type": "stdout", "data": "Hi Ada\n"}
        assert socket.receive_json()["type"] == "exit"
    db.expire_all()
    run = db.scalar(select(Run).where(Run.workspace_id == workspace["id"]))
    assert run.stdin == "Ada\n"
    assert run.stdout == "Name? Hi Ada\n"


def test_timeout_is_recorded(world, db, runner):
    runner.script = [{"type": "exit", "exit_code": None, "timed_out": True, "duration_ms": 10_000}]
    workspace = open_workspace(world.alice, world.lab_id)
    with world.alice.websocket_connect(run_url(workspace["id"])) as socket:
        socket.send_json(as_writer(workspace["id"], {"type": "start", "entry": "main.py", "files": FILES}))
        assert socket.receive_json() == {
            "type": "exit",
            "exit_code": None,
            "timed_out": True,
            "duration_ms": 10_000,
        }
    db.expire_all()
    assert db.scalar(select(Run).where(Run.workspace_id == workspace["id"])).timed_out is True


def test_foreign_origin_is_refused(world, runner):
    workspace = open_workspace(world.alice, world.lab_id)
    with pytest.raises(WebSocketDisconnect) as refused:
        with world.alice.websocket_connect(
            run_url(workspace["id"]), headers={"origin": "http://evil.example"}
        ):
            pass
    assert refused.value.code == 4401
    assert runner.interactive_calls == []


def test_same_origin_is_accepted(world, runner):
    workspace = open_workspace(world.alice, world.lab_id)
    with world.alice.websocket_connect(
        run_url(workspace["id"]), headers={"origin": "http://testserver"}
    ) as socket:
        socket.send_json(as_writer(workspace["id"], {"type": "start", "entry": "main.py", "files": FILES}))
        socket.receive_json()
        assert socket.receive_json()["type"] == "exit"


def test_not_logged_in_or_not_owner_is_refused(world, runner):
    workspace = open_workspace(world.alice, world.lab_id)
    with pytest.raises(WebSocketDisconnect) as anonymous:
        with world.client().websocket_connect(run_url(workspace["id"])):
            pass
    assert anonymous.value.code == 4401
    for outsider in (world.bob, world.professor, world.admin):
        with pytest.raises(WebSocketDisconnect) as refused:
            with outsider.websocket_connect(run_url(workspace["id"])):
                pass
        assert refused.value.code == 4404
    assert runner.interactive_calls == []


def test_bad_start_message_gets_an_error(world, runner):
    workspace = open_workspace(world.alice, world.lab_id)
    with world.alice.websocket_connect(run_url(workspace["id"])) as socket:
        socket.send_json(
            as_writer(workspace["id"], {"type": "start", "entry": "notes.txt", "files": {"notes.txt": "hi"}})
        )
        assert socket.receive_json()["type"] == "error"
    assert runner.interactive_calls == []


def test_runner_unavailable_is_reported(world, runner):
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def down(files, entry):
        raise RunnerUnavailable("down")
        yield

    runner.interactive = down
    workspace = open_workspace(world.alice, world.lab_id)
    with world.alice.websocket_connect(run_url(workspace["id"])) as socket:
        socket.send_json(as_writer(workspace["id"], {"type": "start", "entry": "main.py", "files": FILES}))
        assert socket.receive_json() == {
            "type": "error",
            "message": "The code runner is not available right now.",
        }


def test_health_reports_database_and_runner(world):
    assert world.client().get("/api/health").json() == {
        "status": "ok",
        "database": True,
        "runner": True,
        "demo_mode": False,
    }


def stored(db, workspace_id) -> list[dict]:
    db.expire_all()
    return [event_to_dict(e) for e in list_events(db, workspace_id)]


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


def test_stdin_with_a_lone_surrogate_is_replaced_and_the_run_is_stored(world, db, runner):
    runner.script = ["echo_stdin", {"type": "exit", "exit_code": 0, "timed_out": False, "duration_ms": 3}]
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    messages = run_once(world, workspace_id, START, ['{"type": "stdin", "data": "x\\ud800\\n"}'])
    assert messages[-1]["type"] == "exit"
    db.expire_all()
    run = db.scalar(select(Run))
    assert run.stdin == "x�\n"
    run_events = [e for e in stored(db, workspace_id) if e["type"] == "run"]
    assert run_events[0]["payload"]["stdin"] == "x�\n"


def test_output_with_nul_and_lone_surrogates_is_stored_cleaned(world, db, runner):
    runner.script = [
        {"type": "stdout", "data": "a\x00b\ud800"},
        {"type": "stderr", "data": "\udfff"},
        {"type": "exit", "exit_code": 0, "timed_out": False, "duration_ms": 3},
    ]
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    messages = run_once(world, workspace_id, START)
    assert messages[-1]["type"] == "exit"
    db.expire_all()
    run = db.scalar(select(Run))
    assert run.stdout == "a�b�" and run.stderr == "�"
    assert verify_chain(stored(db, workspace_id)) == (True, None)


def test_a_storage_error_after_the_run_still_records_the_run(world, db, runner, monkeypatch):
    from app.routes import workspaces as routes

    original = routes.append_event
    calls = {"n": 0}

    def flaky(db, workspace_id, type, *args, **kwargs):
        if type == "run":
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("disk hiccup")
        return original(db, workspace_id, type, *args, **kwargs)

    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    monkeypatch.setattr(routes, "append_event", flaky)
    messages = run_once(world, workspace_id, START)
    assert messages[-1]["type"] == "exit"
    db.expire_all()
    assert len(list(db.scalars(select(Run)))) == 1
    run_events = [e for e in stored(db, workspace_id) if e["type"] == "run"]
    assert len(run_events) == 1 and run_events[0]["payload"]["error"]
    assert calls["n"] == 2


def test_a_runner_failure_mid_run_still_records_the_run(world, db, runner):
    class Broken:
        async def send_stdin(self, data):
            pass

        async def stop(self):
            pass

        async def messages(self):
            yield {"type": "stdout", "data": "partial"}
            raise ConnectionError("runner went away")

    @asynccontextmanager
    async def interactive(files, entry):
        yield Broken()

    runner.interactive = interactive
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    messages = run_once(world, workspace_id, START)
    assert messages[-1]["type"] in ("exit", "error")
    db.expire_all()
    run = db.scalar(select(Run))
    assert run is not None and run.stdout == "partial" and run.exit_code is None
    assert [e["type"] for e in stored(db, workspace_id)].count("run") == 1


# Run WebSocket input checks.


@pytest.mark.parametrize("section_id", [{"a": 1}, "abc", True, 1.5])
def test_bad_section_id_on_the_run_socket_is_an_error_message(world, runner, section_id):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    messages = run_once(world, workspace_id, {**START, "section_id": section_id})
    assert messages[-1]["type"] == "error"
    assert runner.interactive_calls == []


def test_stdin_kept_in_memory_is_capped(world, db, runner, monkeypatch):
    from app.routes import workspaces as routes

    monkeypatch.setattr(routes, "MAX_STORED_OUTPUT", 10)
    runner.script = [
        "echo_stdin",
        "echo_stdin",
        {"type": "exit", "exit_code": 0, "timed_out": False, "duration_ms": 1},
    ]
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    run_once(
        world,
        workspace_id,
        START,
        ['{"type": "stdin", "data": "0123456789abc\\n"}', '{"type": "stdin", "data": "more\\n"}'],
    )
    db.expire_all()
    assert db.scalar(select(Run)).stdin == "0123456789"


def test_a_run_the_runner_cuts_off_is_recorded_as_failed(world, db, runner):
    runner.script = [{"type": "stdout", "data": "Hello\n"}]  # no exit message
    workspace = open_workspace(world.alice, world.lab_id)
    with world.alice.websocket_connect(f"/api/workspaces/{workspace['id']}/run") as socket:
        socket.send_json(
            as_writer(
                workspace["id"],
                {"type": "start", "section_id": None, "entry": "main.py", "files": {"main.py": ""}},
            )
        )
        assert socket.receive_json() == {"type": "stdout", "data": "Hello\n"}
        assert socket.receive_json() == {
            "type": "error",
            "message": "The code runner stopped during the run.",
        }
    db.expire_all()
    run = db.scalar(select(Run).where(Run.workspace_id == workspace["id"]))
    assert run is not None and run.exit_code is None


def user_id(client: TestClient) -> int:
    return client.get("/api/auth/me").json()["id"]


def run_error(world, client, workspace_id: int, section_id) -> dict:
    with client.websocket_connect(f"/api/workspaces/{workspace_id}/run") as socket:
        socket.send_json(
            as_writer(
                workspace_id,
                {
                    "type": "start",
                    "section_id": section_id,
                    "entry": "main.py",
                    "files": {"main.py": "print(1)\n"},
                },
            )
        )
        return socket.receive_json()


def test_reasons_in_run_websocket_error_frames(world, runner):
    workspace = open_workspace(world.alice, world.lab_id)["id"]
    archived = world.sections[2]["id"]
    world.professor.patch(f"/api/sections/{archived}", json={"archived": True})
    frame = run_error(world, world.alice, workspace, archived)
    assert frame == {"type": "error", "reason": "section_archived", "message": "That section is archived."}

    other_lab = world.professor.post(f"/api/courses/{world.course_id}/labs", json={"title": "Lab 2"}).json()
    other = world.professor.post(f"/api/labs/{other_lab['id']}/sections", json={"title": "Elsewhere"}).json()
    assert run_error(world, world.alice, workspace, other["id"])["reason"] == "section_not_in_lab"

    bob_workspace = open_workspace(world.bob, world.lab_id)["id"]
    world.professor.delete(f"/api/courses/{world.course_id}/students/{user_id(world.bob)}")
    frame = run_error(world, world.bob, bob_workspace, None)
    assert frame == {
        "type": "error",
        "reason": "not_enrolled",
        "message": "You are no longer enrolled in this course.",
    }

    world.professor.patch(f"/api/labs/{world.lab_id}", json={"archived": True})
    assert run_error(world, world.alice, workspace, None)["reason"] == "lab_archived"
    assert runner.interactive_calls == []
