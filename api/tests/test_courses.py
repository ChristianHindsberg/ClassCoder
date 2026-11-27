"""Courses, sections, materials and section rules: what professors manage and who may see what."""

import io

import pytest
from conftest import PASSWORD, accept_invite, as_writer, edit, open_workspace, upload
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from sqlalchemy import select

from app.chain import verify_chain
from app.event_log import event_to_dict, list_events
from app.models import Material
from app.replay import replay
from app.tutor.embeddings import HashingEmbedder
from app.tutor.materials import NO_TEXT, NO_TEXT_IN_PDF, ingest, ingest_warning

# Materials with no text


def test_material_with_no_text_gives_a_warning(world, db, tmp_path):
    blank = PdfWriter()
    blank.add_blank_page(width=200, height=200)
    path = tmp_path / "scanned.pdf"
    with path.open("wb") as handle:
        blank.write(handle)
    material = Material(
        section_id=world.sections[1]["id"], filename="scanned.pdf", kind="pdf", storage_path=str(path)
    )
    db.add(material)
    db.flush()
    count = ingest(db, material, path, HashingEmbedder())
    db.rollback()
    assert count == 0
    assert ingest_warning("pdf", count) == NO_TEXT_IN_PDF
    assert ingest_warning("markdown", 0) == NO_TEXT
    assert ingest_warning("pdf", 3) is None


def stored(db, workspace_id: int) -> list[dict]:
    db.expire_all()
    return [event_to_dict(e) for e in list_events(db, workspace_id)]


def rules_events(db, workspace_id: int) -> list[dict]:
    """The rules recorded in the log, as {"seq", "payload"}: the ones in the workspace_created
    payload, then every section_rules event."""
    found = []
    for event in stored(db, workspace_id):
        if event["type"] == "workspace_created":
            found.append({"seq": event["seq"], "payload": event["payload"]["section_rules"]})
        elif event["type"] == "section_rules":
            assert event["section_id"] is None and event["client_ts"] is None
            found.append({"seq": event["seq"], "payload": event["payload"]})
    return found


def levels(event: dict) -> dict:
    return {
        s["id"]: (s["ai_level"], s["tutor_code_line_limit"], s["archived"])
        for s in event["payload"]["sections"]
    }


def send(client: TestClient, workspace_id: int, events: list[dict]):
    return client.post(
        f"/api/workspaces/{workspace_id}/events", json=as_writer(workspace_id, {"events": events})
    )


# ---------- Rules in effect ----------


def test_new_workspace_records_the_rules_in_effect(world, db):
    workspace = open_workspace(world.alice, world.lab_id)
    events = stored(db, workspace["id"])
    assert [e["type"] for e in events] == ["workspace_created"]
    # The owner fields are still there next to the rules.
    assert {"files", "user_id", "lab_id", "course_id", "section_rules"} <= set(events[0]["payload"])
    rules = rules_events(db, workspace["id"])[0]
    assert rules["payload"]["reason"] == "workspace_created"
    assert rules["payload"]["lab_archived"] is False
    assert levels(rules) == {s["id"]: (s["ai_level"], 3, False) for s in world.sections}
    assert [s["title"] for s in rules["payload"]["sections"]] == ["Part 0", "Part 1", "Part 2"]
    assert verify_chain(events) == (True, None)
    assert replay(events) == {"main.py": ""}


def test_changing_a_level_or_limit_is_appended_to_every_workspace(world, db):
    alice = open_workspace(world.alice, world.lab_id)
    bob = open_workspace(world.bob, world.lab_id)
    assert send(world.alice, alice["id"], [edit(1, "main.py", 0, 0, "print(1)\n")]).status_code == 200
    section = world.sections[0]

    response = world.professor.patch(
        f"/api/sections/{section['id']}", json={"ai_level": 2, "tutor_code_line_limit": 5}
    )
    assert response.status_code == 200, response.text
    for workspace in (alice, bob):
        history = rules_events(db, workspace["id"])
        assert len(history) == 2
        assert history[-1]["payload"]["reason"] == "section_changed"
        assert levels(history[-1])[section["id"]] == (2, 5, False)
        assert verify_chain(stored(db, workspace["id"])) == (True, None)
    # The rules event changes no files and does not move the client's numbering.
    assert replay(stored(db, alice["id"])) == {"main.py": "print(1)\n"}
    assert send(world.alice, alice["id"], [edit(2, "main.py", 8, 0, "# ok")]).status_code == 200

    # Prompt and same-value changes are not rule changes: no event. (A title is in the recorded
    # rules, so a title change is one: see the section move tests below.)
    world.professor.patch(f"/api/sections/{section['id']}", json={"prompt": "New"})
    world.professor.patch(f"/api/sections/{section['id']}", json={"ai_level": 2, "tutor_code_line_limit": 5})
    assert len(rules_events(db, alice["id"])) == 2

    # A new section is a rule change too.
    created = world.professor.post(
        f"/api/labs/{world.lab_id}/sections", json={"title": "Extra", "ai_level": 1}
    )
    assert created.status_code == 200
    last = rules_events(db, bob["id"])[-1]
    assert last["payload"]["reason"] == "section_created"
    assert levels(last)[created.json()["id"]] == (1, 3, False)


