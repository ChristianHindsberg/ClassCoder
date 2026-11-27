"""Signed export bundles: a bundle verifies with only the bundle and the public key; any edit fails."""

import base64
import copy
import json

import pytest
from conftest import FIXTURES_DIR, as_writer, edit, open_workspace
from make_bundle_fixtures import build_fixture_bundle, tamper
from make_bundle_fixtures import test_signing_key as fixture_signing_key

from app.event_log import event_to_dict, list_events
from app.export import build_bundle, public_key_raw, sign_bundle, verify_bundle
from app.models import Workspace


def test_record_and_export_show_the_rules_history(world, db):
    workspace = open_workspace(world.alice, world.lab_id)
    section = world.sections[1]
    world.professor.patch(f"/api/sections/{section['id']}", json={"ai_level": 0})
    for client in (world.alice, world.professor):
        record = client.get(f"/api/workspaces/{workspace['id']}/record").json()
        assert record["chain"]["ok"] is True
        assert [s["ai_level"] for s in record["sections"]] == [0, 0, 2]
        assert {"tutor_code_line_limit", "archived", "level_name"} <= set(record["sections"][0])
        history = record["rules_history"]
        assert [h["reason"] for h in history] == ["workspace_created", "section_changed"]
        assert history[0]["sections"][1]["ai_level"] == 1
        assert history[0]["sections"][1]["level_name"] == "Assigned materials"
        assert history[1]["sections"][1]["ai_level"] == 0
        assert history[1]["seq"] > history[0]["seq"]
        # Server-written rules count for nothing in the summary.
        assert record["summary"]["total"]["active_seconds"] == 0

    bundle = world.alice.get(f"/api/workspaces/{workspace['id']}/export").json()
    assert [h["reason"] for h in bundle["rules_history"]] == ["workspace_created", "section_changed"]
    assert [s["ai_level"] for s in bundle["sections"]] == [0, 0, 2]
    checks = verify_bundle(bundle, public_key_raw())
    assert checks["valid"] is True and checks["owner"] is True

    # The rules are signed: changing them breaks the signature.
    bundle["rules_history"][0]["sections"][1]["ai_level"] = 2
    assert verify_bundle(bundle, public_key_raw())["valid"] is False


def test_bundles_from_before_section_rules_still_verify():
    bundles = FIXTURES_DIR / "bundles"
    old = json.loads((bundles / "before_section_rules.json").read_text(encoding="utf-8"))
    assert "rules_history" not in old and "section_rules" not in old["events"][0]["payload"]
    raw = base64.b64decode((bundles / "public_key.txt").read_text().strip())
    assert verify_bundle(old, raw)["valid"] is True
    current = json.loads((bundles / "valid.json").read_text(encoding="utf-8"))
    assert "section_rules" in current["events"][0]["payload"]
    assert [h["reason"] for h in current["rules_history"]] == ["workspace_created"]
    assert verify_bundle(current, raw)["valid"] is True


BUNDLES = FIXTURES_DIR / "bundles"


def load(name: str) -> dict:
    return json.loads((BUNDLES / name).read_text(encoding="utf-8"))


@pytest.fixture
def public_key() -> bytes:
    return base64.b64decode((BUNDLES / "public_key.txt").read_text().strip())


def test_fixture_key_matches_the_generator(public_key):
    assert public_key == public_key_raw(fixture_signing_key())


def test_valid_fixture_bundle_verifies(public_key):
    checks = verify_bundle(load("valid.json"), public_key)
    assert checks["valid"] is True
    assert checks == {
        "signature": True,
        "chain": True,
        "chain_head": True,
        "final_files": True,
        "first_bad_seq": None,
        # The fixture predates owner fields in workspace_created, so the check cannot be made.
        "owner": "not recorded",
        # The fixture's rules_history matches the one rebuilt from its events.
        "rules_history": True,
        "valid": True,
    }


def test_tampered_fixture_bundle_fails(public_key):
    checks = verify_bundle(load("tampered.json"), public_key)
    assert checks["valid"] is False
    assert checks["signature"] is False
    assert checks["chain"] is False


def test_fixture_files_are_reproducible(public_key):
    """Regenerating gives the same bundles, so the committed fixtures are not stale."""
    bundle = build_fixture_bundle()
    assert bundle == load("valid.json")
    assert tamper(bundle) == load("tampered.json")


def test_tampered_signature_fails(public_key):
    bundle = load("valid.json")
    signature = bytearray(base64.b64decode(bundle["signature"]))
    signature[0] ^= 1
    bundle["signature"] = base64.b64encode(bytes(signature)).decode()
    checks = verify_bundle(bundle, public_key)
    assert checks["signature"] is False and checks["valid"] is False


def test_missing_or_garbage_signature_fails(public_key):
    bundle = load("valid.json")
    del bundle["signature"]
    assert verify_bundle(bundle, public_key)["valid"] is False
    bundle["signature"] = "not base64!"
    assert verify_bundle(bundle, public_key)["valid"] is False


@pytest.mark.parametrize("position", [0, 4, -1])
def test_removed_event_fails(public_key, position):
    bundle = load("valid.json")
    del bundle["events"][position]
    checks = verify_bundle(bundle, public_key)
    assert checks["valid"] is False
    assert checks["signature"] is False


