"""Shared test setup: a fresh SQLite database and data folder per test, a fake runner that never
executes code, and a fake model provider that records what it was sent."""

import asyncio
import io
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import auth
from app import db as app_db
from app.auth import hash_password
from app.config import get_settings
from app.db import Base
from app.export import signing_key
from app.models import User
from app.runner_client import get_runner
from app.tutor.embeddings import HashingEmbedder, get_embedder
from app.tutor.provider import FakeProvider, get_provider

API_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = API_DIR.parent
FIXTURES_DIR = REPO_ROOT / "fixtures"
PASSWORD = "correct horse battery"


def _clear_caches() -> None:
    get_settings.cache_clear()
    signing_key.cache_clear()
    get_embedder.cache_clear()
    get_provider.cache_clear()


@pytest.fixture(autouse=True)
def fast_password_hashing(monkeypatch):
    """Real argon2, but with the cheapest parameters so tests stay quick."""
    monkeypatch.setattr(auth, "_hasher", PasswordHasher(time_cost=1, memory_cost=8, parallelism=1))


@pytest.fixture(autouse=True)
def fresh_limits():
    """Rate limits and live-job counters live in memory; every test starts with none used."""
    from app import limits

    limits.reset_all()
    WRITER_SESSIONS.clear()
    yield
    limits.reset_all()


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    monkeypatch.setenv("EMBEDDER", "hashing")
    monkeypatch.setenv("MODEL_PROVIDER", "fake")
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    # Test clients talk plain http to "testserver", so they use the local-development cookie.
    monkeypatch.setenv("COOKIE_SECURE", "false")
    _clear_caches()
    yield get_settings()
    _clear_caches()


@pytest.fixture
def engine(settings):
    engine = app_db.configure(settings.database_url)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def db(engine):
    """The test's own session. On SQLite it does not take the write lock (see app/db.py), so it can
    stay open while the app handles requests."""
    session = Session(bind=engine.execution_options(**{app_db.NO_WRITE_LOCK: True}), expire_on_commit=False)
    yield session
    session.close()


class FakeSession:
    """Plays a script of runner messages. The step "echo_stdin" waits for typed input and greets it."""

    def __init__(self, script: list):
        self.script = script
        self.stdin: asyncio.Queue = asyncio.Queue()
        self.stopped = False

    async def send_stdin(self, data: str) -> None:
        await self.stdin.put(data)

    async def stop(self) -> None:
        self.stopped = True
        await self.stdin.put(None)

    async def messages(self):
        for step in self.script:
            if step == "echo_stdin":
                data = await self.stdin.get()
                if data is None:
                    yield {"type": "exit", "exit_code": -1, "timed_out": False, "duration_ms": 1}
                    return
                yield {"type": "stdout", "data": f"Hi {data.strip()}\n"}
            else:
                yield step


class FakeRunner:
    """Stands in for the runner service. It never executes anything; output is scripted."""

    def __init__(self):
        self.batch_calls: list[dict] = []
        self.interactive_calls: list[dict] = []
        self.batch_responder = None
        self.script: list = [
            {"type": "stdout", "data": "Hello\n"},
            {"type": "exit", "exit_code": 0, "timed_out": False, "duration_ms": 12},
        ]

    async def batch(self, files: dict, entry: str, stdin: str = "", mode: str = "run") -> dict:
        call = {"files": dict(files), "entry": entry, "stdin": stdin, "mode": mode}
        self.batch_calls.append(call)
        if self.batch_responder:
            return self.batch_responder(call)
        return {"stdout": "", "stderr": "", "exit_code": 0, "timed_out": False, "duration_ms": 5}

    @asynccontextmanager
    async def interactive(self, files: dict, entry: str):
        self.interactive_calls.append({"files": dict(files), "entry": entry})
        yield FakeSession(self.script)

    async def healthy(self) -> bool:
        return True


@pytest.fixture
def runner():
    return FakeRunner()


@pytest.fixture
def provider():
    return FakeProvider()


@pytest.fixture
def app(engine, runner, provider):
    from app.main import app as fastapi_app

    fastapi_app.dependency_overrides[get_runner] = lambda: runner
    fastapi_app.dependency_overrides[get_provider] = lambda: provider
    fastapi_app.dependency_overrides[get_embedder] = lambda: HashingEmbedder()
    yield fastapi_app
    fastapi_app.dependency_overrides.clear()


