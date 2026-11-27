"""Writes fixtures/bundles/ for the Python and TypeScript bundle verification tests.

    cd api && uv run python -m tests.make_bundle_fixtures

The bundle is signed with a fixed TEST key derived from a public string. It is not a secret and
must never be used by a real server. tampered.json is valid.json with one event payload changed.
"""

import base64
import copy
import hashlib
import json
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app import db as app_db
from app.db import Base
from app.event_log import append_events
from app.export import build_bundle, public_key_raw, sign_bundle
from app.models import Course, Enrollment, Lab, Section, User, Workspace

BUNDLES_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "bundles"
TEST_KEY_SEED = hashlib.sha256(b"ClassCoder test signing key. Public, never use on a server.").digest()
EXPORTED_AT = "2026-11-20T15:00:00.000000Z"
START = datetime(2026, 11, 20, 14, 0, tzinfo=UTC)


def test_signing_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(TEST_KEY_SEED)


test_signing_key.__test__ = False  # not a pytest test


def session_events(section_ids: list[int]) -> list[tuple[int, dict]]:
    """(seconds after START, event) for a short session that touches the tricky JSON cases."""
    first, second = section_ids
    paste_text = 'def mean(xs):\n\treturn sum(xs) / len(xs)  # "quotes" \\ backslash 🎉\n'
    return [
        (0, {"type": "workspace_created", "section_id": first, "payload": {"files": {"main.py": ""}}}),
        (
            2,
            {
                "type": "edit",
                "section_id": first,
                "client_ts": 1_763_647_202_000,
                "payload": {
                    "file": "main.py",
                    "changes": [{"offset": 0, "length": 0, "text": "x = int(input())\n"}],
                },
            },
        ),
        (
            4,
            {
                "type": "edit",
                "section_id": first,
                "client_ts": 1_763_647_204_000,
                "payload": {
                    "file": "main.py",
                    "changes": [
                        {"offset": 17, "length": 0, "text": "print(x * 2)\n"},
                        {"offset": 0, "length": 1, "text": "n"},
                    ],
                },
            },
        ),
        (
            5,
            {
                "type": "edit",
                "section_id": first,
                "client_ts": 1_763_647_205_000,
                "payload": {"file": "main.py", "changes": [{"offset": 23, "length": 1, "text": "n"}]},
            },
        ),
        (
            9,
            {
                "type": "run",
                "section_id": first,
                "payload": {
                    "run_id": 1,
                    "entry": "main.py",
                    "files": {"main.py": "n = int(input())\nprint(n * 2)\n"},
                    "stdin": "21\n",
                    "stdout": "42\n",
                    "stderr": "",
                    "exit_code": 0,
                    "timed_out": False,
                    "duration_ms": 120,
                },
            },
        ),
        (12, {"type": "focus_lost", "section_id": first, "payload": {}}),
        (40, {"type": "focus_gained", "section_id": first, "payload": {}}),
        (41, {"type": "section_switch", "section_id": second, "payload": {"from": first, "to": second}}),
        (43, {"type": "file_create", "section_id": second, "payload": {"file": "stats.py", "content": ""}}),
        (
            45,
            {
                "type": "paste",
                "section_id": second,
                "client_ts": 1_763_647_245_000,
                "payload": {
                    "file": "stats.py",
                    "content": paste_text,
                    "length": len(paste_text.encode("utf-16-le")) // 2,
                    "external": True,
                },
            },
        ),
        (
            45,
            {
                "type": "edit",
                "section_id": second,
                "client_ts": 1_763_647_245_001,
                "payload": {"file": "stats.py", "changes": [{"offset": 0, "length": 0, "text": paste_text}]},
            },
        ),
        (
            50,
            {
                "type": "tutor_question",
                "section_id": second,
                "payload": {"message_id": 1, "question": "what does len() do? café   \u001f"},
            },
        ),
        (
            51,
            {
                "type": "tutor_answer",
                "section_id": second,
                "payload": {
                    "message_id": 1,
                    "status": "answered",
                    "answer": "len(xs) counts the items in xs [S1]",
                    "citations": [
                        {
                            "source": "S1",
                            "material_id": 1,
                            "filename": "lecture-3.pdf",
                            "page": 4,
                            "chunk_id": 9,
                        }
                    ],
                    "code_lines_removed": 0,
                },
            },
        ),
    ]


def build_fixture_bundle() -> dict:
    with tempfile.TemporaryDirectory() as folder:
        engine = app_db.configure(f"sqlite:///{(Path(folder) / 'bundle.db').as_posix()}")
        Base.metadata.create_all(engine)
        with app_db.new_session() as db:
            professor = User(email="prof@example.edu", name="Test Professor", role="professor")
            student = User(email="student@example.edu", name="Test Student", role="student")
            db.add_all([professor, student])
            db.flush()
            course = Course(name="Intro Python", term="Fall 2026", owner_id=professor.id)
            db.add(course)
            db.flush()
            db.add(Enrollment(user_id=student.id, course_id=course.id, role="student"))
            lab = Lab(course_id=course.id, title="Lab 1: Input")
            db.add(lab)
            db.flush()
            sections = [Section(lab_id=lab.id, position=n, title=f"Part {n}", ai_level=n) for n in (1, 2)]
            db.add_all(sections)
            db.flush()
            workspace = Workspace(user_id=student.id, lab_id=lab.id, files={})
            db.add(workspace)
            db.flush()
            for seconds, event in session_events([s.id for s in sections]):
                append_events(db, workspace.id, [event], now=START + timedelta(seconds=seconds))
            db.commit()
            bundle = build_bundle(db, workspace)
        engine.dispose()
    bundle["exported_at"] = EXPORTED_AT
    return sign_bundle(bundle, test_signing_key())


def tamper(bundle: dict) -> dict:
    tampered = copy.deepcopy(bundle)
    paste = next(e for e in tampered["events"] if e["type"] == "paste")
    paste["payload"]["content"] = "def mean(xs):\n\treturn 0\n"
    return tampered


def write(name: str, data) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n" if not isinstance(data, str) else data
    (BUNDLES_DIR / name).write_text(text, encoding="utf-8", newline="\n")


def main() -> None:
    BUNDLES_DIR.mkdir(parents=True, exist_ok=True)
    bundle = build_fixture_bundle()
    write("valid.json", bundle)
    write("tampered.json", tamper(bundle))
    write("public_key.txt", base64.b64encode(public_key_raw(test_signing_key())).decode() + "\n")
    print(f"Wrote {BUNDLES_DIR}")


if __name__ == "__main__":
    main()
