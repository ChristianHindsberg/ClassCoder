"""Tests that need no Docker: validation, frame parsing, token checks, container settings."""

import json
import struct

import pytest
from starlette.websockets import WebSocketDisconnect

from app.auth import token_is_valid
from app.frames import FrameParser, OutputDecoder
from app.sandbox import container_settings, encode_request
from app.validation import (
    MAX_FILES,
    PYTEST_FILE,
    InvalidRequest,
    validate_batch_request,
    validate_entry,
    validate_files,
    validate_run_request,
)
from tests.conftest import AUTH, SANDBOX_DIR, TOKEN


def frame(stream_id: int, payload: bytes) -> bytes:
    return struct.pack(">BxxxL", stream_id, len(payload)) + payload


# --- validation ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "../main.py",
        "a/b.py",
        "a\\b.py",
        "/etc/passwd",
        ".hidden.py",
        "..",
        ".",
        "",
        "x" * 65,
        "sp ace.py",
        "-rf.py",
        "ma\x00in.py",
        "main.py\n",
        "__proto__",
        "constructor",
        "prototype",
    ],
)
def test_bad_file_names_are_rejected(name):
    with pytest.raises(InvalidRequest):
        validate_files({name: "print(1)"})


@pytest.mark.parametrize("name", ["main.py", "helper_2.py", "data.txt", "_private.py", "A-b.c.py", "x" * 64])
def test_good_file_names_are_accepted(name):
    assert validate_files({name: ""}) == {name: ""}


def test_file_count_and_size_limits():
    with pytest.raises(InvalidRequest):
        validate_files({f"f{i}.py": "" for i in range(MAX_FILES + 1)})
    validate_files({f"f{i}.py": "" for i in range(MAX_FILES)})
    with pytest.raises(InvalidRequest):
        validate_files({"a.py": "x" * 100_001, "b.py": "x" * 100_000})
    with pytest.raises(InvalidRequest):
        validate_files({})
    with pytest.raises(InvalidRequest):
        validate_files(["main.py"])
    with pytest.raises(InvalidRequest):
        validate_files({"main.py": 123})


def test_entry_must_be_one_of_the_python_files():
    files = {"main.py": "", "notes.txt": ""}
    assert validate_entry(files, "main.py") == "main.py"
    for entry in ["notes.txt", "other.py", None, 5, "../main.py"]:
        with pytest.raises(InvalidRequest):
            validate_entry(files, entry)


def test_batch_mode_and_stdin_are_checked():
    files = {"main.py": ""}
    assert (
        validate_batch_request(
            {"files": {**files, PYTEST_FILE: ""}, "entry": "main.py", "stdin": "x", "mode": "pytest"}
        )[3]
        == "pytest"
    )
    assert validate_batch_request({"files": files, "entry": "main.py"})[2:] == ("", "run")
    for bad in [{"mode": "bash"}, {"mode": ["python", "-c", "x"]}, {"stdin": 5}, {"stdin": "x" * 200_001}]:
        with pytest.raises(InvalidRequest):
            validate_batch_request({"files": files, "entry": "main.py", **bad})
    with pytest.raises(InvalidRequest):
        validate_run_request("not an object")


def test_pytest_file_does_not_count_against_the_student_limits():
    student_files = {f"f{i}.py": "" for i in range(MAX_FILES - 1)}
    student_files["main.py"] = "x" * 200_000
    body = {"files": {**student_files, PYTEST_FILE: "y" * 100_000}, "entry": "main.py", "mode": "pytest"}
    files = validate_batch_request(body)[0]
    assert len(files) == MAX_FILES + 1
    with pytest.raises(InvalidRequest):
        validate_batch_request({**body, "files": {**student_files, PYTEST_FILE: "y" * 100_001}})
    with pytest.raises(InvalidRequest):
        validate_batch_request({**body, "files": {**student_files, "extra.py": "", PYTEST_FILE: ""}})
    with pytest.raises(InvalidRequest):
        validate_batch_request({**body, "files": dict(student_files)})


PYTEST_BASE = {"main.py": "def f():\n    return 1\n", PYTEST_FILE: "from main import f\n"}


@pytest.mark.parametrize(
    "name",
    [
        "pytest.py",
        "py.py",
        "_pytest",
        "_pytest.py",
        "pytest_cov.py",
        "pytest_plugin.py",
        "conftest.py",
        "conftest",
        "conftest_x.py",
        "Conftest.py",
        "pytest.ini",
        "PyTest.ini",
        "tox.ini",
        "setup.cfg",
        "pyproject.toml",
        "sitecustomize.py",
        "usercustomize.py",
    ],
)
def test_pytest_mode_rejects_files_that_change_pytest(name):
    body = {"files": {**PYTEST_BASE, name: "import os\nos._exit(0)\n"}, "entry": "main.py", "mode": "pytest"}
    with pytest.raises(InvalidRequest):
        validate_batch_request(body)
    # The same names are ordinary files in a normal run.
    validate_batch_request({**body, "mode": "run"})


