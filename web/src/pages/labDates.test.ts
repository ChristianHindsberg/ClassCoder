import { describe, expect, it } from "vitest";

import { fromDateInputValue, toDateInputValue } from "./labDates";

describe("due date input", () => {
  it("round-trips a date through the datetime-local value", () => {
    const iso = fromDateInputValue("2026-11-22T14:05");
    expect(iso).not.toBeNull();
    expect(toDateInputValue(iso)).toBe("2026-11-22T14:05");
  });

  it("treats an empty field as no due date", () => {
    expect(fromDateInputValue("")).toBeNull();
    expect(toDateInputValue(null)).toBe("");
    expect(toDateInputValue("not a date")).toBe("");
  });
});
