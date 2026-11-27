"""One sandbox container per run. This is the only place student code is executed.

Flow for a run:
  1. Create a container from the fixed sandbox image with every limit in container_settings().
  2. Attach to its stdin, stdout and stderr, then start it.
  3. Send the request (files, entry, batch stdin) to the bootstrap on stdin. The bootstrap writes the
     files into /work and execs Python; in interactive runs stdin stays attached for input().
  4. A reader thread demultiplexes output frames into an asyncio queue; the event loop decodes and
     forwards them. A watchdog kills the container after the wall-clock timeout, and the output cap
     kills it too.
  5. The container is always force-removed at the end, also on errors and cancellation.
"""

import asyncio
import json
import threading
import time
import uuid

import docker
from docker.errors import DockerException, ImageNotFound, NotFound
from docker.types import LogConfig, Ulimit

try:  # Windows named pipe (local development on Docker Desktop); the module needs pywin32
    from docker.transport.npipesocket import NpipeSocket
except ImportError:
    NpipeSocket = None

from app import config
from app.frames import FrameParser, OutputDecoder

READ_CHUNK = 65536
MAX_INTERACTIVE_STDIN_CHARS = 1_000_000
OUTPUT_LIMIT_NOTE = "\n[ClassCoder] Output limit reached; the program was stopped.\n"
MEMORY_LIMIT_NOTE = "\n[ClassCoder] The program used more than 256 MB of memory and was stopped.\n"


class SandboxUnavailable(Exception):
    """Docker or the sandbox image is not usable, so the run could not start."""


_client = None
_client_lock = threading.Lock()


def docker_client() -> docker.DockerClient:
    global _client
    with _client_lock:
        if _client is None:
            _client = docker.from_env(timeout=30)
        return _client


def docker_is_ready() -> bool:
    """True when the daemon answers and the sandbox image exists."""
    try:
        client = docker_client()
        client.ping()
        client.images.get(config.sandbox_image())
        return True
    except Exception:
        return False


def remove_leftover_containers(
    older_than_seconds: float = config.LEFTOVER_AGE_SECONDS, label: str = config.CONTAINER_LABEL
) -> int:
    """Removes sandbox containers that outlived any possible run, for example after a runner crash or a
    failed removal. Only old ones: another runner on the same daemon may have live runs right now.
    Returns how many were removed."""
    removed = 0
    try:
        client = docker_client()
        for summary in client.api.containers(all=True, filters={"label": label}):
            if time.time() - summary.get("Created", 0) >= older_than_seconds:
                try:
                    client.api.remove_container(summary["Id"], force=True)
                    removed += 1
                except NotFound:
                    pass
    except DockerException:
        pass
    return removed


def container_settings(mode: str) -> dict:
    """Everything passed to containers.create. The command is chosen here from the mode only."""
    if mode not in ("run", "pytest"):
        raise ValueError("unknown mode")
    return {
        "image": config.sandbox_image(),
        "command": [mode],
        "user": config.SANDBOX_USER,
        "working_dir": "/work",
        "stdin_open": True,
        "tty": False,
        "network_mode": "none",
        "read_only": True,
        "tmpfs": {
            "/work": f"rw,noexec,nosuid,nodev,size={config.WORK_DIR_SIZE},uid=10001,gid=10001,mode=0700",
        },
        "mem_limit": config.MEMORY_LIMIT,
        "memswap_limit": config.MEMORY_LIMIT,  # equal to the memory limit: no extra swap
        "nano_cpus": config.CPU_LIMIT_NANO,
        "pids_limit": config.PIDS_LIMIT,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "ipc_mode": "private",
        "shm_size": config.SHM_SIZE,
        "ulimits": [
            Ulimit(name="nofile", soft=256, hard=256),
            Ulimit(name="core", soft=0, hard=0),
        ],
        "log_config": LogConfig(type="none"),  # output goes only through the attach stream
        "labels": {
            config.CONTAINER_LABEL: "1",
            config.INSTANCE_LABEL: config.runner_instance(),
            "classcoder.run": uuid.uuid4().hex,
        },
        "hostname": "sandbox",
    }