# ---------- Archiving ----------


def test_archived_section_is_hidden_from_students_and_takes_no_work(world, db):
    workspace = open_workspace(world.alice, world.lab_id)
    section = world.sections[2]
    response = world.professor.patch(f"/api/sections/{section['id']}", json={"archived": True})
    assert response.status_code == 200 and response.json()["archived"] is True
    assert rules_events(db, workspace["id"])[-1]["payload"]["reason"] == "section_archived"
    assert levels(rules_events(db, workspace["id"])[-1])[section["id"]] == (2, 3, True)

    student_lab = world.alice.get(f"/api/labs/{world.lab_id}").json()
    assert section["id"] not in [s["id"] for s in student_lab["sections"]]
    professor_lab = world.professor.get(f"/api/labs/{world.lab_id}").json()
    assert [s["archived"] for s in professor_lab["sections"]] == [False, False, True]

    material = world.materials[2]["id"]
    assert world.alice.get(f"/api/materials/{material}/text").status_code == 404
    assert world.professor.get(f"/api/materials/{material}/text").status_code == 200
    tutor = world.alice.post(
        f"/api/workspaces/{workspace['id']}/tutor",
        json={"section_id": section["id"], "question": "What is a loop?"},
    )
    assert tutor.status_code == 400
    # Keystrokes from a tab still in the archived section are recorded, not lost (L2)...
    kept = send(world.alice, workspace["id"], [edit(1, "main.py", 0, 0, "x", section_id=section["id"])])
    assert kept.status_code == 200
    # ...but new runs, tests and tutor questions there are refused.
    run = world.alice.post(f"/api/workspaces/{workspace['id']}/tests/run", json={"section_id": section["id"]})
    assert run.status_code == 400

    # Professors still see it in records; restoring brings it back and is recorded.
    record = world.professor.get(f"/api/workspaces/{workspace['id']}/record").json()
    assert [s["archived"] for s in record["sections"]] == [False, False, True]
    world.professor.patch(f"/api/sections/{section['id']}", json={"archived": False})
    assert rules_events(db, workspace["id"])[-1]["payload"]["reason"] == "section_restored"
    assert section["id"] in [s["id"] for s in world.alice.get(f"/api/labs/{world.lab_id}").json()["sections"]]


def test_archived_lab_is_hidden_from_students_and_refuses_work(world, db):
    workspace = open_workspace(world.alice, world.lab_id)
    response = world.professor.patch(f"/api/labs/{world.lab_id}", json={"archived": True})
    assert response.status_code == 200 and response.json()["archived"] is True
    last = rules_events(db, workspace["id"])[-1]
    assert last["payload"]["reason"] == "lab_archived" and last["payload"]["lab_archived"] is True

    assert world.alice.get(f"/api/courses/{world.course_id}").json()["labs"] == []
    assert [
        lab["archived"] for lab in world.professor.get(f"/api/courses/{world.course_id}").json()["labs"]
    ] == [True]
    # Alice has work here and is told why it is read-only; Bob never opened it and sees nothing.
    for url in (f"/api/labs/{world.lab_id}", f"/api/labs/{world.lab_id}/workspace"):
        page = world.alice.get(url)
        assert page.status_code == 403 and page.json()["detail"]["reason"] == "lab_archived"
    assert world.bob.get(f"/api/labs/{world.lab_id}").status_code == 404
    assert world.bob.get(f"/api/labs/{world.lab_id}/workspace").status_code == 404
    refused = send(world.alice, workspace["id"], [edit(1, "main.py", 0, 0, "x")])
    assert refused.status_code == 403
    assert world.alice.post(f"/api/workspaces/{workspace['id']}/submit", json={}).status_code == 403
    # The student keeps seeing and exporting their own record; professors see the lab.
    assert world.alice.get(f"/api/workspaces/{workspace['id']}/record").status_code == 200
    assert world.alice.get(f"/api/workspaces/{workspace['id']}/export").status_code == 200
    assert world.professor.get(f"/api/labs/{world.lab_id}").status_code == 200
    assert world.professor.get(f"/api/labs/{world.lab_id}/dashboard").status_code == 200

    world.professor.patch(f"/api/labs/{world.lab_id}", json={"archived": False})
    assert rules_events(db, workspace["id"])[-1]["payload"]["reason"] == "lab_restored"
    assert world.alice.get(f"/api/labs/{world.lab_id}").status_code == 200


