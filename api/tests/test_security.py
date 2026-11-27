"""Deployment hardening: owner credentials dropped at start, cross-site checks, log redaction, API docs
off, and per-user rate limits."""

import random

import pytest
from conftest import API_DIR, REPO_ROOT, as_writer, edit, open_workspace
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import limits
from app.config import get_settings
from app.models import Workspace

# Cross-site requests are refused.


def test_cross_site_writes_are_refused(world):
    client = world.client()
    body = {"email": "nobody@example.edu", "password": "x"}
    assert (
        client.post("/api/auth/login", json=body, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    )
    assert (
        client.post("/api/auth/login", json=body, headers={"Sec-Fetch-Site": "same-site"}).status_code == 403
    )
    assert (
        client.post("/api/auth/login", json=body, headers={"Sec-Fetch-Site": "same-origin"}).status_code
        == 401
    )
    assert client.post("/api/auth/login", json=body, headers={"Sec-Fetch-Site": "none"}).status_code == 401
    assert (
        client.post("/api/auth/login", json=body, headers={"Origin": "http://evil.example"}).status_code
        == 403
    )
    assert (
        client.post("/api/auth/login", json=body, headers={"Origin": "http://testserver"}).status_code == 401
    )
    assert client.post("/api/auth/login", json=body).status_code == 401
    # Reads are not affected.
    assert world.alice.get("/api/courses", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 200


# API docs


def test_api_docs_are_off_by_default(app):
    client = TestClient(app)
    assert client.get("/api/docs").status_code == 404
    assert client.get("/api/openapi.json").status_code == 404


def test_api_docs_can_be_enabled(app, monkeypatch):

    monkeypatch.setenv("ENABLE_API_DOCS", "true")
    get_settings.cache_clear()
    client = TestClient(app)
    assert client.get("/api/openapi.json").status_code == 200
    assert client.get("/api/docs").status_code == 200


# Rate-limit memory does not grow with expired keys.


def test_expired_keys_are_dropped(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(limits, "_clock", lambda: now[0])
    window = limits.SlidingWindow(seconds=60)
    for _ in range(10_000):
        window.allow(f"key-{random.random()}", limit=5)
    assert len(window) == 10_000
    now[0] += 61
    for _ in range(limits.SWEEP_EVERY):
        window.allow("steady", limit=10_000)
    assert len(window) <= 1
    # A key whose hits all expired is removed when it is next checked.
    window.allow("lone", limit=5)
    now[0] += 61
    assert window.would_allow("lone", limit=5)
    assert "lone" not in window.keys()


# The serving process does not keep the owner credentials.


def test_entrypoint_drops_owner_credentials_before_serving():
    script = (API_DIR / "entrypoint.sh").read_text()
    migrate = script.index("alembic upgrade head")
    unset = script.index("unset MIGRATION_DATABASE_URL")
    serve = script.index("exec uvicorn")
    assert migrate < unset < serve
    assert "DB_OWNER_PASSWORD" in script[unset:serve]
    assert "--ws-max-size 1048576" in script[serve:]


# Quotas.


def test_at_most_two_live_jobs_per_user(world, db, monkeypatch):
    workspace = open_workspace(world.alice, world.lab_id)
    user_id = db.get(Workspace, workspace["id"]).user_id
    section_id = world.sections[0]["id"]
    assert limits.MAX_LIVE_JOBS_PER_USER == 2
    limits.live_jobs.acquire(user_id)
    limits.live_jobs.acquire(user_id)
    try:
        url = f"/api/workspaces/{workspace['id']}"
        assert world.alice.post(f"{url}/tests/run", json={"section_id": section_id}).status_code == 429
        assert world.alice.post(f"{url}/submit", json={}).status_code == 429
        with world.alice.websocket_connect(f"{url}/run") as socket:
            start = {"type": "start", "section_id": None, "entry": "main.py", "files": {"main.py": ""}}
            socket.send_json(as_writer(workspace["id"], start))
            assert socket.receive_json() == {
                "type": "error",
                "message": "Too many runs at once, try again in a moment.",
            }
            with pytest.raises(WebSocketDisconnect) as closed:
                socket.receive_json()
            assert closed.value.code == 4429
        # Bob is not affected.
        bob_workspace = open_workspace(world.bob, world.lab_id)["id"]
        assert world.bob.post(f"/api/workspaces/{bob_workspace}/submit", json={}).status_code == 200
    finally:
        limits.live_jobs.release(user_id)
        limits.live_jobs.release(user_id)
    assert world.alice.post(f"{url}/submit", json={}).status_code == 200
    assert limits.live_jobs.count(user_id) == 0


def test_event_batches_per_minute(world, monkeypatch):
    from app.routes import workspaces as routes

    assert routes.EVENT_BATCHES_PER_MINUTE == 120
    monkeypatch.setattr(routes, "EVENT_BATCHES_PER_MINUTE", 3)
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    url = f"/api/workspaces/{workspace_id}/events"
    for seq in (1, 2, 3):
        assert (
            world.alice.post(
                url, json=as_writer(workspace_id, {"events": [edit(seq, "main.py", 0, 0, "a")]})
            ).status_code
            == 200
        )
    assert (
        world.alice.post(
            url, json=as_writer(workspace_id, {"events": [edit(4, "main.py", 0, 0, "a")]})
        ).status_code
        == 429
    )


def test_event_bytes_per_minute(world, monkeypatch):
    from app.routes import workspaces as routes

    assert routes.EVENT_BYTES_PER_MINUTE == 5 * 1024 * 1024
    monkeypatch.setattr(routes, "EVENT_BYTES_PER_MINUTE", 1000)
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    url = f"/api/workspaces/{workspace_id}/events"
    assert (
        world.alice.post(
            url, json=as_writer(workspace_id, {"events": [edit(1, "main.py", 0, 0, "a" * 600)]})
        ).status_code
        == 200
    )
    assert (
        world.alice.post(
            url, json=as_writer(workspace_id, {"events": [edit(2, "main.py", 0, 0, "b" * 600)]})
        ).status_code
        == 429
    )


def test_tutor_questions_per_minute_and_per_day(world, monkeypatch):
    from app.routes import workspaces as routes

    assert (routes.TUTOR_QUESTIONS_PER_MINUTE, routes.TUTOR_QUESTIONS_PER_DAY) == (10, 200)
    monkeypatch.setattr(routes, "TUTOR_QUESTIONS_PER_MINUTE", 2)
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    url = f"/api/workspaces/{workspace_id}/tutor"
    body = {"section_id": world.sections[2]["id"], "question": "What does range do?"}
    assert world.alice.post(url, json=body).status_code == 200
    assert world.alice.post(url, json=body).status_code == 200
    assert world.alice.post(url, json=body).status_code == 429

    limits.reset_all()
    monkeypatch.setattr(routes, "TUTOR_QUESTIONS_PER_MINUTE", 10)
    monkeypatch.setattr(routes, "TUTOR_QUESTIONS_PER_DAY", 1)
    assert world.alice.post(url, json=body).status_code == 200
    assert world.alice.post(url, json=body).status_code == 429


def test_tutor_question_length_is_checked_in_the_route(world, provider):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    response = world.alice.post(
        f"/api/workspaces/{workspace_id}/tutor",
        json={"section_id": world.sections[2]["id"], "question": "x" * 2001},
    )
    assert response.status_code == 400
    assert provider.calls == []


def test_sliding_window_limiter(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(limits, "_clock", lambda: now[0])
    window = limits.SlidingWindow(seconds=60)
    assert window.allow("k", limit=2)
    assert window.allow("k", limit=2)
    assert not window.allow("k", limit=2)
    now[0] += 61
    assert window.allow("k", limit=2)
    assert window.allow("k", amount=10, limit=12)
    assert not window.allow("k", amount=10, limit=12)


# ---------- Tokens stay out of the logs ----------


def test_nginx_redacts_reset_tokens_and_uvicorn_logs_no_paths():
    config = (REPO_ROOT / "web" / "nginx.conf").read_text(encoding="utf-8")

    def block(start: str) -> str:
        """From `start` to the closing brace on a line of its own."""
        rest = config[config.index(start) :]
        return rest[: rest.index("\n}") if start.startswith("map") else rest.index("\n    }")]

    uri_map = block("map $request_uri $logged_uri")
    for prefix in ("/api/invites/", "/invite/", "/api/password-resets/", "/reset-password/"):
        assert f'"~^{prefix}"' in uri_map and f'"{prefix}[token]"' in uri_map
    referer_map = block("map $http_referer $logged_referer")
    assert "/reset-password/[token]" in referer_map and "/invite/[token]" in referer_map
    reset_api = block("location ^~ /api/password-resets/")
    assert "error_log /var/log/nginx/error.log crit;" in reset_api and "limit_req" in reset_api
    assert "access_log /var/log/nginx/access.log classcoder;" in config
    entrypoint = (API_DIR / "entrypoint.sh").read_text(encoding="utf-8")
    assert "--no-access-log" in entrypoint[entrypoint.index("exec uvicorn") :]
