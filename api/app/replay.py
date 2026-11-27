"""Rebuild a workspace's files from its events. web/src/shared/replay.ts must stay identical.

Event types that change files:
  workspace_created {files}                         start state
  edit {file, changes: [{offset, length, text}]}    one Monaco change event; offsets refer to the
                                                    text before the event, so they apply end first
  file_create {file, content}
  file_delete {file}
  file_rename {file, new_name}
  resync {files}                                    server reset to the autosaved files (flagged)
Every other type leaves the files alone, among them section_rules (the rules in effect, written
by the server; app/section_rules.py) and password_reset (app/event_log.py).

Offsets and lengths count UTF-16 code units, the way JavaScript strings and Monaco count them, so an
emoji is 2 long. Python strings count code points, so edits are applied to the UTF-16 encoding.
Changes in one event are applied from the highest offset down; changes with the same offset keep
their order in the list (a stable sort). An edit to a file that does not exist yet starts from "".
A change outside the text, or one that splits an emoji in half, is an error.
"""

UTF16 = "utf-16-le"


def apply_changes(text: str, changes: list[dict]) -> str:
    units = text.encode(UTF16)
    for change in sorted(changes, key=lambda c: c["offset"], reverse=True):
        start = change["offset"] * 2
        end = start + change["length"] * 2
        if change["offset"] < 0 or change["length"] < 0 or end > len(units):
            where = f"change at {change['offset']} of length {change['length']}"
            raise ValueError(f"{where} is outside a text of length {len(units) // 2}")
        units = units[:start] + change["text"].encode(UTF16) + units[end:]
    # A strict decode fails if a change cut a surrogate pair in half.
    return units.decode(UTF16)


def apply_event(files: dict[str, str], event_type: str, payload: dict) -> dict[str, str]:
    if event_type in ("workspace_created", "resync"):
        return dict(payload["files"])
    if event_type == "edit":
        updated = dict(files)
        updated[payload["file"]] = apply_changes(files.get(payload["file"], ""), payload["changes"])
        return updated
    if event_type == "file_create":
        return {**files, payload["file"]: payload.get("content", "")}
    if event_type == "file_delete":
        return {name: text for name, text in files.items() if name != payload["file"]}
    if event_type == "file_rename":
        updated = {name: text for name, text in files.items() if name != payload["file"]}
        updated[payload["new_name"]] = files.get(payload["file"], "")
        return updated
    return files


def replay(events: list[dict], up_to_seq: int | None = None) -> dict[str, str]:
    files: dict[str, str] = {}
    for event in events:
        if up_to_seq is not None and event["seq"] > up_to_seq:
            break
        files = apply_event(files, event["type"], event["payload"])
    return files


def replay_from_last_reset(events: list[dict]) -> dict[str, str]:
    """Same result as replay() for a valid log, but starts at the last workspace_created or resync
    event, so one broken edit before a resync does not make every later replay fail."""
    start = 0
    for index, event in enumerate(events):
        if event["type"] in ("workspace_created", "resync"):
            start = index
    return replay(events[start:])