# ---------- Section order ----------


def test_moving_a_section_keeps_positions_unique(world):
    first, second, third = (s["id"] for s in world.sections)

    def order():
        sections = world.professor.get(f"/api/labs/{world.lab_id}").json()["sections"]
        return [(s["id"], s["position"]) for s in sections]

    assert world.professor.patch(f"/api/sections/{third}", json={"position": 1}).status_code == 200
    assert order() == [(third, 1), (first, 2), (second, 3)]
    assert world.professor.patch(f"/api/sections/{third}", json={"position": 99}).status_code == 200
    assert order() == [(first, 1), (second, 2), (third, 3)]
    assert world.professor.patch(f"/api/sections/{first}", json={"position": 0}).status_code == 422

    response = world.professor.put(
        f"/api/labs/{world.lab_id}/sections/order", json={"section_ids": [second, third, first]}
    )
    assert response.status_code == 200
    assert [s["id"] for s in response.json()] == [second, third, first]
    assert order() == [(second, 1), (third, 2), (first, 3)]
    for bad in ([second, third], [second, third, first, first], [second, third, 999]):
        assert (
            world.professor.put(
                f"/api/labs/{world.lab_id}/sections/order", json={"section_ids": bad}
            ).status_code
            == 400
        )
    assert (
        world.alice.put(f"/api/labs/{world.lab_id}/sections/order", json={"section_ids": [first]}).status_code
        == 403
    )


# ---------- Course administration ----------


def test_professor_edits_course_name_and_term(world):
    url = f"/api/courses/{world.course_id}"
    response = world.professor.patch(url, json={"name": " Intro Python II ", "term": "Winter 2027"})
    assert response.status_code == 200
    assert response.json() == {
        "id": world.course_id,
        "name": "Intro Python II",
        "term": "Winter 2027",
        "role": "professor",
    }
    assert world.alice.get(url).json()["name"] == "Intro Python II"
    assert world.professor.patch(url, json={"name": ""}).status_code == 422
    assert world.alice.patch(url, json={"name": "Mine"}).status_code == 403
    assert world.other_professor.patch(url, json={"name": "Mine"}).status_code == 404


def test_removed_student_keeps_their_record_but_cannot_work(world, db):
    workspace = open_workspace(world.alice, world.lab_id)
    assert send(world.alice, workspace["id"], [edit(1, "main.py", 0, 0, "print(1)\n")]).status_code == 200
    alice_id = world.alice.get("/api/auth/me").json()["id"]
    url = f"/api/courses/{world.course_id}/students/{alice_id}"
    assert world.bob.delete(url).status_code == 403
    assert world.other_professor.delete(url).status_code == 404
    assert world.professor.delete(url).status_code == 200
    assert world.professor.delete(url).status_code == 404  # already removed

    names = [s["name"] for s in world.professor.get(f"/api/courses/{world.course_id}/students").json()]
    assert names == ["Bob Student"]
    assert world.alice.get("/api/courses").json() == []
    assert world.alice.get(f"/api/courses/{world.course_id}").status_code == 404
    lab_page = world.alice.get(f"/api/labs/{world.lab_id}")
    assert lab_page.status_code == 403 and lab_page.json()["detail"]["reason"] == "not_enrolled"
    refused = send(world.alice, workspace["id"], [edit(2, "main.py", 9, 0, "x")])
    assert refused.status_code == 403 and "no longer enrolled" in refused.json()["detail"]["message"]
    # Nothing was deleted: the student and the professor still see the whole record.
    for client in (world.alice, world.professor):
        record = client.get(f"/api/workspaces/{workspace['id']}/record")
        assert record.status_code == 200 and record.json()["chain"]["ok"] is True
    assert replay(stored(db, workspace["id"])) == {"main.py": "print(1)\n"}

    # Professors cannot be removed this way.
    professor_id = world.professor.get("/api/auth/me").json()["id"]
    assert (
        world.professor.delete(f"/api/courses/{world.course_id}/students/{professor_id}").status_code == 404
    )

    # A new invite brings the student back to the same workspace.
    token = world.professor.post(
        f"/api/courses/{world.course_id}/invites", json={"emails": ["zelda.quixote@example.edu"]}
    ).json()[0]["token"]
    back = world.alice.post(
        f"/api/invites/{token}/accept", json={"name": "Zelda Quixote", "password": PASSWORD}
    )
    assert back.status_code == 200
    again = open_workspace(world.alice, world.lab_id)
    assert again["id"] == workspace["id"]