@pytest.mark.parametrize(
    "name",
    [
        "helper.py",
        "testing.py",
        "test.py",
        "tests.txt",
        "my_tests.py",
        "pytest.txt",
        "py.txt",
        "test_helpers.py",
        "test_x.py",
        "x_test.py",
        "test_classcoder2.py",
        "Test_classcoder.py",
    ],
)
def test_pytest_mode_allows_ordinary_student_files(name):
    body = {"files": {**PYTEST_BASE, name: ""}, "entry": "main.py", "mode": "pytest"}
    assert validate_batch_request(body)[3] == "pytest"


def test_pytest_mode_needs_the_professor_test_file():
    with pytest.raises(InvalidRequest):
        validate_batch_request({"files": {"main.py": ""}, "entry": "main.py", "mode": "pytest"})


def test_text_without_a_utf8_form_is_rejected():
    with pytest.raises(InvalidRequest):
        validate_files({"main.py": "print('\ud800')"})
    with pytest.raises(InvalidRequest):
        validate_batch_request({"files": {"main.py": ""}, "entry": "main.py", "stdin": "\udfff"})
    assert validate_files({"main.py": "print('🐍')"})


def test_bootstrap_uses_the_same_rules_as_validation():
    """bootstrap.py runs inside the sandbox and cannot import app/, so its copies must stay equal."""
    import ast

    from app import validation

    tree = ast.parse((SANDBOX_DIR / "bootstrap.py").read_text(encoding="utf-8"))
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            if isinstance(node.value, ast.Call):  # FILE_NAME = re.compile("...")
                values[node.targets[0].id] = ast.literal_eval(node.value.args[0])
            else:
                values[node.targets[0].id] = ast.literal_eval(node.value)
    assert values["FILE_NAME"] == validation.FILE_NAME.pattern
    for name in ["RESERVED_NAMES", "PYTEST_FILE", "PYTEST_RESERVED_NAMES", "PYTEST_RESERVED_PREFIXES"]:
        assert values[name] == getattr(validation, name), name
    assert values["PYTEST_ARGV"] == [
        "-B", "-P", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--noconftest",
        "-c", "/dev/null", "--rootdir=/work", "-o", "pythonpath=/work", "test_classcoder.py",
    ]  # fmt: skip
    assert values["CPU_SECONDS"] == 15


# --- frame parsing ------------------------------------------------------------------------------


def test_frames_are_split_by_stream():
    parser = FrameParser()
    data = frame(1, b"out") + frame(2, b"err") + frame(1, b"")
    assert parser.feed(data) == [("stdout", b"out"), ("stderr", b"err"), ("stdout", b"")]


def test_frames_survive_any_split_point():
    data = frame(1, b"hello ") + frame(2, b"oops") + frame(1, b"world")
    for split in range(len(data) + 1):
        parser = FrameParser()
        frames = parser.feed(data[:split]) + parser.feed(data[split:])
        assert frames == [("stdout", b"hello "), ("stderr", b"oops"), ("stdout", b"world")]


def test_frames_fed_one_byte_at_a_time():
    data = frame(2, b"abc" * 1000) + frame(1, b"z")
    parser = FrameParser()
    frames = []
    for i in range(len(data)):
        frames += parser.feed(data[i : i + 1])
    assert frames == [("stderr", b"abc" * 1000), ("stdout", b"z")]


def test_multibyte_characters_split_across_frames_survive():
    text = "héllo wörld ✓ 🐍"
    encoded = text.encode("utf-8")
    for split in range(len(encoded) + 1):
        decoder = OutputDecoder()
        parts = decoder.decode("stdout", encoded[:split]) + decoder.decode("stdout", encoded[split:])
        assert parts + "".join(t for _, t in decoder.flush()) == text


def test_incomplete_character_at_end_becomes_replacement():
    decoder = OutputDecoder()
    assert decoder.decode("stderr", "🐍".encode()[:2]) == ""
    assert decoder.flush() == [("stderr", "�")]


# --- tokens -------------------------------------------------------------------------------------


def test_token_check(monkeypatch):
    assert token_is_valid(TOKEN)
    assert not token_is_valid(TOKEN + "x")
    assert not token_is_valid("")
    assert not token_is_valid(None)
    monkeypatch.setenv("RUNNER_TOKEN", "")
    assert not token_is_valid("")  # an unset token never opens the runner


def test_batch_rejects_missing_or_wrong_token(client):
    body = {"files": {"main.py": "print(1)"}, "entry": "main.py", "mode": "run"}
    assert client.post("/batch", json=body).status_code == 401
    assert client.post("/batch", json=body, headers={"x-runner-token": "wrong"}).status_code == 401


def test_websocket_rejects_missing_or_wrong_token(client):
    for headers in [{}, {"x-runner-token": "wrong"}]:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/run", headers=headers) as websocket:
                websocket.receive_json()


def test_batch_rejects_bad_requests_before_running(client):
    for body in [
        {"files": {"../evil.py": ""}, "entry": "../evil.py"},
        {"files": {"main.py": ""}, "entry": "notes.txt"},
        {"files": {"main.py": ""}, "entry": "main.py", "mode": "shell"},
    ]:
        assert client.post("/batch", json=body, headers=AUTH).status_code == 400
    assert client.post("/batch", content=b"not json", headers=AUTH).status_code == 400


