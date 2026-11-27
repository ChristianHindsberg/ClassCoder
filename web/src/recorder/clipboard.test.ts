import { describe, expect, it } from "vitest";

import { ClipboardTracker } from "./clipboard";

describe("paste origin (ClipboardTracker)", () => {
  it("marks a paste of text copied in the editor as internal", () => {
    const tracker = new ClipboardTracker();
    tracker.remember("total = 0");
    expect(tracker.isInternal("total = 0")).toBe(true);
    expect(tracker.isInternal("print(sum(xs))")).toBe(false);
  });

  it("matches a whole-line copy with or without its line break, and ignores CRLF differences", () => {
    const tracker = new ClipboardTracker();
    tracker.remember("for x in xs:\n");
    expect(tracker.isInternal("for x in xs:")).toBe(true);
    expect(tracker.isInternal("for x in xs:\r\n")).toBe(true);
  });

  it("forgets copies after a few hours", () => {
    let now = 0;
    const tracker = new ClipboardTracker(() => now);
    tracker.remember("x = 1");
    now = 4 * 60 * 60 * 1000;
    expect(tracker.isInternal("x = 1")).toBe(false);
  });
});
