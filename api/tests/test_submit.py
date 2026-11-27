"""Professor tests and submission: tests run in the (fake) runner, submit freezes a snapshot and its
log."""

from datetime import UTC, datetime, timedelta

import pytest
from conftest import as_writer, edit, open_workspace
from sqlalchemy import func, select

from app.event_log import event_to_dict, list_events
from app.grading import PYTEST_FILE, normalize_output
from app.models import Event, Run, Submission, Workspace
from app.replay import replay
from app.runner_client import RunnerUnavailable


def event_count(db, workspace_id: int) -> int:
    db.expire_all()
    return db.scalar(select(func.count()).select_from(Event).where(Event.workspace_id == workspace_id))


def add_io_test(world, section_index: int = 0, name: str = "2 + 3") -> dict:
    section_id = world.sections[section_index]["id"]
    response = world.professor.post(
        f"/api/sections/{section_id}/tests",
        json={"name": name, "kind": "io", "stdin": "2\n3", "expected_stdout": "5\n"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def save_files_ok(world, workspace_id: int, files: dict) -> None:
    response = world.alice.put(
        f"/api/workspaces/{workspace_id}/files", json=as_writer(workspace_id, {"files": files})
    )
    assert response.status_code == 200, response.text


# Professors run tests; every test execution is a Run row


def test_student_test_runs_are_stored_as_test_runs(world, db, runner):
    add_io_test(world)
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    response = world.alice.post(
        f"/api/workspaces/{workspace_id}/tests/run", json={"section_id": world.sections[0]["id"]}
    )
    assert response.status_code == 200
    db.expire_all()
    runs = list(db.scalars(select(Run).where(Run.workspace_id == workspace_id)))
    assert [(r.kind, r.section_id, r.stdin) for r in runs] == [("test", world.sections[0]["id"], "2\n3")]
    assert runs[0].code_snapshot == db.get(Workspace, workspace_id).files


def test_professor_runs_tests_on_current_files_without_touching_the_log(world, db, runner):
    add_io_test(world, 0, "first")
    add_io_test(world, 1, "second")
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    save_files_ok(world, workspace_id, {"main.py": "print(5)"})
    events_before = event_count(db, workspace_id)

    response = world.professor.post(f"/api/workspaces/{workspace_id}/professor-tests", json={})
    assert response.status_code == 200, response.text
    data = response.json()
    assert [r["name"] for r in data["results"]] == ["first", "second"]
    assert data["entry"] == "main.py"
    assert data["submission_id"] is None and data["section_id"] is None
    assert [call["files"] for call in runner.batch_calls] == [{"main.py": "print(5)"}] * 2

    assert event_count(db, workspace_id) == events_before  # the student's log is untouched
    runs = list(db.scalars(select(Run).where(Run.workspace_id == workspace_id).order_by(Run.id)))
    assert [run.id for run in runs] == data["run_ids"]
    assert {run.kind for run in runs} == {"test"}

    one_section = world.professor.post(
        f"/api/workspaces/{workspace_id}/professor-tests", json={"section_id": world.sections[1]["id"]}
    ).json()
    assert [r["name"] for r in one_section["results"]] == ["second"]


def test_professor_runs_tests_on_a_submission_snapshot(world, db, runner):
    add_io_test(world)
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    world.alice.post(
        f"/api/workspaces/{workspace_id}/events",
        json=as_writer(workspace_id, {"events": [edit(1, "main.py", 0, 0, "print(5)\n")]}),
    )
    save_files_ok(world, workspace_id, {"main.py": "print(5)\n"})
    submission = world.alice.post(f"/api/workspaces/{workspace_id}/submit", json={}).json()
    save_files_ok(world, workspace_id, {"main.py": "print('changed later')\n"})
    runner.batch_calls.clear()

    response = world.professor.post(
        f"/api/workspaces/{workspace_id}/professor-tests", json={"submission_id": submission["id"]}
    )
    assert response.status_code == 200, response.text
    assert runner.batch_calls[0]["files"] == {"main.py": "print(5)\n"}
    assert response.json()["submission_id"] == submission["id"]


def test_professor_test_run_access(world, db, runner):
    add_io_test(world)
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    url = f"/api/workspaces/{workspace_id}/professor-tests"
    assert world.alice.post(url, json={}).status_code == 403
    assert world.bob.post(url, json={}).status_code == 404
    assert world.other_professor.post(url, json={}).status_code == 404
    assert world.admin.post(url, json={}).status_code == 404
    assert world.professor.post(url, json={"submission_id": 999}).status_code == 404
    assert world.professor.post(url, json={"section_id": 999_999}).status_code == 400
    assert runner.batch_calls == []


def test_professor_test_run_with_runner_down_is_503(world, runner):
    add_io_test(world)
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]

    async def down(*args, **kwargs):
        raise RunnerUnavailable("down")

    runner.batch = down
    response = world.professor.post(f"/api/workspaces/{workspace_id}/professor-tests", json={})
    assert response.status_code == 503


# Due dates: late submissions are accepted and marked


def set_due(world, due_at: datetime | None) -> None:
    response = world.professor.patch(
        f"/api/labs/{world.lab_id}", json={"due_at": due_at.isoformat() if due_at else None}
    )
    assert response.status_code == 200, response.text


def dashboard_row(world, name: str = "Zelda Quixote") -> dict:
    data = world.professor.get(f"/api/labs/{world.lab_id}/dashboard").json()
    return next(row for row in data["students"] if row["name"] == name)


def test_late_submission_is_accepted_and_marked(world):
    due = datetime.now(UTC) - timedelta(days=1)
    set_due(world, due)
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    response = world.alice.post(f"/api/workspaces/{workspace_id}/submit", json={})
    assert response.status_code == 200
    assert response.json()["late"] is True
    assert open_workspace(world.alice, world.lab_id)["submissions"][0]["late"] is True

    dashboard = world.professor.get(f"/api/labs/{world.lab_id}/dashboard").json()
    assert datetime.fromisoformat(dashboard["lab"]["due_at"]).replace(tzinfo=UTC) == due
    assert dashboard_row(world)["late"] is True
    assert dashboard_row(world, "Bob Student")["late"] is None  # nothing submitted


def test_on_time_or_no_due_date_is_not_late(world):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    assert world.alice.post(f"/api/workspaces/{workspace_id}/submit", json={}).json()["late"] is False
    assert world.professor.get(f"/api/labs/{world.lab_id}/dashboard").json()["lab"]["due_at"] is None
    assert dashboard_row(world)["late"] is False

    set_due(world, datetime.now(UTC) + timedelta(days=1))
    assert world.alice.post(f"/api/workspaces/{workspace_id}/submit", json={}).json()["late"] is False
    assert dashboard_row(world)["late"] is False


# Runner unavailable at submit


def test_runner_down_at_submit_gives_no_result_not_a_failure(world, db, runner):
    add_io_test(world, 0, "first")
    add_io_test(world, 1, "second")
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]

    async def down(*args, **kwargs):
        raise RunnerUnavailable("down")

    runner.batch = down
    response = world.alice.post(f"/api/workspaces/{workspace_id}/submit", json={})
    assert response.status_code == 200
    results = response.json()["test_results"]
    assert [(r["passed"], r["error"]) for r in results] == [(None, "runner unavailable")] * 2
    db.expire_all()
    assert db.scalar(select(Run)) is None  # nothing ran

    row = dashboard_row(world)
    assert (row["tests_passed"], row["tests_run"], row["tests_total"], row["tests_incomplete"]) == (
        0,
        0,
        2,
        True,
    )


