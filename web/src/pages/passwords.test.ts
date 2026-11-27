import { describe, expect, it } from "vitest";

import { ApiError, SESSION_ENDED, isWrongPassword } from "../api";
import { RESET_LINK_INVALID, changePasswordErrorText, newPasswordProblem, resetErrorText, resetLinkIsDead } from "./passwords";

describe("reset page errors", () => {
  it("explains a bad, used or expired link (404) and stops offering the form", () => {
    expect(resetErrorText(404, "This reset link is not valid", "open")).toBe(RESET_LINK_INVALID);
    expect(resetErrorText(404, "", "submit")).toBe(RESET_LINK_INVALID);
    expect(resetLinkIsDead(404)).toBe(true);
  });

  it("explains a link used at the same moment elsewhere (409)", () => {
    expect(resetErrorText(409, "This reset link was just used", "submit")).toContain("another tab");
    expect(resetLinkIsDead(409)).toBe(true);
  });

  it("explains a refused password (422) and lets the user try again", () => {
    expect(resetErrorText(422, "password: String should have at least 8 characters", "submit")).toBe(
      "Choose a password with 8 to 200 characters.",
    );
    expect(resetLinkIsDead(422)).toBe(false);
  });

  it("keeps the server's reason for too many attempts (429)", () => {
    expect(resetErrorText(429, "Too many invalid reset links. Wait a while and try again.", "open")).toBe(
      "Too many invalid reset links. Wait a while and try again.",
    );
    expect(resetLinkIsDead(429)).toBe(false);
  });

  it("covers no connection and other errors", () => {
    expect(resetErrorText(0, "Cannot reach", "open")).toContain("Check your connection");
    expect(resetErrorText(500, "Internal error", "open")).toBe("The reset link could not be checked: Internal error");
    expect(resetErrorText(500, "Internal error", "submit")).toBe("Internal error");
  });
});

describe("new passwords", () => {
  it("need 8 to 200 characters, typed the same twice", () => {
    expect(newPasswordProblem("short", "short")).toContain("at least 8");
    expect(newPasswordProblem("x".repeat(201), "x".repeat(201))).toContain("at most 200");
    expect(newPasswordProblem("long enough", "long enougH")).toContain("not the same");
    expect(newPasswordProblem("long enough", "long enough")).toBeNull();
  });
});

describe("changing the password", () => {
  it("maps a wrong current password, refusals and limits", () => {
    expect(changePasswordErrorText(401, "The current password is wrong.")).toBe("The current password is wrong.");
    expect(changePasswordErrorText(422, "")).toContain("8 to 200");
    expect(changePasswordErrorText(429, "Too many wrong passwords. Wait a while and try again.")).toBe(
      "Too many wrong passwords. Wait a while and try again.",
    );
  });

  it("does not treat a wrong password as an ended session, but does treat the real one so", () => {
    expect(isWrongPassword("/api/auth/change-password", new ApiError(401, "The current password is wrong."))).toBe(true);
    expect(isWrongPassword("/api/auth/change-password", new ApiError(401, SESSION_ENDED))).toBe(false);
    expect(isWrongPassword("/api/auth/login", new ApiError(401, "Wrong email or password."))).toBe(true);
    expect(isWrongPassword("/api/courses", new ApiError(401, SESSION_ENDED))).toBe(false);
  });
});
