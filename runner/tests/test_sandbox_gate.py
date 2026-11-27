"""Stage 1 gate: real runs in the real sandbox image. Skipped when no Docker daemon is reachable."""

import time

import pytest

from app import config
from tests.conftest import AUTH, INSTANCE

pytestmark = pytest.mark.docker


@pytest.fixture(autouse=True)
def _needs_docker(docker_api):
    return docker_api


def sandbox_containers(docker_api) -> list:
    # The low-level call lists without inspecting each container, so a removal in between cannot 404.
    return docker_api.api.containers(all=True, filters={"label": f"{config.INSTANCE_LABEL}={INSTANCE}"})


def wait_until(condition, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.1)
    return condition()


def run_interactive(client, code: str, files: dict | None = None) -> tuple[str, str, dict]:
    """Runs main.py over the WebSocket with no input and returns (stdout, stderr, exit message)."""
    output = {"stdout": "", "stderr": ""}
    with client.websocket_connect("/run", headers=AUTH) as websocket:
        websocket.send_json({"files": {"main.py": code, **(files or {})}, "entry": "main.py"})
        while True:
            message = websocket.receive_json()
            if message["type"] == "exit":
                return output["stdout"], output["stderr"], message
            output[message["type"]] += message["data"]


def run_batch(client, files: dict, stdin: str = "", mode: str = "run") -> dict:
    response = client.post(
        "/batch", json={"files": files, "entry": "main.py", "stdin": stdin, "mode": mode}, headers=AUTH
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_health_reports_docker_ready(client):
    assert client.get("/health").json() == {"status": "ok", "docker": True}


def test_hello_world_prints(client):
    stdout, stderr, result = run_interactive(client, 'print("Hello, world!")')
    assert stdout == "Hello, world!\n"
    assert stderr == ""
    assert result["exit_code"] == 0 and result["timed_out"] is False
    assert isinstance(result["duration_ms"], int)


def test_input_program_receives_stdin_over_websocket(client):
    code = (
        'name = input("What is your name? ")\n'
        'age = int(input("Age? "))\n'
        'print(f"Hello, {name}! Next year you are {age + 1}.")'
    )
    stdout = ""
    with client.websocket_connect("/run", headers=AUTH) as websocket:
        websocket.send_json({"files": {"main.py": code}, "entry": "main.py"})
        assert websocket.receive_json() == {"type": "stdout", "data": "What is your name? "}
        websocket.send_json({"type": "stdin", "data": "Ada\n"})
        assert websocket.receive_json() == {"type": "stdout", "data": "Age? "}
        websocket.send_json({"type": "stdin", "data": "36\n"})
        while (message := websocket.receive_json())["type"] != "exit":
            stdout += message["data"]
    assert stdout == "Hello, Ada! Next year you are 37.\n"
    assert message["exit_code"] == 0


def test_stderr_and_exit_code_are_reported(client):
    stdout, stderr, result = run_interactive(client, 'print("before")\nraise SystemExit("bad")')
    assert stdout == "before\n"
    assert "bad" in stderr
    assert result["exit_code"] == 1


def test_multi_file_import_and_unicode(client):
    stdout, _, result = run_interactive(
        client, "import helper\nhelper.greet()", {"helper.py": 'def greet():\n    print("héllo ✓ 🐍" * 3)'}
    )
    assert stdout == "héllo ✓ 🐍" * 3 + "\n"
    assert result["exit_code"] == 0


def test_infinite_loop_is_killed_at_ten_seconds(client):
    started = time.monotonic()
    _, _, result = run_interactive(client, "while True:\n    pass")
    elapsed = time.monotonic() - started
    assert result["timed_out"] is True
    assert result["exit_code"] is None
    assert 9_500 <= result["duration_ms"] <= 11_500, result
    assert elapsed < 14, elapsed


def test_program_waiting_for_input_is_killed_at_ten_seconds(client):
    _, _, result = run_interactive(client, "input()")
    assert result["timed_out"] is True
    assert 9_500 <= result["duration_ms"] <= 11_500


def test_sandbox_has_no_network(client):
    code = """
import os, socket
try:
    socket.create_connection(("1.1.1.1", 80), timeout=3)
    print("CONNECTED")
except OSError as error:
    print("connect failed:", type(error).__name__)
try:
    socket.getaddrinfo("example.com", 80)
    print("RESOLVED")
except OSError as error:
    print("dns failed:", type(error).__name__)
print("interfaces:", sorted(os.listdir("/sys/class/net")))
"""
    stdout, _, result = run_interactive(client, code)
    assert "CONNECTED" not in stdout and "RESOLVED" not in stdout
    assert "connect failed" in stdout and "dns failed" in stdout
    assert "interfaces: ['lo']" in stdout
    assert result["exit_code"] == 0


def test_allocating_512_mb_is_stopped(client):
    code = """
chunks = []
try:
    for _ in range(64):
        chunks.append(b"x" * (8 * 1024 * 1024))
    print("ALLOCATED 512 MB")
except MemoryError:
    print("MemoryError")
"""
    stdout, stderr, result = run_interactive(client, code)
    assert "ALLOCATED" not in stdout
    killed_by_oom = result["exit_code"] == 137 and "256 MB" in stderr
    assert killed_by_oom or "MemoryError" in stdout, (stdout, stderr, result)


def test_writing_outside_the_work_dir_fails(client):
    code = """
import os, subprocess
for path in ["/etc/evil", "/usr/evil", "/opt/classcoder/bootstrap.py", "/tmp/evil", "/evil", "/var/tmp/evil"]:
    try:
        with open(path, "w") as handle:
            handle.write("x")
        print("WROTE", path)
    except OSError as error:
        print("blocked", path, error.errno)
with open("/work/ok.txt", "w") as handle:
    handle.write("fine")
print("work dir writable")
with open("/work/tool.sh", "w") as handle:
    handle.write("#!/bin/sh\\necho EXECUTED\\n")
os.chmod("/work/tool.sh", 0o755)
try:
    subprocess.run(["/work/tool.sh"])
    print("EXECUTED FROM WORK")
except PermissionError:
    print("work dir is noexec")
"""
    stdout, stderr, result = run_interactive(client, code)
    assert "WROTE" not in stdout, stdout
    assert stdout.count("blocked") == 6
    assert "work dir writable" in stdout
    assert "work dir is noexec" in stdout and "EXECUTED" not in stdout
    assert result["exit_code"] == 0, stderr


def test_process_is_not_root_and_has_no_privileges(client):
    code = """
import os
print("uid", os.getuid(), os.geteuid(), os.getgid())
status = dict(line.split(":", 1) for line in open("/proc/self/status").read().splitlines() if ":" in line)
print("CapEff", status["CapEff"].strip())
print("CapBnd", status["CapBnd"].strip())
print("NoNewPrivs", status["NoNewPrivs"].strip())
"""
    stdout, _, result = run_interactive(client, code)
    assert "uid 10001 10001 10001" in stdout
    assert "CapEff 0000000000000000" in stdout
    assert "CapBnd 0000000000000000" in stdout
    assert "NoNewPrivs 1" in stdout
    assert result["exit_code"] == 0


def test_container_is_gone_after_the_run(client, docker_api):
    assert sandbox_containers(docker_api) == []
    with client.websocket_connect("/run", headers=AUTH) as websocket:
        websocket.send_json(
            {"files": {"main.py": 'print("started")\ninput()\nprint("done")'}, "entry": "main.py"}
        )
        assert websocket.receive_json() == {"type": "stdout", "data": "started\n"}
        running = sandbox_containers(docker_api)
        assert len(running) == 1  # proves the label lookup sees our container
        websocket.send_json({"type": "stdin", "data": "\n"})
        while websocket.receive_json()["type"] != "exit":
            pass
    assert wait_until(lambda: sandbox_containers(docker_api) == [], 5)
    run_batch(client, {"main.py": "print(1)"})
    assert sandbox_containers(docker_api) == []


def test_pids_limit_stops_forking(client):
    code = """
import os, time
count = 0
try:
    while count < 1000:
        if os.fork() == 0:
            time.sleep(30)
            os._exit(0)
        count += 1
except OSError as error:
    print("fork failed after", count, type(error).__name__)
"""
    stdout, _, result = run_interactive(client, code)
    assert "fork failed after" in stdout, stdout
    count = int(stdout.split("fork failed after")[1].split()[0])
    assert count < config.PIDS_LIMIT
    assert result["timed_out"] is False  # the children die with the container's first process


def test_fork_bomb_is_contained(client, docker_api):
    code = """
import os
while True:
    try:
        os.fork()
    except OSError:
        pass
"""
    started = time.monotonic()
    _, _, result = run_interactive(client, code)
    assert time.monotonic() - started < 15
    assert result["timed_out"] is True
    assert wait_until(lambda: sandbox_containers(docker_api) == [], 5)
    stdout, _, after = run_interactive(client, 'print("still fine")')
    assert stdout == "still fine\n" and after["exit_code"] == 0


def test_output_flood_is_capped_over_websocket(client):
    started = time.monotonic()
    stdout, stderr, result = run_interactive(client, 'while True:\n    print("x" * 1000)')
    assert len(stdout.encode()) <= config.OUTPUT_LIMIT_BYTES
    assert len(stdout) > config.OUTPUT_LIMIT_BYTES * 0.9
    assert "Output limit reached" in stderr
    assert result["timed_out"] is False and result["exit_code"] is None
    assert time.monotonic() - started < 8


def test_output_flood_is_capped_in_batch(client):
    result = run_batch(
        client,
        {"main.py": "import sys\nwhile True:\n    sys.stderr.write('e' * 5000)\n    print('o' * 3000)"},
    )
    assert len(result["stdout"]) + len(result["stderr"]) <= config.OUTPUT_LIMIT_BYTES + 200
    assert "Output limit reached" in result["stderr"]
    assert result["timed_out"] is False


def test_batch_run_with_stdin(client):
    result = run_batch(
        client, {"main.py": "a = int(input())\nb = int(input())\nprint(a + b)"}, stdin="2\n40\n"
    )
    assert result == {
        "stdout": "42\n",
        "stderr": "",
        "exit_code": 0,
        "timed_out": False,
        "duration_ms": result["duration_ms"],
    }


def test_batch_stdin_ends_with_eof(client):
    result = run_batch(client, {"main.py": "print(input())\ninput()"}, stdin="only line\n")
    assert result["stdout"] == "only line\n"
    assert "EOFError" in result["stderr"]
    assert result["exit_code"] == 1 and result["timed_out"] is False


PROFESSOR_TESTS = """
from main import add

def test_add_small():
    assert add(2, 3) == 5

def test_add_negative():
    assert add(-1, -1) == -2
"""


def test_pytest_mode_reports_pass(client):
    result = run_batch(
        client,
        {"main.py": "def add(a, b):\n    return a + b\n", "test_classcoder.py": PROFESSOR_TESTS},
        mode="pytest",
    )
    assert result["exit_code"] == 0, result
    assert "2 passed" in result["stdout"]


def test_pytest_mode_reports_fail(client):
    result = run_batch(
        client,
        {"main.py": "def add(a, b):\n    return a - b\n", "test_classcoder.py": PROFESSOR_TESTS},
        mode="pytest",
    )
    assert result["exit_code"] == 1, result
    assert "2 failed" in result["stdout"]


def test_pytest_mode_times_out(client):
    result = run_batch(
        client,
        {"main.py": "def add(a, b):\n    while True:\n        pass\n", "test_classcoder.py": PROFESSOR_TESTS},
        mode="pytest",
    )
    assert result["timed_out"] is True and result["exit_code"] is None, result


# --- student files cannot fake a pytest pass ----------------------------------------------------
# What is still possible, and why test results are advisory: the professor's test imports student
# code, and that code can call os._exit(0) while it is imported (or patch pytest at run time) and so
# fake a pass. The checks below only make sure no *other* student file changes what pytest does.

FAILING_STUDENT = {"main.py": "def f():\n    return 1\n"}
FAILING_PROFESSOR_TEST = "from main import f\n\ndef test_f():\n    assert f() == 2\n"
EXIT_ZERO = "import os\nos._exit(0)\n"
HOSTILE_FILES = {
    "pytest.py": "raise SystemExit(0)\n",
    "py.py": "raise SystemExit(0)\n",
    "_pytest.py": "raise SystemExit(0)\n",
    "pytest_evil.py": EXIT_ZERO,
    "conftest.py": EXIT_ZERO,
    "pytest.ini": "[pytest]\naddopts = --co\n",
    "tox.ini": "[pytest]\naddopts = --co\n",
    "setup.cfg": "[tool:pytest]\naddopts = --co\n",
    "pyproject.toml": '[tool.pytest.ini_options]\naddopts = "--co"\n',
    "sitecustomize.py": EXIT_ZERO,
    "usercustomize.py": EXIT_ZERO,
}
# Allowed in pytest mode, but never collected: only test_classcoder.py is named on the command line.
STUDENT_TEST_FILES = {
    "test_x.py": "def test_x():\n    pass\n",
    "x_test.py": "def test_y():\n    pass\n",
}


def post_batch(client, files: dict, mode: str = "pytest"):
    return client.post("/batch", json={"files": files, "entry": "main.py", "mode": mode}, headers=AUTH)


@pytest.mark.parametrize(
    "name, text",
    [
        ("pytest.py", "raise SystemExit(0)\n"),
        ("conftest.py", EXIT_ZERO),
        ("pytest.ini", "[pytest]\naddopts = --co\n"),
    ],
)
def test_runner_rejects_reserved_student_files_in_pytest_mode(client, name, text):
    files = {**FAILING_STUDENT, name: text, "test_classcoder.py": FAILING_PROFESSOR_TEST}
    response = post_batch(client, files)
    assert response.status_code == 400 and name in response.text, response.text


def test_bootstrap_rejects_reserved_files_on_its_own():
    """Skips the runner's validation and talks to the sandbox directly: bootstrap.py must refuse too."""
    import asyncio

    from app.sandbox import SandboxRun

    for name, text in HOSTILE_FILES.items():
        files = {**FAILING_STUDENT, name: text, "test_classcoder.py": FAILING_PROFESSOR_TEST}
        output = []

        async def collect(stream, text, output=output):
            output.append(text)

        result = asyncio.run(SandboxRun(files, "main.py", "pytest", batch_stdin="").run(collect))
        assert result["exit_code"] == 2, (name, result, output)
        assert f"A file named {name} is not allowed" in "".join(output), name


def test_pytest_command_line_ignores_reserved_files(docker_api):
    """The third wall: even if both name checks were gone, the pytest command line ignores every hostile
    file. Writes all of them next to a failing professor test and runs the exact argv from bootstrap.py."""
    import ast
    import json

    from tests.conftest import SANDBOX_DIR

    tree = ast.parse((SANDBOX_DIR / "bootstrap.py").read_text(encoding="utf-8"))
    pytest_argv = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "PYTEST_ARGV"
    )
    launcher = (
        "import json, os, sys\n"
        "files, argv = json.loads(sys.argv[1]), json.loads(sys.argv[2])\n"
        "os.chdir('/work')\n"
        "for name, text in files.items():\n"
        "    open(name, 'w').write(text)\n"
        "environment = {**os.environ, 'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1'}\n"
        "os.execve(sys.executable, [sys.executable, *argv], environment)\n"
    )

    def run(files: dict) -> tuple[int, str]:
        container = docker_api.containers.run(
            config.sandbox_image(),
            entrypoint=["python", "-c", launcher],
            command=[json.dumps(files), json.dumps(pytest_argv)],
            user=config.SANDBOX_USER,
            network_mode="none",
            read_only=True,
            tmpfs={"/work": "rw,noexec,nosuid,nodev,size=16m,uid=10001,gid=10001,mode=0700"},
            detach=True,
        )
        try:
            status = container.wait(timeout=60)["StatusCode"]
            return status, container.logs().decode("utf-8", "replace")
        finally:
            container.remove(force=True)

    hostile = {**HOSTILE_FILES, **STUDENT_TEST_FILES}
    status, output = run({**FAILING_STUDENT, **hostile, "test_classcoder.py": FAILING_PROFESSOR_TEST})
    assert status == 1 and "1 failed" in output, output
    assert "test_x" not in output and "test_y" not in output, output
    # And the same command line passes a correct solution, importing main from /work.
    passing = {**hostile, "main.py": "def f():\n    return 2\n"}
    status, output = run({**passing, "test_classcoder.py": FAILING_PROFESSOR_TEST})
    assert status == 0 and "1 passed" in output, output


