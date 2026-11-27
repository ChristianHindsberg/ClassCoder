"""On a real Postgres, connected as the app role: events are append-only, the app role may only change
the columns the app changes, and the whole app works with those narrower rights. Needs
MIGRATION_DATABASE_URL (schema owner) and PG_APP_DATABASE_URL (app role)."""

import os
import threading
import uuid
from datetime import UTC, datetime

import pytest
from conftest import API_DIR, PASSWORD, as_writer, edit, login, open_workspace, upload
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.orm import Session

from app.chain import verify_chain
from app.event_log import event_to_dict, list_events
from app.models import Run, TutorMessage
from app.section_rules import rules_history

OWNER_URL = os.environ.get("MIGRATION_DATABASE_URL")
APP_URL = os.environ.get("PG_APP_DATABASE_URL")


pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not (OWNER_URL and APP_URL), reason="MIGRATION_DATABASE_URL and PG_APP_DATABASE_URL not set"
    ),
]


@pytest.fixture(scope="module")
def migrated():
    from alembic import command
    from alembic.config import Config

    config = Config(str(API_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(API_DIR / "alembic"))
    config.attributes["url"] = OWNER_URL
    command.upgrade(config, "head")
    return config


@pytest.fixture
def app_engine(migrated):
    engine = create_engine(APP_URL)
    yield engine
    engine.dispose()


def insert_workspace_with_event(app_engine) -> tuple[int, int]:
    """Uses the app's own code path, connected as the app role."""
    from app.event_log import append_events
    from app.models import Course, Lab, Section, User, Workspace

    with Session(app_engine) as db:
        student = User(email=f"{uuid.uuid4().hex}@example.edu", name="PG Student", role="student")
        db.add(student)
        db.flush()
        course = Course(name="PG", term="T", owner_id=student.id)
        db.add(course)
        db.flush()
        lab = Lab(course_id=course.id, title="PG lab")
        db.add(lab)
        db.flush()
        section = Section(lab_id=lab.id, position=1, title="S", ai_level=0)
        workspace = Workspace(user_id=student.id, lab_id=lab.id, files={"main.py": ""})
        db.add_all([section, workspace])
        db.flush()
        events = append_events(
            db,
            workspace.id,
            [
                {
                    "type": "workspace_created",
                    "payload": {"files": {"main.py": ""}},
                    "section_id": section.id,
                },
                {
                    "type": "edit",
                    "payload": {"file": "main.py", "changes": [{"offset": 0, "length": 0, "text": "é🎉"}]},
                },
            ],
            now=datetime.now(UTC),
        )
        db.commit()
        return workspace.id, events[0].id


def test_postgres_schema_matches_the_models(migrated):
    from alembic import command

    command.check(migrated)


def test_app_role_can_insert_and_select_events(app_engine):
    from app.chain import verify_chain
    from app.event_log import event_to_dict, list_events

    workspace_id, _ = insert_workspace_with_event(app_engine)
    with Session(app_engine) as db:
        events = [event_to_dict(e) for e in list_events(db, workspace_id)]
    assert [e["seq"] for e in events] == [1, 2]
    assert verify_chain(events) == (True, None)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE events SET payload = '{}' WHERE id = :id",
        "UPDATE events SET hash = 'x' WHERE id = :id",
        "DELETE FROM events WHERE id = :id",
        "TRUNCATE events",
        "TRUNCATE events CASCADE",
        "DELETE FROM alembic_version",
    ],
)
def test_app_role_cannot_change_or_remove_events(app_engine, statement):
    _, event_id = insert_workspace_with_event(app_engine)
    with app_engine.connect() as connection:
        with pytest.raises(ProgrammingError) as error:
            connection.execute(text(statement), {"id": event_id})
        assert "permission denied" in str(error.value).lower()
        connection.rollback()


def test_app_role_can_still_update_other_tables(app_engine):
    workspace_id, _ = insert_workspace_with_event(app_engine)
    with app_engine.begin() as connection:
        connection.execute(
            text('UPDATE workspaces SET files = \'{"main.py": "x"}\' WHERE id = :id'), {"id": workspace_id}
        )


