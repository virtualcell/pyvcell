"""Run control against a fake VCell server: the /api/v2 start, request and run waits, stop, and the v1 fallback.

The fake server answers the HTTP calls the generated client makes, so these tests cover the generated client's
paths and the parsing of its answers as well as the logic in ``vcml_remote`` and ``run_control``.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

import pytest

import pyvcell.vcml.run_control as run_control
import pyvcell.vcml.vcml_remote as remote
from pyvcell._internal.api.vcell_client.api_client import ApiClient
from pyvcell._internal.api.vcell_client.configuration import Configuration
from pyvcell._internal.api.vcell_client.models.status import Status
from pyvcell.vcml.run_control import (
    RUN_CONTROL_ENV,
    RUN_CONTROL_FEATURE_GROUP,
    RunCancelledError,
    RunRejectedError,
    SimulationRunningError,
)
from pyvcell.vcml.session import SimulationJob

SIM = "301234567"
PROBLEM_JSON = "application/problem+json"


def problem(slug: str, status: int, detail: str) -> dict[str, Any]:
    return {"type": f"/api/problems/{slug}", "title": slug, "status": status, "detail": detail, "requestId": "rq-1"}


@dataclass
class FakeVCell:
    """What the fake server answers. Lists of answers are consumed one per call; the last one repeats."""

    capabilities: list[str] | None = field(default_factory=lambda: [RUN_CONTROL_FEATURE_GROUP])  # None: 404
    capabilities_html: bool = False  # answer the web app's HTML page, as production does today
    start_problem: dict[str, Any] | None = None  # answered to POST .../runs instead of 202
    request_states: list[dict[str, Any]] = field(
        default_factory=lambda: [{"state": "pending"}, {"state": "accepted", "runId": "7"}]
    )
    run_states: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {"state": "queued", "hasData": False},
            {"state": "running", "hasData": True},
            {"state": "completed", "hasData": True},
        ]
    )
    # The latest run as GET .../run-status shows it: an EARLIER run that has completed.
    run_status: dict[str, Any] = field(
        default_factory=lambda: {"state": "completed", "hasData": True, "latestRun": run_body("6", "completed")}
    )
    v1_statuses: list[str] = field(default_factory=lambda: ["RUNNING", "COMPLETED"])
    v1_start_conflict: str | None = None  # message of a v1 409
    calls: list[tuple[str, str]] = field(default_factory=list)

    @staticmethod
    def _next(answers: list[Any]) -> Any:
        return answers.pop(0) if len(answers) > 1 else answers[0]

    def answer(self, method: str, path: str) -> tuple[int, str, Any]:
        self.calls.append((method, path))
        base = f"/api/v2/simulations/{SIM}"
        if path == "/api/v2/capabilities":
            if self.capabilities_html:
                return 200, "text/html", "<!DOCTYPE html><html>VCell</html>"
            if self.capabilities is None:
                return 404, PROBLEM_JSON, problem("not-found", 404, "no such path")
            return (
                200,
                "application/json",
                {"serverVersion": "8.3.7", "areas": ["core"], "featureGroups": self.capabilities},
            )
        if method == "POST" and path == f"{base}/runs":
            if self.start_problem is not None:
                return self.start_problem["status"], PROBLEM_JSON, self.start_problem
            return 202, "application/json", request_body({"state": "pending"})
        if method == "GET" and path == f"{base}/run-requests/41":
            return 200, "application/json", request_body(self._next(self.request_states))
        if method == "GET" and path == f"{base}/runs/7":
            state = self._next(self.run_states)
            return 200, "application/json", run_body("7", state["state"], has_data=state["hasData"])
        if method == "GET" and path == f"{base}/run-status":
            return 200, "application/json", {"simulationId": SIM, "dataSimulationId": SIM, **self.run_status}
        if method == "POST" and path.startswith(f"{base}/runs/") and path.endswith("/stop"):
            run_id = path.split("/")[-2]
            return 202, "application/json", run_body(run_id, "running", stop_requested=True)
        if method == "POST" and path == f"/api/v1/Simulation/{SIM}/startSimulation":
            if self.v1_start_conflict is not None:
                return 409, "application/json", {"exceptionType": "Conflict", "message": self.v1_start_conflict}
            return 200, "application/json", []
        if method == "POST" and path == f"/api/v1/Simulation/{SIM}/stopSimulation":
            return 200, "application/json", []
        if method == "GET" and path == f"/api/v1/Simulation/{SIM}/simulationStatus":
            return 200, "application/json", {"status": self._next(self.v1_statuses), "details": "d"}
        return 404, PROBLEM_JSON, problem("not-found", 404, f"fake server: no {method} {path}")

    def v2_calls(self) -> list[tuple[str, str]]:
        return [c for c in self.calls if c[1].startswith("/api/v2/simulations")]

    def v1_calls(self) -> list[tuple[str, str]]:
        return [c for c in self.calls if c[1].startswith("/api/v1/")]


def request_body(state: dict[str, Any]) -> dict[str, Any]:
    return {"requestId": "41", "simulationId": SIM, "dataSimulationId": SIM, "kind": "start", **state}


def run_body(run_id: str, state: str, has_data: bool = True, stop_requested: bool = False) -> dict[str, Any]:
    return {
        "simulationId": SIM,
        "dataSimulationId": SIM,
        "runId": run_id,
        "ownerId": "4567",
        "ownerName": "jdoe",
        "state": state,
        "jobCount": 1,
        "stopRequested": stop_requested,
        "hasData": has_data,
        "jobs": [
            {
                "simulationId": SIM,
                "runId": run_id,
                "jobIndex": 0,
                "taskId": "112",
                "state": state,
                "hasData": has_data,
                "message": f"job is {state}",
                "futureField": "ignored",
            }
        ],
        "anotherFutureField": 1,
    }


@pytest.fixture
def fake() -> FakeVCell:
    return FakeVCell()


@pytest.fixture
def api_client(fake: FakeVCell) -> Iterator[ApiClient]:
    class Handler(BaseHTTPRequestHandler):
        def _reply(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            status, content_type, body = fake.answer(self.command, self.path.split("?")[0])
            data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _reply

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        yield ApiClient(configuration=Configuration(host=f"http://127.0.0.1:{server.server_address[1]}"))
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(autouse=True)
def clean_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv(RUN_CONTROL_ENV, raising=False)
    remote._v2_starts.clear()
    run_control.forget_capabilities()
    yield
    remote._v2_starts.clear()
    run_control.forget_capabilities()


@pytest.fixture
def saved(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    """save_and_start's save step, faked; its start goes to the fake server."""
    saved_sim = SimpleNamespace(name="Simulation0", version=SimpleNamespace(key=SIM))
    saved_bm = SimpleNamespace(name="model", version=SimpleNamespace(key="2001"))

    class FakeBioModelApi:
        def __init__(self, api_client: object) -> None:
            pass

        def save_bio_model(self, **kwargs: Any) -> str:
            return "<saved/>"

    monkeypatch.setattr(remote, "BioModelResourceApi", FakeBioModelApi)
    monkeypatch.setattr(remote, "to_vcml_str", lambda biomodel: "<vcml/>")
    monkeypatch.setattr(remote, "load_vcml_str", lambda vcml: saved_bm)
    monkeypatch.setattr(remote, "_find_simulation", lambda biomodel, name: (None, saved_sim))
    return saved_bm, saved_sim


