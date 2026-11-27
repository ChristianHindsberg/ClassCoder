"""Demo data. seed_demo makes one professor, one course, one lab with three sections and 20 fake
students with recorded sessions; it is used for the Stage 5 dashboard gate and for trying the app.
seed_demo_accounts adds the named accounts that demo mode (app/demo.py) offers as one-click logins:
a co-professor, an admin, four students with recorded work and two who have not started.
Every demo account has an @demo.classcoder email. Runs here are synthetic (marked "seeded") so
seeding needs no runner."""

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.config import get_settings
from app.demo import DEMO_DOMAIN, is_demo_email
from app.event_log import append_events, event_to_dict, list_events
from app.models import Course, Enrollment, Lab, Material, Section, Submission, TestCase, User, Workspace
from app.replay import replay
from app.tutor.embeddings import Embedder, HashingEmbedder
from app.tutor.materials import ingest
from app.tutor.provider import FakeProvider
from app.tutor.service import ask

DEMO_PASSWORD = "classcoder-demo"
PROFESSOR_EMAIL = f"professor@{DEMO_DOMAIN}"
COURSE_NAME = "Intro to Python (demo)"
DUE_IN_DAYS = 7

# The accounts demo mode offers on the login page, in this order. Demo login accepts exactly these
# emails and no others. "work" is what seed_demo_accounts records for a student: how many sections
# were typed, which section (position) got an external paste, how many tutor questions, whether
# the lab was submitted and whether the pytest test passed.
DEMO_ACCOUNTS = [
    {
        "key": "professor",
        "label": "Professor",
        "email": PROFESSOR_EMAIL,
        "name": "Professor Demo",
        "role": "professor",
    },
    {
        "key": "co-professor",
        "label": "Co-professor",
        "email": f"coprofessor@{DEMO_DOMAIN}",
        "name": "Co-professor Demo",
        "role": "professor",
    },
    {
        "key": "admin",
        "label": "Admin",
        "email": f"admin@{DEMO_DOMAIN}",
        "name": "Admin Demo",
        "role": "admin",
    },
    {
        "key": "ada",
        "email": f"ada.lovelace@{DEMO_DOMAIN}",
        "name": "Ada Lovelace",
        "role": "student",
        "work": {"sections": 3, "paste_in": None, "questions": 3, "submit": True, "pytest_passes": True},
    },
    {
        "key": "alan",
        "email": f"alan.turing@{DEMO_DOMAIN}",
        "name": "Alan Turing",
        "role": "student",
        "work": {"sections": 3, "paste_in": 2, "questions": 0, "submit": True, "pytest_passes": False},
    },
    {
        "key": "grace",
        "email": f"grace.hopper@{DEMO_DOMAIN}",
        "name": "Grace Hopper",
        "role": "student",
        "work": {"sections": 2, "paste_in": None, "questions": 0, "submit": False, "pytest_passes": False},
    },
    {
        "key": "katherine",
        "email": f"katherine.johnson@{DEMO_DOMAIN}",
        "name": "Katherine Johnson",
        "role": "student",
        "work": {"sections": 3, "paste_in": None, "questions": 2, "submit": True, "pytest_passes": True},
    },
    # Not started: no workspace yet and the first-login notice still to accept, so the whole student
    # flow can be tried from the start (twice, before a reset is needed).
    {
        "key": "margaret",
        "email": f"margaret.hamilton@{DEMO_DOMAIN}",
        "name": "Margaret Hamilton",
        "role": "student",
    },
    {
        "key": "edsger",
        "email": f"edsger.dijkstra@{DEMO_DOMAIN}",
        "name": "Edsger Dijkstra",
        "role": "student",
    },
]
DEMO_EMAILS = frozenset(account["email"] for account in DEMO_ACCOUNTS)

NOTES = """# Reading input
`input()` reads one line the user types and always returns text (a string).
To do arithmetic, convert it: `int(input())` for whole numbers, `float(input())` for decimals.

# Arithmetic
Python has `+`, `-`, `*`, `/` (always gives a float), `//` (whole-number division) and `%` (remainder).
`round(x, 2)` rounds to two decimal places.

# Printing
`print(a, b)` prints values separated by a space. An f-string like `f"{x} degrees"` puts values inside text.

# Loops
`for i in range(5):` repeats the indented block five times with i = 0, 1, 2, 3, 4.
`range(start, stop, step)` counts from start up to, but not including, stop.

# Functions
`def name(parameter):` starts a function. `return value` sends a value back to the caller.
"""

