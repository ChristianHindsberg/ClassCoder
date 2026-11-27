import os
from pathlib import Path

import pytest

TOKEN = "test-runner-token"
os.environ["RUNNER_TOKEN"] = TOKEN
os.environ.setdefault("SANDBOX_IMAGE", "classcoder-sandbox:latest")
# Other runners (for example a compose stack) may share the daemon; tests only count their own containers.
INSTANCE = f"tests-{os.getpid()}"
os.environ["RUNNER_INSTANCE"] = INSTANCE

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

SANDBOX_DIR = Path(__file__).resolve().parent.parent / "sandbox"
AUTH = {"x-runner-token": TOKEN}


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(scope="session")
def docker_api():
    """A Docker client with the sandbox image built from runner/sandbox. Skips when no daemon is reachable."""
    try:
        import docker

        docker_client = docker.from_env(timeout=10)
        docker_client.ping()
    except Exception as error:
        pytest.skip(f"Docker daemon not reachable: {error}")
    docker_client.images.build(path=str(SANDBOX_DIR), tag=os.environ["SANDBOX_IMAGE"], rm=True)
    return docker_client