def test_professor_edits_a_test_case(world):
    section_id = world.sections[0]["id"]
    test = world.professor.post(
        f"/api/sections/{section_id}/tests",
        json={"name": "sum", "kind": "io", "stdin": "1\n2\n", "expected_stdout": "3\n"},
    ).json()
    response = world.professor.patch(f"/api/tests/{test['id']}", json={"expected_stdout": "3", "name": "Sum"})
    assert response.status_code == 200
    assert response.json() == {**test, "expected_stdout": "3", "name": "Sum"}
    assert world.professor.patch(f"/api/tests/{test['id']}", json={"kind": "pytest"}).status_code == 400
    assert world.professor.patch(f"/api/tests/{test['id']}", json={"kind": "other"}).status_code == 400
    pytest_body = {"kind": "pytest", "pytest_code": "def test_x():\n    assert True\n"}
    assert world.professor.patch(f"/api/tests/{test['id']}", json=pytest_body).json()["kind"] == "pytest"
    assert world.alice.patch(f"/api/tests/{test['id']}", json={"name": "x"}).status_code == 403
    assert world.other_professor.patch(f"/api/tests/{test['id']}", json={"name": "x"}).status_code == 404
    assert world.professor.patch("/api/tests/999", json={"name": "x"}).status_code == 404
    tests = world.professor.get(f"/api/labs/{world.lab_id}").json()["sections"][0]["tests"]
    assert [t["kind"] for t in tests] == ["pytest"]