def start_and_wait(api_client: ApiClient) -> tuple[Any, Any]:
    bm, sim = remote.save_and_start(SimpleNamespace(name="model"), "Simulation0", api_client=api_client)  # type: ignore[arg-type]
    remote.wait_for_simulation(bm, sim, poll_interval=0.01, timeout=10, api_client=api_client)
    return bm, sim


# --------------------------------------------------------------------------------------------------------------------
# v2: start, follow the request to its run, wait for that run
# --------------------------------------------------------------------------------------------------------------------


def test_v2_start_polls_the_request_then_waits_for_its_own_run(
    fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]
) -> None:
    progress: list[str] = []
    bm, sim = remote.save_and_start(SimpleNamespace(name="model"), "Simulation0", api_client=api_client)  # type: ignore[arg-type]
    remote.wait_for_simulation(
        bm, sim, poll_interval=0.01, timeout=10, on_progress=progress.append, api_client=api_client
    )

    base = f"/api/v2/simulations/{SIM}"
    assert fake.v2_calls() == [
        ("POST", f"{base}/runs"),
        ("GET", f"{base}/run-requests/41"),  # pending
        ("GET", f"{base}/run-requests/41"),  # accepted, run 7
        ("GET", f"{base}/runs/7"),  # queued
        ("GET", f"{base}/runs/7"),  # running
        ("GET", f"{base}/runs/7"),  # completed
    ]
    # The earlier run 6 that run-status shows as completed is never consulted, and v1 is not used.
    assert fake.v1_calls() == []
    assert fake.calls.count(("GET", "/api/v2/capabilities")) == 1
    assert remote.run_id_of(sim) == "7"
    assert "Start accepted: run 7" in progress
    assert progress[-1] == "Status: completed, Details: job is completed"


