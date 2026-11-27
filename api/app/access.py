"""Who may see or change what. Every route goes through one of these checks.

Transparency rule: a student can always see everything a professor sees about the student's own
workspace. Admins get no access to student work unless they are a professor in that course.

Removed students: a professor can remove a student from a course. The enrollment row stays with
removed_at set, so the student has no course role any more: the course, its labs and materials are
gone for them and their workspace takes no more changes ("no longer enrolled"), but they can still
see their own record and export it.

Archived labs and sections are hidden from students (404, like something that does not exist) and
stay visible to professors and in records. An archived lab takes no more work at all. An archived
section takes no new runs, tests or tutor questions, but events already happening in it (keystrokes
from a tab that was open when it was archived) are still recorded.

Refusals because of archived or removed state have a machine-readable detail
{"reason": ..., "message": ...} (refusal()), reasons: "not_enrolled", "lab_archived",
"section_archived", "section_not_in_lab". The run WebSocket sends the same reasons in its error
messages.
"""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Course, Enrollment, Lab, Section, User, Workspace

NO_LONGER_ENROLLED = "You are no longer enrolled in this course."
LAB_ARCHIVED = "This lab is archived and takes no more work."
SECTION_ARCHIVED = "That section is archived."
SECTION_NOT_IN_LAB = "That section is not part of this lab."


def refusal(status: int, reason: str, message: str) -> HTTPException:
    return HTTPException(status, {"reason": reason, "message": message})


def course_role(db: Session, user: User, course_id: int) -> str | None:
    enrollment = db.get(Enrollment, (user.id, course_id))
    if enrollment is None or enrollment.removed_at is not None:
        return None
    return enrollment.role


def require_course(db: Session, user: User, course_id: int, roles=("student", "professor")) -> Course:
    course = db.get(Course, course_id)
    role = course_role(db, user, course_id) if course else None
    if course is None or role is None:
        raise HTTPException(404, "Course not found.")
    if role not in roles:
        raise HTTPException(403, "You do not have access to this.")
    return course


def require_lab(db: Session, user: User, lab_id: int, roles=("student", "professor")) -> tuple[Lab, str]:
    lab = db.get(Lab, lab_id)
    if lab is None:
        raise HTTPException(404, "Lab not found.")
    require_course(db, user, lab.course_id, roles)
    role = course_role(db, user, lab.course_id)
    if lab.archived_at is not None and role != "professor":
        raise HTTPException(404, "Lab not found.")
    return lab, role


def require_lab_page(db: Session, user: User, lab_id: int, roles=("student", "professor")) -> tuple[Lab, str]:
    """require_lab for the lab page and opening its workspace. A student who has a workspace in the
    lab gets 403 "not_enrolled" (removed from the course) or "lab_archived" instead of 404, so the
    page can say why their work is read-only. Everyone else still gets 404: nothing is revealed to
    someone who never worked in the lab."""
    try:
        return require_lab(db, user, lab_id, roles)
    except HTTPException as error:
        if error.status_code != 404:
            raise
        lab = db.get(Lab, lab_id)
        owns_work = lab is not None and db.scalar(
            select(Workspace.id).where(Workspace.user_id == user.id, Workspace.lab_id == lab_id)
        )
        if not owns_work:
            raise
        if course_role(db, user, lab.course_id) != "student":
            raise refusal(403, "not_enrolled", NO_LONGER_ENROLLED) from error
        if lab.archived_at is not None:
            raise refusal(403, "lab_archived", LAB_ARCHIVED) from error
        raise


def require_section(db: Session, user: User, section_id: int, roles=("student", "professor")):
    section = db.get(Section, section_id)
    if section is None:
        raise HTTPException(404, "Section not found.")
    lab, role = require_lab(db, user, section.lab_id, roles)
    if section.archived_at is not None and role != "professor":
        raise HTTPException(404, "Section not found.")
    return section, lab, role


def workspace_for_viewing(db: Session, user: User, workspace_id: int) -> tuple[Workspace, Lab]:
    """The student who owns it (even after being removed from the course or the lab being
    archived), or a professor of its course."""
    workspace = db.get(Workspace, workspace_id)
    if workspace is None:
        raise HTTPException(404, "Workspace not found.")
    lab = db.get(Lab, workspace.lab_id)
    if workspace.user_id == user.id:
        return workspace, lab
    if course_role(db, user, lab.course_id) == "professor":
        return workspace, lab
    raise HTTPException(404, "Workspace not found.")


def workspace_for_professor(db: Session, user: User, workspace_id: int) -> tuple[Workspace, Lab]:
    """Only a professor of its course (for example to run the tests on a student's code)."""
    workspace, lab = workspace_for_viewing(db, user, workspace_id)
    if course_role(db, user, lab.course_id) != "professor":
        raise HTTPException(403, "Only a professor of this course may do this.")
    return workspace, lab


def workspace_for_working(db: Session, user: User, workspace_id: int) -> tuple[Workspace, Lab]:
    """Only the student who owns it may change it, while still enrolled and the lab not archived."""
    workspace = db.get(Workspace, workspace_id)
    if workspace is None or workspace.user_id != user.id:
        raise HTTPException(404, "Workspace not found.")
    lab = db.get(Lab, workspace.lab_id)
    if course_role(db, user, lab.course_id) != "student":
        raise refusal(403, "not_enrolled", NO_LONGER_ENROLLED)
    if lab.archived_at is not None:
        raise refusal(403, "lab_archived", LAB_ARCHIVED)
    return workspace, lab


def section_of_lab(db: Session, lab: Lab, section_id) -> Section | None:
    """A section of the lab, archived or not (professor views of past work)."""
    if section_id is None:
        return None
    if type(section_id) is not int:  # from a WebSocket message it could be anything
        raise HTTPException(400, "section_id must be a number or null.")
    section = db.get(Section, section_id)
    if section is None or section.lab_id != lab.id:
        raise refusal(400, "section_not_in_lab", SECTION_NOT_IN_LAB)
    return section


def section_in_lab(db: Session, lab: Lab, section_id) -> Section | None:
    """A section a student is working in: part of the lab and not archived."""
    section = section_of_lab(db, lab, section_id)
    if section is None:
        return None
    if section.archived_at is not None:
        raise refusal(400, "section_archived", SECTION_ARCHIVED)
    return section


def lab_sections(db: Session, lab_id: int, include_archived: bool = False) -> list[Section]:
    """The lab's sections in order. Archived ones only when asked for (professor views, records)."""
    query = select(Section).where(Section.lab_id == lab_id)
    if not include_archived:
        query = query.where(Section.archived_at.is_(None))
    return list(db.scalars(query.order_by(Section.position, Section.id)))
