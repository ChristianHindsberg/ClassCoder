import { describe, expect, it } from "vitest";

import { pageErrorText, pageErrorTitle } from "./ui";

describe("page error messages", () => {
  it("gives 403, 404 and no-connection their own friendly text", () => {
    expect(pageErrorTitle(404)).toBe("Not found");
    expect(pageErrorTitle(403)).toBe("You do not have access to this page");
    expect(pageErrorTitle(0)).toBe("Cannot reach the server");
    expect(pageErrorText(403, "Not a member")).not.toContain("Not a member");
  });

  it("shows the server's message for other errors", () => {
    expect(pageErrorTitle(500)).toBe("This page could not be loaded");
    expect(pageErrorText(500, "Internal error")).toBe("Internal error");
  });
});