def test_v2_run_ending_failed_or_without_data_is_an_error(
    fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]
) -> None:
    fake.run_states = [{"state": "failed", "hasData": False}]
    with pytest.raises(RuntimeError, match="ended with status: failed"):
        start_and_wait(api_client)

    remote._v2_starts.clear()
    fake.run_states = [{"state": "completed", "hasData": False}]
    with pytest.raises(RuntimeError, match="completed but has no data"):
        start_and_wait(api_client)


def test_v2_unknown_states_are_neither_success_nor_failure(
    fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]
) -> None:
    fake.request_states = [{"state": "some-new-state"}, {"state": "accepted", "runId": "7"}]
    fake.run_states = [{"state": "some-new-state", "hasData": False}, {"state": "completed", "hasData": True}]
    start_and_wait(api_client)
    assert fake.calls.count(("GET", f"/api/v2/simulations/{SIM}/runs/7")) == 2


def test_v2_rejected_start_raises_with_the_problem(
    fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]
) -> None:
    fake.request_states = [
        {"state": "pending"},
        {"state": "rejected", "problem": problem("too-many-jobs", 409, "simulation has 2000 jobs")},
    ]
    with pytest.raises(RunRejectedError, match="too-many-jobs: simulation has 2000 jobs") as caught:
        start_and_wait(api_client)
    assert caught.value.problem.slug == "too-many-jobs"
    assert not any("/runs/" in path for _, path in fake.calls)


def test_v2_start_rejected_as_running_is_a_simulation_running_error(
    fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]
) -> None:
    fake.request_states = [{"state": "rejected", "problem": problem("simulation-running", 409, "run 6 is active")}]
    with pytest.raises(SimulationRunningError, match="run 6 is active"):
        start_and_wait(api_client)


def test_v2_cancelled_start_raises(fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]) -> None:
    fake.request_states = [{"state": "cancelled"}]
    with pytest.raises(RunCancelledError):
        start_and_wait(api_client)


def test_v2_409_on_start_raises_and_does_not_fall_back_to_v1(
    fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]
) -> None:
    fake.start_problem = problem("simulation-running", 409, "simulation 301234567 is running (running)")
    with pytest.raises(SimulationRunningError, match="simulation 301234567 is running") as caught:
        remote.save_and_start(SimpleNamespace(name="model"), "Simulation0", api_client=api_client)  # type: ignore[arg-type]
    assert caught.value.problem.status == 409
    assert caught.value.problem.request_id == "rq-1"
    assert fake.v1_calls() == []
    assert remote._v2_starts == {}


def test_v2_server_error_on_start_does_not_fall_back_to_v1(
    fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]
) -> None:
    fake.start_problem = problem("internal-error", 500, "boom")
    with pytest.raises(run_control.VCellProblemError, match="internal-error: boom"):
        remote.save_and_start(SimpleNamespace(name="model"), "Simulation0", api_client=api_client)  # type: ignore[arg-type]
    assert fake.v1_calls() == []