async def run_to_completion(function):
    """Runs a blocking Docker call on its own thread, waits for it and returns its result.

    Unlike asyncio.to_thread, the call always runs to the end even if the waiting task is cancelled:
    a queued to_thread job is dropped when its task is cancelled before a worker picks it up, which is
    exactly what happens when a client disconnects. Non-daemon, so a stopping runner still finishes
    removing containers.
    """
    outcome = {}

    def work():
        try:
            outcome["value"] = function()
        except BaseException as error:
            outcome["error"] = error

    worker = threading.Thread(target=work, name="sandbox-docker-call", daemon=False)
    worker.start()
    await asyncio.to_thread(worker.join)
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


def encode_request(files: dict, entry: str, batch_stdin: str | None) -> bytes:
    # Plain UTF-8, not \u escapes: an emoji is 4 bytes instead of 12, so every valid request fits the
    # bootstrap's size limit. Validation has already rejected text with no UTF-8 form.
    request = {"files": files, "entry": entry, "stdin": batch_stdin}
    payload = json.dumps(request, ensure_ascii=False).encode("utf-8")
    return str(len(payload)).encode("ascii") + b"\n" + payload


class AttachedSocket:
    """The raw attach connection. Hides the difference between a Unix socket and a Windows named pipe."""

    def __init__(self, attached):
        self.attached = attached
        self.raw = getattr(attached, "_sock", attached)

    def read(self) -> bytes:
        if NpipeSocket is not None and isinstance(self.raw, NpipeSocket):
            # NpipeSocket.recv does a non-overlapped read on an overlapped handle; recv_into is correct.
            buffer = bytearray(READ_CHUNK)
            count = self.raw.recv_into(buffer)
            return bytes(buffer[:count])
        return self.raw.recv(READ_CHUNK)

    def write(self, data: bytes) -> None:
        self.raw.sendall(data)

    def close(self) -> None:
        for thing in (self.attached, self.raw):
            try:
                thing.close()
            except Exception:
                pass  # closing a dead connection may fail; that is fine


