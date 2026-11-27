"""Demo mode (STAGE-6 tooling): one-click demo logins, the demo seed, and the refusals that keep it
off real deployments. See app/demo.py."""

import os
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import cli
from app.config import get_settings
from app.demo import demo_mode_problems
from app.models import Event, User, Workspace
from app.runner_client import get_runner
from app.seed import DEMO_ACCOUNTS, DEMO_EMAILS, PROFESSOR_EMAIL, ensure_demo_data, seed_demo
from app.tutor.embeddings import HashingEmbedder, get_embedder
from app.tutor.provider import get_provider
from tests.conftest import PASSWORD, REPO_ROOT, accept_invite, login, make_user

LOCAL = "http://localhost"
LOOPBACK = ("127.0.0.1", 50000)


def local(app, base_url: str = LOCAL, client: tuple = LOOPBACK) -> TestClient:
    """A client on this machine (loopback address) talking to the given host name."""
    return TestClient(app, base_url=base_url, client=client)


def _build_demo_app(monkeypatch, runner, provider, **env):
    monkeypatch.setenv("DEMO_MODE", "true")
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    from app.main import build_app

    demo_app = build_app()
    demo_app.dependency_overrides[get_runner] = lambda: runner
    demo_app.dependency_overrides[get_provider] = lambda: provider
    demo_app.dependency_overrides[get_embedder] = lambda: HashingEmbedder()
    return demo_app


@pytest.fixture
def demo_app(engine, runner, provider, monkeypatch):
    demo_app = _build_demo_app(monkeypatch, runner, provider)
    yield demo_app
    monkeypatch.delenv("DEMO_MODE")
    get_settings.cache_clear()


@pytest.fixture
def seeded(demo_app, db):
    ensure_demo_data(db)
    return demo_app


@pytest.fixture
def demo_admin(db):
    """One demo account without the (slow) full seed."""
    return make_user(db, "admin@demo.classcoder", "Admin Demo", "admin")


def _accounts(client: TestClient) -> dict:
    response = client.get("/api/demo/accounts")
    assert response.status_code == 200, response.text
    return {account["key"]: account for account in response.json()}


# ---------- Off by default ----------


def test_demo_routes_do_not_exist_when_demo_mode_is_off(app, demo_admin):
    client = TestClient(app, base_url=LOCAL)
    assert client.get("/api/demo/accounts").status_code == 404
    assert client.post("/api/demo/login", json={"user_id": demo_admin.id}).status_code == 404
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/health").json()["demo_mode"] is False
    assert not any(path.startswith("/api/demo") for path in app.openapi()["paths"])


def test_demo_mode_is_off_by_default(settings):
    assert settings.demo_mode is False
    assert demo_mode_problems(settings) == []


# ---------- On ----------


