"""Running a section's professor-written tests in the sandbox.

Results are advisory. The runner starts pytest as `python -P -m pytest -p no:cacheprovider
--noconftest -c /dev/null test_classcoder.py`, and the API refuses to run pytest tests at all when the
student's files could shadow pytest or its configuration (RESERVED_PYTEST_NAMES below). But the test
imports the student's code, and that code runs in the same process as pytest: it can still call
os._exit(0) or patch pytest at import time and make a failing test look passed. A professor who needs
a trustworthy grade must look at the code, not only at the result.
"""

from sqlalchemy.orm import Session

from app.models import Run, TestCase
from app.runner_client import RunnerClient
from app.text_safety import clean_text

MAX_SHOWN_OUTPUT = 4000
PYTEST_FILE = "test_classcoder.py"
NO_PYTHON_FILE = "no Python file to run"
RUNNER_UNAVAILABLE = "runner unavailable"
RESERVED_EXACT = {
    "pytest.py",
    "py.py",
    "pytest.ini",
    "tox.ini",
    "setup.cfg",
    "pyproject.toml",
    "sitecustomize.py",
    "usercustomize.py",
    PYTEST_FILE,  # ours: a student file with this name would be overwritten by the test
}
RESERVED_PREFIXES = ("_pytest", "pytest_", "conftest")


def is_reserved_for_pytest(name: str) -> bool:
    """Student file names that pytest or Python would load as configuration or plugins, and our
    own test file's name. Other test_*.py files are fine: the runner names test_classcoder.py on
    the command line, so pytest collects nothing else, and conftest loading is off."""
    lowered = name.lower()
    return lowered in RESERVED_EXACT or lowered.startswith(RESERVED_PREFIXES)


def normalize_output(text: str) -> str:
    """Line endings (\r\n and a lone \r) become \n, spaces at the end of each line and blank
    lines at the end are ignored. Leading spaces and leading blank lines still count."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines = [line.rstrip() for line in lines]
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def failed_result(test: TestCase, reason: str) -> dict:
    return {
        "test_id": test.id,
        "section_id": test.section_id,
        "name": test.name,
        "kind": test.kind,
        "passed": False,
        "timed_out": False,
        "exit_code": None,
        "stdout": "",
        "stderr": "",
        "error": reason,
    }


def not_run_result(test: TestCase, reason: str = RUNNER_UNAVAILABLE) -> dict:
    """A test that could not be run at all (the runner was down). passed is None, not False: it is
    no result, and the dashboard does not count it as a failure."""
    return {**failed_result(test, reason), "passed": None}


def is_real_result(result: dict) -> bool:
    """True for a test that passed or failed. Results stored before not_run_result existed marked
    an unavailable runner as passed False with this error, so those do not count either."""
    return result.get("passed") is not None and result.get("error") != RUNNER_UNAVAILABLE


async def run_tests(
    runner: RunnerClient, files: dict, entry: str | None, tests: list[TestCase]
) -> list[dict]:
    """entry None means the workspace has no Python file: every test fails without running."""
    reserved = sorted(name for name in files if is_reserved_for_pytest(name))
    results = []
    for test in tests:
        if entry is None:
            results.append(failed_result(test, NO_PYTHON_FILE))
            continue
        if test.kind == "pytest":
            if reserved:
                reason = (
                    f"Rename {', '.join(reserved)}: these file names are reserved for the test runner, "
                    "so pytest tests cannot run while they exist."
                )
                results.append(failed_result(test, reason))
                continue
            outcome = await runner.batch({**files, PYTEST_FILE: test.pytest_code}, entry, "", mode="pytest")
            passed = outcome["exit_code"] == 0 and not outcome["timed_out"]
        else:
            stdin = test.stdin if test.stdin.endswith("\n") or not test.stdin else test.stdin + "\n"
            outcome = await runner.batch(files, entry, stdin, mode="run")
            passed = (
                not outcome["timed_out"]
                and outcome["exit_code"] == 0
                and normalize_output(outcome["stdout"]) == normalize_output(test.expected_stdout)
            )
        results.append(
            {
                "test_id": test.id,
                "section_id": test.section_id,
                "name": test.name,
                "kind": test.kind,
                "passed": passed,
                "timed_out": bool(outcome["timed_out"]),
                "exit_code": outcome["exit_code"],
                "stdout": clean_text(str(outcome.get("stdout") or ""))[:MAX_SHOWN_OUTPUT],
                "stderr": clean_text(str(outcome.get("stderr") or ""))[:MAX_SHOWN_OUTPUT],
                "duration_ms": outcome["duration_ms"] if type(outcome.get("duration_ms")) is int else 0,
            }
        )
    return results


def store_test_runs(
    db: Session,
    workspace_id: int,
    files: dict,
    tests: list[TestCase],
    results: list[dict],
    requested_by: int | None = None,
) -> list[Run]:
    """One Run row with kind "test" for each test the runner actually ran, so every execution of
    a student's code is on record, with the test and the user who asked for it (the student, or a
    professor). Tests refused before running (no Python file, reserved names, runner down) have
    no row. The caller commits."""
    tests_by_id = {test.id: test for test in tests}
    runs = []
    for result in results:
        test = tests_by_id.get(result["test_id"])
        if test is None or result.get("error"):
            continue
        run = Run(
            workspace_id=workspace_id,
            section_id=test.section_id,
            kind="test",
            test_id=test.id,
            requested_by=requested_by,
            code_snapshot=files,
            stdin=test.stdin if test.kind == "io" else "",
            stdout=result["stdout"],
            stderr=result["stderr"],
            exit_code=result["exit_code"] if type(result["exit_code"]) is int else None,
            timed_out=result["timed_out"],
            duration_ms=result.get("duration_ms", 0),
        )
        db.add(run)
        runs.append(run)
    db.flush()
    return runs


def result_summary(results: list[dict]) -> list[dict]:
    """The short form stored in events: which test, passed or not."""
    return [{"test_id": r["test_id"], "name": r["name"], "passed": r["passed"]} for r in results]
