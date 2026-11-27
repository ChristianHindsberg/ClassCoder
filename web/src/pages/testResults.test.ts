import { describe, expect, it } from "vitest";

import { RESULT_LABELS, countResults, dashboardTestsText, lateLabel, resultState, resultsHeadline, testsText } from "./testResults";

describe("test result display", () => {
  it("shows passed: null as not run, not as failed", () => {
    expect(resultState({ passed: null, error: "runner unavailable" })).toBe("not_run");
    expect(RESULT_LABELS[resultState({ passed: null })]).toBe("Not run");
  });

  it("treats an older stored 'runner unavailable' failure as not run", () => {
    expect(resultState({ passed: false, error: "runner unavailable" })).toBe("not_run");
    expect(resultState({ passed: false, error: "Rename conftest.py" })).toBe("failed");
    expect(resultState({ passed: true })).toBe("passed");
  });

  it("counts passed out of the tests that ran", () => {
    const counts = countResults([{ passed: true }, { passed: false }, { passed: null }]);
    expect(counts).toEqual({ passed: 1, run: 2, total: 3 });
    expect(testsText(counts)).toBe("1/2 (1 of 3 not run)");
    expect(resultsHeadline(counts)).toBe("1 of 2 passed. 1 of the 3 tests could not run: the code runner was unavailable.");
    expect(testsText({ passed: 2, run: 3, total: 3 })).toBe("2/3");
    expect(resultsHeadline({ passed: 2, run: 3, total: 3 })).toBe("2 of 3 passed");
  });

  it("formats the dashboard cell, also for an older API without tests_run", () => {
    expect(dashboardTestsText({ tests_passed: null, tests_total: null, tests_run: null })).toBe("");
    expect(dashboardTestsText({ tests_passed: 2, tests_total: 4, tests_run: 3 })).toBe("2/3 (1 of 4 not run)");
    expect(dashboardTestsText({ tests_passed: 2, tests_total: 4 })).toBe("2/4");
  });

  it("shows the late tag only for a late submission", () => {
    expect(lateLabel(true)).toBe("Late");
    expect(lateLabel(false)).toBeNull();
    expect(lateLabel(null)).toBeNull();
    expect(lateLabel(undefined)).toBeNull();
  });
});