def test_demo_accounts_one_click_logins_and_seeded_data(seeded):
    """One seed (it is slow) for the account list, staff logins and a fresh student's first steps."""
    client = local(seeded, LOCAL)
    assert client.get("/api/health").json()["demo_mode"] is True
    accounts = _accounts(client)
    assert list(accounts) == [account["key"] for account in DEMO_ACCOUNTS]
    assert accounts["professor"]["label"] == "Professor" and accounts["professor"]["status"] is None
    assert accounts["co-professor"]["role"] == "professor"
    assert accounts["admin"]["role"] == "admin"
    for key in ("ada", "alan", "grace", "katherine"):
        assert accounts[key]["status"] == "has work", key
    for key in ("margaret", "edsger"):
        assert accounts[key]["status"] == "fresh", key
    assert all(account["email"].endswith("@demo.classcoder") for account in accounts.values())

    # The professor: a normal session, the notice already accepted, a dashboard with content.
    response = client.post("/api/demo/login", json={"user_id": accounts["professor"]["user_id"]})
    assert response.status_code == 200, response.text
    assert response.json()["email"] == PROFESSOR_EMAIL
    me = client.get("/api/auth/me").json()
    assert me["role"] == "professor" and me["notice_accepted"] is True
    course = client.get("/api/courses").json()[0]
    lab = client.get(f"/api/courses/{course['id']}").json()["labs"][0]
    assert lab["due_at"] is not None
    dashboard = client.get(f"/api/labs/{lab['id']}/dashboard").json()
    assert [section["ai_level"] for section in dashboard["class_view"]] == [0, 1, 2]
    rows = {row["name"]: row for row in dashboard["students"]}
    assert len(rows) == 26  # 20 seeded plus six named
    assert rows["Ada Lovelace"]["submitted_at"] and rows["Ada Lovelace"]["ai_questions"] == 3
    assert rows["Alan Turing"]["pastes"] == 1
    assert rows["Alan Turing"]["tests_passed"] < rows["Alan Turing"]["tests_total"]
    assert rows["Grace Hopper"]["started"] and rows["Grace Hopper"]["submitted_at"] is None
    assert not rows["Margaret Hamilton"]["started"]
    record = client.get(f"/api/workspaces/{rows['Ada Lovelace']['workspace_id']}/record").json()
    assert record["chain"]["ok"] is True

    # The co-professor teaches the same course.
    co_professor = local(seeded, LOCAL)
    co_professor.post("/api/demo/login", json={"user_id": accounts["co-professor"]["user_id"]})
    assert co_professor.get("/api/courses").json()[0] == {**course, "role": "professor"}

    # A fresh student still gets the notice, then can open the lab and from then on has work.
    fresh = local(seeded, LOCAL)
    me = fresh.post("/api/demo/login", json={"user_id": accounts["margaret"]["user_id"]}).json()
    assert me["notice_accepted"] is False
    assert fresh.post("/api/auth/accept-notice").json()["notice_accepted"] is True
    assert fresh.get(f"/api/labs/{lab['id']}/workspace").status_code == 200
    assert _accounts(fresh)["margaret"]["status"] == "has work"


def test_demo_login_refuses_users_the_demo_seed_did_not_make(demo_app, demo_admin, db):
    client = local(demo_app, LOCAL)
    real = make_user(db, "real.professor@example.edu", "Real Professor", "professor")
    lookalike = make_user(db, "intruder@demo.classcoder", "Look Alike", "admin")
    bulk_student = make_user(db, "student01@demo.classcoder", "Student 01", "student")
    for user_id in (real.id, lookalike.id, bulk_student.id, 999_999):
        response = client.post("/api/demo/login", json={"user_id": user_id})
        assert response.status_code == 404, user_id
    assert client.get("/api/auth/me").status_code == 401
    listed = {a["email"] for a in client.get("/api/demo/accounts").json()}
    assert listed == {"admin@demo.classcoder"}


def test_demo_routes_answer_only_on_localhost(demo_app, demo_admin):
    for base_url in ("http://classcoder.cs.example.edu", "http://10.0.0.5:8081", "http://testserver"):
        client = local(demo_app, base_url)
        assert client.get("/api/demo/accounts").status_code == 403, base_url
        assert client.post("/api/demo/login", json={"user_id": demo_admin.id}).status_code == 403
        assert client.get("/api/auth/me").status_code == 401
    for base_url in ("http://127.0.0.1:8081", "http://localhost:8081", "http://[::1]:8081"):
        client = local(demo_app, base_url)
        assert client.post("/api/demo/login", json={"user_id": demo_admin.id}).status_code == 200, base_url
        assert client.get("/api/auth/me").json()["email"] == "admin@demo.classcoder"


def test_demo_login_keeps_the_csrf_check(demo_app, demo_admin):
    professor = demo_admin
    client = local(demo_app, LOCAL)
    response = client.post(
        "/api/demo/login", json={"user_id": professor.id}, headers={"Sec-Fetch-Site": "cross-site"}
    )
    assert response.status_code == 403
    response = client.post(
        "/api/demo/login", json={"user_id": professor.id}, headers={"Origin": "http://evil.example"}
    )
    assert response.status_code == 403
    assert client.get("/api/auth/me").status_code == 401