def test_professor_invites_a_co_professor(world, db):
    url = f"/api/courses/{world.course_id}/invites"
    assert world.alice.post(url, json={"emails": ["x@example.edu"], "role": "professor"}).status_code == 403
    assert world.professor.post(url, json={"emails": ["x@example.edu"], "role": "admin"}).status_code == 422
    refused = world.professor.post(url, json={"emails": ["bob@example.edu"], "role": "professor"})
    assert refused.status_code == 400

    invite = world.professor.post(url, json={"emails": ["co@example.edu"], "role": "professor"}).json()[0]
    assert invite["role"] == "professor"
    co = world.client()
    assert co.get(f"/api/invites/{invite['token']}").json()["role"] == "professor"
    accepted = co.post(
        f"/api/invites/{invite['token']}/accept", json={"name": "Co Prof", "password": PASSWORD}
    )
    assert accepted.status_code == 200 and accepted.json()["role"] == "professor"
    assert co.get(f"/api/courses/{world.course_id}").json()["role"] == "professor"
    assert co.patch(f"/api/labs/{world.lab_id}", json={"title": "Lab One"}).status_code == 200
    professors = world.professor.get(f"/api/courses/{world.course_id}/professors").json()
    assert sorted(p["name"] for p in professors) == ["Co Prof", "Professor Plum"]
    assert world.alice.get(f"/api/courses/{world.course_id}/professors").status_code == 403

    # An existing account keeps its own role and joins as a professor of this course.
    invite = world.professor.post(url, json={"emails": ["other@example.edu"], "role": "professor"}).json()[0]
    joined = world.other_professor.post(
        f"/api/invites/{invite['token']}/accept", json={"name": "ignored", "password": PASSWORD}
    )
    assert joined.status_code == 200
    assert world.other_professor.get(f"/api/courses/{world.course_id}").json()["role"] == "professor"


# ---------- Uploads and the retention notice ----------


def test_upload_without_text_warns_the_professor(world):
    section_id = world.sections[1]["id"]
    empty = world.professor.post(
        f"/api/sections/{section_id}/materials",
        files={"file": ("blank.md", io.BytesIO(b"   \n"), "text/markdown")},
    )
    assert empty.status_code == 200
    assert empty.json()["chunks"] == 0 and "tutor cannot use it" in empty.json()["warning"]
    good = world.professor.post(
        f"/api/sections/{section_id}/materials",
        files={"file": ("ok.md", io.BytesIO(b"# A\nText.\n"), "text/markdown")},
    )
    assert good.json()["warning"] is None and good.json()["chunks"] >= 1


