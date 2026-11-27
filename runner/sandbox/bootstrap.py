"""Runs inside the sandbox container as its entrypoint.

The runner writes one request to stdin: a decimal byte length, a newline, then that many bytes of
JSON {"files": {name: text}, "entry": "main.py", "stdin": str | null}. This script writes the files
into the tmpfs work dir and replaces itself with Python. The command line comes only from the mode
argument the runner passes ("run" or "pytest"), never from the request.

In interactive runs ("stdin" is null) stdin stays attached, so input() reads what the student types.
In batch runs the given stdin text becomes the program's whole stdin, followed by end of file.

Pytest mode runs only the professor's test_classcoder.py. Student files cannot change what pytest does:
  -P                       the current directory (/work) is not put on sys.path, so a student pytest.py
                           or _pytest/ cannot replace the real pytest from site-packages
  -c /dev/null --rootdir   no pytest.ini, tox.ini, setup.cfg or pyproject.toml is read from /work
  --noconftest             no conftest.py is loaded
  test_classcoder.py       the only file collected, so a student test_*.py is never run
                           (such files are allowed, for example a scratch test_helpers.py)
  -o pythonpath=/work      lets the test do "from main import f"; pytest adds /work to sys.path only
                           after pytest and its plugins are imported
  PYTEST_DISABLE_PLUGIN_AUTOLOAD  no installed plugin is loaded from entry points
The reserved names are also rejected below (and in runner/app/validation.py).

Test results are advisory, not proof: the test imports student code, and that code can still call
os._exit(0) while it is imported (or monkeypatch pytest at run time) and fake a pass. Professors should
read the code they grade. The API documents the same.
"""

import json
import os
import re
import resource
import sys

WORK_DIR = "/work"
FILE_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")
RESERVED_NAMES = ("__proto__", "constructor", "prototype")
PYTEST_FILE = "test_classcoder.py"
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
PYTEST_ARGV = [
    "-B",
    "-P",
    "-m",
    "pytest",
    "-q",
    "-p",
    "no:cacheprovider",
    "--noconftest",
    "-c",
    "/dev/null",
    "--rootdir=/work",
    "-o",
    "pythonpath=/work",
    "test_classcoder.py",
]
MAX_REQUEST_BYTES = 4_000_000
# CPU seconds for the program. The runner kills it after 10 s of wall time; this is the backstop that
# still ends a busy loop if the runner is gone and the container was orphaned.
CPU_SECONDS = 15


def fail(message: str) -> None:
    sys.stderr.write(f"[ClassCoder sandbox] {message}\n")
    sys.exit(2)


def read_exactly(count: int) -> bytes:
    chunks = []
    while count > 0:
        chunk = os.read(0, min(count, 65536))
        if not chunk:
            fail("The run request ended early.")
        chunks.append(chunk)
        count -= len(chunk)
    return b"".join(chunks)


def read_request() -> dict:
    # Read the length byte by byte so nothing meant for the program is consumed here.
    header = b""
    while not header.endswith(b"\n"):
        byte = os.read(0, 1)
        if not byte or len(header) > 12:
            fail("No run request received.")
        header += byte
    length = int(header.strip())
    if not 0 < length <= MAX_REQUEST_BYTES:
        fail("The run request has a bad size.")
    return json.loads(read_exactly(length).decode("utf-8"))


def is_allowed_file_name(name) -> bool:
    return (
        isinstance(name, str)
        and FILE_NAME.fullmatch(name) is not None
        and name not in (".", "..")
        and name not in RESERVED_NAMES
    )


def is_pytest_reserved_name(name: str) -> bool:
    # Student test_*.py files are allowed: pytest is told to collect only test_classcoder.py.
    lowered = name.lower()
    return lowered in PYTEST_RESERVED_NAMES or lowered.startswith(PYTEST_RESERVED_PREFIXES)


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in ("run", "pytest"):
        fail("Unknown mode.")
    request = read_request()
    files = request["files"]
    entry = request["entry"]
    for name in files:
        if not is_allowed_file_name(name):
            fail("Bad file name.")
        if mode == "pytest" and is_pytest_reserved_name(name):
            fail(f"A file named {name} is not allowed when running tests.")
    if mode == "pytest" and PYTEST_FILE not in files:
        fail(f"Pytest mode needs {PYTEST_FILE}.")
    for name, text in files.items():
        with open(os.path.join(WORK_DIR, name), "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
    if entry not in files or not entry.endswith(".py"):
        fail("Bad entry file.")

    stdin_text = request.get("stdin")
    if stdin_text is not None:
        # ".stdin" can never clash with a student file: names may not start with a dot.
        stdin_path = os.path.join(WORK_DIR, ".stdin")
        with open(stdin_path, "w", encoding="utf-8", newline="") as handle:
            handle.write(stdin_text)
        stdin_fd = os.open(stdin_path, os.O_RDONLY)
        os.unlink(stdin_path)
        os.dup2(stdin_fd, 0)
        os.close(stdin_fd)

    os.chdir(WORK_DIR)
    environment = dict(os.environ)
    if mode == "run":
        argv = [sys.executable, "-u", "-B", entry]
    else:
        argv = [sys.executable, *PYTEST_ARGV]
        environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        environment.pop("PYTEST_ADDOPTS", None)
        environment.pop("PYTEST_PLUGINS", None)
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    sys.stdout.flush()
    os.execve(sys.executable, argv, environment)


if __name__ == "__main__":
    main()
