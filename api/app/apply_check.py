"""Checks that an incoming file-changing event applies to the workspace's current files (H1).

replay.py is lenient on purpose (it must match web/src/shared/replay.ts for every stored log, and an
edit to a missing file starts from ""). Before an event is stored, the server is strict instead, so
every new event can be replayed: a stored log never gets an edit it cannot apply.
"""

from app.files import MAX_FILES
from app.replay import apply_changes


class EventDoesNotApply(ValueError):
    pass


def apply_checked(files: dict[str, str], event_type: str, payload: dict) -> dict[str, str]:
    """Returns the files after the event, or raises EventDoesNotApply."""
    name = payload["file"]
    if event_type == "edit":
        if name not in files:
            raise EventDoesNotApply(f"{name} does not exist")
        try:
            text = apply_changes(files[name], payload["changes"])
        except ValueError as error:  # outside the text, or a surrogate pair cut in half
            raise EventDoesNotApply(str(error)) from error
        return {**files, name: text}
    if event_type == "file_create":
        if name in files:
            raise EventDoesNotApply(f"{name} already exists")
        if len(files) >= MAX_FILES:
            raise EventDoesNotApply(f"a workspace can have at most {MAX_FILES} files")
        return {**files, name: payload.get("content", "")}
    if event_type == "file_delete":
        if name not in files:
            raise EventDoesNotApply(f"{name} does not exist")
        return {other: text for other, text in files.items() if other != name}
    if event_type == "file_rename":
        new_name = payload["new_name"]
        if name not in files:
            raise EventDoesNotApply(f"{name} does not exist")
        if new_name in files:
            raise EventDoesNotApply(f"{new_name} already exists")
        renamed = {other: text for other, text in files.items() if other != name}
        renamed[new_name] = files[name]
        return renamed
    return files


FILE_EVENT_TYPES = {"edit", "file_create", "file_delete", "file_rename"}
