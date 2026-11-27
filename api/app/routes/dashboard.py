"""Professor dashboard. Facts only: no scores, no AI-detection numbers."""

from collections import Counter, defaultdict
from statistics import median

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access import lab_sections, require_lab
from app.auth import current_user
from app.db import get_db
from app.event_log import event_to_dict, list_events
from app.grading import is_real_result
from app.models import Enrollment, Material, Submission, TutorMessage, User, Workspace
from app.routes.workspaces import is_late
from app.summary import summarize
from app.tutor.materials import location_label

router = APIRouter(prefix="/api")
TOPICS_SHOWN = 5
EXAMPLES_PER_TOPIC = 3


def _median(values: list[int]) -> int:
    return int(round(median(values))) if values else 0


def topic_label(message: TutorMessage, material_kinds: dict) -> str:
    """Questions are grouped by the page, slide or section the tutor answered from."""
    if not message.citations:
        return "Not covered by the materials"
    first = message.citations[0]
    location = first.get("location")
    if not location:  # messages stored before citations carried their location
        location = location_label(material_kinds.get(first.get("material_id")), first.get("page"))
    return f"{first.get('filename')}, {location}"


@router.get("/labs/{lab_id}/dashboard")
def lab_dashboard(lab_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    lab, _ = require_lab(db, user, lab_id, roles=("professor",))
    # Archived sections too (marked "archived"): students' past work in them still counts.
    sections = lab_sections(db, lab_id, include_archived=True)
    students = list(
        db.scalars(
            select(User)
            .join(Enrollment, Enrollment.user_id == User.id)
            .where(
                Enrollment.course_id == lab.course_id,
                Enrollment.role == "student",
                Enrollment.removed_at.is_(None),
            )
            .order_by(User.name)
        )
    )
    workspaces = {w.user_id: w for w in db.scalars(select(Workspace).where(Workspace.lab_id == lab_id))}

    rows = []
    per_section_time = defaultdict(list)
    per_section_runs = defaultdict(list)
    for student in students:
        workspace = workspaces.get(student.id)
        row = {
            "user_id": student.id,
            "name": student.name,
            "email": student.email,
            "workspace_id": workspace.id if workspace else None,
            "started": workspace is not None,
            "submitted_at": None,
            "late": None,
            "replay_matches": None,
            "active_seconds": 0,
            "runs": 0,
            "pastes": 0,
            "paste_chars": 0,
            "ai_questions": 0,
            # tests_run counts tests with a real result; tests_incomplete is true when some could
            # not run (the runner was down at submit), so tests_passed is out of tests_run.
            "tests_passed": None,
            "tests_run": None,
            "tests_total": None,
            "tests_incomplete": None,
        }
        if workspace:
            summary = summarize([event_to_dict(e) for e in list_events(db, workspace.id)])
            for key in ("active_seconds", "runs", "pastes", "paste_chars", "ai_questions"):
                row[key] = summary["total"][key]
            by_section = {s["section_id"]: s for s in summary["sections"]}
            for section in sections:
                # Only students with at least one event in a section count for its medians.
                numbers = by_section.get(section.id)
                if numbers:
                    per_section_time[section.id].append(numbers["active_seconds"])
                    per_section_runs[section.id].append(numbers["runs"])
            latest = db.scalar(
                select(Submission)
                .where(Submission.workspace_id == workspace.id)
                .order_by(Submission.id.desc())
                .limit(1)
            )
            if latest:
                real_results = [r for r in latest.test_results if is_real_result(r)]
                row["submitted_at"] = latest.submitted_at.isoformat()
                row["late"] = is_late(latest, lab.due_at)
                row["replay_matches"] = latest.replay_matches
                row["tests_total"] = len(latest.test_results)
                row["tests_run"] = len(real_results)
                row["tests_passed"] = sum(1 for r in real_results if r["passed"] is True)
                row["tests_incomplete"] = len(real_results) < len(latest.test_results)
        rows.append(row)

    # Only the listed students' work, so the class view agrees with the table (no removed students).
    workspace_ids = [workspaces[s.id].id for s in students if s.id in workspaces]
    messages = (
        list(db.scalars(select(TutorMessage).where(TutorMessage.workspace_id.in_(workspace_ids))))
        if workspace_ids
        else []
    )
    section_ids = [s.id for s in sections]
    kinds_query = select(Material.id, Material.kind).where(Material.section_id.in_(section_ids))
    material_kinds = dict(db.execute(kinds_query).all())
    class_view = []
    for section in sections:
        section_messages = [m for m in messages if m.section_id == section.id]
        counts = Counter(topic_label(m, material_kinds) for m in section_messages)
        examples = defaultdict(list)
        for message in section_messages:
            label = topic_label(message, material_kinds)
            if len(examples[label]) < EXAMPLES_PER_TOPIC and message.question not in examples[label]:
                examples[label].append(message.question)
        class_view.append(
            {
                "section_id": section.id,
                "title": section.title,
                "ai_level": section.ai_level,
                "archived": section.archived_at is not None,
                "students_started": len(per_section_time[section.id]),
                "median_active_seconds": _median(per_section_time[section.id]),
                "median_runs": _median(per_section_runs[section.id]),
                "total_runs": sum(per_section_runs[section.id]),
                "tutor_questions": len(section_messages),
                "topics": [
                    {"label": label, "count": count, "examples": examples[label]}
                    for label, count in counts.most_common(TOPICS_SHOWN)
                ],
            }
        )
    return {
        "lab": {"id": lab.id, "title": lab.title, "due_at": lab.due_at.isoformat() if lab.due_at else None},
        "sections": [
            {"id": s.id, "title": s.title, "ai_level": s.ai_level, "archived": s.archived_at is not None}
            for s in sections
        ],
        "students": rows,
        "class_view": class_view,
    }