def test_v2_wait_times_out_on_a_request_that_stays_pending(
    fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]
) -> None:
    fake.request_states = [{"state": "pending"}]
    bm, sim = remote.save_and_start(SimpleNamespace(name="model"), "Simulation0", api_client=api_client)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="timed out waiting for start request 41"):
        remote.wait_for_simulation(bm, sim, poll_interval=0.01, timeout=0.2, api_client=api_client)


def test_v2_wait_without_a_known_start_follows_the_run_status(fake: FakeVCell, api_client: ApiClient) -> None:
    sim: Any = SimpleNamespace(name="Simulation0", version=SimpleNamespace(key=SIM))
    bm: Any = SimpleNamespace(version=None)  # v2 status needs no BioModel id
    remote.wait_for_simulation(bm, sim, poll_interval=0.01, timeout=10, api_client=api_client)
    assert fake.v2_calls() == [("GET", f"/api/v2/simulations/{SIM}/run-status")]


# --------------------------------------------------------------------------------------------------------------------
# Stop and status
# --------------------------------------------------------------------------------------------------------------------


def test_v2_stop_waits_for_the_start_to_be_accepted_and_stops_its_run(
    fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]
) -> None:
    bm, sim = remote.save_and_start(SimpleNamespace(name="model"), "Simulation0", api_client=api_client)  # type: ignore[arg-type]
    job = SimulationJob(api_client, bm, sim, poll_interval=0.01)
    assert job.run_id is None
    remote.stop_simulation(sim, poll_interval=0.01, api_client=api_client)
    assert job.run_id == "7"
    assert fake.v2_calls()[-1] == ("POST", f"/api/v2/simulations/{SIM}/runs/7/stop")
    assert fake.v1_calls() == []


def test_simulation_job_stop_names_the_run(fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]) -> None:
    fake.request_states = [{"state": "accepted", "runId": "7"}]
    bm, sim = remote.save_and_start(SimpleNamespace(name="model"), "Simulation0", api_client=api_client)  # type: ignore[arg-type]
    job = SimulationJob(api_client, bm, sim, poll_interval=0.01)
    job.stop()
    assert ("POST", f"/api/v2/simulations/{SIM}/runs/7/stop") in fake.calls


def test_v2_stop_of_a_rejected_start_stops_nothing(
    fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]
) -> None:
    fake.request_states = [{"state": "rejected", "problem": problem("too-many-jobs", 409, "too many")}]
    bm, sim = remote.save_and_start(SimpleNamespace(name="model"), "Simulation0", api_client=api_client)  # type: ignore[arg-type]
    remote.stop_simulation(sim, poll_interval=0.01, api_client=api_client)
    assert not any(path.endswith("/stop") for _, path in fake.calls)


def test_v2_stop_without_a_known_start_stops_the_latest_run(fake: FakeVCell, api_client: ApiClient) -> None:
    sim: Any = SimpleNamespace(name="Simulation0", version=SimpleNamespace(key=SIM))
    remote.stop_simulation(sim, api_client=api_client)
    assert fake.v2_calls() == [
        ("GET", f"/api/v2/simulations/{SIM}/run-status"),
        ("POST", f"/api/v2/simulations/{SIM}/runs/6/stop"),
    ]
    remote.stop_simulation(sim, run_id="3", api_client=api_client)
    assert fake.v2_calls()[-1] == ("POST", f"/api/v2/simulations/{SIM}/runs/3/stop")


def test_simulation_job_status_follows_its_own_start(
    fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]
) -> None:
    fake.run_states = [{"state": "running", "hasData": False}, {"state": "completed", "hasData": True}]
    bm, sim = remote.save_and_start(SimpleNamespace(name="model"), "Simulation0", api_client=api_client)  # type: ignore[arg-type]
    job = SimulationJob(api_client, bm, sim)
    assert [job.status for _ in range(3)] == [Status.START_REQUESTED, Status.RUNNING, Status.COMPLETED]
    assert job.run_id == "7"


