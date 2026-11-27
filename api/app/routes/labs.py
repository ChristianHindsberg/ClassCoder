"""Labs, sections (AI level and rules), course materials and professor test cases."""

import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import section_rules
from app.access import lab_sections, require_lab, require_lab_page, require_section
from app.auth import current_user
from app.config import get_settings
from app.db import get_db
from app.event_log import append_event, append_lab_rules, lock_lab_rules
from app.models import Material, MaterialChunk, Section, TestCase, TutorMessage, User, Workspace
from app.routes.courses import lab_json
from app.section_rules import LEVEL_NAMES
from app.text_safety import clean_text
from app.tutor.embeddings import get_embedder
from app.tutor.materials import ingest, ingest_warning, kind_for, location_label
from app.tutor.service import message_json

router = APIRouter(prefix="/api")

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MVP_LEVELS = (0, 1, 2)


class LabUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    due_at: datetime | None = None
    # true hides the lab from students and stops new work in it; false brings it back.
    archived: bool | None = None


class SectionBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    prompt: str = Field(default="", max_length=20000)
    ai_level: int = 0
    tutor_code_line_limit: int = Field(default=3, ge=0, le=20)


class SectionUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    prompt: str | None = Field(default=None, max_length=20000)
    ai_level: int | None = None
    tutor_code_line_limit: int | None = Field(default=None, ge=0, le=20)
    # Moves the section to this place (1 is first); the others shift so positions stay 1, 2, 3...
    position: int | None = Field(default=None, ge=1)
    archived: bool | None = None


class TestCaseBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    kind: str  # io or pytest
    stdin: str = Field(default="", max_length=100_000)
    expected_stdout: str = Field(default="", max_length=100_000)
    pytest_code: str = Field(default="", max_length=100_000)


class TestCaseUpdate(BaseModel):
    __test__ = False  # tell pytest this is not a test class
    name: str | None = Field(default=None, min_length=1, max_length=200)
    kind: str | None = None
    stdin: str | None = Field(default=None, max_length=100_000)
    expected_stdout: str | None = Field(default=None, max_length=100_000)
    pytest_code: str | None = Field(default=None, max_length=100_000)


class SectionOrder(BaseModel):
    section_ids: list[int] = Field(min_length=1, max_length=500)


def check_level(level: int) -> None:
    if level not in MVP_LEVELS:
        raise HTTPException(400, "Only AI levels 0, 1 and 2 are available for now.")


def check_test(kind: str, pytest_code: str) -> None:
    if kind not in ("io", "pytest"):
        raise HTTPException(400, "A test is either 'io' (input and expected output) or 'pytest'.")
    if kind == "pytest" and not pytest_code.strip():
        raise HTTPException(400, "A pytest test needs pytest code.")


def renumber(sections: list[Section]) -> None:
    """Positions 1, 2, 3... in list order."""
    for number, section in enumerate(sections, start=1):
        section.position = number


def move_section(db: Session, section: Section, position: int) -> None:
    """Puts the section at this place among all the lab's sections (archived ones too) and
    renumbers, so positions stay unique and without gaps. The caller holds the lab rules lock."""
    others = [s for s in lab_sections(db, section.lab_id, include_archived=True) if s.id != section.id]
    index = min(position, len(others) + 1) - 1
    renumber(others[:index] + [section] + others[index:])


def with_locations(db: Session, citations: list) -> list:
    """New citations carry "location" (app/tutor/service.py). Messages stored before that get it
    derived here from the material's kind, so every response has it."""
    kinds = {}
    labelled = []
    for citation in citations or []:
        if "location" in citation:
            labelled.append(citation)
            continue
        material_id = citation.get("material_id")
        if material_id not in kinds:
            material = db.get(Material, material_id) if isinstance(material_id, int) else None
            kinds[material_id] = material.kind if material else None
        labelled.append({**citation, "location": location_label(kinds[material_id], citation.get("page"))})
    return labelled


