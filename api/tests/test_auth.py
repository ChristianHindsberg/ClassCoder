"""Accounts and logins: invites, passwords, reset links, login limits and sessions."""

import logging
from datetime import UTC, datetime, timedelta

import pytest
from conftest import PASSWORD, accept_invite, as_writer, edit, login, make_user, open_workspace
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import auth, cli, limits
from app.auth import hash_token
from app.chain import verify_chain
from app.config import Settings, get_settings
from app.event_log import event_to_dict, list_events
from app.export import public_key_raw, verify_bundle
from app.models import Invite, LoginSession, PasswordReset, User, Workspace
from app.routes import auth as auth_routes
from app.summary import summarize

NEW_PASSWORD = "a brand new password"


def test_professor_revokes_an_unused_invite(world):
    url = f"/api/courses/{world.course_id}/invites"
    invite = world.professor.post(url, json={"emails": ["late@example.edu"]}).json()[0]
    assert invite["role"] == "student" and invite["revoked"] is False
    assert world.alice.delete(f"{url}/{invite['id']}").status_code == 403
    assert world.other_professor.delete(f"{url}/{invite['id']}").status_code == 404
    response = world.professor.delete(f"{url}/{invite['id']}")
    assert response.status_code == 200 and response.json()["revoked"] is True
    assert response.json()["token"] is None
    assert world.client().get(f"/api/invites/{invite['token']}").status_code == 404
    accept = world.client().post(
        f"/api/invites/{invite['token']}/accept", json={"name": "L", "password": PASSWORD}
    )
    assert accept.status_code == 404
    listed = {i["email"]: i for i in world.professor.get(url).json()}
    assert listed["late@example.edu"]["revoked"] is True and listed["late@example.edu"]["token"] is None
    used = listed["bob@example.edu"]
    assert world.professor.delete(f"{url}/{used['id']}").status_code == 409
    assert world.professor.delete(f"{url}/99999").status_code == 404


# ---------- Passwords ----------


def test_change_password_ends_other_logins(world):
    other_device = world.client()
    login(other_device, "zelda.quixote@example.edu")
    url = "/api/auth/change-password"
    wrong = world.alice.post(url, json={"current_password": "nope nope", "new_password": NEW_PASSWORD})
    assert wrong.status_code == 401
    short = world.alice.post(url, json={"current_password": PASSWORD, "new_password": "short"})
    assert short.status_code == 422
    assert (
        world.client()
        .post(url, json={"current_password": PASSWORD, "new_password": NEW_PASSWORD})
        .status_code
        == 401
    )

    response = world.alice.post(url, json={"current_password": PASSWORD, "new_password": NEW_PASSWORD})
    assert response.status_code == 200 and response.json()["email"] == "zelda.quixote@example.edu"
    assert world.alice.get("/api/auth/me").status_code == 200  # this login stays
    assert other_device.get("/api/auth/me").status_code == 401  # the others end
    assert (
        world.client()
        .post("/api/auth/login", json={"email": "zelda.quixote@example.edu", "password": PASSWORD})
        .status_code
        == 401
    )
    login(world.client(), "zelda.quixote@example.edu", NEW_PASSWORD)


def test_change_password_is_rate_limited_like_login(world):
    url = "/api/auth/change-password"
    for _ in range(10):
        body = {"current_password": "wrong guess", "new_password": NEW_PASSWORD}
        assert world.bob.post(url, json=body).status_code == 401
    right = world.bob.post(url, json={"current_password": PASSWORD, "new_password": NEW_PASSWORD})
    assert right.status_code == 429


def test_professor_reset_link_sets_a_new_password_once(world, db):
    alice_id = world.alice.get("/api/auth/me").json()["id"]
    url = f"/api/courses/{world.course_id}/students/{alice_id}/password-reset"
    assert world.bob.post(url).status_code == 403
    assert world.other_professor.post(url).status_code == 404
    professor_id = world.professor.get("/api/auth/me").json()["id"]
    not_student = f"/api/courses/{world.course_id}/students/{professor_id}/password-reset"
    assert world.professor.post(not_student).status_code == 404

    link = world.professor.post(url)
    assert link.status_code == 200
    data = link.json()
    assert data["email"] == "zelda.quixote@example.edu"
    assert data["path"] == f"/reset-password/{data['token']}"
    assert datetime.fromisoformat(data["expires_at"]) > datetime.now(UTC) + timedelta(hours=71)
    db.expire_all()
    stored_reset = db.query(PasswordReset).one()
    assert (
        stored_reset.token_hash == hash_token(data["token"]) and data["token"] not in stored_reset.token_hash
    )

    browser = world.client()
    info = browser.get(f"/api/password-resets/{data['token']}")
    assert info.status_code == 200 and info.json()["email"] == "zelda.quixote@example.edu"
    assert (
        browser.post(f"/api/password-resets/{data['token']}", json={"password": "short"}).status_code == 422
    )
    used = browser.post(f"/api/password-resets/{data['token']}", json={"password": NEW_PASSWORD})
    assert used.status_code == 200 and used.json()["email"] == "zelda.quixote@example.edu"
    assert browser.get("/api/auth/me").status_code == 200
    assert world.alice.get("/api/auth/me").status_code == 401  # every older login ended
    login(world.client(), "zelda.quixote@example.edu", NEW_PASSWORD)

    # Once only.
    assert world.client().get(f"/api/password-resets/{data['token']}").status_code == 404
    again = world.client().post(
        f"/api/password-resets/{data['token']}", json={"password": "another password"}
    )
    assert again.status_code == 404
    assert world.client().get("/api/password-resets/made-up-token").status_code == 404