def test_professor_only_routes_reject_students(world):
    lab_id = world.lab_id
    section_id = world.sections[0]["id"]
    attempts = [
        ("post", "/api/courses", {"name": "Mine", "term": "Now"}),
        ("post", f"/api/courses/{world.course_id}/invites", {"emails": ["friend@example.edu"]}),
        ("get", f"/api/courses/{world.course_id}/invites", None),
        ("get", f"/api/courses/{world.course_id}/students", None),
        ("post", f"/api/courses/{world.course_id}/labs", {"title": "Extra"}),
        ("patch", f"/api/labs/{lab_id}", {"title": "Renamed"}),
        ("post", f"/api/labs/{lab_id}/sections", {"title": "Extra", "ai_level": 2}),
        ("patch", f"/api/sections/{section_id}", {"ai_level": 2}),
        ("post", f"/api/sections/{section_id}/tests", {"name": "t", "kind": "io"}),
        ("delete", f"/api/materials/{world.materials[1]['id']}", None),
        ("get", f"/api/labs/{lab_id}/dashboard", None),
    ]
    for method, url, body in attempts:
        kwargs = {"json": body} if body is not None else {}
        response = getattr(world.alice, method)(url, **kwargs)
        assert response.status_code == 403, (method, url, response.status_code)
    assert upload(world.alice, section_id, "mine.md", "# hi").status_code == 403


def test_outsiders_cannot_see_the_course(world):
    for outsider in (world.admin, world.other_professor):
        assert outsider.get(f"/api/courses/{world.course_id}").status_code == 404
        assert outsider.get(f"/api/labs/{world.lab_id}").status_code == 404
        assert outsider.get(f"/api/labs/{world.lab_id}/dashboard").status_code == 404
    assert TestClient(world.app).get(f"/api/labs/{world.lab_id}").status_code == 401


@pytest.mark.parametrize("level", [3, 4, -1])
def test_only_levels_0_to_2(world, level):
    create = world.professor.post(
        f"/api/labs/{world.lab_id}/sections", json={"title": "Later", "ai_level": level}
    )
    assert create.status_code == 400
    update = world.professor.patch(f"/api/sections/{world.sections[0]['id']}", json={"ai_level": level})
    assert update.status_code == 400


def test_section_has_prompt_level_and_code_limit(world):
    section = world.professor.post(
        f"/api/labs/{world.lab_id}/sections",
        json={"title": "Part 4", "prompt": "Print a table.", "ai_level": 2, "tutor_code_line_limit": 1},
    ).json()
    assert (section["prompt"], section["ai_level"], section["tutor_code_line_limit"]) == (
        "Print a table.",
        2,
        1,
    )
    assert section["position"] == 4
    assert world.sections[0]["tutor_code_line_limit"] == 3  # default


def test_materials_are_chunked_on_upload(world):
    assert world.materials[1]["chunks"] == 2  # two Markdown headings
    response = world.professor.get(f"/api/materials/{world.materials[1]['id']}/text")
    pages = response.json()["pages"]
    assert [p["page"] for p in pages] == [1, 2]
    assert "for loop" in pages[0]["text"]
    assert upload(world.professor, world.sections[0]["id"], "virus.exe", "MZ").status_code == 400


def test_student_sees_badge_and_materials_by_level(world):
    lab = world.alice.get(f"/api/labs/{world.lab_id}").json()
    assert lab["role"] == "student"
    by_level = {s["ai_level"]: s for s in lab["sections"]}
    assert by_level[0]["level_name"] == "Closed book"
    assert by_level[1]["level_name"] == "Assigned materials"
    assert by_level[2]["level_name"] == "Course tutor"
    assert by_level[0]["materials"] == []
    assert [m["filename"] for m in by_level[1]["materials"]] == ["notes-1.md"]
    assert [m["filename"] for m in by_level[2]["materials"]] == ["notes-2.md"]

    closed = world.materials[0]["id"]
    assert world.alice.get(f"/api/materials/{closed}/file").status_code == 403
    assert world.alice.get(f"/api/materials/{closed}/text").status_code == 403
    for level in (1, 2):
        material = world.materials[level]["id"]
        response = world.alice.get(f"/api/materials/{material}/file")
        assert response.status_code == 200
        assert "for loop" in response.text
        assert world.alice.get(f"/api/materials/{material}/text").status_code == 200

    # The professor still sees the closed-book section's materials.
    professor_view = world.professor.get(f"/api/labs/{world.lab_id}").json()
    assert professor_view["sections"][0]["materials"][0]["filename"] == "notes-0.md"
    assert world.professor.get(f"/api/materials/{closed}/file").status_code == 200


def test_changing_level_changes_what_the_student_sees(world):
    closed = world.sections[0]["id"]
    world.professor.patch(f"/api/sections/{closed}", json={"ai_level": 1})
    lab = world.alice.get(f"/api/labs/{world.lab_id}").json()
    assert [m["filename"] for m in lab["sections"][0]["materials"]] == ["notes-0.md"]