def test_pytest_mode_pass_and_fail_with_from_main_import(client):
    professor = "from main import f\n\ndef test_f():\n    assert f() == 2\n"
    helper = {"helper.py": "def two():\n    return 2\n"}  # main may import its own modules from /work
    passing = {"main.py": "from helper import two\n\ndef f():\n    return two()\n", **helper}
    result = run_batch(client, {**passing, "test_classcoder.py": professor}, mode="pytest")
    assert result["exit_code"] == 0 and "1 passed" in result["stdout"], result
    result = run_batch(client, {**FAILING_STUDENT, "test_classcoder.py": professor}, mode="pytest")
    assert result["exit_code"] == 1 and "1 failed" in result["stdout"], result


def test_student_test_files_are_allowed_but_not_collected(client):
    """A scratch test_helpers.py must not fail every professor test, and its tests never run."""
    scratch = {"test_helpers.py": "import os\n\ndef test_scratch():\n    os._exit(0)\n"}
    professor = "from main import f\n\ndef test_f():\n    assert f() == 2\n"
    passing = {"main.py": "def f():\n    return 2\n", **scratch, "test_classcoder.py": professor}
    result = run_batch(client, passing, mode="pytest")
    assert result["exit_code"] == 0 and "1 passed" in result["stdout"], result
    result = run_batch(client, {**FAILING_STUDENT, **scratch, "test_classcoder.py": professor}, mode="pytest")
    assert result["exit_code"] == 1 and "1 failed" in result["stdout"], result
    assert "test_scratch" not in result["stdout"]


