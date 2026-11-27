"""Runner settings, read from the environment."""

import os

TIMEOUT_SECONDS = 10.0
MEMORY_LIMIT = "256m"
CPU_LIMIT_NANO = 1_000_000_000  # one CPU
PIDS_LIMIT = 64
WORK_DIR_SIZE = "16m"
SHM_SIZE = "1m"
OUTPUT_LIMIT_BYTES = 1_000_000
SANDBOX_USER = "10001:10001"
CONTAINER_LABEL = "classcoder.sandbox"
INSTANCE_LABEL = "classcoder.runner"
# No run lives longer than the timeout plus cleanup, so a sandbox container older than this is orphaned.
LEFTOVER_AGE_SECONDS = 60
LEFTOVER_SWEEP_INTERVAL_SECONDS = 60


def runner_token() -> str:
    return os.environ.get("RUNNER_TOKEN", "")


def sandbox_image() -> str:
    return os.environ.get("SANDBOX_IMAGE", "classcoder-sandbox:latest")


def runner_instance() -> str:
    """Tags this runner's containers, so several runners can share one Docker daemon (tests, CI)."""
    return os.environ.get("RUNNER_INSTANCE", "runner")


def max_concurrent_runs() -> int:
    return int(os.environ.get("MAX_CONCURRENT_RUNS", "8"))


def max_waiting_runs() -> int:
    """Runs allowed to queue for a free slot; past this the runner answers "busy" at once."""
    return int(os.environ.get("MAX_WAITING_RUNS", "16"))
