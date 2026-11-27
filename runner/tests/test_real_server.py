"""The runner served by real uvicorn, talked to with the `websockets` library like api/app/runner_client.py.

TestClient cancels the app on close; a real server instead delivers a disconnect, so both paths are tested.
"""

import asyncio
import json
import socket
import threading
import time

import pytest
import uvicorn
import websockets

from app import config
from app.main import app
from tests.conftest import AUTH, INSTANCE

pytestmark = pytest.mark.docker


@pytest.fixture(scope="module")
def server_url(docker_api):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started
    yield f"ws://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(10)


def sandbox_count(docker_api) -> int:
    return len(docker_api.api.containers(all=True, filters={"label": f"{config.INSTANCE_LABEL}={INSTANCE}"}))


async def wait_for_no_containers(docker_api, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if sandbox_count(docker_api) == 0:
            return True
        await asyncio.sleep(0.1)
    return sandbox_count(docker_api) == 0


def test_wrong_token_is_refused_at_the_handshake(server_url):
    async def attempt(headers):
        with pytest.raises(websockets.InvalidStatus):
            async with websockets.connect(f"{server_url}/run", additional_headers=headers):
                pass

    asyncio.run(attempt({}))
    asyncio.run(attempt({"x-runner-token": "wrong"}))


def test_input_round_trip_with_the_api_client_library(server_url):
    async def scenario():
        async with websockets.connect(
            f"{server_url}/run", additional_headers=AUTH, max_size=2**22
        ) as connection:
            await connection.send(
                json.dumps({"files": {"main.py": "print('Hi ' + input('? '))"}, "entry": "main.py"})
            )
            assert json.loads(await connection.recv()) == {"type": "stdout", "data": "? "}
            await connection.send(json.dumps({"type": "stdin", "data": "Grace\n"}))
            messages = [json.loads(raw) async for raw in connection]
        return messages

    messages = asyncio.run(scenario())
    assert messages[0] == {"type": "stdout", "data": "Hi Grace\n"}
    assert messages[-1]["type"] == "exit" and messages[-1]["exit_code"] == 0


def test_client_disconnect_kills_the_container(server_url, docker_api):
    async def scenario():
        connection = await websockets.connect(f"{server_url}/run", additional_headers=AUTH)
        await connection.send(
            json.dumps({"files": {"main.py": "print('go')\nwhile True:\n    pass"}, "entry": "main.py"})
        )
        assert json.loads(await connection.recv())["data"] == "go\n"
        assert sandbox_count(docker_api) == 1
        closed_at = time.monotonic()
        await connection.close()
        gone = await wait_for_no_containers(docker_api, 4)
        return gone, time.monotonic() - closed_at

    gone, seconds = asyncio.run(scenario())
    assert gone, "container still present after the client disconnected"
    assert seconds < 5


def test_dropped_tcp_connection_kills_the_container(server_url, docker_api):
    """The client vanishes without a close handshake (for example the API process dies)."""

    async def scenario():
        connection = await websockets.connect(f"{server_url}/run", additional_headers=AUTH)
        await connection.send(
            json.dumps({"files": {"main.py": "print('go')\nwhile True:\n    pass"}, "entry": "main.py"})
        )
        assert json.loads(await connection.recv())["data"] == "go\n"
        connection.transport.abort()
        return await wait_for_no_containers(docker_api, 4)

    assert asyncio.run(scenario())


def test_batch_client_disconnect_kills_the_container(server_url, docker_api):
    """The API gives up on a /batch call (timeout or crash): the run stops at once,
    instead of holding a slot for 10 s."""
    import httpx

    http_url = server_url.replace("ws://", "http://")
    body = {"files": {"main.py": "while True:\n    pass"}, "entry": "main.py", "stdin": "", "mode": "run"}

    async def scenario():
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=3.0)) as http:
            with pytest.raises(httpx.ReadTimeout):
                await http.post(f"{http_url}/batch", json=body, headers=AUTH)
        gave_up_at = time.monotonic()
        gone = await wait_for_no_containers(docker_api, 4)
        return gone, time.monotonic() - gave_up_at

    gone, seconds = asyncio.run(scenario())
    assert gone, "container still present after the batch client disconnected"
    assert seconds < 5
