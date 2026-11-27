"""Courses, invites, enrolled students and professors, and creating labs."""

import secrets
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.access import course_role, require_course
from app.auth import (
    close_open_reset_links,
    current_user,
    find_user_by_email,
    new_reset_link,
    professor_may_reset,
    require_professor,
)
from app.db import get_db
from app.event_log import append_password_reset
from app.models import Course, Enrollment, Invite, Lab, User

router = APIRouter(prefix="/api")


class CourseBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    term: str = Field(min_length=1, max_length=50)


class CourseUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    term: str | None = Field(default=None, min_length=1, max_length=50)


class InviteBody(BaseModel):
    emails: list[str] = Field(min_length=1, max_length=500)
    # "professor" invites co-professors. Only a professor of the course can invite anyone.
    role: Literal["student", "professor"] = "student"


class LabBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    due_at: datetime | None = None


def lab_json(lab: Lab) -> dict:
    return {
        "id": lab.id,
        "course_id": lab.course_id,
        "title": lab.title,
        "due_at": lab.due_at.isoformat() if lab.due_at else None,
        "archived": lab.archived_at is not None,
    }


def course_json(course: Course, role: str) -> dict:
    return {"id": course.id, "name": course.name, "term": course.term, "role": role}


def invite_json(invite: Invite) -> dict:
    open_ = invite.accepted_at is None and invite.revoked_at is None
    return {
        "id": invite.id,
        "email": invite.email,
        "role": invite.role,
        "token": invite.token if open_ else None,
        "accepted": invite.accepted_at is not None,
        "revoked": invite.revoked_at is not None,
    }