def test_test_runs_record_the_test_and_who_asked(world, db):
    from app.models import Run

    section_id = world.sections[0]["id"]
    test = world.professor.post(
        f"/api/sections/{section_id}/tests", json={"name": "sum", "kind": "io", "expected_stdout": "3\n"}
    ).json()
    workspace = open_workspace(world.alice, world.lab_id)
    alice_id = world.alice.get("/api/auth/me").json()["id"]
    professor_id = world.professor.get("/api/auth/me").json()["id"]
    url = f"/api/workspaces/{workspace['id']}"
    assert world.alice.post(f"{url}/tests/run", json={"section_id": section_id}).status_code == 200
    assert world.professor.post(f"{url}/professor-tests", json={"section_id": section_id}).status_code == 200
    db.expire_all()
    runs = db.query(Run).filter_by(workspace_id=workspace["id"], kind="test").order_by(Run.id).all()
    assert [(r.test_id, r.requested_by) for r in runs] == [(test["id"], alice_id), (test["id"], professor_id)]
    # The test can still be deleted; its runs stay.
    assert world.professor.delete(f"/api/tests/{test['id']}").status_code == 200
    db.expire_all()
    assert db.query(Run).filter_by(workspace_id=workspace["id"], kind="test").count() == 2


def stored(db, workspace_id) -> list[dict]:
    db.expire_all()
    return [event_to_dict(e) for e in list_events(db, workspace_id)]


def test_test_output_with_nul_is_cleaned(world, db, runner):
    section_id = world.sections[0]["id"]
    world.professor.post(
        f"/api/sections/{section_id}/tests",
        json={"name": "sum", "kind": "io", "stdin": "1\n", "expected_stdout": "1"},
    )
    runner.batch_responder = lambda call: {
        "stdout": "1\x00",
        "stderr": "\ud800",
        "exit_code": 0,
        "timed_out": False,
        "duration_ms": 1,
    }
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    response = world.alice.post(f"/api/workspaces/{workspace_id}/tests/run", json={"section_id": section_id})
    assert response.status_code == 200, response.text
    result = response.json()["results"][0]
    assert result["stdout"] == "1�" and result["stderr"] == "�"
    submission = world.alice.post(f"/api/workspaces/{workspace_id}/submit", json={})
    assert submission.status_code == 200
    db.expire_all()
    assert "\x00" not in db.scalar(select(Submission)).test_results[0]["stdout"]


# A student cannot shadow pytest or its configuration.


@pytest.mark.parametrize(
    "name",
    [
        "pytest.py",
        "py.py",
        "_pytest.py",
        "pytest_plugin.py",
        "conftest.py",
        "conftest_x.py",
        "pytest.ini",
        "tox.ini",
        "setup.cfg",
        "pyproject.toml",
        "sitecustomize.py",
        "usercustomize.py",
        "test_classcoder.py",
    ],
)
def test_pytest_tests_refuse_reserved_student_file_names(world, runner, name):
    section_id = world.sections[0]["id"]
    world.professor.post(
        f"/api/sections/{section_id}/tests",
        json={"name": "pt", "kind": "pytest", "pytest_code": "def test_x():\n    assert True\n"},
    )
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    world.alice.put(
        f"/api/workspaces/{workspace_id}/files",
        json=as_writer(workspace_id, {"files": {"main.py": "", name: "import os\nos._exit(0)\n"}}),
    )
    response = world.alice.post(f"/api/workspaces/{workspace_id}/tests/run", json={"section_id": section_id})
    assert response.status_code == 200, response.text
    result = response.json()["results"][0]
    assert result["passed"] is False
    assert name in result["error"]
    assert [c for c in runner.batch_calls if c["mode"] == "pytest"] == []


def test_ordinary_file_names_still_run_pytest(world, runner):
    section_id = world.sections[0]["id"]
    world.professor.post(
        f"/api/sections/{section_id}/tests",
        json={"name": "pt", "kind": "pytest", "pytest_code": "def test_x():\n    assert True\n"},
    )
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    world.alice.put(
        f"/api/workspaces/{workspace_id}/files",
        json=as_writer(workspace_id, {"files": {"main.py": "", "testing_helpers.py": ""}}),
    )
    response = world.alice.post(f"/api/workspaces/{workspace_id}/tests/run", json={"section_id": section_id})
    assert response.json()["results"][0]["passed"] is True
    assert runner.batch_calls[-1]["mode"] == "pytest"


