"""Signed replay bundles.

The bundle is signed with the server's Ed25519 key over the canonical JSON of every field except
"signature". Anyone with the bundle and the server's public key can check that nothing was changed:
the signature, every event hash, the chain links, the chain head, that replaying the events
gives the final files, and that the log belongs to the student and lab named in the bundle.
web/src/shared/verify.ts does the same checks in the browser.

If an old log cannot be replayed (stored before the server checked every edit), the bundle says so
instead of failing: "replay_ok" is false, "replay_error" says why, and "final_files" are the files
rebuilt from the last workspace_created or resync event, or null if even that fails. Verification
then reports final_files as not matching, which is the honest answer for such a log.

Owner check: workspace_created payloads include "user_id", "lab_id" and "course_id" (added after
version 1 bundles were first made). "owner" is true if user_id and lab_id match student.id and
lab.id, false if they differ, and "not recorded" for older logs without them.

Section rules: "sections" is every section of the lab as it was at export time (archived ones
too), and "rules_history" lists the rules the log recorded (the workspace_created payload, then
every section_rules event; app/section_rules.py): what
was allowed from each one's seq on. Both are covered by the signature; the events they come from
are also in the chain. Verification also rebuilds rules_history from the bundle's events and
refuses a bundle whose rules_history differs ("rules_history" check: true, false, or "not recorded"
for bundles made before the field existed, which still verify).
"""

import base64
import hashlib
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from sqlalchemy.orm import Session

from app.chain import GENESIS_HASH, canonical_json, format_ts, verify_chain
from app.config import get_settings
from app.event_log import event_to_dict, list_events
from app.models import Course, Lab, User, Workspace
from app.replay import replay, replay_from_last_reset
from app.section_rules import rules_history, sections_now
from app.summary import summarize

BUNDLE_FORMAT = "classcoder-replay-bundle"
BUNDLE_VERSION = 1
KEY_FILE = "export_ed25519.pem"


@lru_cache
def signing_key() -> Ed25519PrivateKey:
    keys_dir: Path = get_settings().keys_dir
    path = keys_dir / KEY_FILE
    if path.exists():
        return serialization.load_pem_private_key(path.read_bytes(), password=None)
    keys_dir.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    path.write_bytes(pem)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return key


def public_key_raw(key: Ed25519PrivateKey | None = None) -> bytes:
    key = key or signing_key()
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def key_id(raw_public: bytes) -> str:
    return hashlib.sha256(raw_public).hexdigest()[:16]


def build_bundle(db: Session, workspace: Workspace) -> dict:
    lab = db.get(Lab, workspace.lab_id)
    course = db.get(Course, lab.course_id)
    student = db.get(User, workspace.user_id)
    events = [event_to_dict(e) for e in list_events(db, workspace.id)]
    replay_ok, replay_error = True, None
    try:
        final_files = replay(events)
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        replay_ok, replay_error = False, str(error)
        try:
            final_files = replay_from_last_reset(events)
        except (ValueError, KeyError, TypeError, AttributeError):
            final_files = None
    return {
        "format": BUNDLE_FORMAT,
        "version": BUNDLE_VERSION,
        "exported_at": format_ts(datetime.now(UTC)),
        "course": {"id": course.id, "name": course.name, "term": course.term},
        "lab": {"id": lab.id, "title": lab.title},
        "student": {"id": student.id, "name": student.name, "email": student.email},
        "workspace_id": workspace.id,
        "sections": sections_now(db, lab),
        "rules_history": rules_history(events),
        "events": events,
        "event_count": len(events),
        "chain_head": events[-1]["hash"] if events else GENESIS_HASH,
        "final_files": final_files,
        "replay_ok": replay_ok,
        "replay_error": replay_error,
        "summary": summarize(events),
        "note": "A replay is evidence of how the code was written, not proof. It shows facts; people judge.",
    }


def sign_bundle(bundle: dict, key: Ed25519PrivateKey | None = None) -> dict:
    key = key or signing_key()
    unsigned = {k: v for k, v in bundle.items() if k != "signature"}
    unsigned["key_id"] = key_id(public_key_raw(key))
    signature = key.sign(canonical_json(unsigned))
    return {**unsigned, "signature": base64.b64encode(signature).decode()}


NOT_RECORDED = "not recorded"


def owner_check(bundle: dict):
    """The first event must be workspace_created (every log starts with it). True when it names the
    bundle's student and lab, "not recorded" when it is from before those fields existed, and False
    otherwise, also for an empty log. checkOwner in web/src/shared/verify.ts uses the same rule."""
    try:
        first = bundle["events"][0]
        payload = first["payload"]
        if first["type"] != "workspace_created":
            return False
        if "user_id" not in payload or "lab_id" not in payload:
            return NOT_RECORDED
        return payload["user_id"] == bundle["student"]["id"] and payload["lab_id"] == bundle["lab"]["id"]
    except (KeyError, IndexError, TypeError):
        return False


def verify_bundle(bundle: dict, raw_public: bytes) -> dict:
    checks = {
        "signature": False,
        "chain": False,
        "chain_head": False,
        "final_files": False,
        "first_bad_seq": None,
        "owner": False,
        "rules_history": NOT_RECORDED,
    }
    try:
        unsigned = {k: v for k, v in bundle.items() if k != "signature"}
        Ed25519PublicKey.from_public_bytes(raw_public).verify(
            base64.b64decode(bundle["signature"]), canonical_json(unsigned)
        )
        checks["signature"] = True
    except (InvalidSignature, KeyError, ValueError, TypeError):
        pass
    try:
        events = bundle["events"]
        chain_ok, bad_seq = verify_chain(events)
        checks["chain"] = chain_ok and len(events) == bundle.get("event_count")
        checks["first_bad_seq"] = bad_seq
        checks["chain_head"] = bundle.get("chain_head") == (events[-1]["hash"] if events else GENESIS_HASH)
        checks["final_files"] = replay(events) == bundle.get("final_files")
    except (KeyError, TypeError, ValueError):
        pass
    checks["owner"] = owner_check(bundle)
    if "rules_history" in bundle:
        try:
            checks["rules_history"] = rules_history(bundle["events"]) == bundle["rules_history"]
        except (KeyError, TypeError, AttributeError):
            checks["rules_history"] = False
    checks["valid"] = (
        all(checks[k] for k in ("signature", "chain", "chain_head", "final_files"))
        and checks["owner"] is not False
        and checks["rules_history"] is not False
    )
    return checks