def test_expired_reset_link_does_not_work(world, db):
    bob_id = world.bob.get("/api/auth/me").json()["id"]
    data = world.professor.post(f"/api/courses/{world.course_id}/students/{bob_id}/password-reset").json()
    db.expire_all()
    reset = db.query(PasswordReset).one()
    reset.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()
    assert (
        world.client()
        .post(f"/api/password-resets/{data['token']}", json={"password": NEW_PASSWORD})
        .status_code
        == 404
    )


def test_bad_reset_links_are_rate_limited(world):
    client = world.client()
    for number in range(100):
        assert client.get(f"/api/password-resets/guess-{number}").status_code == 404
    assert client.get("/api/password-resets/guess-again").status_code == 429


def test_admin_cli_resets_a_password(world, db, capsys):
    assert cli.main(["reset-password", "nobody@example.edu"]) == 1
    assert cli.main(["reset-password", "Bob@example.edu"]) == 0
    output = capsys.readouterr().out
    password = output.split("(every login was ended): ")[1].split()[0]
    assert world.bob.get("/api/auth/me").status_code == 401
    login(world.client(), "bob@example.edu", password)

    reset_args = ["reset-password", "bob@example.edu", "--link", "--base-url", "https://lab.example/"]
    assert cli.main(reset_args) == 0
    link = [line for line in capsys.readouterr().out.splitlines() if line.startswith("https://")][0]
    assert link.startswith("https://lab.example/reset-password/")
    token = link.rsplit("/", 1)[1]
    assert (
        world.client().post(f"/api/password-resets/{token}", json={"password": NEW_PASSWORD}).status_code
        == 200
    )
    login(world.client(), "bob@example.edu", NEW_PASSWORD)


def test_me_says_how_long_data_is_kept(app, db, monkeypatch):
    from app.config import get_settings

    make_user(db, "s@example.edu", "S", "student")
    client = TestClient(app)
    assert login(client, "s@example.edu")["retention_notice"] == "the end of the term plus one year"
    monkeypatch.setenv("RETENTION_NOTICE", "31 December 2027")
    get_settings.cache_clear()
    assert client.get("/api/auth/me").json()["retention_notice"] == "31 December 2027"
    get_settings.cache_clear()


def test_new_professor_invite_account_is_a_professor(world, db):
    invite = world.professor.post(
        f"/api/courses/{world.course_id}/invites", json={"emails": ["ta@example.edu"], "role": "professor"}
    ).json()[0]
    accept_invite_client = world.client()
    accept_invite_client.post(
        f"/api/invites/{invite['token']}/accept", json={"name": "T A", "password": PASSWORD}
    )
    db.expire_all()
    assert db.query(User).filter_by(email="ta@example.edu").one().role == "professor"
    # A professor invite still does not let a student invite professors.
    student = accept_invite(world.app, world.professor, world.course_id, "new@example.edu", "New")
    assert (
        student.post(
            f"/api/courses/{world.course_id}/invites", json={"emails": ["y@example.edu"], "role": "professor"}
        ).status_code
        == 403
    )


def test_invite_accept_then_login(app, db):
    make_user(db, "prof@example.edu", "Prof", "professor")
    professor = TestClient(app)
    login(professor, "prof@example.edu")
    course = professor.post("/api/courses", json={"name": "Intro Python", "term": "Fall 2026"}).json()
    invites = professor.post(
        f"/api/courses/{course['id']}/invites", json={"emails": [" New.Student@Example.edu "]}
    ).json()
    assert invites[0]["email"] == "new.student@example.edu"
    token = invites[0]["token"]

    anonymous = TestClient(app)
    info = anonymous.get(f"/api/invites/{token}").json()
    assert info == {
        "email": "new.student@example.edu",
        "course": {"name": "Intro Python", "term": "Fall 2026"},
        "role": "student",
        "has_account": False,
    }
    assert (
        anonymous.post(f"/api/invites/{token}/accept", json={"name": "N", "password": "short"}).status_code
        == 422
    )
    accepted = anonymous.post(
        f"/api/invites/{token}/accept", json={"name": "New Student", "password": PASSWORD}
    )
    assert accepted.status_code == 200
    assert accepted.json()["role"] == "student"
    assert accepted.json()["notice_accepted"] is False
    assert anonymous.get("/api/auth/me").json()["email"] == "new.student@example.edu"
    assert [c["role"] for c in anonymous.get("/api/courses").json()] == ["student"]

    # The link works once.
    assert TestClient(app).get(f"/api/invites/{token}").status_code == 404
    assert (
        TestClient(app)
        .post(f"/api/invites/{token}/accept", json={"name": "X", "password": PASSWORD})
        .status_code
        == 404
    )

    fresh = TestClient(app)
    login(fresh, "NEW.student@example.edu")
    assert fresh.post("/api/auth/accept-notice").json()["notice_accepted"] is True
    assert fresh.post("/api/auth/logout").status_code == 200
    assert fresh.get("/api/auth/me").status_code == 401


