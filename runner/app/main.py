"""ClassCoder runner service. Its only client is the API (api/app/runner_client.py).

  GET  /health   {"status": "ok", "docker": bool}; no token, reveals nothing else.
  WS   /run      header x-runner-token. First message {"files": {name: text}, "entry": "main.py"};
                 then {"type": "stdin", "data": str} or {"type": "stop"} from the client.
                 Sends {"type": "stdout"|"stderr", "data": str} as output arrives, then
                 {"type": "exit", "exit_code": int | null, "timed_out": bool, "duration_ms": int},
                 then closes.
  POST /batch    header x-runner-token. {"files", "entry", "stdin", "mode": "run"|"pytest"} ->
                 {"stdout", "stderr", "exit_code", "timed_out", "duration_ms"}.

exit_code is null when the runner stopped the program (timeout, stop request, output limit).

At most MAX_CONCURRENT_RUNS programs run at once and at most MAX_WAITING_RUNS more wait for a slot.
Past that /batch answers 503 and /run sends a "busy" message and an exit at once. A /batch run is
stopped (and its container removed) when the HTTP client disconnects.
"""

import asyncio
import json
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect

from app import config
from app.auth import token_is_valid
from app.sandbox import SandboxRun, SandboxUnavailable, docker_is_ready, remove_leftover_containers
from app.validation import InvalidRequest, validate_batch_request, validate_run_request

MAX_CLIENT_MESSAGE_CHARS = 65536
NOT_AVAILABLE = "The code runner could not start the program. Please try again.\n"
BUSY = "The code runner is busy right now. Please try again in a moment.\n"


class RunnerBusy(Exception):
    pass


class RunSlots:
    """A limit on runs at once, with a bounded queue: a full queue refuses instead of piling up."""

    def __init__(self, slots: int, max_waiting: int):
        self.semaphore = asyncio.Semaphore(slots)
        self.max_waiting = max_waiting
        self.waiting = 0

    @asynccontextmanager
    async def take(self):
        if self.semaphore.locked() and self.waiting >= self.max_waiting:
            raise RunnerBusy()
        self.waiting += 1
        try:
            await self.semaphore.acquire()
        finally:
            self.waiting -= 1
        try:
            yield
        finally:
            self.semaphore.release()


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.run_slots = RunSlots(config.max_concurrent_runs(), config.max_waiting_runs())
    sweeper = asyncio.create_task(sweep_leftover_containers())
    yield
    sweeper.cancel()


async def sweep_leftover_containers() -> None:
    while True:
        await asyncio.to_thread(remove_leftover_containers)
        await asyncio.sleep(config.LEFTOVER_SWEEP_INTERVAL_SECONDS)


app = FastAPI(title="ClassCoder runner", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health")
async def health():
    return {"status": "ok", "docker": await asyncio.to_thread(docker_is_ready)}


@app.post("/batch")
async def batch(request: Request, x_runner_token: str | None = Header(default=None)):
    if not token_is_valid(x_runner_token):
        raise HTTPException(401, "Bad runner token.")
    try:
        body = await request.json()
        files, entry, stdin, mode = validate_batch_request(body)
    except ValueError as error:
        raise HTTPException(400, "Expected a JSON body.") from error
    except InvalidRequest as error:
        raise HTTPException(400, str(error)) from error

    output = {"stdout": [], "stderr": []}

    async def collect(stream: str, text: str) -> None:
        output[stream].append(text)

    run = SandboxRun(files, entry, mode, batch_stdin=stdin)
    watcher = asyncio.create_task(stop_when_client_leaves(request, run))
    try:
        async with request.app.state.run_slots.take():
            result = await run.run(collect)
    except RunnerBusy as error:
        raise HTTPException(503, BUSY.strip()) from error
    except SandboxUnavailable as error:
        raise HTTPException(503, NOT_AVAILABLE.strip()) from error
    finally:
        watcher.cancel()
    return {"stdout": "".join(output["stdout"]), "stderr": "".join(output["stderr"]), **result}


async def stop_when_client_leaves(request: Request, run: SandboxRun) -> None:
    """The body is already read, so the next ASGI message is the disconnect (or never comes)."""
    while True:
        message = await request.receive()
        if message["type"] == "http.disconnect":
            await run.stop()
            return


@app.websocket("/run")
async def run_interactive(websocket: WebSocket):
    if not token_is_valid(websocket.headers.get("x-runner-token")):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    try:
        files, entry = validate_run_request(json.loads(await websocket.receive_text()))
    except WebSocketDisconnect:
        return
    except (ValueError, KeyError, InvalidRequest) as error:
        message = str(error) if isinstance(error, InvalidRequest) else "Bad run request."
        await finish_without_running(websocket, message + "\n")
        return

    run = SandboxRun(files, entry, "run", batch_stdin=None)

    async def from_client() -> None:
        try:
            while True:
                try:
                    message = json.loads(await websocket.receive_text())
                except (ValueError, KeyError):
                    continue
                if not isinstance(message, dict):
                    continue
                if message.get("type") == "stdin" and isinstance(message.get("data"), str):
                    await run.write_stdin(message["data"][:MAX_CLIENT_MESSAGE_CHARS])
                elif message.get("type") == "stop":
                    await run.stop()
        except (WebSocketDisconnect, RuntimeError):
            # The client is gone: kill the program now rather than letting it run to the timeout.
            await run.stop()

    async def to_client(stream: str, text: str) -> None:
        await websocket.send_json({"type": stream, "data": text})

    client_task = asyncio.create_task(from_client())
    try:
        async with websocket.app.state.run_slots.take():
            result = await run.run(to_client)
        await websocket.send_json({"type": "exit", **result})
        await websocket.close()
    except RunnerBusy:
        await finish_without_running(websocket, BUSY)
    except SandboxUnavailable:
        await finish_without_running(websocket, NOT_AVAILABLE)
    except (WebSocketDisconnect, RuntimeError, OSError):
        pass  # client went away; run.run() has already removed the container
    finally:
        client_task.cancel()


async def finish_without_running(websocket: WebSocket, message: str) -> None:
    try:
        await websocket.send_json({"type": "stderr", "data": message})
        await websocket.send_json({"type": "exit", "exit_code": None, "timed_out": False, "duration_ms": 0})
        await websocket.close()
    except (WebSocketDisconnect, RuntimeError, OSError):
        pass
