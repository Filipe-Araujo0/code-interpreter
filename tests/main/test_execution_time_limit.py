"""The time limit of one code run: the caller can ask for a time, the server caps it, and a run that is
still going when the time ends is stopped (its container is removed) and answered with a 504."""

import subprocess
import time

import pytest

from app.services import docker_executor as docker_executor_module
from app.services.docker_executor import DockerExecutor, docker_executor

SLEEP_LONGER_THAN_ANY_LIMIT_HERE = "import time\ntime.sleep(60)\nprint('finished')"


def _sandbox_containers_running() -> list[str]:
    """Ids of sandbox containers that are still alive, asked to Docker itself."""
    image = docker_executor_module.settings.PY_CONTAINER_IMAGE
    result = subprocess.run(
        ["docker", "ps", "-q", "--filter", f"ancestor={image}"], capture_output=True, text=True, check=True
    )
    return result.stdout.split()


def test_run_time_limit_is_what_was_asked_but_never_above_the_server_maximum(monkeypatch):
    monkeypatch.setattr(docker_executor_module.settings, "SANDBOX_MAX_EXECUTION_TIME", 300)

    assert DockerExecutor.run_time_limit(None) == 300, "without a request the server maximum is the limit"
    assert DockerExecutor.run_time_limit(45) == 45, "a request below the maximum must be honored"
    assert DockerExecutor.run_time_limit(1000) == 300, "a request above the maximum must be capped to it"


def test_code_that_runs_past_its_time_is_stopped_and_answered_with_504(client):
    started = time.monotonic()
    response = client.post(
        "/v1/execute", json={"code": SLEEP_LONGER_THAN_ANY_LIMIT_HERE, "lang": "py", "timeout_seconds": 2}
    )
    elapsed = time.monotonic() - started

    assert response.status_code == 504, "a run stopped for taking too long must be a 504, not a service failure (503)"
    assert "time limit of 2 s" in response.json()["detail"], "the answer must say which limit was hit"
    assert elapsed < 30, f"the run must be stopped near its limit, but the request took {elapsed:.1f} s"
    assert _sandbox_containers_running() == [], "stopping the run must remove its container, or the code keeps running"
    assert docker_executor._active_containers == {}, "the executor must not keep tracking the stopped container"


def test_the_server_maximum_is_the_limit_when_the_caller_asks_for_nothing(client, monkeypatch):
    monkeypatch.setattr(docker_executor_module.settings, "SANDBOX_MAX_EXECUTION_TIME", 2)

    response = client.post("/v1/execute", json={"code": SLEEP_LONGER_THAN_ANY_LIMIT_HERE, "lang": "py"})

    assert response.status_code == 504, "the declared server maximum must be enforced even if the caller sends no time"
    assert "time limit of 2 s" in response.json()["detail"]


def test_a_request_above_the_server_maximum_is_capped(client, monkeypatch):
    monkeypatch.setattr(docker_executor_module.settings, "SANDBOX_MAX_EXECUTION_TIME", 2)

    response = client.post(
        "/v1/execute", json={"code": SLEEP_LONGER_THAN_ANY_LIMIT_HERE, "lang": "py", "timeout_seconds": 1000}
    )

    assert response.status_code == 504, "the caller must not be able to lift the server maximum"
    assert "time limit of 2 s" in response.json()["detail"]


def test_code_that_finishes_within_its_time_runs_normally(client):
    response = client.post("/v1/execute", json={"code": "print('quick')", "lang": "py", "timeout_seconds": 30})

    assert response.status_code == 200, "a time limit must not affect runs that finish in time"
    assert response.json()["run"]["status"] == "ok"
    assert "quick" in response.json()["run"]["stdout"]


@pytest.mark.parametrize("invalid", [0, -5])
def test_a_time_that_is_not_positive_is_rejected(client, invalid):
    response = client.post("/v1/execute", json={"code": "print(1)", "lang": "py", "timeout_seconds": invalid})

    assert response.status_code == 422, "a zero or negative time makes no sense and must be refused up front"