# --------------------------------------------------------------------------------------------------------------------
# The v2 / v1 decision
# --------------------------------------------------------------------------------------------------------------------


def test_server_without_capabilities_endpoint_gets_v1(
    fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]
) -> None:
    fake.capabilities = None  # 404, an older server
    start_and_wait(api_client)
    assert fake.v2_calls() == []
    assert fake.v1_calls() == [
        ("POST", f"/api/v1/Simulation/{SIM}/startSimulation"),
        ("GET", f"/api/v1/Simulation/{SIM}/simulationStatus"),
        ("GET", f"/api/v1/Simulation/{SIM}/simulationStatus"),
    ]
    assert fake.calls.count(("GET", "/api/v2/capabilities")) == 1  # the answer is kept for the client


def test_server_not_listing_the_feature_group_gets_v1(
    fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]
) -> None:
    fake.capabilities = ["users.preferences"]  # dev today: v2 endpoints deployed, not advertised
    start_and_wait(api_client)
    assert fake.v2_calls() == []
    assert ("POST", f"/api/v1/Simulation/{SIM}/startSimulation") in fake.calls
    assert fake.calls.count(("GET", "/api/v2/capabilities")) == 1


def test_server_answering_html_for_capabilities_gets_v1(
    fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]
) -> None:
    fake.capabilities_html = True
    start_and_wait(api_client)
    assert fake.v2_calls() == []
    assert ("POST", f"/api/v1/Simulation/{SIM}/startSimulation") in fake.calls
    assert fake.calls.count(("GET", "/api/v2/capabilities")) == 1


def test_capabilities_are_read_once_per_client(fake: FakeVCell, api_client: ApiClient) -> None:
    assert run_control.use_v2_run_control(api_client)
    assert run_control.use_v2_run_control(api_client)
    assert fake.calls.count(("GET", "/api/v2/capabilities")) == 1


def test_unreachable_capabilities_mean_v1_and_are_asked_again() -> None:
    client = ApiClient(configuration=Configuration(host="http://127.0.0.1:9"))  # nothing listens there
    client.configuration.retries = 0
    assert not run_control.use_v2_run_control(client)
    assert run_control._cached_capabilities(client) is None


def test_v1_409_is_a_simulation_running_error(fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any]) -> None:
    fake.capabilities = None
    fake.v1_start_conflict = "simulation-running: simulation 301234567 is running (running)"
    with pytest.raises(SimulationRunningError, match="is running") as caught:
        remote.save_and_start(SimpleNamespace(name="model"), "Simulation0", api_client=api_client)  # type: ignore[arg-type]
    assert caught.value.problem.slug == "simulation-running"


def test_v1_stop(fake: FakeVCell, api_client: ApiClient) -> None:
    fake.capabilities = None
    sim: Any = SimpleNamespace(name="Simulation0", version=SimpleNamespace(key=SIM))
    remote.stop_simulation(sim, api_client=api_client)
    assert fake.v1_calls() == [("POST", f"/api/v1/Simulation/{SIM}/stopSimulation")]


def test_forced_v2_skips_the_capability_check(
    fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.capabilities = ["users.preferences"]  # not advertised
    monkeypatch.setenv(RUN_CONTROL_ENV, "v2")
    start_and_wait(api_client)
    assert ("GET", "/api/v2/capabilities") not in fake.calls
    assert fake.v1_calls() == []
    assert remote.run_id_of(saved[1]) == "7"


def test_forced_v1_ignores_the_capabilities(
    fake: FakeVCell, api_client: ApiClient, saved: tuple[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(RUN_CONTROL_ENV, "V1")
    start_and_wait(api_client)
    assert fake.v2_calls() == []
    assert ("GET", "/api/v2/capabilities") not in fake.calls


def test_bad_mode_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(RUN_CONTROL_ENV, "v3")
    with pytest.raises(ValueError, match=RUN_CONTROL_ENV):
        run_control.run_control_mode()