def test_wrong_password_and_unknown_user(app, db):
    make_user(db, "prof@example.edu", "Prof", "professor")
    client = TestClient(app)
    assert (
        client.post(
            "/api/auth/login", json={"email": "prof@example.edu", "password": "wrong password"}
        ).status_code
        == 401
    )
    assert (
        client.post("/api/auth/login", json={"email": "nobody@example.edu", "password": PASSWORD}).status_code
        == 401
    )
    assert client.get("/api/auth/me").status_code == 401


def test_existing_account_joins_a_second_course_with_its_password(world):
    second = world.professor.post("/api/courses", json={"name": "Intro Python II", "term": "Winter"}).json()
    token = world.professor.post(
        f"/api/courses/{second['id']}/invites", json={"emails": ["bob@example.edu"]}
    ).json()[0]["token"]
    client = TestClient(world.app)
    assert client.get(f"/api/invites/{token}").json()["has_account"] is True
    assert (
        client.post(
            f"/api/invites/{token}/accept", json={"name": "Bob", "password": "not bobs password"}
        ).status_code
        == 401
    )
    assert (
        client.post(f"/api/invites/{token}/accept", json={"name": "Bob", "password": PASSWORD}).status_code
        == 200
    )
    assert len(client.get("/api/courses").json()) == 2