class SandboxRun:
    def __init__(self, files: dict, entry: str, mode: str, batch_stdin: str | None):
        self.files = files
        self.entry = entry
        self.mode = mode
        self.batch_stdin = batch_stdin
        self.container = None
        self.socket: AttachedSocket | None = None
        self.ready = asyncio.Event()
        self.output_ended = False
        self.timed_out = False
        self.stopped = False
        self.output_limited = False
        self.stdin_lock = asyncio.Lock()
        self.stdin_chars = 0
        # Held while the container is being created, so removal never misses a container still starting.
        self.lifecycle_lock = threading.Lock()

    async def run(self, on_output) -> dict:
        """Runs the program to the end. on_output(stream, text) is awaited for each piece of output.
        Returns {"exit_code", "timed_out", "duration_ms"}."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        watchdog = None
        try:
            if self.stopped:
                return {"exit_code": None, "timed_out": False, "duration_ms": 0}
            await run_to_completion(self._create_and_start)
            started = time.monotonic()
            self.ready.set()
            watchdog = asyncio.create_task(self._kill_after_timeout())
            reader = threading.Thread(target=self._read_output, args=(loop, queue), daemon=True)
            reader.start()
            if self.stopped:  # stop arrived while the container was starting
                await self.kill()

            decoder = OutputDecoder()
            sent_bytes = 0
            while True:
                item = await queue.get()
                if item is None:
                    break
                if self.output_limited:
                    continue
                stream, data = item
                if sent_bytes + len(data) > config.OUTPUT_LIMIT_BYTES:
                    data = data[: config.OUTPUT_LIMIT_BYTES - sent_bytes]
                    self.output_limited = True
                    await self.kill()
                sent_bytes += len(data)
                text = decoder.decode(stream, data)
                if text:
                    await on_output(stream, text)
            self.output_ended = True
            duration_ms = int((time.monotonic() - started) * 1000)
            watchdog.cancel()
            for stream, text in decoder.flush():
                await on_output(stream, text)

            exit_code, out_of_memory = await asyncio.to_thread(self._wait_for_exit)
            if self.output_limited:
                await on_output("stderr", OUTPUT_LIMIT_NOTE)
            elif out_of_memory:
                await on_output("stderr", MEMORY_LIMIT_NOTE)
            if self.timed_out or self.stopped or self.output_limited:
                exit_code = None
            return {"exit_code": exit_code, "timed_out": self.timed_out, "duration_ms": duration_ms}
        finally:
            self.output_ended = True
            if watchdog is not None:
                watchdog.cancel()
            await run_to_completion(self._remove)

    async def write_stdin(self, text: str) -> None:
        await self.ready.wait()
        async with self.stdin_lock:
            if self.output_ended or self.socket is None:
                return
            self.stdin_chars += len(text)
            if self.stdin_chars > MAX_INTERACTIVE_STDIN_CHARS:
                return
            try:
                await asyncio.to_thread(self.socket.write, text.encode("utf-8"))
            except Exception:
                pass  # the program may already have ended

    async def stop(self) -> None:
        self.stopped = True
        await self.kill()

    async def kill(self) -> None:
        if self.container is not None:
            await run_to_completion(self._kill)

    async def _kill_after_timeout(self) -> None:
        await asyncio.sleep(config.TIMEOUT_SECONDS)
        if not self.output_ended:
            self.timed_out = True
            await self.kill()

    def _create_and_start(self) -> None:
        with self.lifecycle_lock:
            self._create_and_start_locked()

    def _create_and_start_locked(self) -> None:
        try:
            client = docker_client()
            self.container = client.containers.create(**container_settings(self.mode))
            attached = client.api.attach_socket(
                self.container.id, params={"stdin": 1, "stdout": 1, "stderr": 1, "stream": 1}
            )
            self.socket = AttachedSocket(attached)
            self.container.start()
            self.socket.write(encode_request(self.files, self.entry, self.batch_stdin))
        except ImageNotFound as error:
            raise SandboxUnavailable("The sandbox image is missing.") from error
        except DockerException as error:
            raise SandboxUnavailable(str(error)) from error

    def _read_output(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue) -> None:
        """Runs in its own thread until the attach stream ends.

        Past the output cap, frames are read and dropped (bounding memory) but reading never stops early:
        Docker cannot finish killing a container whose attached output nobody drains, so kill() would hang.
        """
        parser = FrameParser()
        output_bytes = 0

        def hand_over(item) -> None:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, item)
            except RuntimeError:
                pass  # the event loop is gone (task cancelled); keep draining so removal can finish

        try:
            while True:
                data = self.socket.read()
                if not data:
                    break
                if output_bytes > config.OUTPUT_LIMIT_BYTES:
                    continue
                for frame in parser.feed(data):
                    output_bytes += len(frame[1])
                    hand_over(frame)
        except Exception:
            pass  # a closed or broken connection is the end of output
        finally:
            hand_over(None)

    def _wait_for_exit(self) -> tuple[int | None, bool]:
        try:
            status = self.container.wait(timeout=15)
            self.container.reload()
            return status.get("StatusCode"), bool(self.container.attrs["State"].get("OOMKilled"))
        except Exception:
            return None, False  # if we cannot tell, report no exit code

    def _kill(self) -> None:
        try:
            self.container.kill()
        except (NotFound, DockerException):
            pass  # already stopped or removed

    def _remove(self) -> None:
        with self.lifecycle_lock:
            self._remove_locked()

    def _remove_locked(self) -> None:
        if self.socket is not None:
            self.socket.close()
        if self.container is not None:
            try:
                self.container.remove(force=True)
            except NotFound:
                pass
            except DockerException:
                # One retry; leftovers are also cleaned when the runner starts.
                try:
                    self.container.remove(force=True)
                except DockerException:
                    pass