def test_demo_login_is_rate_limited(demo_app, demo_admin):
    from app.routes.demo import DEMO_LOGINS_PER_MINUTE

    professor = demo_admin
    client = local(demo_app, LOCAL)
    for _ in range(DEMO_LOGINS_PER_MINUTE):
        assert client.post("/api/demo/login", json={"user_id": professor.id}).status_code == 200
    assert client.post("/api/demo/login", json={"user_id": professor.id}).status_code == 429


# ---------- Seed ----------


def test_demo_seed_is_idempotent_and_completes_an_older_seed(db):
    """A database seeded before the named accounts existed gets them on the next start, and after
    that a start changes nothing."""
    assert seed_demo(db)["created"] is True
    first = ensure_demo_data(db)
    assert first["created"] is False
    assert set(first["added"]) == DEMO_EMAILS - {PROFESSOR_EMAIL}
    users = db.scalar(select(func.count()).select_from(User))
    workspaces = db.scalar(select(func.count()).select_from(Workspace))
    events = db.scalar(select(func.count()).select_from(Event))
    second = ensure_demo_data(db)
    assert second["created"] is False and second["added"] == []
    assert db.scalar(select(func.count()).select_from(User)) == users
    assert db.scalar(select(func.count()).select_from(Workspace)) == workspaces
    assert db.scalar(select(func.count()).select_from(Event)) == events


def test_startup_seeds_the_demo_data(demo_app, db):
    with local(demo_app, LOCAL) as client:
        accounts = _accounts(client)
    assert set(accounts) == {account["key"] for account in DEMO_ACCOUNTS}


# ---------- Refusing unsafe combinations ----------


@pytest.mark.parametrize(
    "env",
    [
        {"COOKIE_SECURE": "true"},
        {"CLASSCODER_DOMAIN": "classcoder.cs.example.edu"},
        {"COOKIE_SECURE": "true", "CLASSCODER_DOMAIN": "classcoder.cs.example.edu"},
    ],
)
def test_api_refuses_to_start_demo_mode_on_a_deployment(engine, runner, provider, monkeypatch, env):
    with pytest.raises(RuntimeError, match="Refusing to start"):
        _build_demo_app(monkeypatch, runner, provider, **env)
    monkeypatch.delenv("DEMO_MODE")
    for name in env:
        monkeypatch.delenv(name)
    get_settings.cache_clear()


def test_api_refuses_at_startup_too(demo_app, monkeypatch):
    """The lifespan checks again, in case settings changed after the app was built."""
    monkeypatch.setenv("COOKIE_SECURE", "true")
    get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="Refusing to start"), local(demo_app, LOCAL):
        pass
    monkeypatch.setenv("COOKIE_SECURE", "false")
    get_settings.cache_clear()


SH = shutil.which("sh")
SECRETS = {
    name: "a" * 40 for name in ("POSTGRES_PASSWORD", "DB_OWNER_PASSWORD", "DB_APP_PASSWORD", "RUNNER_TOKEN")
}


def _check_config(**env) -> subprocess.CompletedProcess:
    full_env = {"PATH": os.environ.get("PATH", ""), **SECRETS, **env}
    return subprocess.run(
        [SH, str(REPO_ROOT / "scripts" / "check-config.sh")], env=full_env, capture_output=True, text=True
    )


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
def test_config_check_allows_a_local_demo():
    result = _check_config(DEMO_MODE="true", COOKIE_SECURE="false", DEMO_WEB_PUBLISH="127.0.0.1:8081")
    assert result.returncode == 0, result.stderr
    assert _check_config().returncode == 0  # normal stack, demo off