def make_user(db, email: str, name: str, role: str, password: str = PASSWORD) -> User:
    user = User(email=email, name=name, role=role, password_hash=hash_password(password))
    db.add(user)
    db.commit()
    return user


def login(client: TestClient, email: str, password: str = PASSWORD) -> dict:
    response = client.post("/api/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return response.json()


def upload(client: TestClient, section_id: int, filename: str, text: str):
    return client.post(
        f"/api/sections/{section_id}/materials",
        files={"file": (filename, io.BytesIO(text.encode("utf-8")), "text/markdown")},
    )


NOTES = """# Loops
A for loop repeats the indented block once for each item. range(5) gives 0, 1, 2, 3, 4.

# Input
input() reads one line the user types and returns it as text. Use int(input()) for whole numbers.
"""


@dataclass
class World:
    """One course with a lab of three sections (levels 0, 1, 2), two students and outsiders."""

    app: object
    professor: TestClient
    alice: TestClient
    bob: TestClient
    admin: TestClient
    other_professor: TestClient
    course_id: int
    lab_id: int
    sections: list[dict]
    materials: dict = field(default_factory=dict)

    def client(self) -> TestClient:
        return TestClient(self.app)


def accept_invite(app, professor: TestClient, course_id: int, email: str, name: str) -> TestClient:
    token = professor.post(f"/api/courses/{course_id}/invites", json={"emails": [email]}).json()[0]["token"]
    client = TestClient(app)
    response = client.post(f"/api/invites/{token}/accept", json={"name": name, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return client


@pytest.fixture
def world(app, db) -> World:
    make_user(db, "prof@example.edu", "Professor Plum", "professor")
    make_user(db, "admin@example.edu", "Admin Ada", "admin")
    make_user(db, "other@example.edu", "Professor Other", "professor")

    professor = TestClient(app)
    login(professor, "prof@example.edu")
    course = {"name": "Intro Python", "term": "Fall 2026"}
    course_id = professor.post("/api/courses", json=course).json()["id"]
    lab_id = professor.post(f"/api/courses/{course_id}/labs", json={"title": "Lab 1"}).json()["id"]
    sections = []
    for level in (0, 1, 2):
        response = professor.post(
            f"/api/labs/{lab_id}/sections",
            json={
                "title": f"Part {level}",
                "prompt": "Read two numbers and print their sum.",
                "ai_level": level,
            },
        )
        assert response.status_code == 200, response.text
        sections.append(response.json())
    materials = {}
    for section in sections:
        response = upload(professor, section["id"], f"notes-{section['ai_level']}.md", NOTES)
        assert response.status_code == 200, response.text
        materials[section["ai_level"]] = response.json()

    alice = accept_invite(app, professor, course_id, "zelda.quixote@example.edu", "Zelda Quixote")
    bob = accept_invite(app, professor, course_id, "bob@example.edu", "Bob Student")

    admin = TestClient(app)
    login(admin, "admin@example.edu")
    other_professor = TestClient(app)
    login(other_professor, "other@example.edu")
    return World(app, professor, alice, bob, admin, other_professor, course_id, lab_id, sections, materials)


# The writer_session each workspace was last opened with, like the tab that opened it last.
WRITER_SESSIONS: dict[int, str] = {}


def open_workspace(client: TestClient, lab_id: int) -> dict:
    response = client.get(f"/api/labs/{lab_id}/workspace")
    assert response.status_code == 200, response.text
    data = response.json()
    WRITER_SESSIONS[data["id"]] = data["writer_session"]
    return data


def as_writer(workspace_id: int, body: dict) -> dict:
    """An events or files body sent by the tab that opened the workspace last."""
    return {**body, "writer_session": WRITER_SESSIONS[workspace_id]}


def edit(
    client_seq: int, file: str, offset: int, length: int, text: str, section_id: int | None = None
) -> dict:
    return {
        "client_seq": client_seq,
        "type": "edit",
        "payload": {"file": file, "changes": [{"offset": offset, "length": length, "text": text}]},
        "section_id": section_id,
        "client_ts": 1_700_000_000_000 + client_seq,
    }