def test_embeddings_are_pgvector_columns(app_engine):
    from app.db_types import EMBEDDING_DIMENSIONS
    from app.models import Material, MaterialChunk

    with app_engine.connect() as connection:
        column_type = connection.execute(
            text(
                "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
                "WHERE attrelid = 'material_chunks'::regclass AND attname = 'embedding'"
            )
        ).scalar()
    assert column_type == f"vector({EMBEDDING_DIMENSIONS})"

    workspace_id, _ = insert_workspace_with_event(app_engine)
    with Session(app_engine) as db:
        section_id = db.execute(text("SELECT id FROM sections ORDER BY id DESC LIMIT 1")).scalar()
        material = Material(section_id=section_id, filename="n.md", kind="markdown", storage_path="/tmp/n.md")
        db.add(material)
        db.flush()
        vector = [0.0] * EMBEDDING_DIMENSIONS
        vector[3] = 1.0
        db.add(MaterialChunk(material_id=material.id, page_or_slide=1, text="hello", embedding=vector))
        db.commit()
        stored = db.query(MaterialChunk).filter_by(material_id=material.id).one()
        assert stored.embedding[3] == 1.0 and len(stored.embedding) == EMBEDDING_DIMENSIONS


def test_nul_in_program_output_is_stored_on_postgres(world, db, runner):
    runner.script = [
        {"type": "stdout", "data": "a\x00b"},
        {"type": "exit", "exit_code": 0, "timed_out": False, "duration_ms": 1},
    ]
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    with world.alice.websocket_connect(f"/api/workspaces/{workspace_id}/run") as socket:
        socket.send_json(
            as_writer(
                workspace_id,
                {"type": "start", "section_id": None, "entry": "main.py", "files": {"main.py": "x"}},
            )
        )
        while socket.receive_json()["type"] != "exit":
            pass
    db.expire_all()
    assert db.scalar(select(Run)).stdout == "a�b"
    assert [e.type for e in list_events(db, workspace_id)].count("run") == 1


def test_nul_in_tutor_question_and_test_output_is_stored_on_postgres(world, db, runner):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    response = world.alice.post(
        f"/api/workspaces/{workspace_id}/tutor",
        json={"section_id": world.sections[2]["id"], "question": "for\x00 loop?"},
    )
    assert response.status_code == 200, response.text
    db.expire_all()
    assert "\x00" not in db.scalar(select(TutorMessage)).question

    section_id = world.sections[0]["id"]
    world.professor.post(
        f"/api/sections/{section_id}/tests",
        json={"name": "t", "kind": "io", "stdin": "", "expected_stdout": ""},
    )
    runner.batch_responder = lambda call: {
        "stdout": "\x00",
        "stderr": "\x00",
        "exit_code": 0,
        "timed_out": False,
        "duration_ms": 1,
    }
    assert (
        world.alice.post(
            f"/api/workspaces/{workspace_id}/tests/run", json={"section_id": section_id}
        ).status_code
        == 200
    )
    assert world.alice.post(f"/api/workspaces/{workspace_id}/submit", json={}).status_code == 200
    assert upload(world.professor, world.sections[1]["id"], "n.md", "# A\nx\x00y\n").status_code == 200


