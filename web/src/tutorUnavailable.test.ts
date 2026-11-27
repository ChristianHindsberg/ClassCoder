import { describe, expect, it } from "vitest";

import { ApiError, unavailableTutorMessage } from "./api";

const recorded = {
  id: 3,
  section_id: 1,
  question: "what is a loop?",
  answer: "The tutor is unavailable right now. Try again in a few minutes.",
  citations: [],
  status: "unavailable",
  code_lines_removed: 0,
  created_at: "2026-11-22T10:00:00Z",
};

describe("tutor unavailable (503)", () => {
  it("returns the recorded message so it can be shown in the log", () => {
    const problem = new ApiError(503, "unavailable", {
      reason: "tutor_unavailable",
      message: recorded.answer,
      tutor_message: recorded,
    });
    expect(unavailableTutorMessage(problem)).toEqual(recorded);
  });

  it("ignores other errors", () => {
    expect(unavailableTutorMessage(new ApiError(503, "The code runner is not available right now."))).toBeNull();
    expect(unavailableTutorMessage(new ApiError(429, "slow down", { reason: "tutor_unavailable", tutor_message: recorded }))).toBeNull();
    expect(unavailableTutorMessage(new Error("boom"))).toBeNull();
  });
});