def test_admin_cli_creates_professors(engine, capsys):
    assert (
        cli.main(
            ["create-user", "--email", "New.Prof@example.edu", "--name", "New Prof", "--role", "professor"]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "Temporary password:" in output
    assert cli.main(["create-user", "--email", "new.prof@example.edu", "--name", "Again"]) == 1


# Login


def test_login_with_unknown_email_still_runs_a_password_check(app, db, monkeypatch):
    checked = []
    real_hasher = auth._hasher

    class Spy:
        def verify(self, password_hash, password):
            checked.append(password_hash)
            return real_hasher.verify(password_hash, password)

    monkeypatch.setattr(auth, "_hasher", Spy())
    response = TestClient(app).post(
        "/api/auth/login", json={"email": "ghost@example.edu", "password": "whatever"}
    )
    assert response.status_code == 401
    assert checked == [auth.DUMMY_PASSWORD_HASH]


def test_login_is_limited_per_email(app, db):
    make_user(db, "limited@example.edu", "Limited", "student")
    client = TestClient(app)
    for _ in range(10):
        body = {"email": "limited@example.edu", "password": "wrong password"}
        assert client.post("/api/auth/login", json=body).status_code == 401
    right = client.post("/api/auth/login", json={"email": "limited@example.edu", "password": PASSWORD})
    assert right.status_code == 429


def test_a_few_failures_for_other_emails_do_not_lock_out_an_address(app, db):
    """Ten failures from one address do not block other accounts there; the per-address limit is
    300 (see the classroom login tests in this file)."""
    make_user(db, "other@example.edu", "Other", "student")
    client = TestClient(app)
    for number in range(10):
        body = {"email": f"guess{number}@example.edu", "password": "x"}
        assert client.post("/api/auth/login", json=body).status_code == 401
    assert (
        client.post("/api/auth/login", json={"email": "other@example.edu", "password": PASSWORD}).status_code
        == 200
    )


def test_login_failures_older_than_15_minutes_do_not_count(app, db, monkeypatch):
    from app import limits

    make_user(db, "patient@example.edu", "Patient", "student")
    client = TestClient(app)
    now = [1_000_000.0]
    monkeypatch.setattr(limits, "_clock", lambda: now[0])
    for _ in range(10):
        client.post("/api/auth/login", json={"email": "patient@example.edu", "password": "nope"})
    now[0] += 15 * 60 + 1
    assert (
        client.post(
            "/api/auth/login", json={"email": "patient@example.edu", "password": PASSWORD}
        ).status_code
        == 200
    )


# Invites


def test_invites_expire_after_30_days(world, db):
    token = world.professor.post(
        f"/api/courses/{world.course_id}/invites", json={"emails": ["late@example.edu"]}
    ).json()[0]["token"]
    invite = db.scalar(select(Invite).where(Invite.token == token))
    invite.created_at = datetime.now(UTC) - timedelta(days=31)
    db.commit()
    client = world.client()
    assert client.get(f"/api/invites/{token}").status_code == 404
    accept = client.post(f"/api/invites/{token}/accept", json={"name": "Late", "password": PASSWORD})
    assert accept.status_code == 404


def test_racing_invite_accepts_get_409(world, db, monkeypatch):
    """Simulates the loser of two simultaneous accepts: it read 'no account yet', but by the time it
    inserts, the other request has created the account."""
    from app.routes import auth as auth_routes

    token = world.professor.post(
        f"/api/courses/{world.course_id}/invites", json={"emails": ["racer@example.edu"]}
    ).json()[0]["token"]
    make_user(db, "racer@example.edu", "Racer", "student")
    monkeypatch.setattr(auth_routes, "find_user_by_email", lambda db, email: None)
    response = world.client().post(
        f"/api/invites/{token}/accept", json={"name": "Racer", "password": PASSWORD}
    )
    assert response.status_code == 409


# Login limits that a classroom behind one address does not trip.


def test_sixty_students_behind_one_address_can_all_log_in(app, db):
    students = [make_user(db, f"student{n:02d}@example.edu", f"Student {n}", "student") for n in range(60)]
    shared = ("203.0.113.7", 50000)
    for number, student in enumerate(students):
        client = TestClient(app, client=shared)
        for _ in range(1 + number % 3):
            body = {"email": student.email, "password": "typo typo"}
            assert client.post("/api/auth/login", json=body).status_code == 401
        assert (
            client.post("/api/auth/login", json={"email": student.email, "password": PASSWORD}).status_code
            == 200
        )


def test_ten_failures_lock_only_that_address_and_email_pair(app, db):
    make_user(db, "pair@example.edu", "Pair", "student")
    here = TestClient(app, client=("198.51.100.1", 1))
    for _ in range(10):
        assert (
            here.post("/api/auth/login", json={"email": "pair@example.edu", "password": "bad"}).status_code
            == 401
        )
    assert (
        here.post("/api/auth/login", json={"email": "pair@example.edu", "password": PASSWORD}).status_code
        == 429
    )
    elsewhere = TestClient(app, client=("198.51.100.2", 1))
    assert (
        elsewhere.post(
            "/api/auth/login", json={"email": "pair@example.edu", "password": PASSWORD}
        ).status_code
        == 200
    )


def test_email_and_address_limits(app, db, monkeypatch):
    from app.routes import auth as auth_routes

    assert (auth_routes.EMAIL_FAILURES_PER_HOUR, auth_routes.ADDRESS_FAILURES_PER_15_MINUTES) == (100, 300)
    assert auth_routes.PAIR_FAILURES_PER_15_MINUTES == 10
    monkeypatch.setattr(auth_routes, "EMAIL_FAILURES_PER_HOUR", 3)
    monkeypatch.setattr(auth_routes, "ADDRESS_FAILURES_PER_15_MINUTES", 4)
    make_user(db, "target@example.edu", "Target", "student")
    for n in range(3):
        TestClient(app, client=(f"192.0.2.{n}", 1)).post(
            "/api/auth/login", json={"email": "target@example.edu", "password": "x"}
        )
    fresh = TestClient(app, client=("192.0.2.200", 1))
    assert (
        fresh.post("/api/auth/login", json={"email": "target@example.edu", "password": PASSWORD}).status_code
        == 429
    )

    limits.reset_all()
    make_user(db, "other@example.edu", "Other", "student")
    busy = TestClient(app, client=("192.0.2.99", 1))
    for n in range(4):
        busy.post("/api/auth/login", json={"email": f"nobody{n}@example.edu", "password": "x"})
    assert (
        busy.post("/api/auth/login", json={"email": "other@example.edu", "password": PASSWORD}).status_code
        == 429
    )


# Secure session cookie.


def test_cookies_are_secure_by_default(monkeypatch):
    monkeypatch.delenv("COOKIE_SECURE", raising=False)
    assert Settings(_env_file=None).cookie_secure is True


@pytest.fixture
def secure_cookies(monkeypatch, app):
    monkeypatch.setenv("COOKIE_SECURE", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_secure_mode_uses_a_host_prefixed_cookie(secure_cookies, app, db):
    make_user(db, "secure@example.edu", "Secure", "student")
    client = TestClient(app, base_url="https://testserver")
    response = client.post("/api/auth/login", json={"email": "secure@example.edu", "password": PASSWORD})
    assert response.status_code == 200
    header = response.headers["set-cookie"]
    assert header.startswith("__Host-cc_session=")
    assert "Secure" in header and "Path=/" in header and "Domain" not in header
    assert client.get("/api/auth/me").status_code == 200
    # The plain name is not accepted in secure mode.
    token = client.cookies.get("__Host-cc_session")
    other = TestClient(app, base_url="https://testserver")
    other.cookies.set("cc_session", token)
    assert other.get("/api/auth/me").status_code == 401


def test_insecure_mode_keeps_the_plain_cookie_and_warns(app, db, caplog):
    make_user(db, "plain@example.edu", "Plain", "student")
    with caplog.at_level(logging.WARNING), TestClient(app) as client:
        response = client.post("/api/auth/login", json={"email": "plain@example.edu", "password": PASSWORD})
        assert response.headers["set-cookie"].startswith("cc_session=")
        assert client.get("/api/auth/me").status_code == 200
    assert any("COOKIE_SECURE" in record.getMessage() for record in caplog.records)


# Idle timeout and purge.


def _session_row(db, client) -> LoginSession:
    db.expire_all()
    return db.get(LoginSession, hash_token(client.cookies.get("cc_session")))


def test_sessions_end_after_12_idle_hours(world, db):
    row = _session_row(db, world.alice)
    row.last_seen_at = datetime.now(UTC) - timedelta(hours=12, minutes=1)
    db.commit()
    assert world.alice.get("/api/auth/me").status_code == 401


def test_last_seen_is_refreshed_at_most_once_a_minute(world, db):
    row = _session_row(db, world.alice)
    recent = datetime.now(UTC) - timedelta(seconds=20)
    row.last_seen_at = recent
    db.commit()
    assert world.alice.get("/api/auth/me").status_code == 200
    assert _session_row(db, world.alice).last_seen_at.replace(tzinfo=UTC) == recent

    older = datetime.now(UTC) - timedelta(minutes=5)
    row = _session_row(db, world.alice)
    row.last_seen_at = older
    db.commit()
    assert world.alice.get("/api/auth/me").status_code == 200
    refreshed = _session_row(db, world.alice).last_seen_at.replace(tzinfo=UTC)
    assert refreshed > datetime.now(UTC) - timedelta(seconds=30)


def test_the_14_day_maximum_still_applies(world, db):
    row = _session_row(db, world.alice)
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db.commit()
    assert world.alice.get("/api/auth/me").status_code == 401


def test_login_purges_expired_sessions(app, db):
    user = make_user(db, "purge@example.edu", "Purge", "student")
    now = datetime.now(UTC)
    db.add_all(
        [
            LoginSession(
                token_hash="a" * 64, user_id=user.id, expires_at=now - timedelta(days=1), last_seen_at=now
            ),
            LoginSession(
                token_hash="b" * 64,
                user_id=user.id,
                expires_at=now + timedelta(days=1),
                last_seen_at=now - timedelta(hours=13),
            ),
            LoginSession(
                token_hash="c" * 64, user_id=user.id, expires_at=now + timedelta(days=1), last_seen_at=now
            ),
        ]
    )
    db.commit()
    login(TestClient(app), "purge@example.edu")
    db.expire_all()
    hashes = {s.token_hash for s in db.scalars(select(LoginSession))}
    assert "a" * 64 not in hashes and "b" * 64 not in hashes and "c" * 64 in hashes
    assert len(hashes) == 2


RESET_SHAPE = {"stage", "by_role", "by_user_id", "course_id"}


def stored(db, workspace_id: int) -> list[dict]:
    db.expire_all()
    return [event_to_dict(e) for e in list_events(db, workspace_id)]


def reset_events(db, workspace_id: int) -> list[dict]:
    return [e for e in stored(db, workspace_id) if e["type"] == "password_reset"]


def user_id(client: TestClient) -> int:
    return client.get("/api/auth/me").json()["id"]


def send(client: TestClient, workspace_id: int, events: list[dict]):
    return client.post(
        f"/api/workspaces/{workspace_id}/events", json=as_writer(workspace_id, {"events": events})
    )


def reset_url(world, student_id: int) -> str:
    return f"/api/courses/{world.course_id}/students/{student_id}/password-reset"


def second_course_with(world, email: str, role: str = "student", client: TestClient | None = None) -> int:
    """A course of other_professor that the existing account `email` joins with `role`."""
    course = world.other_professor.post("/api/courses", json={"name": "B", "term": "T"}).json()["id"]
    token = world.other_professor.post(
        f"/api/courses/{course}/invites", json={"emails": [email], "role": role}
    ).json()[0]["token"]
    joining = client or TestClient(world.app)
    response = joining.post(f"/api/invites/{token}/accept", json={"name": "x", "password": PASSWORD})
    assert response.status_code == 200, response.text
    return course


# ---------- Accepting an invite is limited like a login ----------


def test_invite_accept_cannot_brute_force_an_existing_password(world):
    course = world.other_professor.post("/api/courses", json={"name": "X", "term": "T"}).json()["id"]
    token = world.other_professor.post(
        f"/api/courses/{course}/invites", json={"emails": ["admin@example.edu"]}
    ).json()[0]["token"]
    attacker = TestClient(world.app)
    codes = []
    for number in range(30):
        body = {"name": "x", "password": f"guess{number:04d}xx"}
        codes.append(attacker.post(f"/api/invites/{token}/accept", json=body).status_code)
    assert codes[:10] == [401] * 10
    assert set(codes[10:]) == {429}
    # Even the right password is refused now, and the invite is still unused.
    right = attacker.post(f"/api/invites/{token}/accept", json={"name": "x", "password": PASSWORD})
    assert right.status_code == 429
    assert attacker.get("/api/auth/me").status_code == 401
    # The guesses count against the same windows as a login from this address.
    login_now = TestClient(world.app).post(
        "/api/auth/login", json={"email": "admin@example.edu", "password": PASSWORD}
    )
    assert login_now.status_code == 429


def test_wrong_logins_also_block_invite_guessing(world):
    course = world.other_professor.post("/api/courses", json={"name": "X", "term": "T"}).json()["id"]
    token = world.other_professor.post(
        f"/api/courses/{course}/invites", json={"emails": ["admin@example.edu"]}
    ).json()[0]["token"]
    client = TestClient(world.app)
    for number in range(10):
        body = {"email": "admin@example.edu", "password": f"wrong-{number}"}
        assert client.post("/api/auth/login", json=body).status_code == 401
    accept = client.post(f"/api/invites/{token}/accept", json={"name": "x", "password": PASSWORD})
    assert accept.status_code == 429


def test_new_accounts_are_not_limited(world):
    """Only the existing-account branch checks a password; a new account sets one."""
    token = world.professor.post(
        f"/api/courses/{world.course_id}/invites", json={"emails": ["new@example.edu"]}
    ).json()[0]["token"]
    client = TestClient(world.app)
    response = client.post(f"/api/invites/{token}/accept", json={"name": "New", "password": PASSWORD})
    assert response.status_code == 200


# ---------- Every reset is in the record ----------


def test_professor_reset_is_visible_in_every_workspace_of_the_student(world, db):
    first = open_workspace(world.alice, world.lab_id)["id"]
    other_lab = world.professor.post(f"/api/courses/{world.course_id}/labs", json={"title": "Lab 2"}).json()
    second = open_workspace(world.alice, other_lab["id"])["id"]
    # A workspace in another professor's course gets the event too.
    other_course = second_course_with(world, "zelda.quixote@example.edu", client=world.alice)
    other_course_lab = world.other_professor.post(
        f"/api/courses/{other_course}/labs", json={"title": "Elsewhere"}
    ).json()
    third = open_workspace(world.alice, other_course_lab["id"])["id"]
    bob_workspace = open_workspace(world.bob, world.lab_id)["id"]

    alice_id, professor_id = user_id(world.alice), user_id(world.professor)
    link = world.professor.post(reset_url(world, alice_id)).json()
    created = {"stage": "link_created", "by_role": "professor", "by_user_id": professor_id}
    for workspace_id in (first, second, third):
        events = reset_events(db, workspace_id)
        assert [e["payload"] for e in events] == [{**created, "course_id": world.course_id}]
        assert events[0]["section_id"] is None and events[0]["client_ts"] is None
    assert reset_events(db, bob_workspace) == []

    # The professor uses the link and writes as the student: the record shows it.
    as_alice = TestClient(world.app)
    assert (
        as_alice.post(f"/api/password-resets/{link['token']}", json={"password": NEW_PASSWORD}).status_code
        == 200
    )
    data = as_alice.get(f"/api/labs/{world.lab_id}/workspace").json()
    body = {"writer_session": data["writer_session"], "events": [edit(1, "main.py", 0, 0, "print('x')\n")]}
    assert as_alice.post(f"/api/workspaces/{data['id']}/events", json=body).status_code == 200

    record = world.professor.get(f"/api/workspaces/{first}/record").json()
    assert record["chain"]["ok"] is True
    stages = [e["payload"]["stage"] for e in record["events"] if e["type"] == "password_reset"]
    assert stages == ["link_created", "link_used"]
    used = [e for e in record["events"] if e["type"] == "password_reset"][1]["payload"]
    assert used == {
        "stage": "link_used",
        "by_role": "professor",
        "by_user_id": professor_id,
        "course_id": world.course_id,
    }
    assert set(used) == RESET_SHAPE
    for workspace_id in (first, second, third):
        assert [e["payload"]["stage"] for e in reset_events(db, workspace_id)] == [
            "link_created",
            "link_used",
        ]
        assert verify_chain(stored(db, workspace_id))[0] is True
    # The student sees the same in their own record.
    own = as_alice.get(f"/api/workspaces/{first}/record").json()
    assert [e["type"] for e in own["events"]].count("password_reset") == 2


def test_cli_resets_are_recorded_as_admin(world, db, capsys):
    workspace_id = open_workspace(world.bob, world.lab_id)["id"]
    assert cli.main(["reset-password", "bob@example.edu"]) == 0
    assert cli.main(["reset-password", "bob@example.edu", "--link"]) == 0
    token = [line for line in capsys.readouterr().out.splitlines() if "/reset-password/" in line][0].rsplit(
        "/", 1
    )[1]
    assert (
        TestClient(world.app)
        .post(f"/api/password-resets/{token}", json={"password": NEW_PASSWORD})
        .status_code
        == 200
    )
    admin = {"by_role": "admin", "by_user_id": None, "course_id": None}
    assert [e["payload"] for e in reset_events(db, workspace_id)] == [
        {"stage": "admin_reset", **admin},
        {"stage": "link_created", **admin},
        {"stage": "link_used", **admin},
    ]


def test_a_lab_opened_after_a_reset_still_shows_it(world, db):
    """The attack: reset a student with no workspace yet, log in as them, open a lab. The new
    workspace's first event carries the whole reset history."""
    alice_before = open_workspace(world.alice, world.lab_id)["id"]
    bob_id, professor_id = user_id(world.bob), user_id(world.professor)
    link = world.professor.post(reset_url(world, bob_id)).json()
    db.expire_all()
    assert db.scalars(select(Workspace).where(Workspace.user_id == bob_id)).all() == []

    as_bob = TestClient(world.app)
    used = as_bob.post(f"/api/password-resets/{link['token']}", json={"password": NEW_PASSWORD})
    assert used.status_code == 200
    workspace_id = open_workspace(as_bob, world.lab_id)["id"]
    first = stored(db, workspace_id)[0]
    assert first["type"] == "workspace_created"
    history = first["payload"]["password_resets"]
    by_professor = {"by_role": "professor", "by_user_id": professor_id, "course_id": world.course_id}
    assert [{k: v for k, v in h.items() if k != "at"} for h in history] == [
        {"stage": "link_created", **by_professor},
        {"stage": "link_used", **by_professor},
    ]
    assert all(h["at"].endswith("Z") and h["at"] <= first["server_ts"] for h in history)
    assert reset_events(db, workspace_id) == []  # the history is in the first event, not repeated

    # The professor sees it in the record and the export, and the bundle still verifies.
    record = world.professor.get(f"/api/workspaces/{workspace_id}/record").json()
    assert record["events"][0]["payload"]["password_resets"] == history and record["chain"]["ok"] is True
    bundle = world.professor.get(f"/api/workspaces/{workspace_id}/export").json()
    assert bundle["events"][0]["payload"]["password_resets"] == history
    assert verify_bundle(bundle, public_key_raw())["valid"] is True
    # A workspace made while its owner had no reset has no history key at all.
    assert "password_resets" not in stored(db, alice_before)[0]["payload"]


def test_cli_reset_of_a_user_without_workspaces_is_kept_for_later(world, db, capsys):
    assert cli.main(["reset-password", "bob@example.edu"]) == 0
    password = capsys.readouterr().out.split("(every login was ended): ")[1].split()[0]
    bob = TestClient(world.app)
    login(bob, "bob@example.edu", password)
    workspace_id = open_workspace(bob, world.lab_id)["id"]
    history = stored(db, workspace_id)[0]["payload"]["password_resets"]
    assert [(h["stage"], h["by_role"], h["by_user_id"], h["course_id"]) for h in history] == [
        ("admin_reset", "admin", None, None)
    ]


def test_summary_ignores_reset_events_and_export_carries_them(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    assert send(world.alice, workspace_id, [edit(1, "main.py", 0, 0, "a")]).status_code == 200
    world.professor.post(reset_url(world, user_id(world.alice)))
    events = stored(db, workspace_id)
    assert events[-1]["type"] == "password_reset"
    without = [e for e in events if e["type"] != "password_reset"]
    assert summarize(events) == summarize(without)
    # Far apart in time, a reset event between two edits does not join them into active time.
    base = {"section_id": None, "payload": {}}
    spaced = [
        {**base, "seq": 1, "type": "edit", "server_ts": "2026-01-01T10:00:00.000Z"},
        {**base, "seq": 2, "type": "password_reset", "server_ts": "2026-01-01T10:00:50.000Z"},
        {**base, "seq": 3, "type": "edit", "server_ts": "2026-01-01T10:01:40.000Z"},
    ]
    assert summarize(spaced)["total"]["active_seconds"] == 0

    bundle = world.alice.get(f"/api/workspaces/{workspace_id}/export").json()
    assert [e["type"] for e in bundle["events"]][-1] == "password_reset"
    assert verify_bundle(bundle, public_key_raw())["valid"] is True


# ---------- Professors reset only plain students ----------


def test_professor_cannot_reset_a_ta_who_teaches_another_course(world):
    course_b = second_course_with(world, "bob@example.edu", role="professor", client=world.bob)
    response = world.professor.post(reset_url(world, user_id(world.bob)))
    assert response.status_code == 403
    detail = response.json()["detail"]
    assert detail["reason"] == "reset_not_allowed" and "app.cli reset-password" in detail["message"]
    # Bob keeps his account: nothing was made.
    assert world.bob.get(f"/api/courses/{course_b}/students").status_code == 200


def test_professor_or_admin_account_enrolled_as_student_cannot_be_reset(world):
    for email, client in (("other@example.edu", world.other_professor), ("admin@example.edu", world.admin)):
        token = world.professor.post(
            f"/api/courses/{world.course_id}/invites", json={"emails": [email]}
        ).json()[0]["token"]
        assert (
            client.post(f"/api/invites/{token}/accept", json={"name": "x", "password": PASSWORD}).status_code
            == 200
        )
        response = world.professor.post(reset_url(world, user_id(client)))
        assert response.status_code == 403 and response.json()["detail"]["reason"] == "reset_not_allowed"


def test_a_link_stops_working_when_the_student_becomes_a_professor(world):
    link = world.professor.post(reset_url(world, user_id(world.bob))).json()
    second_course_with(world, "bob@example.edu", role="professor", client=world.bob)
    browser = TestClient(world.app)
    assert browser.get(f"/api/password-resets/{link['token']}").status_code == 404
    used = browser.post(f"/api/password-resets/{link['token']}", json={"password": NEW_PASSWORD})
    assert used.status_code == 404
    login(TestClient(world.app), "bob@example.edu", PASSWORD)  # the password did not change


# ---------- Links do not outlive account changes ----------


def link_works(world, token: str) -> bool:
    return TestClient(world.app).get(f"/api/password-resets/{token}").status_code == 200


def test_a_new_link_closes_the_older_one(world):
    bob_id = user_id(world.bob)
    old = world.professor.post(reset_url(world, bob_id)).json()["token"]
    new = world.professor.post(reset_url(world, bob_id)).json()["token"]
    assert not link_works(world, old) and link_works(world, new)


def test_changing_the_password_closes_open_links(world):
    token = world.professor.post(reset_url(world, user_id(world.bob))).json()["token"]
    body = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    assert world.bob.post("/api/auth/change-password", json=body).status_code == 200
    assert not link_works(world, token)


def test_removing_the_student_closes_open_links(world):
    bob_id = user_id(world.bob)
    token = world.professor.post(reset_url(world, bob_id)).json()["token"]
    assert world.professor.delete(f"/api/courses/{world.course_id}/students/{bob_id}").status_code == 200
    assert not link_works(world, token)
    # Brought back with a new invite, the old link stays closed.
    invite = world.professor.post(
        f"/api/courses/{world.course_id}/invites", json={"emails": ["bob@example.edu"]}
    ).json()[0]["token"]
    assert (
        world.bob.post(
            f"/api/invites/{invite}/accept", json={"name": "Bob", "password": PASSWORD}
        ).status_code
        == 200
    )
    assert not link_works(world, token)


def test_cli_reset_closes_open_links(world, capsys):
    token = world.professor.post(reset_url(world, user_id(world.bob))).json()["token"]
    assert cli.main(["reset-password", "bob@example.edu"]) == 0
    assert not link_works(world, token)


def test_using_a_link_closes_the_others(world, db):
    bob_id = user_id(world.bob)
    first = world.professor.post(reset_url(world, bob_id)).json()["token"]
    db.expire_all()
    # A second open link, as left over from before links closed each other.
    db.query(PasswordReset).update({PasswordReset.used_at: None})
    db.commit()
    from app.auth import hash_token

    second_hash = hash_token("leftover-token-0123456789")
    original = db.query(PasswordReset).one()
    db.add(
        PasswordReset(
            user_id=bob_id,
            created_by=original.created_by,
            course_id=original.course_id,
            token_hash=second_hash,
            created_at=original.created_at,
            expires_at=original.expires_at,
        )
    )
    db.commit()
    assert link_works(world, "leftover-token-0123456789")
    assert (
        TestClient(world.app)
        .post(f"/api/password-resets/{first}", json={"password": NEW_PASSWORD})
        .status_code
        == 200
    )
    assert not link_works(world, "leftover-token-0123456789")


# ---------- A revoked invite cannot be claimed ----------


def test_claim_requires_the_invite_not_revoked(world, db, monkeypatch):
    token = world.professor.post(
        f"/api/courses/{world.course_id}/invites", json={"emails": ["late@example.edu"]}
    ).json()[0]["token"]

    def open_without_checks(session, value):
        """As if the invite was revoked after it was opened, between the check and the claim."""
        invite = session.scalar(select(Invite).where(Invite.token == value))
        invite.revoked_at = datetime.now(UTC)
        session.flush()
        return invite

    monkeypatch.setattr(auth_routes, "_open_invite", open_without_checks)
    response = TestClient(world.app).post(
        f"/api/invites/{token}/accept", json={"name": "Late", "password": PASSWORD}
    )
    assert response.status_code == 409
    db.expire_all()
    assert db.scalar(select(Invite).where(Invite.token == token)).accepted_at is None


def test_revoke_loses_cleanly_to_an_accept_at_the_same_moment(world, monkeypatch):
    from sqlalchemy import update as sql_update

    from app.routes import courses as course_routes

    url = f"/api/courses/{world.course_id}/invites"
    invite = world.professor.post(url, json={"emails": ["race@example.edu"]}).json()[0]
    sessions = []
    original_require_course = course_routes.require_course

    def remember_session(db, *args, **kwargs):
        sessions.append(db)
        return original_require_course(db, *args, **kwargs)

    def accept_first(*args, **kwargs):
        """The invite is accepted after the route read it and before it writes."""
        sessions[-1].execute(
            sql_update(Invite).where(Invite.id == invite["id"]).values(accepted_at=datetime.now(UTC))
        )
        return sql_update(*args, **kwargs)

    monkeypatch.setattr(course_routes, "require_course", remember_session)
    monkeypatch.setattr(course_routes, "update", accept_first)
    response = world.professor.delete(f"{url}/{invite['id']}")
    assert response.status_code == 409
    monkeypatch.undo()
    listed = {i["email"]: i for i in world.professor.get(url).json()}
    assert listed["race@example.edu"]["accepted"] is True and listed["race@example.edu"]["revoked"] is False
    # Revoking an invite that is already revoked stays a harmless 200.
    other = world.professor.post(url, json={"emails": ["twice@example.edu"]}).json()[0]
    assert world.professor.delete(f"{url}/{other['id']}").status_code == 200
    again = world.professor.delete(f"{url}/{other['id']}")
    assert again.status_code == 200 and again.json()["revoked"] is True