def test_the_app_works_with_column_level_grants(world, db, runner):
    """Every route that writes, run as the app role, so a missing grant shows up as a failure."""
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    assert world.alice.post("/api/auth/accept-notice").status_code == 200
    url = f"/api/workspaces/{workspace_id}"
    assert (
        world.alice.post(
            f"{url}/events",
            json=as_writer(workspace_id, {"events": [edit(1, "main.py", 0, 0, "print(1)\n")]}),
        ).status_code
        == 200
    )
    assert (
        world.alice.put(
            f"{url}/files", json=as_writer(workspace_id, {"files": {"main.py": "print(2)\n"}})
        ).status_code
        == 200
    )
    open_workspace(world.alice, world.lab_id)  # resync
    section_id = world.sections[0]["id"]
    test = world.professor.post(
        f"/api/sections/{section_id}/tests",
        json={"name": "t", "kind": "io", "stdin": "", "expected_stdout": ""},
    ).json()
    assert world.alice.post(f"{url}/tests/run", json={"section_id": section_id}).status_code == 200
    assert world.alice.post(f"{url}/submit", json={}).status_code == 200
    assert world.professor.delete(f"/api/tests/{test['id']}").status_code == 200
    assert world.professor.patch(f"/api/labs/{world.lab_id}", json={"title": "Lab one"}).status_code == 200
    assert (
        world.professor.patch(f"/api/sections/{section_id}", json={"prompt": "New prompt"}).status_code == 200
    )
    assert world.alice.get(f"/api/materials/{world.materials[1]['id']}/text").status_code == 200
    assert world.professor.delete(f"/api/materials/{world.materials[1]['id']}").status_code == 200
    assert world.professor.get(f"/api/labs/{world.lab_id}/dashboard").status_code == 200
    assert world.alice.get(f"{url}/export").status_code == 200
    assert world.alice.post("/api/auth/logout").status_code == 200
    db.expire_all()
    events = [event_to_dict(e) for e in list_events(db, workspace_id)]
    assert verify_chain(events) == (True, None)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE workspaces SET user_id = user_id WHERE id = :id",
        "UPDATE workspaces SET lab_id = lab_id WHERE id = :id",
        "UPDATE workspaces SET id = id WHERE id = :id",
        "UPDATE submissions SET snapshot = '{}' WHERE workspace_id = :id",
        "UPDATE runs SET stdout = 'x' WHERE workspace_id = :id",
        "UPDATE tutor_messages SET answer = 'x' WHERE workspace_id = :id",
        "UPDATE enrollments SET role = 'professor'",
        "UPDATE users SET role = 'admin'",
        "UPDATE users SET email = 'x@y'",
        "UPDATE invites SET course_id = course_id",
        "UPDATE login_sessions SET user_id = user_id",
        "UPDATE labs SET course_id = course_id",
        "UPDATE sections SET lab_id = lab_id",
        "UPDATE materials SET storage_path = '/etc/passwd'",
        "DELETE FROM workspaces WHERE id = :id",
        "DELETE FROM enrollments",
        "DELETE FROM users",
        "DELETE FROM submissions",
        "DELETE FROM runs",
    ],
)
def test_app_role_cannot_reassign_or_rewrite(world, statement):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    world.alice.post(f"/api/workspaces/{workspace_id}/submit", json={})
    app_engine = create_engine(APP_URL)
    try:
        with app_engine.connect() as connection:
            with pytest.raises(ProgrammingError) as error:
                connection.execute(text(statement), {"id": workspace_id})
            assert "permission denied" in str(error.value).lower()
            connection.rollback()
    finally:
        app_engine.dispose()


def test_app_role_can_update_the_columns_it_needs(world):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    app_engine = create_engine(APP_URL)
    try:
        with app_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE workspaces SET files = '{}', last_client_seq = 1, updated_at = now() "
                    "WHERE id = :id"
                ),
                {"id": workspace_id},
            )
    finally:
        app_engine.dispose()


