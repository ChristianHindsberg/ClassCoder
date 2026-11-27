/**
 * How test results are shown (student test panel, submissions, professor runs, dashboard).
 * A test the runner could not run (the runner was down) has passed: null. That is no result, not a
 * failure. Results stored by older servers marked it passed: false with the error below, so those
 * count as "not run" too (same rule as is_real_result in api/app/grading.py).
 */
import type { TestResult } from "../api";

export const RUNNER_UNAVAILABLE = "runner unavailable";

export type ResultState = "passed" | "failed" | "not_run";

export function resultState(result: Pick<TestResult, "passed" | "error">): ResultState {
  if (result.passed === null || result.passed === undefined || result.error === RUNNER_UNAVAILABLE) return "not_run";
  return result.passed ? "passed" : "failed";
}

export const RESULT_LABELS: Record<ResultState, string> = {
  passed: "Passed",
  failed: "Failed",
  not_run: "Not run",
};

export interface ResultCounts {
  passed: number;
  /** Tests with a real result (passed or failed). */
  run: number;
  total: number;
}

export function countResults(results: Pick<TestResult, "passed" | "error">[]): ResultCounts {
  let passed = 0;
  let run = 0;
  for (const result of results) {
    const state = resultState(result);
    if (state !== "not_run") run++;
    if (state === "passed") passed++;
  }
  return { passed, run, total: results.length };
}

/** "3/4", or "2/3 (1 of 4 not run)" when some tests could not run. */
export function testsText(counts: ResultCounts): string {
  if (counts.run === counts.total) return `${counts.passed}/${counts.total}`;
  return `${counts.passed}/${counts.run} (${counts.total - counts.run} of ${counts.total} not run)`;
}

/** "3 of 4 passed", plus a sentence when some tests could not run. */
export function resultsHeadline(counts: ResultCounts): string {
  const headline = `${counts.passed} of ${counts.run} passed`;
  if (counts.run === counts.total) return headline;
  const notRun = counts.total - counts.run;
  return `${headline}. ${notRun} of the ${counts.total} tests could not run: the code runner was unavailable.`;
}

/** The dashboard's "Tests passed" cell. Older APIs send no tests_run; then every test counts as run. */
export function dashboardTestsText(row: {
  tests_passed: number | null;
  tests_total: number | null;
  tests_run?: number | null;
}): string {
  if (row.tests_total === null || row.tests_passed === null) return "";
  const run = row.tests_run ?? row.tests_total;
  return testsText({ passed: row.tests_passed, run, total: row.tests_total });
}

/** The text of the late tag, or null when the submission was on time (or the lab has no due date). */
export function lateLabel(late: boolean | null | undefined): string | null {
  return late ? "Late" : null;
}