@pytest.mark.skipif(SH is None, reason="needs a POSIX sh")
@pytest.mark.parametrize(
    "env",
    [
        {"COOKIE_SECURE": "true"},
        {},  # COOKIE_SECURE unset means true
        {"COOKIE_SECURE": "false", "CLASSCODER_DOMAIN": "classcoder.cs.example.edu"},
        {"COOKIE_SECURE": "false", "COMPOSE_PROFILES": "deploy"},
        {"COOKIE_SECURE": "false", "COMPOSE_PROFILES": "other,deploy"},
        {"COOKIE_SECURE": "false", "DEMO_WEB_PUBLISH": "0.0.0.0:8081"},
        {"COOKIE_SECURE": "false", "DEMO_WEB_PUBLISH": "8081"},
        {"COOKIE_SECURE": "false", "DEMO_WEB_PUBLISH": "192.168.1.5:8081"},
    ],
)
def test_config_check_refuses_demo_mode_on_a_deployment(env):
    full = {"DEMO_MODE": "true", "DEMO_WEB_PUBLISH": "127.0.0.1:8081", **env}
    if "DEMO_WEB_PUBLISH" in env:
        full["DEMO_WEB_PUBLISH"] = env["DEMO_WEB_PUBLISH"]
    result = _check_config(**full)
    assert result.returncode == 1, (env, result.stdout)
    assert "DEMO_MODE is on" in result.stderr


# ---------- Proxies, tunnels and other client addresses ----------


@pytest.mark.parametrize(
    "header",
    [
        {"Forwarded": "for=203.0.113.7;host=localhost"},
        {"Via": "1.1 ngrok"},
        {"X-Forwarded-Host": "demo.example.ngrok.app"},
        # What the demo stack's nginx sends on when the client itself had these headers.
        {"X-Demo-Client-Forwarded-For": "203.0.113.7"},
        {"X-Demo-Client-Real-Ip": "203.0.113.7"},
        {"X-Demo-Client-Forwarded-Proto": "https"},
    ],
)
def test_demo_routes_refuse_requests_that_came_through_a_proxy(demo_app, demo_admin, header):
    client = local(demo_app)
    assert client.get("/api/demo/accounts", headers=header).status_code == 403
    assert client.post("/api/demo/login", json={"user_id": demo_admin.id}, headers=header).status_code == 403
    assert client.get("/api/auth/me").status_code == 401


def test_demo_routes_refuse_other_client_addresses(demo_app, demo_admin):
    for address in ("10.0.0.7", "203.0.113.7", "172.30.90.1", "testclient"):
        client = local(demo_app, client=(address, 50000))
        assert client.post("/api/demo/login", json={"user_id": demo_admin.id}).status_code == 403, address


def test_demo_routes_accept_the_configured_docker_gateway(engine, runner, provider, monkeypatch, db):
    demo_app = _build_demo_app(monkeypatch, runner, provider, DEMO_ALLOWED_CLIENTS="172.30.90.1")
    admin = make_user(db, "admin@demo.classcoder", "Admin Demo", "admin")
    client = local(demo_app, client=("172.30.90.1", 50000))
    assert client.post("/api/demo/login", json={"user_id": admin.id}).status_code == 200
    other = local(demo_app, client=("172.30.90.5", 50000))
    assert other.post("/api/demo/login", json={"user_id": admin.id}).status_code == 403
    for name in ("DEMO_MODE", "DEMO_ALLOWED_CLIENTS"):
        monkeypatch.delenv(name)
    get_settings.cache_clear()


# ---------- Demo accounts are inert with demo mode off ----------

WRONG_PASSWORD = {"detail": "Wrong email or password."}


def test_demo_accounts_cannot_log_in_with_their_password_when_demo_mode_is_off(app, db):
    from app.seed import DEMO_PASSWORD

    make_user(db, "admin@demo.classcoder", "Admin Demo", "admin", password=DEMO_PASSWORD)
    make_user(db, "real@example.edu", "Real Admin", "admin", password=DEMO_PASSWORD)
    client = TestClient(app)
    response = client.post(
        "/api/auth/login", json={"email": "Admin@Demo.Classcoder ", "password": DEMO_PASSWORD}
    )
    wrong = client.post("/api/auth/login", json={"email": "real@example.edu", "password": "not it"})
    assert response.status_code == wrong.status_code == 401
    assert response.json() == wrong.json() == WRONG_PASSWORD
    assert client.get("/api/auth/me").status_code == 401
    login(client, "real@example.edu", DEMO_PASSWORD)  # ordinary accounts are unaffected


