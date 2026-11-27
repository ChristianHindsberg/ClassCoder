import { describe, expect, it } from "vitest";

import { listFixtures, readFixture } from "../testing/fixtures";
import { ReplayIndex, applyChanges, replay, sameFiles, type ReplayEvent } from "./replay";

interface Session {
  name: string;
  events: ReplayEvent[];
  expected_files: Record<string, string>;
}

const sessionFiles = listFixtures("sessions", ".json");

describe("replay matches the shared fixture sessions (fixtures/sessions)", () => {
  it("finds the fixture sessions", () => {
    expect(sessionFiles.length).toBeGreaterThan(0);
  });

  for (const fileName of sessionFiles) {
    const session = JSON.parse(readFixture("sessions", fileName)) as Session;
    it(`${fileName}: ${session.name}`, () => {
      expect(replay(session.events)).toEqual(session.expected_files);
      // The scrubbing index gives the same final files, with snapshots at every step.
      const index = new ReplayIndex(session.events, 2);
      expect(index.filesAt(session.events.length - 1)).toEqual(session.expected_files);
      expect(index.filesAt(0)).toEqual(replay(session.events.slice(0, 1)));
    });
  }
});

describe("replay rules (inline cases, same as api/app/replay.py)", () => {
  const start: ReplayEvent = { seq: 1, type: "workspace_created", payload: { files: { "main.py": "abc" } } };

  it("applies changes from the highest offset down, all relative to the text before the event", () => {
    expect(
      applyChanges("a\nb\nc", [
        { offset: 0, length: 0, text: "1" },
        { offset: 2, length: 0, text: "2" },
        { offset: 4, length: 0, text: "3" },
      ]),
    ).toBe("1a\n2b\n3c");
  });

  it("keeps the list order for changes with the same offset (stable sort)", () => {
    expect(
      applyChanges("x", [
        { offset: 0, length: 0, text: "A" },
        { offset: 0, length: 0, text: "B" },
      ]),
    ).toBe("BAx");
  });

  it("counts UTF-16 units: an emoji is 2 long", () => {
    expect(applyChanges("a🎉b", [{ offset: 1, length: 2, text: "-" }])).toBe("a-b");
  });

  it("rejects a change that splits an emoji in half", () => {
    expect(() => applyChanges("🎉", [{ offset: 1, length: 0, text: "x" }])).toThrow();
  });

  it("rejects changes outside the text and negative lengths", () => {
    expect(() => applyChanges("abc", [{ offset: 2, length: 5, text: "" }])).toThrow();
    expect(() => applyChanges("abc", [{ offset: -1, length: 0, text: "" }])).toThrow();
    expect(() => applyChanges("abc", [{ offset: 1, length: -1, text: "" }])).toThrow();
  });

  it("starts an edit to a missing file from an empty text", () => {
    expect(
      replay([start, { seq: 2, type: "edit", payload: { file: "new.py", changes: [{ offset: 0, length: 0, text: "x" }] } }]),
    ).toEqual({ "main.py": "abc", "new.py": "x" });
  });

  it("handles create, rename, delete, resync and ignores other events", () => {
    const events: ReplayEvent[] = [
      start,
      { seq: 2, type: "file_create", payload: { file: "util.py", content: "u" } },
      { seq: 3, type: "run", payload: { files: { "main.py": "ignored" } } },
      { seq: 4, type: "file_rename", payload: { file: "util.py", new_name: "helpers.py" } },
      { seq: 5, type: "file_delete", payload: { file: "main.py" } },
    ];
    expect(replay(events)).toEqual({ "helpers.py": "u" });
    expect(replay(events, 2)).toEqual({ "main.py": "abc", "util.py": "u" });
    expect(replay([...events, { seq: 6, type: "resync", payload: { files: { "main.py": "z" } } }])).toEqual({
      "main.py": "z",
    });
  });

  it("treats __proto__ as an ordinary file name, like a Python dict (fixture-style session)", () => {
    // Written as JSON, the way fixtures/sessions/*.json are, so "__proto__" is an own key.
    const session = JSON.parse(`{
      "name": "a file called __proto__ in an old log",
      "events": [
        {"seq": 1, "type": "workspace_created", "payload": {"files": {"main.py": "print(1)"}}},
        {"seq": 2, "type": "file_create", "payload": {"file": "__proto__", "content": "p"}},
        {"seq": 3, "type": "file_create", "payload": {"file": "a.py", "content": "a"}},
        {"seq": 4, "type": "edit", "payload": {"file": "__proto__", "changes": [{"offset": 1, "length": 0, "text": "q"}]}},
        {"seq": 5, "type": "file_delete", "payload": {"file": "a.py"}}
      ],
      "expected_files": {"main.py": "print(1)", "__proto__": "pq"}
    }`) as Session;
    const files = replay(session.events);
    expect(Object.keys(files).sort()).toEqual(["__proto__", "main.py"]);
    expect(Object.getPrototypeOf(files)).toBeNull();
    expect(files["__proto__"]).toBe("pq");
    expect(sameFiles(files, session.expected_files)).toBe(true);
    expect(sameFiles(files, JSON.parse(`{"main.py": "print(1)"}`))).toBe(false);
    // Renaming to and from such names and the scrubbing index behave the same way.
    const renamed = replay([
      ...session.events,
      { seq: 6, type: "file_rename", payload: { file: "__proto__", new_name: "constructor" } },
    ]);
    expect(Object.keys(renamed).sort()).toEqual(["constructor", "main.py"]);
    expect(renamed.constructor).toBe("pq");
    const index = new ReplayIndex(session.events, 2);
    expect(sameFiles(index.filesAt(4), session.expected_files)).toBe(true);
    expect(Object.keys(index.filesAt(1) ?? {}).sort()).toEqual(["__proto__", "main.py"]);
  });

  it("compares file maps without caring about key order", () => {
    expect(sameFiles({ a: "1", b: "2" }, { b: "2", a: "1" })).toBe(true);
    expect(sameFiles({ a: "1" }, { a: "1", b: "" })).toBe(false);
  });

  it("marks the replay as broken from a bad event on instead of throwing", () => {
    const index = new ReplayIndex([
      start,
      { seq: 2, type: "edit", payload: { file: "main.py", changes: [{ offset: 10, length: 0, text: "x" }] } },
    ]);
    expect(index.brokenStretchAt(1)?.start).toBe(1);
    expect(index.filesAt(0)).toEqual({ "main.py": "abc" });
    expect(index.filesAt(1)).toBeNull();
  });

  it("rebuilds the files again from a resync after a bad event", () => {
    const badEdit = { file: "main.py", changes: [{ offset: 10, length: 0, text: "x" }] };
    const goodEdit = { file: "main.py", changes: [{ offset: 0, length: 0, text: "y" }] };
    const index = new ReplayIndex(
      [
        start,
        { seq: 2, type: "edit", payload: badEdit },
        { seq: 3, type: "edit", payload: goodEdit },
        { seq: 4, type: "resync", payload: { files: { "main.py": "new" } } },
        { seq: 5, type: "edit", payload: goodEdit },
        { seq: 6, type: "edit", payload: goodEdit },
      ],
      2,
    );
    expect(index.broken).toEqual([{ start: 1, end: 3, reason: expect.any(String) }]);
    expect(index.filesAt(2)).toBeNull();
    expect(index.filesAt(3)).toEqual({ "main.py": "new" });
    expect(index.filesAt(5)).toEqual({ "main.py": "yynew" });
  });
});