def test_removed_last_event_fails_even_if_resigned_by_someone_else(public_key):
    """Someone who re-signs an edited bundle with another key cannot pass as this server."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    bundle = load("valid.json")
    del bundle["events"][-1]
    resigned = sign_bundle(bundle, Ed25519PrivateKey.generate())
    assert verify_bundle(resigned, public_key)["signature"] is False


def test_edited_final_files_fails(public_key):
    bundle = load("valid.json")
    bundle["final_files"]["main.py"] = "print('all my own work')\n"
    checks = verify_bundle(bundle, public_key)
    assert checks["final_files"] is False
    assert checks["signature"] is False
    assert checks["valid"] is False


def test_edited_summary_or_student_fails(public_key):
    for change in (
        lambda b: b["summary"]["total"].__setitem__("pastes", 0),
        lambda b: b["student"].__setitem__("name", "Someone Else"),
        lambda b: b.__setitem__("chain_head", "0" * 64),
    ):
        bundle = copy.deepcopy(load("valid.json"))
        change(bundle)
        assert verify_bundle(bundle, public_key)["valid"] is False


def test_wrong_public_key_fails():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    other = public_key_raw(Ed25519PrivateKey.generate())
    assert verify_bundle(load("valid.json"), other)["valid"] is False


def test_export_endpoint_bundle_verifies_with_published_key(world):
    workspace = open_workspace(world.alice, world.lab_id)
    world.alice.post(
        f"/api/workspaces/{workspace['id']}/events",
        json=as_writer(
            workspace["id"],
            {"events": [edit(1, "main.py", 0, 0, "print('hi 🎉')\n", world.sections[0]["id"])]},
        ),
    )
    key = base64.b64decode(world.client().get("/api/export/public-key").json()["public_key"])
    for viewer in (world.alice, world.professor):
        response = viewer.get(f"/api/workspaces/{workspace['id']}/export")
        assert response.status_code == 200
        assert "attachment" in response.headers["content-disposition"]
        bundle = response.json()
        assert verify_bundle(bundle, key)["valid"] is True
        assert bundle["final_files"] == {"main.py": "print('hi 🎉')\n"}
        bundle["events"][1]["payload"]["changes"][0]["text"] = "print('edited')\n"
        assert verify_bundle(bundle, key)["valid"] is False


def test_signing_key_persists_across_restarts(settings):
    from app.export import signing_key

    first = public_key_raw(signing_key())
    signing_key.cache_clear()
    assert public_key_raw(signing_key()) == first
    assert (settings.keys_dir / "export_ed25519.pem").exists()


def test_owner_check_matches_the_browser_rule():
    from app.export import NOT_RECORDED, owner_check

    created = {"type": "workspace_created", "payload": {"files": {}, "user_id": 2, "lab_id": 1}}
    bundle = {"student": {"id": 2}, "lab": {"id": 1}}
    assert owner_check({**bundle, "events": [created]}) is True
    assert owner_check({**bundle, "events": []}) is False
    assert owner_check({**bundle, "events": [{"type": "focus_lost", "payload": {}}, created]}) is False
    old = {"type": "workspace_created", "payload": {"files": {}}}
    assert owner_check({**bundle, "events": [old]}) == NOT_RECORDED


# Ownership recorded in the genesis event and checked on export.


def test_workspace_created_records_the_owner(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    workspace = db.get(Workspace, workspace_id)
    genesis = event_to_dict(list_events(db, workspace_id)[0])
    # The rules in effect are recorded next to the owner (app/section_rules.py).
    rules = genesis["payload"].pop("section_rules")
    assert rules["reason"] == "workspace_created"
    assert genesis["payload"] == {
        "files": {"main.py": ""},
        "user_id": workspace.user_id,
        "lab_id": world.lab_id,
        "course_id": world.course_id,
    }


def test_verify_bundle_checks_the_owner(world, db):
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    workspace = db.get(Workspace, workspace_id)
    bundle = build_bundle(db, workspace)
    checks = verify_bundle(sign_bundle(bundle), public_key_raw())
    assert checks["owner"] is True and checks["valid"] is True
    # Re-signed (by the server key) but claiming another student: the owner check fails.
    moved = sign_bundle({**bundle, "student": {**bundle["student"], "id": bundle["student"]["id"] + 1}})
    checks = verify_bundle(moved, public_key_raw())
    assert checks["owner"] is False and checks["valid"] is False
    moved_lab = sign_bundle({**bundle, "lab": {**bundle["lab"], "id": bundle["lab"]["id"] + 1}})
    assert verify_bundle(moved_lab, public_key_raw())["owner"] is False


def test_old_bundles_without_owner_fields_report_not_recorded():
    import base64
    import json

    from conftest import FIXTURES_DIR

    bundles = FIXTURES_DIR / "bundles"
    raw = base64.b64decode((bundles / "public_key.txt").read_text().strip())
    checks = verify_bundle(json.loads((bundles / "valid.json").read_text(encoding="utf-8")), raw)
    assert checks["owner"] == "not recorded"
    assert checks["valid"] is True


# ---------- Rules_history is rebuilt on verify ----------


def test_a_resigned_bundle_with_edited_rules_history_fails(world):
    workspace = open_workspace(world.alice, world.lab_id)["id"]
    world.professor.patch(f"/api/sections/{world.sections[1]['id']}", json={"ai_level": 0})
    bundle = world.alice.get(f"/api/workspaces/{workspace}/export").json()
    checks = verify_bundle(bundle, public_key_raw())
    assert checks["valid"] is True and checks["rules_history"] is True

    bundle["rules_history"][0]["sections"][1]["ai_level"] = 2
    resigned = sign_bundle(bundle)  # someone holding the key, or a bug that signs the wrong history
    checks = verify_bundle(resigned, public_key_raw())
    assert checks["signature"] is True
    assert checks["rules_history"] is False and checks["valid"] is False

    del bundle["rules_history"]
    old_style = verify_bundle(sign_bundle(bundle), public_key_raw())
    assert old_style["rules_history"] == "not recorded" and old_style["valid"] is True