def test_demo_session_ends_when_demo_mode_is_turned_off(demo_app, demo_admin, monkeypatch):
    client = local(demo_app)
    assert client.post("/api/demo/login", json={"user_id": demo_admin.id}).status_code == 200
    assert client.get("/api/auth/me").status_code == 200
    monkeypatch.setenv("DEMO_MODE", "false")
    get_settings.cache_clear()
    assert client.get("/api/auth/me").status_code == 401
    response = client.post(
        "/api/auth/change-password", json={"current_password": PASSWORD, "new_password": "something new 1"}
    )
    assert response.status_code == 401


def test_demo_emails_cannot_use_invites_or_reset_links_when_demo_mode_is_off(world, db):
    from app.models import Enrollment

    token = world.professor.post(
        f"/api/courses/{world.course_id}/invites", json={"emails": ["sneaky@demo.classcoder"]}
    ).json()[0]["token"]
    outsider = TestClient(world.app)
    assert outsider.get(f"/api/invites/{token}").status_code == 404
    response = outsider.post(f"/api/invites/{token}/accept", json={"name": "Sneaky", "password": PASSWORD})
    assert response.status_code == 404
    assert outsider.get("/api/auth/me").status_code == 401

    # A demo account enrolled in a real course (say, copied in) cannot be taken over by reset link.
    student = make_user(db, "grace.hopper@demo.classcoder", "Grace Hopper", "student")
    db.add(Enrollment(user_id=student.id, course_id=world.course_id, role="student"))
    db.commit()
    created = world.professor.post(f"/api/courses/{world.course_id}/students/{student.id}/password-reset")
    assert created.status_code == 200, created.text
    token = created.json()["token"]
    assert outsider.get(f"/api/password-resets/{token}").status_code == 404
    response = outsider.post(f"/api/password-resets/{token}", json={"password": "a new password 1"})
    assert response.status_code == 404
    assert outsider.get("/api/auth/me").status_code == 401
    # Ordinary invites still work.
    accept_invite(world.app, world.professor, world.course_id, "new.student@example.edu", "New Student")


# ---------- The seed refuses real databases ----------


def test_seed_demo_cli_refuses_without_demo_mode(engine, capsys):
    assert cli.main(["seed-demo"]) == 1
    assert "only runs in demo mode" in capsys.readouterr().err


def test_demo_seed_skips_a_database_with_real_accounts(db, engine, monkeypatch, capsys):
    make_user(db, "prof@example.edu", "Real Professor", "professor")
    result = ensure_demo_data(db)
    assert result["created"] is False and result["added"] == []
    assert "non-demo" in result["skipped"]
    assert db.scalar(select(func.count()).select_from(User)) == 1
    monkeypatch.setenv("DEMO_MODE", "true")
    get_settings.cache_clear()
    assert cli.main(["seed-demo"]) == 1
    assert "non-demo" in capsys.readouterr().err
    monkeypatch.delenv("DEMO_MODE")
    get_settings.cache_clear()


def test_api_refuses_demo_mode_bound_off_this_machine(engine, runner, provider, monkeypatch):
    for publish in ("0.0.0.0:8081", "192.168.1.5:8081", "8081"):
        with pytest.raises(RuntimeError, match="DEMO_WEB_PUBLISH"):
            _build_demo_app(monkeypatch, runner, provider, DEMO_WEB_PUBLISH=publish)
    _build_demo_app(monkeypatch, runner, provider, DEMO_WEB_PUBLISH="127.0.0.1:8081")
    for name in ("DEMO_MODE", "DEMO_WEB_PUBLISH"):
        monkeypatch.delenv(name)
    get_settings.cache_clear()