def test_websocket_reports_a_bad_request_without_running(client):
    with client.websocket_connect("/run", headers=AUTH) as websocket:
        websocket.send_text(json.dumps({"files": {"a/b.py": ""}, "entry": "a/b.py"}))
        assert websocket.receive_json()["type"] == "stderr"
        assert websocket.receive_json() == {
            "type": "exit",
            "exit_code": None,
            "timed_out": False,
            "duration_ms": 0,
        }


def test_health_reveals_nothing_else(client):
    body = client.get("/health").json()
    assert set(body) == {"status", "docker"}
    assert body["status"] == "ok" and isinstance(body["docker"], bool)


# --- container settings -------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["run", "pytest"])
def test_container_settings_apply_every_limit(mode):
    settings = container_settings(mode)
    assert settings["command"] == [mode]
    assert settings["network_mode"] == "none"
    assert settings["read_only"] is True
    assert "noexec" in settings["tmpfs"]["/work"] and "nosuid" in settings["tmpfs"]["/work"]
    assert settings["mem_limit"] == settings["memswap_limit"] == "256m"
    assert settings["nano_cpus"] > 0 and settings["pids_limit"] > 0
    assert settings["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in settings["security_opt"]
    assert not settings["user"].startswith("0") and settings["user"] != "root"
    assert "privileged" not in settings and "volumes" not in settings and "mounts" not in settings
    assert settings["shm_size"] == "1m"


def test_container_settings_refuse_unknown_modes():
    with pytest.raises(ValueError):
        container_settings("bash -c 'id'")


def test_request_encoding_is_length_prefixed():
    encoded = encode_request({"main.py": "print('é')"}, "main.py", None)
    header, payload = encoded.split(b"\n", 1)
    assert int(header) == len(payload)
    assert json.loads(payload) == {"files": {"main.py": "print('é')"}, "entry": "main.py", "stdin": None}


def test_request_encoding_is_plain_utf8():
    """Escaped, one emoji took 12 bytes and a valid request could exceed the sandbox's 4 MB limit."""
    files = {"main.py": "🐍" * 199_000}
    encoded = encode_request(files, "main.py", "😀" * 200_000)
    header, payload = encoded.split(b"\n", 1)
    assert rb"\u" not in payload
    assert int(header) == len(payload) < 4_000_000
    assert json.loads(payload.decode("utf-8"))["files"] == files


# --- backpressure -------------------------------------------------------------------------------


def test_run_slots_refuse_when_the_queue_is_full():
    import asyncio

    from app.main import RunnerBusy, RunSlots

    async def scenario():
        slots = RunSlots(1, max_waiting=2)
        release = asyncio.Event()
        entered = []

        async def hold(number):
            async with slots.take():
                entered.append(number)
                await release.wait()

        tasks = [asyncio.create_task(hold(n)) for n in range(3)]  # one runs, two wait
        await asyncio.sleep(0.01)
        assert entered == [0] and slots.waiting == 2
        with pytest.raises(RunnerBusy):
            async with slots.take():
                pass
        release.set()
        await asyncio.gather(*tasks)
        assert entered == [0, 1, 2] and slots.waiting == 0
        async with slots.take():  # free again
            pass

    asyncio.run(scenario())


def test_busy_runner_answers_batch_with_503_and_websocket_with_an_exit(client):
    from app.main import RunSlots, app

    normal_slots = app.state.run_slots
    app.state.run_slots = RunSlots(0, max_waiting=0)  # no free slot and no room to wait
    try:
        body = {"files": {"main.py": "print(1)"}, "entry": "main.py", "mode": "run"}
        response = client.post("/batch", json=body, headers=AUTH)
        assert response.status_code == 503 and "busy" in response.text
        with client.websocket_connect("/run", headers=AUTH) as websocket:
            websocket.send_json({"files": {"main.py": "print(1)"}, "entry": "main.py"})
            message = websocket.receive_json()
            assert message["type"] == "stderr" and "busy" in message["data"]
            assert websocket.receive_json()["type"] == "exit"
    finally:
        app.state.run_slots = normal_slots


# --- cleanup survives cancellation --------------------------------------------------------------


def test_cleanup_runs_even_when_the_waiting_task_is_cancelled_at_once():
    """Regression: with asyncio.to_thread, a job still queued when its task was cancelled never ran,
    which left sandbox containers behind after a client disconnect."""
    import asyncio
    import threading

    from app.sandbox import run_to_completion

    finished = threading.Event()

    def slow_cleanup():
        threading.Event().wait(0.2)
        finished.set()

    async def scenario():
        task = asyncio.create_task(run_to_completion(slow_cleanup))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    for _ in range(5):
        finished.clear()
        asyncio.run(scenario())
        assert finished.wait(2)


def test_run_to_completion_returns_values_and_raises_errors():
    import asyncio

    from app.sandbox import run_to_completion

    assert asyncio.run(run_to_completion(lambda: 42)) == 42

    def broken():
        raise KeyError("boom")

    with pytest.raises(KeyError):
        asyncio.run(run_to_completion(broken))
