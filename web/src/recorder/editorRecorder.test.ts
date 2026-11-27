import { describe, expect, it } from "vitest";
import type * as Monaco from "monaco-editor/editor/editor.api";

import { applyChanges, type Change } from "../shared/replay";
import { FocusTracker, recordModelEdits, type RecordingContext } from "./editorRecorder";

/** Just enough of a Monaco text model: one line of text, offsets map to columns. */
class FakeModel {
  private listeners: ((event: { changes: { rangeOffset: number; rangeLength: number; text: string }[] }) => void)[] = [];
  constructor(public text: string) {}
  onDidChangeContent(listener: (typeof this.listeners)[number]) {
    this.listeners.push(listener);
    return { dispose: () => (this.listeners = this.listeners.filter((item) => item !== listener)) };
  }
  isDisposed() {
    return false;
  }
  getValue() {
    return this.text;
  }
  getPositionAt(offset: number) {
    return { lineNumber: 1, column: offset + 1 };
  }
  /** Types or pastes text the way the user would: a change event Monaco reports. */
  type(offset: number, length: number, text: string) {
    this.text = this.text.slice(0, offset) + text + this.text.slice(offset + length);
    for (const listener of this.listeners) listener({ changes: [{ rangeOffset: offset, rangeLength: length, text }] });
  }
  applyEdits(edits: { range: { startColumn: number; endColumn: number }; text: string }[]) {
    const changes = edits
      .map((edit) => ({ rangeOffset: edit.range.startColumn - 1, rangeLength: edit.range.endColumn - edit.range.startColumn, text: edit.text }))
      .sort((a, b) => b.rangeOffset - a.rangeOffset);
    for (const change of changes) {
      this.text = this.text.slice(0, change.rangeOffset) + change.text + this.text.slice(change.rangeOffset + change.rangeLength);
    }
    for (const listener of this.listeners) listener({ changes });
  }
}

describe("edit recording never sends a NUL character", () => {
  it("records U+FFFD instead and replaces the NUL in the editor without a second edit", async () => {
    const recorded: { type: string; payload: Record<string, unknown> }[] = [];
    const context = {
      queue: { record: (type: string, payload: Record<string, unknown>) => recorded.push({ type, payload }) },
      currentSection: () => null,
    } as unknown as RecordingContext;
    const model = new FakeModel("ab");
    recordModelEdits(model as unknown as Monaco.editor.ITextModel, "main.py", context);

    model.type(1, 0, "x\u0000y\u0000");
    expect(recorded.length).toBe(1);
    const changes = recorded[0].payload.changes as Change[];
    expect(changes).toEqual([{ offset: 1, length: 0, text: "x�y�" }]);
    expect(JSON.stringify(recorded)).not.toContain("\\u0000");

    await Promise.resolve(); // the replacement runs right after the change event
    expect(model.getValue()).toBe("ax�y�b");
    expect(recorded.length).toBe(1); // the replacement itself is not recorded
    // Replaying the record gives exactly the editor text.
    expect(applyChanges("ab", changes)).toBe(model.getValue());

    model.type(0, 0, "z");
    expect(recorded.length).toBe(2);
    expect(applyChanges(applyChanges("ab", changes), recorded[1].payload.changes as Change[])).toBe(model.getValue());
  });
});

describe("focus events are recorded only on real transitions", () => {
  it("records one focus_lost for blur plus tab hidden, and one focus_gained when back", () => {
    const tracker = new FocusTracker(true);
    const recorded = [
      tracker.update(false), // window blur
      tracker.update(false), // tab hidden right after
      tracker.update(false), // another blur
      tracker.update(true), // tab visible and focused
      tracker.update(true), // window focus right after
      tracker.update(false),
    ].filter((type) => type !== null);
    expect(recorded).toEqual(["focus_lost", "focus_gained", "focus_lost"]);
  });

  it("never records focus_gained without an earlier focus_lost", () => {
    const tracker = new FocusTracker(true);
    expect(tracker.update(true)).toBeNull();
    expect(tracker.isFocused).toBe(true);
  });
});
