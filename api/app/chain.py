"""Hash chain over a workspace's events.

Format version 1. Each event's hash is SHA-256 over the canonical JSON of:
  {"v": 1, "workspace_id", "seq", "section_id", "client_ts", "server_ts", "type", "payload", "prev_hash"}
Canonical JSON: keys sorted, separators "," and ":", UTF-8, no ASCII escaping.
server_ts is written as UTC "YYYY-MM-DDTHH:MM:SS.ffffffZ". The first event's prev_hash is 64 zeros.
Payloads hold only strings, integers, booleans, null, lists and objects (no floats), so the same
bytes come out of Python and of the browser's JSON.stringify. Integers stay within JavaScript's safe
range (+-(2**53 - 1)) and object keys are ASCII, so numbers and key order match in both languages.
Never change this without bumping
the version. web/src/shared/chain.ts must stay identical.
"""

import hashlib
import json
from datetime import UTC, datetime

HASH_VERSION = 1
GENESIS_HASH = "0" * 64
MAX_SAFE_INTEGER = 2**53 - 1


def canonical_json(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def format_ts(moment: datetime) -> str:
    if moment.tzinfo is None:  # SQLite returns naive datetimes; they are stored in UTC
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def event_hash(*, workspace_id, seq, section_id, client_ts, server_ts: str, type, payload, prev_hash) -> str:
    body = {
        "v": HASH_VERSION,
        "workspace_id": workspace_id,
        "seq": seq,
        "section_id": section_id,
        "client_ts": client_ts,
        "server_ts": server_ts,
        "type": type,
        "payload": payload,
        "prev_hash": prev_hash,
    }
    return hashlib.sha256(canonical_json(body)).hexdigest()


def check_json_safe(value, path: str = "payload") -> None:
    """Reject values that would not hash the same in Python and in the browser."""
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int):
        if abs(value) > MAX_SAFE_INTEGER:
            raise ValueError(f"{path}: number is too large")
        return
    if isinstance(value, float):
        raise ValueError(f"{path}: decimal numbers are not allowed in events")
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as error:
            raise ValueError(f"{path}: text is not valid Unicode") from error
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            check_json_safe(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or not key.isascii():
                raise ValueError(f"{path}: keys must be ASCII text")
            check_json_safe(item, f"{path}.{key}")
        return
    raise ValueError(f"{path}: unsupported value")


def verify_chain(events: list[dict]) -> tuple[bool, int | None]:
    """events: dicts with workspace_id, seq, section_id, client_ts, server_ts (str), type, payload,
    prev_hash and hash, sorted by seq. Returns (ok, first bad seq)."""
    expected_prev = GENESIS_HASH
    for position, event in enumerate(events, start=1):
        if event["seq"] != position or event["prev_hash"] != expected_prev:
            return False, event["seq"]
        recomputed = event_hash(
            workspace_id=event["workspace_id"],
            seq=event["seq"],
            section_id=event["section_id"],
            client_ts=event["client_ts"],
            server_ts=event["server_ts"],
            type=event["type"],
            payload=event["payload"],
            prev_hash=event["prev_hash"],
        )
        if recomputed != event["hash"]:
            return False, event["seq"]
        expected_prev = event["hash"]
    return True, None