SOLUTIONS = [
    "a = int(input())\nb = int(input())\nprint(a + b)\n",
    "x = float(input())\ny = float(input())\nz = float(input())\nprint(round((x + y + z) / 3, 2))\n",
    "def c_to_f(c):\n    return c * 9 / 5 + 32\n\nfor c in range(0, 101, 10):\n    print(c, c_to_f(c))\n",
]
QUESTIONS = [
    "how do I read a number the user types?",
    "what does range(0, 101, 10) do?",
    "how do I write a function that returns a value?",
    "why does / give me a decimal?",
    "how do I print two values on one line?",
]


def _type_into(entries: list, file: str, offset: int, text: str, section_id: int, rng: random.Random) -> int:
    position = 0
    while position < len(text):
        piece = text[position : position + rng.randint(1, 6)]
        entries.append(
            {
                "type": "edit",
                "section_id": section_id,
                "payload": {"file": file, "changes": [{"offset": offset, "length": 0, "text": piece}]},
            }
        )
        offset += len(piece)
        position += len(piece)
    return offset


def _record_work(
    db: Session,
    rng: random.Random,
    provider,
    embedder: Embedder,
    student: User,
    course: Course,
    lab: Lab,
    sections: list[Section],
    tests: list[TestCase],
    clock: datetime,
    section_count: int = 3,
    paste_in: int | None = None,
    questions: list[str] | None = None,
    submit: bool = True,
    pytest_passes: bool = True,
) -> None:
    """Records a student's session in the lab: typing (or one external paste, in the section at
    position paste_in) for the first section_count sections, a few runs each, tutor questions in the
    level-2 section if the student got there (questions=None picks 0 to 3 at random), and optionally
    a submission with test results."""
    workspace = Workspace(user_id=student.id, lab_id=lab.id, files={"main.py": ""})
    db.add(workspace)
    db.flush()
    append_events(
        db,
        workspace.id,
        [
            {
                "type": "workspace_created",
                "section_id": sections[0].id,
                "payload": {
                    "files": {"main.py": ""},
                    "user_id": student.id,
                    "lab_id": lab.id,
                    "course_id": course.id,
                },
            }
        ],
        now=clock,
    )
    offset = 0
    text_so_far = ""
    for section, solution in list(zip(sections, SOLUTIONS, strict=True))[:section_count]:
        entries = [{"type": "section_switch", "section_id": section.id, "payload": {"to": section.id}}]
        if section.position == paste_in:
            entries.append(
                {
                    "type": "paste",
                    "section_id": section.id,
                    "payload": {
                        "file": "main.py",
                        "length": len(solution),
                        "content": solution,
                        "external": True,
                    },
                }
            )
            entries.append(
                {
                    "type": "edit",
                    "section_id": section.id,
                    "payload": {
                        "file": "main.py",
                        "changes": [{"offset": offset, "length": 0, "text": solution}],
                    },
                }
            )
            offset += len(solution)
        else:
            offset = _type_into(entries, "main.py", offset, solution, section.id, rng)
        text_so_far += solution
        for entry in entries:
            clock += timedelta(seconds=rng.randint(1, 5))
            append_events(db, workspace.id, [entry], now=clock)
        for _ in range(rng.randint(1, 4)):
            clock += timedelta(seconds=rng.randint(5, 40))
            append_events(
                db,
                workspace.id,
                [
                    {
                        "type": "run",
                        "section_id": section.id,
                        "payload": {
                            "seeded": True,
                            "entry": "main.py",
                            "files": {"main.py": text_so_far},
                            "stdin": "",
                            "stdout": "",
                            "stderr": "",
                            "exit_code": 0,
                            "timed_out": False,
                            "duration_ms": rng.randint(40, 400),
                        },
                    }
                ],
                now=clock,
            )
    workspace.files = {"main.py": text_so_far}
    db.flush()
    if questions is None:
        questions = rng.sample(QUESTIONS, rng.randint(0, 3))
    if section_count >= 3:
        for question in questions:
            ask(db, provider, embedder, workspace, lab, sections[2], question)  # level 2: the tutor
    if not submit:
        return
    events = [event_to_dict(e) for e in list_events(db, workspace.id)]
    matches = replay(events) == workspace.files
    clock += timedelta(seconds=30)
    submitted = append_events(
        db,
        workspace.id,
        [
            {
                "type": "submit",
                "payload": {"files": workspace.files, "replay_matches": matches, "test_results": []},
            }
        ],
        now=clock,
    )[0]
    sum_test, table_test = tests
    db.add(
        Submission(
            workspace_id=workspace.id,
            submitted_at=clock,
            snapshot=workspace.files,
            last_event_seq=submitted.seq,
            replay_matches=matches,
            test_results=[
                {"test_id": sum_test.id, "name": sum_test.name, "passed": True},
                {"test_id": table_test.id, "name": table_test.name, "passed": pytest_passes},
            ],
        )
    )