def test_outsiders_cannot_fetch_materials(world):
    material = world.materials[1]["id"]
    for outsider in (world.admin, world.other_professor):
        assert outsider.get(f"/api/materials/{material}/file").status_code == 404


def test_students_see_pytest_code_but_nothing_more(world):
    # Students may see pytest code: its assertions show up in the test output anyway.
    section_id = world.sections[0]["id"]
    world.professor.post(
        f"/api/sections/{section_id}/tests",
        json={"name": "hidden", "kind": "pytest", "pytest_code": "def test_x(): pass"},
    )
    tests = world.alice.get(f"/api/labs/{world.lab_id}").json()["sections"][0]["tests"]
    assert tests == [
        {"id": tests[0]["id"], "name": "hidden", "kind": "pytest", "pytest_code": "def test_x(): pass"}
    ]


def test_a_student_cannot_read_another_students_work(world):
    workspace = open_workspace(world.alice, world.lab_id)
    world.alice.post(
        f"/api/workspaces/{workspace['id']}/events",
        json=as_writer(workspace["id"], {"events": [edit(1, "main.py", 0, 0, "secret = 1\n")]}),
    )
    workspace_id = workspace["id"]
    reads = [
        ("get", f"/api/workspaces/{workspace_id}/record", None),
        ("get", f"/api/workspaces/{workspace_id}/export", None),
        ("get", f"/api/workspaces/{workspace_id}/tutor", None),
    ]
    writes = [
        # With Alice's real writer_session: the token alone does not let anyone else in.
        (
            "put",
            f"/api/workspaces/{workspace_id}/files",
            as_writer(workspace_id, {"files": {"main.py": "x"}}),
        ),
        (
            "post",
            f"/api/workspaces/{workspace_id}/events",
            as_writer(workspace_id, {"events": [edit(1, "main.py", 0, 0, "x")]}),
        ),
        ("post", f"/api/workspaces/{workspace_id}/submit", {}),
        ("post", f"/api/workspaces/{workspace_id}/tests/run", {"section_id": world.sections[0]["id"]}),
        (
            "post",
            f"/api/workspaces/{workspace_id}/tutor",
            {"section_id": world.sections[2]["id"], "question": "hi"},
        ),
    ]
    for outsider in (world.bob, world.admin, world.other_professor):
        for method, url, body in reads + writes:
            kwargs = {"json": body} if body is not None else {}
            response = getattr(outsider, method)(url, **kwargs)
            assert response.status_code == 404, (method, url, response.status_code)
    # Even the professor cannot write to the student's workspace or log.
    for method, url, body in writes:
        assert getattr(world.professor, method)(url, json=body).status_code == 404
    # Bob's own workspace is a different one.
    assert open_workspace(world.bob, world.lab_id)["id"] != workspace_id


def test_transparency_student_sees_what_the_professor_sees(world):
    workspace = open_workspace(world.alice, world.lab_id)
    world.alice.post(
        f"/api/workspaces/{workspace['id']}/events",
        json=as_writer(
            workspace["id"],
            {
                "events": [
                    edit(1, "main.py", 0, 0, "x = 1\n"),
                    {
                        "client_seq": 2,
                        "type": "paste",
                        "payload": {"file": "main.py", "content": "y = 2\n", "length": 6, "external": True},
                    },
                ]
            },
        ),
    )
    student_view = world.alice.get(f"/api/workspaces/{workspace['id']}/record").json()
    professor_view = world.professor.get(f"/api/workspaces/{workspace['id']}/record").json()
    assert student_view == professor_view
    assert student_view["summary"]["total"]["pastes"] == 1


def test_professors_cannot_open_a_student_workspace_for_themselves(world):
    assert world.professor.get(f"/api/labs/{world.lab_id}/workspace").status_code == 403


def test_new_student_after_invite_has_no_access_to_other_courses(world):
    other_course = world.other_professor.post("/api/courses", json={"name": "Other", "term": "T"}).json()
    newcomer = accept_invite(world.app, world.professor, world.course_id, "new@example.edu", "New")
    assert newcomer.get(f"/api/courses/{other_course['id']}").status_code == 404