@router.get("/courses")
def my_courses(user: User = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.execute(
        select(Course, Enrollment.role)
        .join(Enrollment, Enrollment.course_id == Course.id)
        .where(Enrollment.user_id == user.id, Enrollment.removed_at.is_(None))
        .order_by(Course.created_at.desc())
    ).all()
    return [course_json(c, role) for c, role in rows]


@router.post("/courses")
def create_course(body: CourseBody, user: User = Depends(require_professor), db: Session = Depends(get_db)):
    course = Course(name=body.name.strip(), term=body.term.strip(), owner_id=user.id)
    db.add(course)
    db.flush()
    db.add(Enrollment(user_id=user.id, course_id=course.id, role="professor"))
    db.commit()
    return course_json(course, "professor")


@router.patch("/courses/{course_id}")
def update_course(
    course_id: int, body: CourseUpdate, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    course = require_course(db, user, course_id, roles=("professor",))
    if body.name is not None:
        course.name = body.name.strip()
    if body.term is not None:
        course.term = body.term.strip()
    db.commit()
    return course_json(course, "professor")


@router.get("/courses/{course_id}")
def get_course(course_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    course = require_course(db, user, course_id)
    role = course_role(db, user, course_id)
    query = select(Lab).where(Lab.course_id == course_id)
    if role != "professor":
        query = query.where(Lab.archived_at.is_(None))  # students never see archived labs
    labs = db.scalars(query.order_by(Lab.created_at))
    return {**course_json(course, role), "labs": [lab_json(lab) for lab in labs]}


@router.post("/courses/{course_id}/invites")
def create_invites(
    course_id: int, body: InviteBody, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    """role "professor" invites co-professors. Someone already in the course as a student cannot be
    invited as a professor (their course role cannot be changed)."""
    require_course(db, user, course_id, roles=("professor",))
    created = []
    for raw in body.emails:
        email = raw.strip().lower()
        if not email:
            continue
        if "@" not in email or len(email) > 320:
            raise HTTPException(400, f"Not an email address: {raw!r}")
        if body.role == "professor":
            existing = find_user_by_email(db, email)
            enrollment = db.get(Enrollment, (existing.id, course_id)) if existing else None
            if enrollment is not None and enrollment.role == "student":
                raise HTTPException(
                    400, f"{email} is a student in this course and cannot be made a professor."
                )
        invite = Invite(course_id=course_id, email=email, token=secrets.token_urlsafe(24), role=body.role)
        db.add(invite)
        created.append(invite)
    db.commit()
    return [invite_json(i) for i in created]


@router.get("/courses/{course_id}/invites")
def list_invites(course_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_course(db, user, course_id, roles=("professor",))
    invites = db.scalars(select(Invite).where(Invite.course_id == course_id).order_by(Invite.created_at))
    return [invite_json(i) for i in invites]


@router.delete("/courses/{course_id}/invites/{invite_id}")
def revoke_invite(
    course_id: int, invite_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    """Takes back an unused invite: its link stops working. The row is kept, marked revoked.
    One conditional UPDATE, so an accept at the same moment cannot also succeed: if the invite was
    used first this is 409. Revoking an invite that is already revoked changes nothing (200)."""
    require_course(db, user, course_id, roles=("professor",))
    invite = db.get(Invite, invite_id)
    if invite is None or invite.course_id != course_id:
        raise HTTPException(404, "Invite not found.")
    revoked = db.execute(
        update(Invite)
        .where(Invite.id == invite.id, Invite.accepted_at.is_(None), Invite.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    ).rowcount
    db.commit()
    db.refresh(invite)
    if revoked != 1 and invite.accepted_at is not None:
        raise HTTPException(409, "This invite was already used. Remove the student instead.")
    return invite_json(invite)


@router.get("/courses/{course_id}/students")
def list_students(course_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_course(db, user, course_id, roles=("professor",))
    students = db.scalars(
        select(User)
        .join(Enrollment, Enrollment.user_id == User.id)
        .where(
            Enrollment.course_id == course_id, Enrollment.role == "student", Enrollment.removed_at.is_(None)
        )
        .order_by(User.name)
    )
    return [{"id": s.id, "name": s.name, "email": s.email} for s in students]


@router.get("/courses/{course_id}/professors")
def list_professors(course_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    require_course(db, user, course_id, roles=("professor",))
    professors = db.scalars(
        select(User)
        .join(Enrollment, Enrollment.user_id == User.id)
        .where(
            Enrollment.course_id == course_id,
            Enrollment.role == "professor",
            Enrollment.removed_at.is_(None),
        )
        .order_by(User.name)
    )
    return [{"id": p.id, "name": p.name, "email": p.email} for p in professors]


def _enrolled_student(db: Session, course_id: int, student_id: int) -> tuple[User, Enrollment]:
    enrollment = db.get(Enrollment, (student_id, course_id))
    if enrollment is None or enrollment.removed_at is not None or enrollment.role != "student":
        raise HTTPException(404, "No such student in this course.")
    return db.get(User, student_id), enrollment


@router.delete("/courses/{course_id}/students/{student_id}")
def remove_student(
    course_id: int, student_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    """Removes the student from the course. Their workspaces, events and submissions are kept and
    stay visible to the course's professors and to the student; the student can no longer open
    the course or change their work. A new invite brings them back. Any open reset link of the
    student stops working."""
    require_course(db, user, course_id, roles=("professor",))
    _, enrollment = _enrolled_student(db, course_id, student_id)
    enrollment.removed_at = datetime.now(UTC)
    close_open_reset_links(db, student_id)
    db.commit()
    return {"ok": True}


@router.post("/courses/{course_id}/students/{student_id}/password-reset")
def create_password_reset(
    course_id: int, student_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    """A one-time link (app/auth.py RESET_LINK_HOURS) for a student of this course who forgot their password.
    The professor copies it to the student. Using it sets a new password and ends every login of
    that student. Only for plain students (app/auth.py professor_may_reset): an account that is a
    professor or admin, or a professor in any course, gets 403 reason "reset_not_allowed" and is
    reset with the admin CLI. Making the link closes the student's older links and is recorded as a
    password_reset event ("link_created") in every workspace of the student."""
    require_course(db, user, course_id, roles=("professor",))
    student, _ = _enrolled_student(db, course_id, student_id)
    if not professor_may_reset(db, student):
        message = (
            "This account is not only a student, so its password cannot be reset here. "
            "Ask the admin to run: python -m app.cli reset-password <email>"
        )
        raise HTTPException(403, {"reason": "reset_not_allowed", "message": message})
    link = new_reset_link(db, student, user, course_id=course_id)
    append_password_reset(db, student.id, "link_created", "professor", user.id, course_id)
    db.commit()
    return {"email": student.email, **link}


@router.post("/courses/{course_id}/labs")
def create_lab(
    course_id: int, body: LabBody, user: User = Depends(current_user), db: Session = Depends(get_db)
):
    require_course(db, user, course_id, roles=("professor",))
    lab = Lab(course_id=course_id, title=body.title.strip(), due_at=body.due_at)
    db.add(lab)
    db.commit()
    return lab_json(lab)
