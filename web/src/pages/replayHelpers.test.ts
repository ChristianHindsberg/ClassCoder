import { describe, expect, it } from "vitest";

import type { ChainEvent } from "../shared/chain";
import {
  MARKER_LABELS,
  countPasswordResets,
  describe as describeEvent,
  earlierPasswordResets,
  insertedRanges,
  markerKind,
  sectionAtPosition,
  tutorQuestionPositions,
} from "./replayHelpers";

describe("replay highlight ranges", () => {
  it("places each change's new text after the earlier changes", () => {
    expect(
      insertedRanges([
        { offset: 4, length: 1, text: "xyz" },
        { offset: 0, length: 0, text: "ab" },
      ]),
    ).toEqual([
      [0, 2],
      [6, 9],
    ]);
  });
});

function event(type: string, payload: Record<string, unknown> = {}, seq = 1): ChainEvent {
  return {
    workspace_id: 1,
    seq,
    section_id: 1,
    client_ts: null,
    server_ts: "2026-11-22T10:00:00Z",
    type,
    payload,
    prev_hash: "",
    hash: "",
  } as unknown as ChainEvent;
}

describe("replay event descriptions", () => {
  it("describes material views and recorded rules instead of showing the raw type", () => {
    expect(describeEvent(event("material_view", { material_id: 4, filename: "slides.pdf" }))).toBe("Opened material slides.pdf");
    expect(describeEvent(event("material_view", { material_id: 4 }))).toBe("Opened material #4");
    expect(describeEvent(event("section_rules", { reason: "section_changed" }))).toBe(
      "Lab rules recorded: a section's AI level or tutor code-line limit changed",
    );
    expect(describeEvent(event("section_rules", { reason: "something_new" }))).toBe("Lab rules recorded: the rules were recorded");
  });

  it("tells answered, declined and unavailable tutor answers apart", () => {
    expect(describeEvent(event("tutor_answer", { status: "answered" }))).toBe("Tutor answered");
    expect(describeEvent(event("tutor_answer", { status: "declined" }))).toBe("Tutor declined to answer");
    expect(describeEvent(event("tutor_answer", { status: "unavailable" }))).toBe("Tutor was unavailable (no answer)");
  });

  it("has a description for every event type the API and the browser record", () => {
    const types = [
      "workspace_created", "edit", "paste", "focus_lost", "focus_gained", "section_switch", "file_create",
      "file_delete", "file_rename", "run", "test_run", "tutor_question", "tutor_answer", "material_view",
      "section_rules", "submit", "resync",
    ];
    for (const type of types) expect(describeEvent(event(type, { file: "main.py" }))).not.toBe(type);
  });

  it("finds the question event of each tutor message for the AI log", () => {
    const events = [
      event("workspace_created", {}, 1),
      event("tutor_question", { message_id: 7 }, 2),
      event("tutor_answer", { message_id: 7 }, 3),
      event("tutor_question", { message_id: 9 }, 4),
    ];
    const positions = tutorQuestionPositions(events);
    expect(positions.get(7)).toBe(1);
    expect(positions.get(9)).toBe(3);
    expect(positions.has(8)).toBe(false);
  });
});

describe("password_reset events", () => {
  const reset = (stage: string, by_role: string | null, seq: number) => ({
    ...event("password_reset", { stage, by_role, by_user_id: by_role ? 9 : null, course_id: 4 }, seq),
    section_id: null,
  });

  it("describes every stage, with who started it", () => {
    expect(describeEvent(reset("link_created", "professor", 1))).toBe("Password reset link created by a professor");
    expect(describeEvent(reset("link_created", "admin", 1))).toBe("Password reset link created by an admin");
    expect(describeEvent(reset("link_used", "professor", 2))).toContain("Password reset link used");
    expect(describeEvent(reset("admin_reset", "admin", 3))).toBe("Password reset by an admin");
    expect(describeEvent(reset("something_new", null, 4))).toBe("Password reset");
  });

  it("gets its own timeline marker kind with a label", () => {
    expect(markerKind(reset("link_used", "professor", 1))).toBe("password_reset");
    expect(MARKER_LABELS.password_reset).toBe("Password reset");
    expect(markerKind(event("focus_lost"))).toBeNull();
  });

  it("counts resets (link used or admin reset) apart from links created", () => {
    const events = [
      event("workspace_created", { files: {} }, 1),
      reset("link_created", "professor", 2),
      reset("link_used", "professor", 3),
      reset("admin_reset", "admin", 4),
      reset("link_created", "professor", 5),
    ];
    expect(countPasswordResets(events)).toEqual({ resets: 2, linksCreated: 2, earlier: 0 });
    expect(countPasswordResets([])).toEqual({ resets: 0, linksCreated: 0, earlier: 0 });
  });

  it("does not change the section the student was in", () => {
    const events = [{ ...event("focus_lost", {}, 1), section_id: 3 }, reset("link_used", "professor", 2)];
    expect(sectionAtPosition(events, 1)).toBe(3);
  });
});

describe("password resets from before the workspace (workspace_created.payload.password_resets)", () => {
  const created = (password_resets?: unknown) =>
    event("workspace_created", password_resets === undefined ? { files: {} } : { files: {}, password_resets }, 1);

  it("says so in the start event's line, and stays as before without them", () => {
    const earlier = [
      { stage: "link_created", by_role: "professor", by_user_id: 9, course_id: 4, at: "2026-11-01T10:00:00Z" },
      { stage: "link_used", by_role: "professor", by_user_id: 9, course_id: 4, at: "2026-11-01T11:00:00Z" },
    ];
    expect(describeEvent(created(earlier))).toBe(
      "Workspace created. Account had a password reset before this lab was opened",
    );
    expect(describeEvent(created())).toBe("Workspace created");
    expect(describeEvent(created([]))).toBe("Workspace created");
    expect(describeEvent(created("not a list"))).toBe("Workspace created");
  });

  it("counts them with the reset events of the log", () => {
    const events = [
      created([{ stage: "admin_reset", by_role: "admin" }, { stage: "link_created" }, "junk", null]),
      { ...event("password_reset", { stage: "link_used", by_role: "professor" }, 2), section_id: null },
    ];
    expect(earlierPasswordResets(events[0])).toHaveLength(2);
    expect(countPasswordResets(events)).toEqual({ resets: 2, linksCreated: 1, earlier: 2 });
  });
});
