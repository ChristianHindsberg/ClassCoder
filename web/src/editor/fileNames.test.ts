import { describe, expect, it } from "vitest";

import { fileNameProblem } from "./fileNames";

describe("file name rules (same as api/app/files.py)", () => {
  it("accepts ordinary names", () => {
    expect(fileNameProblem("main.py", [])).toBeNull();
    expect(fileNameProblem("_helpers-2.txt", [])).toBeNull();
    expect(fileNameProblem("a".repeat(64), [])).toBeNull();
  });

  it("matches the whole name: no trailing newline, slash or leading dot", () => {
    for (const name of ["main.py\n", "a/b.py", ".hidden", "", "a".repeat(65), "..", "na me.py"]) {
      expect(fileNameProblem(name, [])).not.toBeNull();
    }
  });

  it("refuses names that are special in JavaScript objects", () => {
    for (const name of ["__proto__", "constructor", "prototype"]) {
      expect(fileNameProblem(name, [])).toMatch(/cannot be used/);
    }
  });

  it("refuses an existing name", () => {
    expect(fileNameProblem("main.py", ["main.py"])).toMatch(/already/);
  });
});
