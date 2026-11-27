"""The rules in effect for a lab's sections, written into every workspace's log.

When a workspace is created, its workspace_created payload holds the lab's rules at that moment
under "section_rules" (reason "workspace_created"). When a section is created, its title, position,
AI level or tutor code-line limit changes, the sections are reordered, or a section or the lab is
archived or brought back, the server
appends a "section_rules" event to every workspace's own chain (app/event_log.py). Both have the
same shape, the whole lab's rules at that moment:

  {"reason": "workspace_created" | "section_created" | "section_changed" | "sections_reordered"
             | "section_archived" | "section_restored" | "lab_archived" | "lab_restored",
   "lab_archived": bool,
   "sections": [{"id", "title", "position", "ai_level", "tutor_code_line_limit", "archived"}]}

So a reader of a record or an export can see what was allowed at every point of the log. The event
changes no files: replay skips it (app/replay.py, web/src/shared/replay.ts) and so does the
summary (app/summary.py). Logs from before this event existed have no rules before the first one.
"""

from sqlalchemy.orm import Session

from app.access import lab_sections
from app.models import Lab
from app.text_safety import clean_text

EVENT_TYPE = "section_rules"
PAYLOAD_KEY = "section_rules"  # in workspace_created payloads
LEVEL_NAMES = {
    0: "Closed book",
    1: "Assigned materials",
    2: "Course tutor",
    3: "Guided assistant",
    4: "Full assistant",
}


def level_name(level) -> str:
    return LEVEL_NAMES.get(level, "Unknown") if type(level) is int else "Unknown"


def rules_payload(db: Session, lab: Lab, reason: str) -> dict:
    return {
        "reason": reason,
        "lab_archived": lab.archived_at is not None,
        "sections": [
            {
                "id": section.id,
                "title": clean_text(section.title),
                "position": section.position,
                "ai_level": section.ai_level,
                "tutor_code_line_limit": section.tutor_code_line_limit,
                "archived": section.archived_at is not None,
            }
            for section in lab_sections(db, lab.id, include_archived=True)
        ],
    }


def sections_now(db: Session, lab: Lab) -> list[dict]:
    """Every section of the lab as it is now, archived ones included, for records and exports."""
    return [
        {
            "id": section.id,
            "title": section.title,
            "position": section.position,
            "ai_level": section.ai_level,
            "level_name": level_name(section.ai_level),
            "tutor_code_line_limit": section.tutor_code_line_limit,
            "archived": section.archived_at is not None,
        }
        for section in lab_sections(db, lab.id, include_archived=True)
    ]


def rules_history(events: list[dict]) -> list[dict]:
    """The rules recorded in a log, oldest first: from each entry's seq on, these rules held.
    Entries come from workspace_created payloads and section_rules events. Payloads are read
    defensively; a value of the wrong shape is passed through as it is."""
    history = []
    for event in events:
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        if event.get("type") == "workspace_created" and isinstance(payload.get(PAYLOAD_KEY), dict):
            payload = payload[PAYLOAD_KEY]
        elif event.get("type") != EVENT_TYPE:
            continue
        sections = payload.get("sections") if isinstance(payload.get("sections"), list) else []
        history.append(
            {
                "seq": event.get("seq"),
                "server_ts": event.get("server_ts"),
                "reason": payload.get("reason"),
                "lab_archived": payload.get("lab_archived"),
                "sections": [
                    {**s, "level_name": level_name(s.get("ai_level"))} if isinstance(s, dict) else s
                    for s in sections
                ],
            }
        )
    return history