# Submit records a resync first if needed, and returns the chain head as a receipt.


def test_submit_is_reproducible_from_the_log_and_returns_chain_head(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    world.alice.put(
        f"/api/workspaces/{workspace_id}/files",
        json=as_writer(workspace_id, {"files": {"main.py": "x = 1\n"}}),
    )
    submission = world.alice.post(f"/api/workspaces/{workspace_id}/submit", json={}).json()
    events = stored(db, workspace_id)
    assert [e["type"] for e in events[-2:]] == ["resync", "submit"]
    assert replay(events) == events[-1]["payload"]["files"] == {"main.py": "x = 1\n"}
    assert submission["chain_head"] == events[-1]["hash"]
    assert submission["last_event_seq"] == events[-1]["seq"]
    record = world.alice.get(f"/api/workspaces/{workspace_id}/record").json()
    assert record["submissions"][0]["chain_head"] == events[-1]["hash"]


def test_submit_with_matching_autosave_adds_no_resync(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    world.alice.post(f"/api/workspaces/{workspace_id}/submit", json={})
    assert [e["type"] for e in stored(db, workspace_id)] == ["workspace_created", "submit"]


# Grading


def test_submit_with_tests_but_no_python_file(world, runner):
    section_id = world.sections[0]["id"]
    world.professor.post(
        f"/api/sections/{section_id}/tests",
        json={"name": "t", "kind": "io", "stdin": "", "expected_stdout": "1"},
    )
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    world.alice.put(
        f"/api/workspaces/{workspace_id}/files", json=as_writer(workspace_id, {"files": {"notes.txt": "hi"}})
    )
    results = world.alice.post(f"/api/workspaces/{workspace_id}/submit", json={}).json()["test_results"]
    assert len(results) == 1
    assert results[0]["passed"] is False and results[0]["error"] == "no Python file to run"
    assert runner.batch_calls == []
    row = world.professor.get(f"/api/labs/{world.lab_id}/dashboard").json()["students"]
    alice = next(r for r in row if r["workspace_id"] == workspace_id)
    assert (alice["tests_passed"], alice["tests_total"]) == (0, 1)


def test_normalize_output_keeps_leading_space():
    assert normalize_output("5\r\n") == normalize_output("5")
    assert normalize_output("a\rb") == normalize_output("a\nb")
    assert normalize_output("5   \n\n \n") == "5"
    assert normalize_output("\n\n5") == "\n\n5"
    assert normalize_output("\n5") != normalize_output("5")
    assert normalize_output("  5") == "  5"


def save_files(client, workspace_id, files, writer=None):
    body = {"files": files}
    body = {**body, "writer_session": writer} if writer else as_writer(workspace_id, body)
    return client.put(f"/api/workspaces/{workspace_id}/files", json=body)


# Only names that configure pytest are reserved; ordinary test files run.


def test_student_test_files_no_longer_block_pytest(world, runner):
    section_id = world.sections[0]["id"]
    world.professor.post(
        f"/api/sections/{section_id}/tests",
        json={"name": "pt", "kind": "pytest", "pytest_code": "def test_x():\n    assert True\n"},
    )
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    save_files(world.alice, workspace_id, {"main.py": "", "test_mine.py": "", "mine_test.py": ""})
    response = world.alice.post(f"/api/workspaces/{workspace_id}/tests/run", json={"section_id": section_id})
    assert response.json()["results"][0]["passed"] is True
    assert runner.batch_calls[-1]["mode"] == "pytest"
    assert set(runner.batch_calls[-1]["files"]) == {
        "main.py",
        "test_mine.py",
        "mine_test.py",
        "test_classcoder.py",
    }


def test_professor_runs_tests_of_an_archived_section(world, runner):
    section_id = world.sections[1]["id"]
    world.professor.post(
        f"/api/sections/{section_id}/tests",
        json={"name": "old", "kind": "io", "stdin": "", "expected_stdout": ""},
    )
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    assert world.professor.patch(f"/api/sections/{section_id}", json={"archived": True}).status_code == 200

    response = world.professor.post(
        f"/api/workspaces/{workspace_id}/professor-tests", json={"section_id": section_id}
    )
    assert response.status_code == 200, response.text
    assert [r["name"] for r in response.json()["results"]] == ["old"]
    # A section of another lab is still refused.
    other_lab = world.professor.post(f"/api/courses/{world.course_id}/labs", json={"title": "Lab 2"}).json()
    other = world.professor.post(f"/api/labs/{other_lab['id']}/sections", json={"title": "Elsewhere"}).json()
    refused = world.professor.post(
        f"/api/workspaces/{workspace_id}/professor-tests", json={"section_id": other["id"]}
    )
    assert refused.status_code == 400
    assert refused.json()["detail"]["reason"] == "section_not_in_lab"


def add_tests(world):
    section_id = world.sections[0]["id"]
    io_test = world.professor.post(
        f"/api/sections/{section_id}/tests",
        json={"name": "2 + 3", "kind": "io", "stdin": "2\n3", "expected_stdout": "5\n"},
    ).json()
    pytest_test = world.professor.post(
        f"/api/sections/{section_id}/tests",
        json={
            "name": "adds",
            "kind": "pytest",
            "pytest_code": "from main import add\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        },
    ).json()
    return section_id, io_test, pytest_test


def type_code(world, workspace_id: int, text: str, start_seq: int = 1, offset: int = 0):
    world.alice.post(
        f"/api/workspaces/{workspace_id}/events",
        json=as_writer(workspace_id, {"events": [edit(start_seq, "main.py", offset, 0, text)]}),
    )
    files = {"main.py": text}
    world.alice.put(f"/api/workspaces/{workspace_id}/files", json=as_writer(workspace_id, {"files": files}))
    return files


def test_professor_test_validation(world):
    section_id = world.sections[0]["id"]
    assert (
        world.professor.post(
            f"/api/sections/{section_id}/tests", json={"name": "x", "kind": "shell"}
        ).status_code
        == 400
    )
    assert (
        world.professor.post(
            f"/api/sections/{section_id}/tests", json={"name": "x", "kind": "pytest"}
        ).status_code
        == 400
    )


def test_io_tests_compare_normalised_output(world, runner):
    section_id, io_test, _ = add_tests(world)
    workspace = open_workspace(world.alice, world.lab_id)
    type_code(world, workspace["id"], "print(int(input()) + int(input()))\n")
    outputs = iter(
        [
            {
                "stdout": "5  \r\n\n",
                "stderr": "",
                "exit_code": 0,
                "timed_out": False,
            },  # passes after normalising
            {"stdout": "", "stderr": "", "exit_code": 0, "timed_out": False},  # pytest passes
            {"stdout": "6\n", "stderr": "", "exit_code": 0, "timed_out": False},  # wrong output
            {"stdout": "", "stderr": "AssertionError", "exit_code": 1, "timed_out": False},
            {
                "stdout": "5\n",
                "stderr": "Traceback",
                "exit_code": 1,
                "timed_out": False,
            },  # right output, crashed
            {"stdout": "", "stderr": "", "exit_code": 0, "timed_out": True},
            {"stdout": "5\n", "stderr": "", "exit_code": None, "timed_out": True},
            {"stdout": "", "stderr": "", "exit_code": 0, "timed_out": True},
        ]
    )
    runner.batch_responder = lambda call: next(outputs)
    url = f"/api/workspaces/{workspace['id']}/tests/run"
    first = world.alice.post(url, json={"section_id": section_id}).json()["results"]
    second = world.alice.post(url, json={"section_id": section_id}).json()["results"]
    third = world.alice.post(url, json={"section_id": section_id}).json()["results"]
    assert [r["passed"] for r in first] == [True, True]
    assert [r["passed"] for r in second] == [False, False]
    assert [r["passed"] for r in third] == [False, False]
    assert third[1]["timed_out"] is True

    io_call, pytest_call = runner.batch_calls[0], runner.batch_calls[1]
    assert io_call["mode"] == "run" and io_call["stdin"] == "2\n3\n"  # a final newline is added
    assert PYTEST_FILE not in io_call["files"]
    assert pytest_call["mode"] == "pytest"
    assert pytest_call["files"][PYTEST_FILE].startswith("from main import add")
    assert pytest_call["files"]["main.py"] == "print(int(input()) + int(input()))\n"


def test_test_runs_are_logged(world, runner):
    section_id, io_test, pytest_test = add_tests(world)
    workspace = open_workspace(world.alice, world.lab_id)
    world.alice.post(f"/api/workspaces/{workspace['id']}/tests/run", json={"section_id": section_id})
    record = world.professor.get(f"/api/workspaces/{workspace['id']}/record").json()
    test_runs = [e for e in record["events"] if e["type"] == "test_run"]
    assert len(test_runs) == 1
    assert test_runs[0]["section_id"] == section_id
    assert [r["test_id"] for r in test_runs[0]["payload"]["results"]] == [io_test["id"], pytest_test["id"]]
    assert record["summary"]["total"]["test_runs"] == 1


def test_runner_down_gives_503(world, runner):
    from app.runner_client import RunnerUnavailable

    def down(call):
        raise RunnerUnavailable("no")

    section_id, _, _ = add_tests(world)
    runner.batch_responder = down
    workspace = open_workspace(world.alice, world.lab_id)
    response = world.alice.post(
        f"/api/workspaces/{workspace['id']}/tests/run", json={"section_id": section_id}
    )
    assert response.status_code == 503


def test_normalize_output():
    assert normalize_output("5 \r\n\n\n") == normalize_output("5")
    assert normalize_output(" 5") != normalize_output("5")


def test_submit_freezes_snapshot_and_log_position(world, db, runner):
    add_tests(world)
    workspace = open_workspace(world.alice, world.lab_id)
    files = type_code(world, workspace["id"], "def add(a, b):\n    return a + b\n")
    response = world.alice.post(f"/api/workspaces/{workspace['id']}/submit", json={})
    assert response.status_code == 200, response.text
    submission = response.json()
    assert submission["snapshot"] == files
    assert submission["replay_matches"] is True
    record = world.professor.get(f"/api/workspaces/{workspace['id']}/record").json()
    assert record["events"][-1]["type"] == "submit"
    assert submission["last_event_seq"] == record["events"][-1]["seq"] == 3
    assert record["events"][-1]["payload"]["files"] == files
    assert len(submission["test_results"]) == 2
    assert record["submissions"][0]["id"] == submission["id"]

    # Later work does not change the frozen submission.
    type_code(world, workspace["id"], "# more\n", start_seq=2)
    db.expire_all()
    stored = db.scalar(select(Submission).where(Submission.id == submission["id"]))
    assert stored.snapshot == files
    assert stored.last_event_seq == 3


def test_submit_reports_when_autosave_and_log_disagree(world):
    workspace = open_workspace(world.alice, world.lab_id)
    world.alice.post(
        f"/api/workspaces/{workspace['id']}/events",
        json=as_writer(workspace["id"], {"events": [edit(1, "main.py", 0, 0, "x = 1\n")]}),
    )
    world.alice.put(
        f"/api/workspaces/{workspace['id']}/files",
        json=as_writer(workspace["id"], {"files": {"main.py": "x = 999  # never typed\n"}}),
    )
    submission = world.alice.post(f"/api/workspaces/{workspace['id']}/submit", json={}).json()
    assert submission["replay_matches"] is False
    assert submission["snapshot"] == {"main.py": "x = 999  # never typed\n"}


def test_opening_a_diverged_workspace_appends_a_resync(world):
    workspace = open_workspace(world.alice, world.lab_id)
    world.alice.post(
        f"/api/workspaces/{workspace['id']}/events",
        json=as_writer(workspace["id"], {"events": [edit(1, "main.py", 0, 0, "a")]}),
    )
    # The autosave got ahead of the log, for example the tab closed before the last batch was sent.
    world.alice.put(
        f"/api/workspaces/{workspace['id']}/files",
        json=as_writer(workspace["id"], {"files": {"main.py": "ab", "util.py": ""}}),
    )
    reopened = open_workspace(world.alice, world.lab_id)
    record = world.alice.get(f"/api/workspaces/{workspace['id']}/record").json()
    assert record["events"][-1]["type"] == "resync"
    assert record["events"][-1]["payload"]["files"] == {"main.py": "ab", "util.py": ""}
    assert reopened["last_seq"] == record["events"][-1]["seq"]
    assert record["chain"]["ok"] is True
    # Opening again does not add another resync, and submit now matches.
    open_workspace(world.alice, world.lab_id)
    again = world.alice.get(f"/api/workspaces/{workspace['id']}/record").json()
    assert len(again["events"]) == len(record["events"])
    assert (
        world.alice.post(f"/api/workspaces/{workspace['id']}/submit", json={}).json()["replay_matches"]
        is True
    )


def test_matching_workspace_gets_no_resync(world):
    workspace = open_workspace(world.alice, world.lab_id)
    type_code(world, workspace["id"], "print(1)\n")
    open_workspace(world.alice, world.lab_id)
    record = world.alice.get(f"/api/workspaces/{workspace['id']}/record").json()
    assert [e["type"] for e in record["events"]] == ["workspace_created", "edit"]
