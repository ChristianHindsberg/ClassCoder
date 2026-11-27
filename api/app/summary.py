"""Facts about a workspace's event log. Counts only, never a judgement or a score.

Old logs may hold payloads from before the server checked them, so nothing here trusts a payload:
a value of the wrong type is skipped, the summary never raises and no count goes below zero.
"""

from datetime import datetime

from app.event_log import CLIENT_EVENT_TYPES

# A gap between two events longer than this is treated as the student being away.
ACTIVE_GAP_SECONDS = 60
# Written by the server when a professor changes the rules or a password is reset, not by anything
# the student did, so they count for nothing and do not split or join the student's active time.
SKIPPED_TYPES = {"section_rules", "password_reset"}


def _parse(ts) -> datetime | None:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return None


def _empty(section_id):
    return {
        "section_id": section_id,
        "active_seconds": 0,
        "runs": 0,
        "test_runs": 0,
        "pastes": 0,
        "paste_chars": 0,
        "ai_questions": 0,
        "material_views": 0,
    }


def paste_length(payload: dict) -> int:
    """UTF-16 length, the way the browser counts. The server sets "length" on every new paste."""
    length = payload.get("length")
    if type(length) is int and length >= 0:
        return length
    content = payload.get("content")
    if isinstance(content, str):
        return len(content.encode("utf-16-le", "surrogatepass")) // 2
    return 0


def summarize(events: list[dict]) -> dict:
    """events: dicts as returned by event_log.event_to_dict, sorted by seq.

    Each event counts in the bucket of its section_id. An event the server wrote without a section
    (resync, submit and the like; anything not in CLIENT_EVENT_TYPES) counts in the last section an
    earlier event named, because the student was still there. Client events keep their own
    section_id, null included."""
    sections: dict = {}

    def bucket(section_id):
        if not (section_id is None or type(section_id) is int):
            section_id = None
        if section_id not in sections:
            sections[section_id] = _empty(section_id)
        return sections[section_id]

    previous = None
    previous_section = None
    previous_time = None
    last_known_section = None
    for event in events:
        if event.get("type") in SKIPPED_TYPES:
            continue
        section_id = event.get("section_id")
        if not (section_id is None or type(section_id) is int):
            section_id = None
        if section_id is None and event.get("type") not in CLIENT_EVENT_TYPES:
            section_id = last_known_section
        if section_id is not None:
            last_known_section = section_id
        current = bucket(section_id)
        moment = _parse(event.get("server_ts"))
        if previous is not None and previous.get("type") != "focus_lost" and moment and previous_time:
            gap = (moment - previous_time).total_seconds()
            if 0 <= gap <= ACTIVE_GAP_SECONDS:
                bucket(previous_section)["active_seconds"] += int(round(gap))
        payload = event.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        kind = event.get("type")
        if kind == "run":
            current["runs"] += 1
        elif kind == "test_run":
            current["test_runs"] += 1
        elif kind == "paste" and payload.get("external") is True:
            current["pastes"] += 1
            current["paste_chars"] += paste_length(payload)
        elif kind == "tutor_question":
            current["ai_questions"] += 1
        elif kind == "material_view":
            current["material_views"] += 1
        previous = event
        previous_section = section_id
        previous_time = moment or previous_time

    total = _empty(None)
    for numbers in sections.values():
        for key in total:
            if key != "section_id":
                total[key] += numbers[key]
    del total["section_id"]
    return {
        "total": total,
        "sections": sorted(sections.values(), key=lambda s: (s["section_id"] is None, s["section_id"] or 0)),
    }