def _demo_lab(db: Session) -> tuple[Course, Lab, list[Section], list[TestCase]] | None:
    """The course, lab, first three sections and the two tests seed_demo made, or None."""
    professor = db.scalar(select(User).where(User.email == PROFESSOR_EMAIL))
    if professor is None:
        return None
    course = db.scalar(
        select(Course).where(Course.owner_id == professor.id, Course.name == COURSE_NAME).order_by(Course.id)
    )
    lab = db.scalar(select(Lab).where(Lab.course_id == course.id).order_by(Lab.id)) if course else None
    if lab is None:
        return None
    sections = list(db.scalars(select(Section).where(Section.lab_id == lab.id).order_by(Section.id)))[:3]
    tests = [
        db.scalar(select(TestCase).where(TestCase.section_id == sections[0].id).order_by(TestCase.id)),
        db.scalar(select(TestCase).where(TestCase.section_id == sections[2].id).order_by(TestCase.id)),
    ]
    return course, lab, sections, tests


def seed_demo(db: Session, embedder: Embedder | None = None) -> dict:
    """The demo course with 20 fake students. Does nothing if the demo professor already exists.
    embedder: the one the tutor will use (get_embedder()), so material search works; tests and the
    default use HashingEmbedder."""
    if db.scalar(select(User).where(User.email == PROFESSOR_EMAIL)):
        return {"created": False}
    embedder = embedder or HashingEmbedder()
    rng = random.Random(42)
    password_hash = hash_password(DEMO_PASSWORD)
    professor = User(
        email=PROFESSOR_EMAIL,
        name="Professor Demo",
        role="professor",
        password_hash=password_hash,
        notice_accepted_at=datetime.now(UTC) - timedelta(days=2),
    )
    db.add(professor)
    db.flush()
    course = Course(name=COURSE_NAME, term="Fall 2026", owner_id=professor.id)
    db.add(course)
    db.flush()
    db.add(Enrollment(user_id=professor.id, course_id=course.id, role="professor"))
    lab = Lab(
        course_id=course.id,
        title="Lab 3: Input and arithmetic",
        due_at=datetime.now(UTC) + timedelta(days=DUE_IN_DAYS),
    )
    db.add(lab)
    db.flush()
    sections = [
        Section(
            lab_id=lab.id,
            position=1,
            title="1a: Add two numbers",
            ai_level=0,
            prompt="Read two whole numbers, one per line, and print their sum.",
        ),
        Section(
            lab_id=lab.id,
            position=2,
            title="1b: Average of three",
            ai_level=1,
            prompt="Read three decimal numbers and print their average rounded to 2 places.",
        ),
        Section(
            lab_id=lab.id,
            position=3,
            title="2: Temperature table",
            ai_level=2,
            prompt="Write c_to_f(c) and print a table of Celsius 0 to 100 in steps of 10 with Fahrenheit.",
        ),
    ]
    db.add_all(sections)
    db.flush()
    sum_test = TestCase(
        section_id=sections[0].id, name="2 + 3", kind="io", stdin="2\n3\n", expected_stdout="5\n"
    )
    table_test = TestCase(
        section_id=sections[2].id,
        name="c_to_f",
        kind="pytest",
        pytest_code="from main import c_to_f\n\ndef test_boiling():\n    assert c_to_f(100) == 212\n",
    )
    db.add_all([sum_test, table_test])
    db.flush()
    folder = get_settings().materials_dir / "seed"
    folder.mkdir(parents=True, exist_ok=True)
    for section in sections[1:]:
        path = Path(folder) / f"lecture-notes-{section.id}.md"
        path.write_text(NOTES, encoding="utf-8")
        material = Material(
            section_id=section.id, filename="lecture-3-notes.md", kind="markdown", storage_path=str(path)
        )
        db.add(material)
        db.flush()
        ingest(db, material, path, embedder)

    provider = FakeProvider()
    start = datetime.now(UTC) - timedelta(days=1)
    for number in range(1, 21):
        student = User(
            email=f"student{number:02d}@{DEMO_DOMAIN}",
            name=f"Student {number:02d}",
            role="student",
            password_hash=password_hash,
            notice_accepted_at=start,
        )
        db.add(student)
        db.flush()
        db.add(Enrollment(user_id=student.id, course_id=course.id, role="student"))
        if number > 18:
            continue  # two students have not started, so the dashboard shows that case
        _record_work(
            db,
            rng,
            provider,
            embedder,
            student,
            course,
            lab,
            sections,
            [sum_test, table_test],
            clock=start + timedelta(minutes=number * 7),
            paste_in=2 if number % 6 == 0 else None,
            pytest_passes=number % 5 != 0,
        )
    db.commit()
    return {"created": True, "course_id": course.id, "lab_id": lab.id, "password": DEMO_PASSWORD}


