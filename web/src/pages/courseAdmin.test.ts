import { describe, expect, it } from "vitest";

import { ApiError } from "../api";
import { RESET_NOT_ALLOWED_FALLBACK, fullLink, inviteStatus, resetNotAllowedMessage, sortInvites } from "./courseAdmin";
import { movedNotice, questionAfterAnswer, sectionAfterRefresh } from "./labSections";
import { NO_SECTION_SUMMARY_LABEL, summarySectionLabel } from "../shared/summary";
import { movedOrder } from "./sectionOrder";

describe("invite status", () => {
  it("is accepted, revoked or pending", () => {
    expect(inviteStatus({ accepted: true, revoked: false })).toBe("accepted");
    expect(inviteStatus({ accepted: false, revoked: true })).toBe("revoked");
    expect(inviteStatus({ accepted: false, revoked: false })).toBe("pending");
    // An older API sends no "revoked".
    expect(inviteStatus({ accepted: false })).toBe("pending");
  });

  it("lists pending invites first, keeping the server's order within each status", () => {
    const invites = [
      { id: 1, accepted: true, revoked: false },
      { id: 2, accepted: false, revoked: true },
      { id: 3, accepted: false, revoked: false },
      { id: 4, accepted: true, revoked: false },
      { id: 5, accepted: false, revoked: false },
    ];
    expect(sortInvites(invites).map((invite) => invite.id)).toEqual([3, 5, 1, 4, 2]);
  });
});

describe("reset links", () => {
  it("joins the site's origin and the API's path with one slash", () => {
    expect(fullLink("https://lab.school.edu", "/reset-password/abc")).toBe("https://lab.school.edu/reset-password/abc");
    expect(fullLink("http://localhost:8080/", "reset-password/abc")).toBe("http://localhost:8080/reset-password/abc");
  });
});

describe("section order", () => {
  it("swaps a section with its neighbour and keeps every id, archived ones too", () => {
    expect(movedOrder([4, 9, 2], 9, -1)).toEqual([9, 4, 2]);
    expect(movedOrder([4, 9, 2], 9, 1)).toEqual([4, 2, 9]);
  });

  it("leaves the order alone at either end or for an unknown id", () => {
    expect(movedOrder([4, 9, 2], 4, -1)).toEqual([4, 9, 2]);
    expect(movedOrder([4, 9, 2], 2, 1)).toEqual([4, 9, 2]);
    expect(movedOrder([4, 9, 2], 5, 1)).toEqual([4, 9, 2]);
  });
});

describe("a section archived while the lab is open", () => {
  it("stays in the current section when it is still there", () => {
    expect(sectionAfterRefresh([{ id: 1 }, { id: 2 }], 2)).toEqual({ sectionId: 2, moved: false });
  });

  it("moves to the first open section when the current one is gone", () => {
    expect(sectionAfterRefresh([{ id: 1 }, { id: 3 }], 2)).toEqual({ sectionId: 1, moved: true });
    expect(sectionAfterRefresh([], 2)).toEqual({ sectionId: null, moved: true });
    expect(sectionAfterRefresh([], null)).toEqual({ sectionId: null, moved: false });
  });

  it("says where the student was moved and that the work is kept", () => {
    expect(movedNotice("Loops", "Functions")).toContain('moved to "Functions"');
    expect(movedNotice("Loops", null)).toContain("no other open section");
    expect(movedNotice(null, "Functions")).toContain("kept");
  });
});

describe("reset link refused for a professor or admin", () => {
  it("shows the server's message for 403 reset_not_allowed", () => {
    const message = "That account is a professor or admin; use the admin command line.";
    expect(resetNotAllowedMessage(new ApiError(403, message, { reason: "reset_not_allowed", message }))).toBe(message);
  });

  it("falls back to a clear message when the server gave none", () => {
    expect(resetNotAllowedMessage(new ApiError(403, "reset_not_allowed", { reason: "reset_not_allowed" }))).toBe(
      RESET_NOT_ALLOWED_FALLBACK,
    );
  });

  it("leaves other errors to the normal error text", () => {
    expect(resetNotAllowedMessage(new ApiError(403, "You do not have access to this."))).toBeNull();
    expect(resetNotAllowedMessage(new ApiError(404, "Student not found.", { reason: "not_found", message: "x" }))).toBeNull();
    expect(resetNotAllowedMessage(new Error("offline"))).toBeNull();
  });
});

describe("the tutor box after an answer arrives", () => {
  it("clears only the question that was sent", () => {
    expect(questionAfterAnswer("What is a list?", "What is a list?")).toBe("");
    expect(questionAfterAnswer("What is a list? And a tuple?", "What is a list?")).toBe("And a tuple?");
    expect(questionAfterAnswer("And a tuple?", "What is a list?")).toBe("And a tuple?");
    expect(questionAfterAnswer("", "What is a list?")).toBe("");
  });
});

describe("summary row labels", () => {
  it("names the row of events without a section clearly", () => {
    const sections = [{ id: 1, title: "Part 1" }];
    expect(summarySectionLabel(sections, null)).toBe(NO_SECTION_SUMMARY_LABEL);
    expect(NO_SECTION_SUMMARY_LABEL).not.toBe("No section");
    expect(summarySectionLabel(sections, 1)).toBe("Part 1");
  });
});
