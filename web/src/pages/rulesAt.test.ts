import { describe, expect, it } from "vitest";

import type { ChainEvent } from "../shared/chain";
import { describe as describeEvent, markerKind, rulesAt, sectionAtPosition } from "./replayHelpers";
import { retentionText } from "./Notice";
import { testInput } from "./LabProfessor";

function event(type: string, payload: Record<string, unknown>, seq: number, sectionId: number | null = 1): ChainEvent {
  return {
    workspace_id: 1,
    seq,
    section_id: sectionId,
    client_ts: null,
    server_ts: "2026-11-22T10:00:00Z",
    type,
    payload,
    prev_hash: "",
    hash: "",
  } as unknown as ChainEvent;
}

describe("rules at the scrubber position", () => {
  const sectionsNow = [
    { id: 1, title: "Loops", ai_level: 2, tutor_code_line_limit: 5, archived: false },
    { id: 2, title: "Files", ai_level: 1, tutor_code_line_limit: 3, archived: true },
  ];
  const history = [
    {
      seq: 1,
      lab_archived: false,
      sections: [
        { id: 1, title: "Loops", ai_level: 0, tutor_code_line_limit: 3, archived: false },
        { id: 2, title: "Files", ai_level: 1, tutor_code_line_limit: 3, archived: false },
      ],
    },
    {
      seq: 10,
      lab_archived: true,
      sections: [
        { id: 1, title: "Loops", ai_level: 2, tutor_code_line_limit: 5, archived: false },
        { id: 2, title: "Files", ai_level: 1, tutor_code_line_limit: 3, archived: true },
      ],
    },
  ];

  it("uses the entry with the greatest seq at or before the event", () => {
    expect(rulesAt(history, sectionsNow, 1, 1)).toMatchObject({ ai_level: 0, source: "recorded", sinceSeq: 1 });
    expect(rulesAt(history, sectionsNow, 9, 1)).toMatchObject({ ai_level: 0, sinceSeq: 1, lab_archived: false });
    expect(rulesAt(history, sectionsNow, 10, 1)).toMatchObject({
      ai_level: 2,
      tutor_code_line_limit: 5,
      sinceSeq: 10,
      lab_archived: true,
    });
    expect(rulesAt(history, sectionsNow, 50, 2)).toMatchObject({ ai_level: 1, archived: true, sinceSeq: 10 });
  });

  it("does not depend on the order of the history", () => {
    expect(rulesAt([...history].reverse(), sectionsNow, 12, 1)).toMatchObject({ ai_level: 2, sinceSeq: 10 });
  });

  it("falls back to the current sections when the log recorded no rules up to the event", () => {
    expect(rulesAt([], sectionsNow, 5, 1)).toMatchObject({ ai_level: 2, source: "current", sinceSeq: null });
    expect(rulesAt(undefined, sectionsNow, 5, 2)).toMatchObject({ ai_level: 1, archived: true, source: "current" });
    expect(rulesAt([{ seq: 20, sections: [] }], sectionsNow, 5, 1)).toMatchObject({ source: "current" });
  });

  it("has nothing to show without a section, or for a section in neither list", () => {
    expect(rulesAt(history, sectionsNow, 10, null)).toBeNull();
    expect(rulesAt(history, sectionsNow, 10, 99)).toBeNull();
    expect(rulesAt([], sectionsNow, 10, 99)).toBeNull();
  });

  it("reads wrongly shaped entries without failing", () => {
    expect(rulesAt([{ seq: 1, sections: "bad" }], sectionsNow, 3, 1)).toBeNull();
    expect(rulesAt([{ seq: 1, sections: [{ id: 1, ai_level: "two" }] }], sectionsNow, 3, 1)).toMatchObject({
      ai_level: null,
      title: "Section 1",
    });
  });

  it("finds the section the student was in from section ids and switches", () => {
    const events = [
      event("workspace_created", {}, 1, null),
      event("edit", {}, 2, 1),
      event("section_switch", { from: 1, to: 2 }, 3, 2),
      event("section_rules", {}, 4, null),
      event("section_switch", { from: 2, to: null }, 5, null),
    ];
    expect(sectionAtPosition(events, 0)).toBeNull();
    expect(sectionAtPosition(events, 1)).toBe(1);
    expect(sectionAtPosition(events, 3)).toBe(2);
    expect(sectionAtPosition(events, 4)).toBeNull();
  });

  it("marks rule changes on the timeline, but not the rules recorded at the start", () => {
    expect(markerKind(event("section_rules", { reason: "section_changed" }, 4))).toBe("rules");
    expect(markerKind(event("workspace_created", { section_rules: {} }, 1))).toBeNull();
  });

  it("describes the automatic move out of an archived section", () => {
    expect(describeEvent(event("section_switch", { from: null, to: 2, reason: "section_archived" }, 6))).toContain(
      "archived",
    );
    expect(describeEvent(event("section_switch", { from: 1, to: 2 }, 6))).toBe("Switched section");
  });
});

describe("first-login notice", () => {
  it("says how long the record is kept, from the server's retention_notice", () => {
    expect(retentionText("the end of the term plus one year")).toBe(
      "Your record (events, runs, submissions and tutor questions) is kept until the end of the term plus one year.",
    );
    expect(retentionText("31 August 2027.")).toContain("kept until 31 August 2027.");
    expect(retentionText(undefined)).toContain("ask your professor");
    expect(retentionText("  ")).toContain("ask your professor");
  });
});

describe("editing a test", () => {
  it("prefills every field, with missing ones empty", () => {
    expect(testInput({ id: 1, name: "adds", kind: "pytest", pytest_code: "def test(): pass" })).toEqual({
      name: "adds",
      kind: "pytest",
      stdin: "",
      expected_stdout: "",
      pytest_code: "def test(): pass",
    });
  });
});
