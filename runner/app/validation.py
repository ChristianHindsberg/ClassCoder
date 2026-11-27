"""Checks every run request before anything reaches Docker. Same file rules as api/app/files.py.

runner/sandbox/bootstrap.py repeats the file name and pytest rules inside the container, so a bug or
bypass here still cannot write a reserved file.
"""

import re

FILE_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")
# Names that are special to JavaScript objects; the API and the web app reject them too.
RESERVED_NAMES = ("__proto__", "constructor", "prototype")
PYTEST_FILE = "test_classcoder.py"
# In pytest mode these student files could change what pytest does or replace pytest itself.
# The sandbox command line already ignores them (see bootstrap.py); rejecting them is a second wall.
PYTEST_RESERVED_NAMES = (
    "pytest.py",
    "py.py",
    "pytest.ini",
    "tox.ini",
    "setup.cfg",
    "pyproject.toml",
    "sitecustomize.py",
    "usercustomize.py",
)
PYTEST_RESERVED_PREFIXES = ("_pytest", "pytest_", "conftest")
MAX_FILES = 20
MAX_TOTAL_CHARS = 200_000
# The professor's test file comes on top of the student's files and has its own limit, the same as
# the API's limit for pytest_code (api/app/routes/labs.py).
MAX_PYTEST_CHARS = 100_000
MAX_STDIN_CHARS = 200_000
MODES = ("run", "pytest")


class InvalidRequest(Exception):
    pass


def validate_files(files) -> dict[str, str]:
    if not isinstance(files, dict) or not files:
        raise InvalidRequest("A run needs at least one file.")
    if len(files) > MAX_FILES:
        raise InvalidRequest(f"A run can have at most {MAX_FILES} files.")
    total = 0
    for name, content in files.items():
        if not is_allowed_file_name(name):
            raise InvalidRequest(f"Not an allowed file name: {name!r}")
        if not isinstance(content, str):
            raise InvalidRequest(f"File {name} must contain text.")
        require_utf8(content, f"File {name}")
        total += len(content)
    if total > MAX_TOTAL_CHARS:
        raise InvalidRequest("The files are too large.")
    return dict(files)


def is_allowed_file_name(name) -> bool:
    return (
        isinstance(name, str)
        and FILE_NAME.fullmatch(name) is not None
        and name not in (".", "..")
        and name not in RESERVED_NAMES
    )


def require_utf8(text: str, what: str) -> None:
    """JSON can carry lone surrogates (a backslash-u escape from D800 to DFFF), which have no UTF-8 form
    and so cannot be sent to the sandbox."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as error:
        raise InvalidRequest(f"{what} contains characters that are not valid text.") from error


def is_pytest_reserved_name(name: str) -> bool:
    # Student test_*.py files are allowed: pytest is told to collect only test_classcoder.py.
    lowered = name.lower()
    return lowered in PYTEST_RESERVED_NAMES or lowered.startswith(PYTEST_RESERVED_PREFIXES)


def validate_pytest_files(files: dict) -> None:
    """Pytest mode runs the professor's test_classcoder.py against the student's files."""
    if PYTEST_FILE not in files:
        raise InvalidRequest(f"Pytest mode needs the file {PYTEST_FILE}.")
    for name in files:
        if is_pytest_reserved_name(name):
            raise InvalidRequest(f"A file named {name} is not allowed when running tests. Please rename it.")


def validate_entry(files: dict, entry) -> str:
    if not isinstance(entry, str) or entry not in files or not entry.endswith(".py"):
        raise InvalidRequest("The entry must be one of the Python files.")
    return entry


def validate_mode(mode) -> str:
    if mode not in MODES:
        raise InvalidRequest("Mode must be 'run' or 'pytest'.")
    return mode


def validate_stdin(stdin) -> str:
    if stdin is None:
        return ""
    if not isinstance(stdin, str):
        raise InvalidRequest("stdin must be text.")
    if len(stdin) > MAX_STDIN_CHARS:
        raise InvalidRequest("stdin is too large.")
    require_utf8(stdin, "stdin")
    return stdin


def validate_run_request(message) -> tuple[dict[str, str], str]:
    """The first message of an interactive run: {"files", "entry"}."""
    if not isinstance(message, dict):
        raise InvalidRequest("Expected a JSON object.")
    files = validate_files(message.get("files"))
    return files, validate_entry(files, message.get("entry"))


def validate_batch_request(body) -> tuple[dict[str, str], str, str, str]:
    """A batch run: {"files", "entry", "stdin", "mode"}."""
    if not isinstance(body, dict):
        raise InvalidRequest("Expected a JSON object.")
    mode = validate_mode(body.get("mode", "run"))
    files = body.get("files")
    if mode == "pytest":
        files = validate_files_with_pytest(files)
    else:
        files = validate_files(files)
    entry = validate_entry(files, body.get("entry"))
    stdin = validate_stdin(body.get("stdin"))
    return files, entry, stdin, mode


def validate_files_with_pytest(files) -> dict[str, str]:
    """The student's files keep the normal limits; test_classcoder.py is counted on its own, so a
    student close to the file limits can still be tested."""
    if not isinstance(files, dict) or PYTEST_FILE not in files:
        raise InvalidRequest(f"Pytest mode needs the file {PYTEST_FILE}.")
    test_code = files[PYTEST_FILE]
    if not isinstance(test_code, str):
        raise InvalidRequest(f"File {PYTEST_FILE} must contain text.")
    if len(test_code) > MAX_PYTEST_CHARS:
        raise InvalidRequest("The test file is too large.")
    require_utf8(test_code, f"File {PYTEST_FILE}")
    student_files = validate_files({name: text for name, text in files.items() if name != PYTEST_FILE})
    validate_pytest_files({**student_files, PYTEST_FILE: test_code})
    return {**student_files, PYTEST_FILE: test_code}
