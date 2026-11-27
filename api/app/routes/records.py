"""Replay data and exports. Students and professors get exactly the same view (transparency rule)."""

import base64
import json

from fastapi import APIRouter, Depends, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.access import workspace_for_viewing
from app.auth import current_user
from app.chain import verify_chain
from app.db import get_db
from app.event_log import event_to_dict, list_events
from app.export import build_bundle, key_id, public_key_raw, sign_bundle
from app.models import Course, Submission, TutorMessage, User
from app.routes.labs import tutor_message_json
from app.routes.workspaces import submission_json
from app.section_rules import rules_history, sections_now
from app.summary import summarize

router = APIRouter(prefix="/api")


@router.get("/workspaces/{workspace_id}/record")
def workspace_record(workspace_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    workspace, lab = workspace_for_viewing(db, user, workspace_id)
    student = db.get(User, workspace.user_id)
    course = db.get(Course, lab.course_id)
    events = [event_to_dict(e) for e in list_events(db, workspace.id)]
    chain_ok, first_bad = verify_chain(events)
    submissions = db.scalars(
        select(Submission).where(Submission.workspace_id == workspace.id).order_by(Submission.id)
    )
    messages = db.scalars(
        select(TutorMessage).where(TutorMessage.workspace_id == workspace.id).order_by(TutorMessage.id)
    )
    return {
        "workspace": {"id": workspace.id, "lab_id": lab.id, "files": workspace.files},
        "student": {"id": student.id, "name": student.name, "email": student.email},
        "lab": {"id": lab.id, "title": lab.title, "archived": lab.archived_at is not None},
        "course": {"id": course.id, "name": course.name, "term": course.term},
        # Every section as it is now (archived ones too), and what the log recorded about the rules:
        # each entry's rules held from its seq until the next entry. Logs from before rules were
        # recorded have none before the first entry.
        "sections": sections_now(db, lab),
        "rules_history": rules_history(events),
        "events": events,
        "chain": {"ok": chain_ok, "first_bad_seq": first_bad},
        "summary": summarize(events),
        "submissions": [submission_json(s, lab.due_at) for s in submissions],
        "tutor_messages": [tutor_message_json(db, m) for m in messages],
    }


@router.get("/workspaces/{workspace_id}/export")
def export_bundle(workspace_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    workspace, lab = workspace_for_viewing(db, user, workspace_id)
    bundle = sign_bundle(build_bundle(db, workspace))
    filename = f"classcoder-replay-lab{lab.id}-workspace{workspace.id}.json"
    return Response(
        json.dumps(bundle, ensure_ascii=False, indent=1),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/export/public-key")
def export_public_key():
    raw = public_key_raw()
    return {"algorithm": "Ed25519", "public_key": base64.b64encode(raw).decode(), "key_id": key_id(raw)}
