import { describe, expect, it } from "vitest";

import { materialLocation } from "../shared/summary";

describe("material location words (same as the tutor's citations)", () => {
  it("uses page for PDF, slide for PowerPoint and section for Markdown or text", () => {
    expect(materialLocation("pdf", 3)).toBe("Page 3");
    expect(materialLocation("slides", 2)).toBe("Slide 2");
    expect(materialLocation("markdown", 4)).toBe("Section 4");
    expect(materialLocation("text", 1)).toBe("Section 1");
    expect(materialLocation(undefined, 5)).toBe("Page 5");
  });
});