# --- extra limits -------------------------------------------------------------------------------


def test_cpu_time_limit_and_small_shm_are_set(client):
    code = (
        "import os, resource\n"
        "print(resource.getrlimit(resource.RLIMIT_CPU))\n"
        "stats = os.statvfs('/dev/shm')\n"
        "print(stats.f_blocks * stats.f_frsize)\n"
    )
    result = run_batch(client, {"main.py": code})
    lines = result["stdout"].split()
    assert result["stdout"].startswith("(15, 15)"), result
    assert int(lines[-1]) <= 1024 * 1024, result


def test_large_emoji_request_fits(client):
    """200k characters of files plus 200k of stdin, all 4-byte UTF-8; escaped JSON would be 4.8 MB."""
    data = "😀" * 199_900
    code = f'import sys\nDATA = "{data}"\nprint(len(DATA), len(sys.stdin.read()))\n'
    assert len(code) <= 200_000
    result = run_batch(client, {"main.py": code}, stdin="🐍" * 200_000)
    assert result["stdout"] == "199900 200000\n", (result["stderr"][-500:], result["exit_code"])
    assert result["exit_code"] == 0


def test_disconnecting_mid_run_kills_the_container(client, docker_api):
    # Repeated, and after a timed-out run, because the bug this guards against was a race.
    run_interactive(client, "input()")
    for _ in range(3):
        with client.websocket_connect("/run", headers=AUTH) as websocket:
            code = 'print("go")\nwhile True:\n    pass'
            websocket.send_json({"files": {"main.py": code}, "entry": "main.py"})
            assert websocket.receive_json() == {"type": "stdout", "data": "go\n"}
            assert len(sandbox_containers(docker_api)) == 1
            closed_at = time.monotonic()
        # Closing happens well before the 10 s timeout, so a quick removal proves the disconnect killed it.
        assert wait_until(lambda: sandbox_containers(docker_api) == [], 4)
        assert time.monotonic() - closed_at < 5


def test_stop_message_kills_the_program(client):
    with client.websocket_connect("/run", headers=AUTH) as websocket:
        websocket.send_json({"files": {"main.py": 'print("go")\nwhile True:\n    pass'}, "entry": "main.py"})
        assert websocket.receive_json()["type"] == "stdout"
        websocket.send_json({"type": "stop"})
        message = websocket.receive_json()
    assert message["type"] == "exit"
    assert message["exit_code"] is None and message["timed_out"] is False
    assert message["duration_ms"] < 5_000


def test_leftover_sweep_only_removes_old_containers(docker_api):
    from app.sandbox import container_settings, remove_leftover_containers

    settings = container_settings("run")
    orphan = docker_api.containers.create(**settings)
    try:
        remove_leftover_containers(older_than_seconds=60, label=f"{config.INSTANCE_LABEL}={INSTANCE}")
        assert len(sandbox_containers(docker_api)) == 1  # young: might be another runner's live run
        remove_leftover_containers(older_than_seconds=0, label=f"{config.INSTANCE_LABEL}={INSTANCE}")
        assert sandbox_containers(docker_api) == []
    finally:
        try:
            orphan.remove(force=True)
        except Exception:
            pass