def test_concurrent_invite_accepts_on_postgres(world):
    token = world.professor.post(
        f"/api/courses/{world.course_id}/invites", json={"emails": ["twice@example.edu"]}
    ).json()[0]["token"]
    statuses = []
    barrier = threading.Barrier(4)

    def accept():
        client = world.client()
        barrier.wait()
        try:
            response = client.post(
                f"/api/invites/{token}/accept", json={"name": "T", "password": "long enough pw"}
            )
            statuses.append(response.status_code)
        except IntegrityError:  # pragma: no cover - would be a 500
            statuses.append(500)

    threads = [threading.Thread(target=accept) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert statuses.count(200) == 1
    assert set(statuses) <= {200, 404, 409}


def test_admin_routes_work_as_the_app_role(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    batch = as_writer(workspace_id, {"events": [edit(1, "main.py", 0, 0, "print(1)\n")]})
    assert world.alice.post(f"/api/workspaces/{workspace_id}/events", json=batch).status_code == 200
    professor, course, lab = world.professor, world.course_id, world.lab_id
    first, second, third = (s["id"] for s in world.sections)

    assert professor.patch(f"/api/courses/{course}", json={"name": "Intro Python II"}).status_code == 200
    assert professor.patch(f"/api/sections/{first}", json={"ai_level": 2, "position": 3}).status_code == 200
    order = {"section_ids": [second, third, first]}
    assert professor.put(f"/api/labs/{lab}/sections/order", json=order).status_code == 200
    assert professor.patch(f"/api/sections/{third}", json={"archived": True}).status_code == 200
    assert professor.patch(f"/api/labs/{lab}", json={"archived": True}).status_code == 200
    assert professor.patch(f"/api/labs/{lab}", json={"archived": False}).status_code == 200
    test = professor.post(
        f"/api/sections/{first}/tests", json={"name": "t", "kind": "io", "expected_stdout": "1\n"}
    ).json()
    assert professor.patch(f"/api/tests/{test['id']}", json={"name": "renamed"}).status_code == 200
    tests_run = world.alice.post(f"/api/workspaces/{workspace_id}/tests/run", json={"section_id": first})
    assert tests_run.status_code == 200
    # A deleted test's runs keep everything but test_id (ON DELETE SET NULL, as the table owner).
    assert professor.delete(f"/api/tests/{test['id']}").status_code == 200

    invites = f"/api/courses/{course}/invites"
    invite = professor.post(invites, json={"emails": ["co@example.edu"], "role": "professor"}).json()[0]
    unused = professor.post(invites, json={"emails": ["late@example.edu"]}).json()[0]
    assert professor.delete(f"{invites}/{unused['id']}").status_code == 200
    co = world.client()
    accepted = co.post(f"/api/invites/{invite['token']}/accept", json={"name": "Co", "password": PASSWORD})
    assert accepted.status_code == 200

    bob_id = world.bob.get("/api/auth/me").json()["id"]
    assert professor.delete(f"/api/courses/{course}/students/{bob_id}").status_code == 200
    again = professor.post(invites, json={"emails": ["bob@example.edu"]}).json()[0]
    back = world.bob.post(f"/api/invites/{again['token']}/accept", json={"name": "B", "password": PASSWORD})
    assert back.status_code == 200

    new_password = "a brand new password"
    body = {"current_password": PASSWORD, "new_password": new_password}
    assert world.alice.post("/api/auth/change-password", json=body).status_code == 200
    alice_id = world.alice.get("/api/auth/me").json()["id"]
    link = professor.post(f"/api/courses/{course}/students/{alice_id}/password-reset").json()
    assert (
        world.client().post(f"/api/password-resets/{link['token']}", json={"password": PASSWORD}).status_code
        == 200
    )
    login(world.client(), "zelda.quixote@example.edu")

    db.expire_all()
    events = [event_to_dict(e) for e in list_events(db, workspace_id)]
    reasons = [entry["reason"] for entry in rules_history(events)]
    assert reasons == [
        "workspace_created",
        "section_changed",  # level and position; the reorder after it keeps the same order
        "section_archived",
        "lab_archived",
        "lab_restored",
    ]
    # The reset link was recorded when made and when used, as the app role.
    stages = [e["payload"]["stage"] for e in events if e["type"] == "password_reset"]
    assert stages == ["link_created", "link_used"]
    assert verify_chain(events) == (True, None)


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE enrollments SET role = 'professor'",
        "UPDATE enrollments SET course_id = course_id",
        "UPDATE invites SET role = 'professor'",
        "UPDATE password_resets SET user_id = user_id",
        "UPDATE password_resets SET token_hash = 'x'",
        "UPDATE password_resets SET course_id = course_id",
        "UPDATE test_cases SET section_id = section_id",
        "DELETE FROM password_resets",
        "UPDATE password_reset_log SET stage = 'x'",
        "DELETE FROM password_reset_log",
        "TRUNCATE password_reset_log",
        "DELETE FROM invites",
        "DELETE FROM labs",
        "DELETE FROM sections",
    ],
)
def test_app_role_still_cannot_reassign(world, statement):
    app_engine = create_engine(APP_URL)
    try:
        with app_engine.connect() as connection:
            with pytest.raises(ProgrammingError) as error:
                connection.execute(text(statement))
            assert "permission denied" in str(error.value).lower()
            connection.rollback()
    finally:
        app_engine.dispose()
