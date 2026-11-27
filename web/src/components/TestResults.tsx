import type { TestResult } from "../api";
import { RESULT_LABELS, countResults, lateLabel, resultState, resultsHeadline } from "../pages/testResults";

const RESULT_CLASSES = { passed: "test-pass", failed: "test-fail", not_run: "test-not-run" } as const;

/** Test results with output, used by the student test panel and the professor's test runs. */
export function TestResults({ results }: { results: TestResult[] }) {
  if (results.length === 0) return <p className="muted">No tests to run.</p>;
  return (
    <div className="stack">
      <strong>{resultsHeadline(countResults(results))}</strong>
      {results.map((result) => {
        const state = resultState(result);
        return (
          <details key={result.test_id} className={RESULT_CLASSES[state]}>
            <summary>
              {RESULT_LABELS[state]}: {result.name}
              {result.timed_out && " (stopped after the 10-second limit)"}
            </summary>
            {state === "not_run" ? (
              <p className="muted">This test could not run: the code runner was unavailable. It is not a failure.</p>
            ) : (
              result.error && <p className="error">{result.error}</p>
            )}
            {result.stdout && (
              <>
                <div className="muted small-text">output</div>
                <pre>{result.stdout}</pre>
              </>
            )}
            {result.stderr && (
              <>
                <div className="muted small-text">errors</div>
                <pre className="stderr">{result.stderr}</pre>
              </>
            )}
          </details>
        );
      })}
    </div>
  );
}

/** "Late" next to a submission made after the due date; nothing otherwise. */
export function LateTag({ late }: { late: boolean | null | undefined }) {
  const label = lateLabel(late);
  if (!label) return null;
  return (
    <span className="tag tag-late" title="Submitted after the due date">
      {label}
    </span>
  );
}