def seed_demo_accounts(db: Session, embedder: Embedder | None = None) -> dict:
    """Adds the DEMO_ACCOUNTS that do not exist yet, in the course seed_demo made (which must exist).
    The co-professor is enrolled as a professor; the admin is not enrolled (admins can create
    courses); students are enrolled and get the recorded work in their "work" entry. Accounts with
    work have the first-login notice accepted; students without work do not, so it can be shown."""
    found = _demo_lab(db)
    if found is None:
        raise RuntimeError("The demo course does not exist; run seed_demo first.")
    course, lab, sections, tests = found
    embedder = embedder or HashingEmbedder()
    rng = random.Random(7)
    provider = FakeProvider()
    password_hash = hash_password(DEMO_PASSWORD)
    start = datetime.now(UTC) - timedelta(hours=20)
    added = []
    for number, account in enumerate(DEMO_ACCOUNTS):
        if db.scalar(select(User).where(User.email == account["email"])):
            continue
        work = account.get("work")
        fresh_student = account["role"] == "student" and work is None
        user = User(
            email=account["email"],
            name=account["name"],
            role=account["role"],
            password_hash=password_hash,
            notice_accepted_at=None if fresh_student else start,
        )
        db.add(user)
        db.flush()
        if account["key"] == "co-professor":
            db.add(Enrollment(user_id=user.id, course_id=course.id, role="professor"))
        if account["role"] == "student":
            db.add(Enrollment(user_id=user.id, course_id=course.id, role="student"))
        if work:
            _record_work(
                db,
                rng,
                provider,
                embedder,
                user,
                course,
                lab,
                sections,
                tests,
                clock=start + timedelta(minutes=number * 11),
                section_count=work["sections"],
                paste_in=work["paste_in"],
                questions=QUESTIONS[: work["questions"]],
                submit=work["submit"],
                pytest_passes=work["pytest_passes"],
            )
        added.append(account["email"])
    db.commit()
    return {"added": added}


def ensure_demo_data(db: Session, embedder: Embedder | None = None) -> dict:
    """Everything demo mode needs, each part created only if it is missing: safe on every start.
    Skips (and says why in "skipped") a database that holds any account that is not a demo account,
    so known-password demo accounts never land next to real ones."""
    others = [email for email in db.scalars(select(User.email)) if not is_demo_email(email)]
    if others:
        return {
            "created": False,
            "added": [],
            "password": DEMO_PASSWORD,
            "skipped": f"not seeding: the database has {len(others)} non-demo account(s).",
        }
    course = seed_demo(db, embedder)
    accounts = seed_demo_accounts(db, embedder)
    return {"created": course["created"], "added": accounts["added"], "password": DEMO_PASSWORD}
