"""The professor dashboard and the per-student summary, partly on the seeded class of 20 fake students."""

from datetime import UTC, datetime, timedelta

import pytest
from conftest import as_writer, edit, open_workspace
from fastapi.testclient import TestClient

from app.chain import verify_chain
from app.config import get_settings
from app.event_log import event_to_dict, list_events
from app.models import Workspace
from app.seed import DEMO_PASSWORD, PROFESSOR_EMAIL, seed_demo
from app.summary import summarize


def add_io_test(world, section_index: int = 0, name: str = "2 + 3") -> dict:
    section_id = world.sections[section_index]["id"]
    response = world.professor.post(
        f"/api/sections/{section_id}/tests",
        json={"name": name, "kind": "io", "stdin": "2\n3", "expected_stdout": "5\n"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def dashboard_row(world, name: str = "Zelda Quixote") -> dict:
    data = world.professor.get(f"/api/labs/{world.lab_id}/dashboard").json()
    return next(row for row in data["students"] if row["name"] == name)


def test_dashboard_counts_only_real_results(world, runner):
    add_io_test(world, 0, "first")
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    runner.batch_responder = lambda call: {
        "stdout": "5\n",
        "stderr": "",
        "exit_code": 0,
        "timed_out": False,
        "duration_ms": 7,
    }
    world.alice.post(f"/api/workspaces/{workspace_id}/submit", json={})
    row = dashboard_row(world)
    assert (row["tests_passed"], row["tests_run"], row["tests_total"], row["tests_incomplete"]) == (
        1,
        1,
        1,
        False,
    )


def test_old_runner_unavailable_results_are_not_counted(world, db):
    from app.grading import is_real_result

    assert is_real_result({"passed": False, "error": "runner unavailable"}) is False
    assert is_real_result({"passed": False, "error": "no Python file to run"}) is True
    assert is_real_result({"passed": None}) is False
    assert is_real_result({"passed": True}) is True


# Dashboard: removed students and archived sections


def test_dashboard_leaves_out_removed_students(world):
    bob_id = dashboard_row(world, "Bob Student")["user_id"]
    response = world.professor.delete(f"/api/courses/{world.course_id}/students/{bob_id}")
    assert response.status_code == 200, response.text
    names = [
        row["name"] for row in world.professor.get(f"/api/labs/{world.lab_id}/dashboard").json()["students"]
    ]
    assert names == ["Zelda Quixote"]


def test_dashboard_keeps_archived_sections_and_marks_them(world):
    archived_id = world.sections[1]["id"]
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    world.alice.post(
        f"/api/workspaces/{workspace_id}/events",
        json=as_writer(workspace_id, {"events": [edit(1, "main.py", 0, 0, "x", archived_id)]}),
    )
    response = world.professor.patch(f"/api/sections/{archived_id}", json={"archived": True})
    assert response.status_code == 200, response.text

    data = world.professor.get(f"/api/labs/{world.lab_id}/dashboard").json()
    sections = {s["id"]: s["archived"] for s in data["sections"]}
    assert sections == {s["id"]: s["id"] == archived_id for s in world.sections}
    class_view = {s["section_id"]: s for s in data["class_view"]}
    assert class_view[archived_id]["archived"] is True
    assert class_view[archived_id]["students_started"] == 1  # past work still shows
    assert class_view[world.sections[0]["id"]]["archived"] is False


def test_class_view_leaves_out_removed_students(world, provider):
    section_id = world.sections[2]["id"]
    for client in (world.alice, world.bob):
        workspace_id = open_workspace(client, world.lab_id)["id"]
        client.post(
            f"/api/workspaces/{workspace_id}/events",
            json=as_writer(workspace_id, {"events": [edit(1, "main.py", 0, 0, "x", section_id)]}),
        )
        body = {"section_id": section_id, "question": "What does range do?"}
        assert client.post(f"/api/workspaces/{workspace_id}/tutor", json=body).status_code == 200
    before = {
        s["section_id"]: s
        for s in world.professor.get(f"/api/labs/{world.lab_id}/dashboard").json()["class_view"]
    }
    assert (before[section_id]["students_started"], before[section_id]["tutor_questions"]) == (2, 2)

    bob_id = dashboard_row(world, "Bob Student")["user_id"]
    assert world.professor.delete(f"/api/courses/{world.course_id}/students/{bob_id}").status_code == 200
    after = {
        s["section_id"]: s
        for s in world.professor.get(f"/api/labs/{world.lab_id}/dashboard").json()["class_view"]
    }
    assert (after[section_id]["students_started"], after[section_id]["tutor_questions"]) == (1, 1)
    assert sum(topic["count"] for topic in after[section_id]["topics"]) == 1


def test_rules_events_do_not_change_active_time():
    def event(seq, seconds, kind):
        moment = datetime(2026, 11, 20, 14, 0, tzinfo=UTC) + timedelta(seconds=seconds)
        return {"seq": seq, "section_id": 1, "server_ts": moment.isoformat(), "type": kind, "payload": {}}

    away = [event(1, 0, "focus_lost"), event(2, 30, "section_rules"), event(3, 80, "focus_gained")]
    assert summarize(away)["total"]["active_seconds"] == 0
    working = [event(1, 0, "edit"), event(2, 30, "section_rules"), event(3, 50, "edit")]
    assert summarize(working)["total"]["active_seconds"] == 50
    only_rules = [{**event(1, 0, "section_rules"), "section_id": None}]
    assert summarize(only_rules)["sections"] == []


ROW_METRICS = [
    "submitted_at",
    "active_seconds",
    "runs",
    "pastes",
    "paste_chars",
    "ai_questions",
    "tests_passed",
    "tests_total",
    "replay_matches",
]


@pytest.fixture
def seeded(app, db, monkeypatch):
    # Demo accounts (known password) only log in with demo mode on (app/demo.py).
    monkeypatch.setenv("DEMO_MODE", "true")
    get_settings.cache_clear()
    result = seed_demo(db)
    assert result["created"] is True
    professor = TestClient(app)
    response = professor.post("/api/auth/login", json={"email": PROFESSOR_EMAIL, "password": DEMO_PASSWORD})
    assert response.status_code == 200
    return result, professor


def test_seed_is_idempotent(seeded, db):
    assert seed_demo(db) == {"created": False}


def test_seeded_logs_are_valid(seeded, db):
    for workspace in db.query(Workspace).all():
        events = [event_to_dict(e) for e in list_events(db, workspace.id)]
        assert verify_chain(events) == (True, None)


def test_every_metric_for_every_student(seeded):
    result, professor = seeded
    dashboard = professor.get(f"/api/labs/{result['lab_id']}/dashboard").json()
    rows = dashboard["students"]
    assert len(rows) == 20
    not_started = [row for row in rows if not row["started"]]
    assert len(not_started) == 2
    for row in not_started:
        assert row["workspace_id"] is None and row["submitted_at"] is None and row["runs"] == 0
    started = [row for row in rows if row["started"]]
    for row in started:
        for metric in ROW_METRICS:
            assert row[metric] is not None, (row["name"], metric)
        assert row["active_seconds"] > 0
        assert row["runs"] >= 3  # at least one per section
        assert row["tests_total"] == 2
        assert row["replay_matches"] is True
    assert any(row["pastes"] > 0 and row["paste_chars"] > 0 for row in started)
    assert any(row["pastes"] == 0 for row in started)
    assert any(row["ai_questions"] > 0 for row in started)
    assert any(row["tests_passed"] < row["tests_total"] for row in started)


def test_any_row_opens_the_replay(seeded):
    result, professor = seeded
    rows = professor.get(f"/api/labs/{result['lab_id']}/dashboard").json()["students"]
    row = next(r for r in rows if r["started"])
    record = professor.get(f"/api/workspaces/{row['workspace_id']}/record").json()
    assert record["chain"]["ok"] is True
    assert record["summary"]["total"]["runs"] == row["runs"]
    assert record["student"]["id"] == row["user_id"]


def test_class_view_per_section(seeded):
    result, professor = seeded
    dashboard = professor.get(f"/api/labs/{result['lab_id']}/dashboard").json()
    class_view = dashboard["class_view"]
    assert [s["ai_level"] for s in class_view] == [0, 1, 2]
    for section in class_view:
        assert section["students_started"] == 18
        assert section["median_active_seconds"] > 0
        assert section["median_runs"] >= 1
        assert section["total_runs"] >= 18
    assert class_view[0]["tutor_questions"] == 0 and class_view[0]["topics"] == []
    tutor_section = class_view[2]
    assert tutor_section["tutor_questions"] > 0
    assert tutor_section["topics"]
    for topic in tutor_section["topics"]:
        assert topic["label"] and topic["count"] >= 1 and topic["examples"]
    assert sum(t["count"] for t in tutor_section["topics"]) <= tutor_section["tutor_questions"]


def test_students_and_the_seeded_student_view(seeded, app):
    result, _ = seeded
    student = TestClient(app)
    student.post("/api/auth/login", json={"email": "student01@demo.classcoder", "password": DEMO_PASSWORD})
    assert student.get(f"/api/labs/{result['lab_id']}/dashboard").status_code == 403
    workspace = student.get(f"/api/labs/{result['lab_id']}/workspace").json()
    record = student.get(f"/api/workspaces/{workspace['id']}/record").json()
    # Opening the seeded workspace did not need a resync: the log rebuilds the saved files.
    assert record["events"][-1]["type"] == "submit"


# Dashboard


def test_dashboard_medians_count_only_students_who_worked_in_the_section(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    open_workspace(world.bob, world.lab_id)
    last_section = world.sections[2]["id"]
    world.alice.post(
        f"/api/workspaces/{workspace_id}/events",
        json=as_writer(workspace_id, {"events": [edit(1, "main.py", 0, 0, "print(1)", last_section)]}),
    )
    for _ in range(3):
        with world.alice.websocket_connect(f"/api/workspaces/{workspace_id}/run") as socket:
            start = {
                "type": "start",
                "section_id": last_section,
                "entry": "main.py",
                "files": {"main.py": "print(1)"},
            }
            socket.send_json(as_writer(workspace_id, start))
            while socket.receive_json()["type"] != "exit":
                pass
    class_view = {
        c["section_id"]: c
        for c in world.professor.get(f"/api/labs/{world.lab_id}/dashboard").json()["class_view"]
    }
    assert class_view[last_section]["students_started"] == 1
    assert class_view[last_section]["median_runs"] == 3
    assert class_view[world.sections[1]["id"]]["students_started"] == 0
    # Both opened the workspace, which is recorded in the first section.
    assert class_view[world.sections[0]["id"]]["students_started"] == 2


# ---------- Summary: server events without a section ----------


def test_summary_server_events_without_a_section_stay_in_the_students_section():
    def event(seq, kind, section_id, second):
        return {
            "seq": seq,
            "type": kind,
            "section_id": section_id,
            "payload": {},
            "server_ts": f"2026-01-01T10:00:{second:02d}.000Z",
        }

    events = [
        event(1, "workspace_created", None, 0),
        event(2, "focus_gained", None, 5),  # a browser event before any section: no section
        event(3, "edit", 7, 10),
        event(4, "resync", None, 20),  # server-written, no section: still section 7
        event(5, "edit", 7, 30),
        event(6, "submit", None, 40),
        event(7, "edit", 8, 50),
    ]
    summary = summarize(events)
    seconds = {row["section_id"]: row["active_seconds"] for row in summary["sections"]}
    assert seconds == {None: 10, 7: 40, 8: 0}
    assert summary["total"]["active_seconds"] == 50