def tutor_message_json(db: Session, message: TutorMessage) -> dict:
    data = message_json(message)
    data["citations"] = with_locations(db, data["citations"])
    return data


def material_json(material: Material, chunk_count: int | None = None) -> dict:
    data = {"id": material.id, "filename": material.filename, "kind": material.kind}
    if chunk_count is not None:
        data["chunks"] = chunk_count
    return data


def test_json(test: TestCase, role: str) -> dict:
    data = {"id": test.id, "name": test.name, "kind": test.kind}
    if role == "professor":
        data.update(stdin=test.stdin, expected_stdout=test.expected_stdout, pytest_code=test.pytest_code)
    elif test.kind == "io":
        data.update(stdin=test.stdin, expected_stdout=test.expected_stdout)
    else:
        # Students see pytest code too: its assertions show up in the test output anyway.
        data.update(pytest_code=test.pytest_code)
    return data


def section_json(db: Session, section: Section, role: str) -> dict:
    data = {
        "id": section.id,
        "lab_id": section.lab_id,
        "position": section.position,
        "title": section.title,
        "prompt": section.prompt,
        "ai_level": section.ai_level,
        "level_name": LEVEL_NAMES[section.ai_level],
        "tutor_code_line_limit": section.tutor_code_line_limit,
        "archived": section.archived_at is not None,
        "materials": [],
    }
    # Level 0 is closed book: students get no materials at all, enforced here on the server.
    if role == "professor" or section.ai_level >= 1:
        materials = db.scalars(
            select(Material).where(Material.section_id == section.id).order_by(Material.id)
        )
        if role == "professor":
            counts = dict(
                db.execute(
                    select(MaterialChunk.material_id, func.count())
                    .join(Material, Material.id == MaterialChunk.material_id)
                    .where(Material.section_id == section.id)
                    .group_by(MaterialChunk.material_id)
                ).all()
            )
            data["materials"] = [material_json(m, counts.get(m.id, 0)) for m in materials]
        else:
            data["materials"] = [material_json(m) for m in materials]
    tests = db.scalars(select(TestCase).where(TestCase.section_id == section.id).order_by(TestCase.id))
    data["tests"] = [test_json(t, role) for t in tests]
    return data


