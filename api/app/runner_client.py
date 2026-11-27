"""Talks to the runner service. The API never executes student code itself.

Runner protocol (see runner/app/main.py):
  WebSocket /run   first message {"files", "entry"}; then {"type": "stdin", "data"} or {"type": "stop"}.
                   The runner sends {"type": "stdout"|"stderr", "data"} and finally
                   {"type": "exit", "exit_code", "timed_out", "duration_ms"}.
  POST /batch      {"files", "entry", "stdin", "mode": "run"|"pytest"} -> the same exit fields plus
                   "stdout" and "stderr".
"""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import websockets

from app.config import get_settings


class RunnerUnavailable(Exception):
    pass


class RunnerSession:
    def __init__(self, connection):
        self.connection = connection

    async def send_stdin(self, data: str) -> None:
        await self.connection.send(json.dumps({"type": "stdin", "data": data}))

    async def stop(self) -> None:
        await self.connection.send(json.dumps({"type": "stop"}))

    async def messages(self) -> AsyncIterator[dict]:
        async for raw in self.connection:
            yield json.loads(raw)


class RunnerClient:
    def __init__(self, url: str, token: str):
        self.url = url.rstrip("/")
        self.token = token

    @asynccontextmanager
    async def interactive(self, files: dict, entry: str):
        try:
            connection = await websockets.connect(
                f"{self.url}/run", additional_headers={"x-runner-token": self.token}, max_size=2**22
            )
        except (OSError, websockets.WebSocketException) as error:
            raise RunnerUnavailable(str(error)) from error
        try:
            await connection.send(json.dumps({"files": files, "entry": entry}))
            yield RunnerSession(connection)
        finally:
            await connection.close()

    async def batch(self, files: dict, entry: str, stdin: str = "", mode: str = "run") -> dict:
        http_url = self.url.replace("ws://", "http://").replace("wss://", "https://")
        try:
            async with httpx.AsyncClient(timeout=60) as client:
                response = await client.post(
                    f"{http_url}/batch",
                    json={"files": files, "entry": entry, "stdin": stdin, "mode": mode},
                    headers={"x-runner-token": self.token},
                )
        except httpx.HTTPError as error:
            raise RunnerUnavailable(str(error)) from error
        if response.status_code != 200:
            raise RunnerUnavailable(response.text)
        return response.json()

    async def healthy(self) -> bool:
        http_url = self.url.replace("ws://", "http://").replace("wss://", "https://")
        try:
            async with httpx.AsyncClient(timeout=3) as client:
                response = await client.get(f"{http_url}/health")
            return response.status_code == 200 and response.json().get("docker") is True
        except (httpx.HTTPError, ValueError):
            return False


def get_runner() -> RunnerClient:
    settings = get_settings()
    return RunnerClient(settings.runner_url, settings.runner_token)