def test_material_text_with_nul_is_cleaned(world, db):
    from conftest import upload

    from app.models import MaterialChunk

    response = upload(world.professor, world.sections[1]["id"], "nul.md", "# Title\nbad\x00byte here\n")
    assert response.status_code == 200, response.text
    db.expire_all()
    chunks = list(db.scalars(select(MaterialChunk).where(MaterialChunk.material_id == response.json()["id"])))
    assert chunks and all("\x00" not in c.text for c in chunks)


# Materials


def test_material_upload_errors_are_generic_and_leave_no_file(world, settings):
    section_id = world.sections[1]["id"]
    folder = settings.materials_dir / str(section_id)
    before = set(folder.iterdir()) if folder.exists() else set()
    response = upload(world.professor, section_id, "broken.pdf", "this is not a pdf at all")
    assert response.status_code == 400
    assert response.json()["detail"] == "Could not read broken.pdf."
    after = set(folder.iterdir()) if folder.exists() else set()
    assert after == before


def test_material_views_are_logged_for_students_with_a_workspace(world, db):
    material = world.materials[1]
    section_id = world.sections[1]["id"]
    # No workspace yet: the view is allowed but there is nowhere to record it.
    assert world.alice.get(f"/api/materials/{material['id']}/text").status_code == 200
    workspace_id = open_workspace(world.alice, world.lab_id)["id"]
    assert world.alice.get(f"/api/materials/{material['id']}/text").status_code == 200
    assert world.alice.get(f"/api/materials/{material['id']}/file").status_code == 200
    assert world.professor.get(f"/api/materials/{material['id']}/text").status_code == 200
    views = [e for e in stored(db, workspace_id) if e["type"] == "material_view"]
    assert [v["payload"] for v in views] == [
        {"material_id": material["id"], "filename": material["filename"]}
    ] * 2
    assert all(v["section_id"] == section_id for v in views)
    summary = world.alice.get(f"/api/workspaces/{workspace_id}/record").json()["summary"]
    by_section = {s["section_id"]: s for s in summary["sections"]}
    assert by_section[section_id]["material_views"] == 2
    assert summary["total"]["material_views"] == 2


def test_students_see_pytest_code(world):
    section_id = world.sections[0]["id"]
    world.professor.post(
        f"/api/sections/{section_id}/tests",
        json={"name": "pt", "kind": "pytest", "pytest_code": "def test_x():\n    assert 1\n"},
    )
    sections = world.alice.get(f"/api/labs/{world.lab_id}").json()["sections"]
    assert sections[0]["tests"][0]["pytest_code"] == "def test_x():\n    assert 1\n"


def user_id(client: TestClient) -> int:
    return client.get("/api/auth/me").json()["id"]


# ---------- Archived sections and closed workspaces ----------


def test_events_in_an_archived_section_are_kept(world, db):
    workspace = open_workspace(world.alice, world.lab_id)
    archived = world.sections[2]["id"]
    assert world.professor.patch(f"/api/sections/{archived}", json={"archived": True}).status_code == 200
    response = send(world.alice, workspace["id"], [edit(1, "main.py", 0, 0, "x", section_id=archived)])
    assert response.status_code == 200, response.text
    assert stored(db, workspace["id"])[-1]["section_id"] == archived
    save = world.alice.put(
        f"/api/workspaces/{workspace['id']}/files",
        json=as_writer(workspace["id"], {"files": {"main.py": "x"}}),
    )
    assert save.status_code == 200

    # New work there is still refused, with a reason.
    for url, body in (
        (f"/api/workspaces/{workspace['id']}/tests/run", {"section_id": archived}),
        (f"/api/workspaces/{workspace['id']}/tutor", {"section_id": archived, "question": "What is a loop?"}),
    ):
        refused = world.alice.post(url, json=body)
        assert refused.status_code == 400
        assert refused.json()["detail"] == {
            "reason": "section_archived",
            "message": "That section is archived.",
        }


def test_reasons_section_of_another_lab(world):
    workspace = open_workspace(world.alice, world.lab_id)
    other_lab = world.professor.post(f"/api/courses/{world.course_id}/labs", json={"title": "Lab 2"}).json()
    other = world.professor.post(f"/api/labs/{other_lab['id']}/sections", json={"title": "Elsewhere"}).json()
    refused = send(world.alice, workspace["id"], [edit(1, "main.py", 0, 0, "x", section_id=other["id"])])
    assert refused.status_code == 400
    assert refused.json()["detail"] == {
        "reason": "section_not_in_lab",
        "message": "That section is not part of this lab.",
    }
    tutor = world.alice.post(
        f"/api/workspaces/{workspace['id']}/tutor", json={"section_id": other["id"], "question": "Hi?"}
    )
    assert tutor.json()["detail"]["reason"] == "section_not_in_lab"