@router.get("/labs/{lab_id}")
def get_lab(lab_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    lab, role = require_lab_page(db, user, lab_id)
    # Professors also see archived sections (marked "archived"); students never do.
    sections = lab_sections(db, lab_id, include_archived=role == "professor")
    return {
        **lab_json(lab),
        "role": role,
        "sections": [section_json(db, s, role) for s in sections],
    }


@router.patch("/labs/{lab_id}")
def update_lab(
    lab_id: int, body: LabUpdate, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    """Archiving or restoring is also recorded in every workspace's log (section_rules)."""
    lab, _ = require_lab(db, user, lab_id, roles=("professor",))
    lab = lock_lab_rules(db, lab.id)
    if body.title is not None:
        lab.title = body.title.strip()
    if "due_at" in body.model_fields_set:
        lab.due_at = body.due_at
    if body.archived is not None and body.archived != (lab.archived_at is not None):
        lab.archived_at = datetime.now(UTC) if body.archived else None
        append_lab_rules(db, lab.id, "lab_archived" if body.archived else "lab_restored")
    db.commit()
    return lab_json(lab)


@router.post("/labs/{lab_id}/sections")
def create_section(
    lab_id: int, body: SectionBody, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    """Also records the lab's new rules in every workspace's log (section_rules)."""
    require_lab(db, user, lab_id, roles=("professor",))
    check_level(body.ai_level)
    lock_lab_rules(db, lab_id)
    position = len(lab_sections(db, lab_id, include_archived=True)) + 1
    section = Section(
        lab_id=lab_id,
        position=position,
        title=body.title.strip(),
        prompt=body.prompt,
        ai_level=body.ai_level,
        tutor_code_line_limit=body.tutor_code_line_limit,
    )
    db.add(section)
    db.flush()
    append_lab_rules(db, lab_id, "section_created")
    db.commit()
    return section_json(db, section, "professor")


@router.patch("/sections/{section_id}")
def update_section(
    section_id: int, body: SectionUpdate, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    """A change to anything in the recorded rules (title, position, ai_level,
    tutor_code_line_limit, archived) is recorded in the log of every workspace of the lab
    (section_rules). A new position moves the section and renumbers the rest. A prompt change
    alone writes nothing."""
    section, _, _ = require_section(db, user, section_id, roles=("professor",))
    if body.ai_level is not None:
        check_level(body.ai_level)
    lab = lock_lab_rules(db, section.lab_id)
    db.refresh(section)
    archived_before = section.archived_at is not None
    rules_before = section_rules.rules_payload(db, lab, "")
    if body.ai_level is not None:
        section.ai_level = body.ai_level
    if body.tutor_code_line_limit is not None:
        section.tutor_code_line_limit = body.tutor_code_line_limit
    if body.title is not None:
        section.title = body.title.strip()
    if body.prompt is not None:
        section.prompt = body.prompt
    if body.archived is not None and body.archived != (section.archived_at is not None):
        section.archived_at = datetime.now(UTC) if body.archived else None
    if body.position is not None:
        move_section(db, section, body.position)
    db.flush()
    if section_rules.rules_payload(db, lab, "") != rules_before:
        archived_after = section.archived_at is not None
        if archived_after != archived_before:
            reason = "section_archived" if archived_after else "section_restored"
        else:
            reason = "section_changed"
        append_lab_rules(db, section.lab_id, reason)
    db.commit()
    return section_json(db, section, "professor")


@router.put("/labs/{lab_id}/sections/order")
def reorder_sections(
    lab_id: int, body: SectionOrder, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    """section_ids: every section of the lab (archived ones too), each once, in the new order.
    A new order is recorded in every workspace's log (section_rules, "sections_reordered")."""
    require_lab(db, user, lab_id, roles=("professor",))
    lab = lock_lab_rules(db, lab_id)
    sections = {s.id: s for s in lab_sections(db, lab_id, include_archived=True)}
    if sorted(body.section_ids) != sorted(sections):
        raise HTTPException(400, "List every section of this lab exactly once.")
    rules_before = section_rules.rules_payload(db, lab, "")
    renumber([sections[section_id] for section_id in body.section_ids])
    db.flush()
    if section_rules.rules_payload(db, lab, "") != rules_before:
        append_lab_rules(db, lab_id, "sections_reordered")
    db.commit()
    return [section_json(db, sections[section_id], "professor") for section_id in body.section_ids]


@router.post("/sections/{section_id}/materials")
def upload_material(
    section_id: int,
    file: UploadFile = File(...),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    section, _, _ = require_section(db, user, section_id, roles=("professor",))
    filename = clean_text((file.filename or "material").replace("\\", "/").split("/")[-1][:200])
    kind = kind_for(filename)
    content = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(400, "Files can be at most 25 MB.")
    folder = get_settings().materials_dir / str(section.id)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{uuid.uuid4().hex}{Path(filename).suffix.lower()}"
    try:
        path.write_bytes(content)
        material = Material(section_id=section.id, filename=filename, kind=kind, storage_path=str(path))
        db.add(material)
        db.flush()
        chunk_count = ingest(db, material, path, get_embedder())
        # Parsers can return NUL characters, which Postgres refuses in TEXT columns.
        for item in db.new:
            if isinstance(item, MaterialChunk):
                item.text = clean_text(item.text)
        db.commit()
    except Exception as error:
        # Never show the parser's own error text; it can be long and reveal internals.
        db.rollback()
        path.unlink(missing_ok=True)
        raise HTTPException(400, f"Could not read {filename}.") from error
    # The file is kept even without text, but the tutor cannot use it: the professor is warned.
    return {**material_json(material, chunk_count), "warning": ingest_warning(kind, chunk_count)}


def log_material_view(db: Session, user: User, role: str, section: Section, material: Material) -> None:
    """A student opening a material is recorded in their workspace for the lab, if they have one."""
    if role != "student":
        return
    workspace = db.scalar(
        select(Workspace).where(Workspace.user_id == user.id, Workspace.lab_id == section.lab_id)
    )
    if workspace is None:
        return
    payload = {"material_id": material.id, "filename": clean_text(material.filename)}
    append_event(db, workspace.id, "material_view", payload, section.id)
    db.commit()


@router.get("/materials/{material_id}/file")
def material_file(material_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    material = db.get(Material, material_id)
    if material is None:
        raise HTTPException(404, "Material not found.")
    section, _, role = require_section(db, user, material.section_id)
    if role != "professor" and section.ai_level < 1:
        raise HTTPException(403, "Materials are not allowed in this section.")
    log_material_view(db, user, role, section, material)
    media = {
        "pdf": "application/pdf",
        "markdown": "text/markdown; charset=utf-8",
        "text": "text/plain; charset=utf-8",
    }
    return FileResponse(
        material.storage_path,
        media_type=media.get(
            material.kind, "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        ),
        filename=material.filename,
        content_disposition_type="inline",
    )


@router.get("/materials/{material_id}/text")
def material_text(material_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Extracted text by page or slide, for the in-editor side panel (slides do not render in browsers)."""
    material = db.get(Material, material_id)
    if material is None:
        raise HTTPException(404, "Material not found.")
    section, _, role = require_section(db, user, material.section_id)
    if role != "professor" and section.ai_level < 1:
        raise HTTPException(403, "Materials are not allowed in this section.")
    log_material_view(db, user, role, section, material)
    chunks = db.scalars(
        select(MaterialChunk).where(MaterialChunk.material_id == material_id).order_by(MaterialChunk.id)
    )
    pages: dict[int, list[str]] = {}
    for chunk in chunks:
        pages.setdefault(chunk.page_or_slide, []).append(chunk.text)
    return {
        "filename": material.filename,
        "kind": material.kind,
        "pages": [{"page": page, "text": "\n\n".join(texts)} for page, texts in sorted(pages.items())],
    }


@router.delete("/materials/{material_id}")
def delete_material(material_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    material = db.get(Material, material_id)
    if material is None:
        raise HTTPException(404, "Material not found.")
    require_section(db, user, material.section_id, roles=("professor",))
    db.execute(delete(MaterialChunk).where(MaterialChunk.material_id == material.id))
    path = material.storage_path
    db.delete(material)
    db.commit()
    Path(path).unlink(missing_ok=True)
    return {"ok": True}


@router.post("/sections/{section_id}/tests")
def create_test(
    section_id: int, body: TestCaseBody, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    require_section(db, user, section_id, roles=("professor",))
    check_test(body.kind, body.pytest_code)
    test = TestCase(section_id=section_id, **body.model_dump())
    db.add(test)
    db.commit()
    return test_json(test, "professor")


@router.patch("/tests/{test_id}")
def update_test(
    test_id: int, body: TestCaseUpdate, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    """Changes only the fields given. Results stored with earlier runs and submissions stay."""
    test = db.get(TestCase, test_id)
    if test is None:
        raise HTTPException(404, "Test not found.")
    require_section(db, user, test.section_id, roles=("professor",))
    changes = body.model_dump(exclude_none=True)
    check_test(changes.get("kind", test.kind), changes.get("pytest_code", test.pytest_code))
    for field, value in changes.items():
        setattr(test, field, value)
    db.commit()
    return test_json(test, "professor")


@router.delete("/tests/{test_id}")
def delete_test(test_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    test = db.get(TestCase, test_id)
    if test is None:
        raise HTTPException(404, "Test not found.")
    require_section(db, user, test.section_id, roles=("professor",))
    db.delete(test)
    db.commit()
    return {"ok": True}