def test_reasons_removed_student_and_archived_lab(world):
    alice_workspace = open_workspace(world.alice, world.lab_id)
    bob_workspace = open_workspace(world.bob, world.lab_id)
    bob_id = user_id(world.bob)
    assert world.professor.delete(f"/api/courses/{world.course_id}/students/{bob_id}").status_code == 200
    refused = send(world.bob, bob_workspace["id"], [edit(1, "main.py", 0, 0, "x")])
    assert refused.status_code == 403
    assert refused.json()["detail"] == {
        "reason": "not_enrolled",
        "message": "You are no longer enrolled in this course.",
    }
    for url in (f"/api/labs/{world.lab_id}", f"/api/labs/{world.lab_id}/workspace"):
        page = world.bob.get(url)
        assert page.status_code == 403 and page.json()["detail"]["reason"] == "not_enrolled"

    assert world.professor.patch(f"/api/labs/{world.lab_id}", json={"archived": True}).status_code == 200
    refused = send(world.alice, alice_workspace["id"], [edit(1, "main.py", 0, 0, "x")])
    assert refused.status_code == 403
    assert refused.json()["detail"] == {
        "reason": "lab_archived",
        "message": "This lab is archived and takes no more work.",
    }
    for url in (f"/api/labs/{world.lab_id}", f"/api/labs/{world.lab_id}/workspace"):
        page = world.alice.get(url)
        assert page.status_code == 403 and page.json()["detail"]["reason"] == "lab_archived"
    submit = world.alice.post(f"/api/workspaces/{alice_workspace['id']}/submit", json={})
    assert submit.json()["detail"]["reason"] == "lab_archived"


def test_reasons_do_not_reveal_labs_to_people_without_work_there(world, db):
    # A course student who never opened the archived lab, and an outsider, both still get 404.
    world.professor.patch(f"/api/labs/{world.lab_id}", json={"archived": True})
    for client in (world.bob, world.other_professor):
        for url in (f"/api/labs/{world.lab_id}", f"/api/labs/{world.lab_id}/workspace"):
            assert client.get(url).status_code == 404
    assert world.bob.get("/api/labs/99999").status_code == 404


# ---------- Moves, reorders and titles are in the rules log ----------


def rules_reasons(db, workspace_id: int) -> list[str]:
    return [e["payload"]["reason"] for e in stored(db, workspace_id) if e["type"] == "section_rules"]


def test_moves_reorders_and_titles_write_section_rules(world, db):
    workspace = open_workspace(world.alice, world.lab_id)["id"]
    first, second, third = (s["id"] for s in world.sections)

    assert world.professor.patch(f"/api/sections/{third}", json={"position": 1}).status_code == 200
    assert rules_reasons(db, workspace) == ["section_changed"]
    last = [e for e in stored(db, workspace) if e["type"] == "section_rules"][-1]["payload"]
    assert [(s["id"], s["position"]) for s in last["sections"]] == [(third, 1), (first, 2), (second, 3)]

    assert world.professor.patch(f"/api/sections/{first}", json={"title": "Warm-up"}).status_code == 200
    assert rules_reasons(db, workspace) == ["section_changed", "section_changed"]
    last = [e for e in stored(db, workspace) if e["type"] == "section_rules"][-1]["payload"]
    assert {s["id"]: s["title"] for s in last["sections"]}[first] == "Warm-up"

    order = {"section_ids": [first, second, third]}
    assert world.professor.put(f"/api/labs/{world.lab_id}/sections/order", json=order).status_code == 200
    assert rules_reasons(db, workspace)[-1] == "sections_reordered"
    count = len(rules_reasons(db, workspace))

    # No change, or only the prompt: nothing written.
    assert world.professor.put(f"/api/labs/{world.lab_id}/sections/order", json=order).status_code == 200
    assert world.professor.patch(f"/api/sections/{first}", json={"position": 1}).status_code == 200
    assert world.professor.patch(f"/api/sections/{first}", json={"prompt": "New prompt"}).status_code == 200
    assert len(rules_reasons(db, workspace)) == count
