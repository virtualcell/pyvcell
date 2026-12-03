"""Run control over VCell's ``/api/v2`` run endpoints, and the choice between them and the v1 calls.

A v2 start does not answer with a run: it records a *start request* (``POST /api/v2/simulations/{id}/runs``,
answered ``202``) that the server's scheduler carries out within a few seconds. The client reads the request
(``GET .../run-requests/{requestId}``) until it is ``accepted`` (with the new run's ``runId``), ``rejected`` (with
an RFC 9457 problem saying why) or ``cancelled`` (a stop overtook it), and then waits for **that** run
(``GET .../runs/{runId}``), so an earlier run's ``completed`` is never taken for the new one's. A stop names the
run (``POST .../runs/{runId}/stop``).

Which API a session uses (vcell ``docs/api-v2-run-control-design.md`` §4.1, §4.2): ``GET /api/v2/capabilities`` is
read once per API client. The v2 run endpoints are used only when the server lists their feature group
(:data:`RUN_CONTROL_FEATURE_GROUP`); a server without the endpoint (``404``), or one that does not list the group,
gets the v1 calls pyvcell has always made. The environment variable :data:`RUN_CONTROL_ENV` overrides the choice:
``v2`` forces the v2 endpoints (for testing against a server that has them but does not advertise them yet),
``v1`` forces the v1 calls, and ``auto`` (the default) asks the server.

Starts and stops never fall back from v2 to v1 after a failure: a timeout or a ``5xx`` may have taken effect, and
repeating it over v1 could start a second run. The error is raised.

Records are read leniently: the server's enums may gain values (vcell ``docs/api-style-guide.md`` §2.2 rule 1), so
states are kept as strings, and a state this version does not know is neither success nor failure.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pyvcell._internal.api.vcell_client.api.server_api import ServerApi
from pyvcell._internal.api.vcell_client.api.simulations_api import SimulationsApi

if TYPE_CHECKING:
    from pyvcell._internal.api.vcell_client.api_client import ApiClient

logger = logging.getLogger(__name__)

#: Environment variable that chooses the run-control API: ``auto`` (default), ``v2`` or ``v1``.
RUN_CONTROL_ENV = "PYVCELL_RUN_CONTROL"

#: The ``/api/v2/capabilities`` feature group of the v2 run endpoints (start, run requests, runs, run status, stop).
#: The server adds it with Phase 5 step 7 of VCell's API migration; until then ``auto`` chooses v1.
RUN_CONTROL_FEATURE_GROUP = "simulations.runs"

#: Run states after which a run changes no more.
TERMINAL_RUN_STATES = frozenset({"completed", "failed", "stopped"})

_PROBLEM_PREFIX = "/api/problems/"


# --------------------------------------------------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Problem:
    """An RFC 9457 problem, the body of every ``/api/v2`` error (vcell ``docs/api-style-guide.md``)."""

    type: str
    title: str | None = None
    status: int | None = None
    detail: str | None = None
    request_id: str | None = None

    @property
    def slug(self) -> str:
        """The problem type without its ``/api/problems/`` prefix, e.g. ``simulation-running``."""
        return self.type[len(_PROBLEM_PREFIX) :] if self.type.startswith(_PROBLEM_PREFIX) else self.type

    @staticmethod
    def from_dict(d: dict[str, Any]) -> Problem:
        status = d.get("status")
        return Problem(
            type=str(d.get("type") or "about:blank"),
            title=d.get("title"),
            status=status if isinstance(status, int) else None,
            detail=d.get("detail"),
            request_id=d.get("requestId"),
        )

    def describe(self) -> str:
        text = f"{self.slug}: {self.detail or self.title or 'no detail'}"
        if self.request_id:
            text += f" (VCell request id {self.request_id})"
        return text


class VCellProblemError(RuntimeError):
    """The server refused or failed a request; :attr:`problem` says why."""

    def __init__(self, message: str, problem: Problem) -> None:
        super().__init__(message)
        self.problem = problem


class SimulationRunningError(VCellProblemError):
    """A start was refused because the simulation is running or a start of it is already pending (``409``)."""


class RunRejectedError(VCellProblemError):
    """The server's scheduler rejected a start request (for example ``too-many-jobs``)."""


class RunCancelledError(RuntimeError):
    """A start request was cancelled by a stop before it ran."""


def problem_error(problem: Problem, action: str) -> VCellProblemError:
    """The exception for a problem answered to ``action`` (``"start simulation 123"``)."""
    message = f"Could not {action}: {problem.describe()}"
    if problem.slug == "simulation-running":
        return SimulationRunningError(message, problem)
    return VCellProblemError(message, problem)


# --------------------------------------------------------------------------------------------------------------------
# Records (lenient views of the generated client's models)
# --------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RunRequest:
    """A start or stop request (``SimulationRunRequest``)."""

    request_id: str
    simulation_id: str
    data_simulation_id: str
    kind: str
    state: str
    run_id: str | None = None
    problem: Problem | None = None

    @staticmethod
    def from_dict(d: dict[str, Any]) -> RunRequest:
        problem = d.get("problem")
        return RunRequest(
            request_id=str(d["requestId"]),
            simulation_id=str(d["simulationId"]),
            data_simulation_id=str(d.get("dataSimulationId") or d["simulationId"]),
            kind=str(d.get("kind", "unknown")),
            state=str(d.get("state", "unknown")),
            run_id=None if d.get("runId") is None else str(d["runId"]),
            problem=Problem.from_dict(problem) if isinstance(problem, dict) else None,
        )


@dataclass(frozen=True)
class RunJob:
    """One job of a run (``SimulationJob``): one point of its parameter scan."""

    job_index: int
    state: str
    message: str | None = None
    progress: float | None = None

    @staticmethod
    def from_dict(d: dict[str, Any]) -> RunJob:
        progress = d.get("progress")
        return RunJob(
            job_index=int(d.get("jobIndex", 0)),
            state=str(d.get("state", "unknown")),
            message=d.get("message"),
            progress=float(progress) if isinstance(progress, (int, float)) else None,
        )


@dataclass(frozen=True)
class SimulationRun:
    """One run of a simulation (``SimulationRun``)."""

    simulation_id: str
    data_simulation_id: str
    run_id: str
    state: str
    has_data: bool
    stop_requested: bool
    jobs: tuple[RunJob, ...] = ()

    @property
    def detail(self) -> str | None:
        """The message of the first job that has one, for progress reports."""
        return next((job.message for job in self.jobs if job.message), None)

    @staticmethod
    def from_dict(d: dict[str, Any]) -> SimulationRun:
        return SimulationRun(
            simulation_id=str(d["simulationId"]),
            data_simulation_id=str(d.get("dataSimulationId") or d["simulationId"]),
            run_id=str(d["runId"]),
            state=str(d.get("state", "unknown")),
            has_data=bool(d.get("hasData", False)),
            stop_requested=bool(d.get("stopRequested", False)),
            jobs=tuple(RunJob.from_dict(j) for j in d.get("jobs") or [] if isinstance(j, dict)),
        )


@dataclass(frozen=True)
class RunStatus:
    """A simulation's run status (``SimulationRunStatus``): its latest run's state, or ``never-ran``."""

    simulation_id: str
    data_simulation_id: str
    state: str
    has_data: bool
    detail: str | None = None
    latest_run: SimulationRun | None = None

    @staticmethod
    def from_dict(d: dict[str, Any]) -> RunStatus:
        latest = d.get("latestRun")
        return RunStatus(
            simulation_id=str(d["simulationId"]),
            data_simulation_id=str(d.get("dataSimulationId") or d["simulationId"]),
            state=str(d.get("state", "unknown")),
            has_data=bool(d.get("hasData", False)),
            detail=d.get("detail"),
            latest_run=SimulationRun.from_dict(latest) if isinstance(latest, dict) else None,
        )


# --------------------------------------------------------------------------------------------------------------------
# Choosing v2 or v1
# --------------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ServerCapabilities:
    """What ``GET /api/v2/capabilities`` says a server serves: its API areas and its feature groups.

    A server without the endpoint (an older server) serves no area and offers no feature group.
    """

    areas: frozenset[str] = frozenset()
    feature_groups: frozenset[str] = frozenset()

    def offers(self, feature_group: str, area: str | None = None) -> bool:
        """Whether the server lists ``feature_group`` (and, when given, serves ``area``)."""
        return feature_group in self.feature_groups and (area is None or area in self.areas)

    @staticmethod
    def from_json(body: bytes | str | None) -> ServerCapabilities:
        """Read a capabilities document; anything that is not one (an HTML page, say) offers nothing."""
        try:
            document = json.loads(body or b"")
        except ValueError:
            # Not a capabilities document: a server without the endpoint whose web app answers unknown paths with
            # its HTML page (production, before /api/v2) is an older server.
            return ServerCapabilities()
        if not isinstance(document, dict):
            return ServerCapabilities()
        return ServerCapabilities(
            areas=frozenset(str(a) for a in document.get("areas") or [] if isinstance(a, str)),
            feature_groups=frozenset(str(g) for g in document.get("featureGroups") or [] if isinstance(g, str)),
        )


# Per API client: what the server advertises. Only definite answers are kept (a capabilities document, or a 404 from
# a server without the endpoint); a failure to ask is asked again next time.
_capabilities: weakref.WeakKeyDictionary[ApiClient, ServerCapabilities] = weakref.WeakKeyDictionary()


def run_control_mode() -> str:
    """The run-control mode from :data:`RUN_CONTROL_ENV`: ``auto``, ``v2`` or ``v1``."""
    mode = os.environ.get(RUN_CONTROL_ENV, "auto").strip().lower() or "auto"
    if mode not in ("auto", "v2", "v1"):
        raise ValueError(f"{RUN_CONTROL_ENV} must be 'auto', 'v2' or 'v1', not {mode!r}")
    return mode


def server_capabilities(api_client: ApiClient) -> ServerCapabilities | None:
    """The server's ``GET /api/v2/capabilities`` answer, read once per API client.

    A server without the endpoint (``404``, or a ``200`` that is not a capabilities document) offers nothing. Any
    other failure is logged and answers ``None`` ("unknown"), which callers take as "not offered" for this call
    only: it is asked again next time.
    """
    cached = _cached_capabilities(api_client)
    if cached is not None:
        return cached
    try:
        response = ServerApi(api_client).get_capabilities_without_preload_content()
        status, body = response.status, response.data
    except Exception as e:  # transport failure: use the older calls now, ask again next time
        logger.warning("Could not read the server's capabilities, using the older calls: %s", e)
        return None
    if status == 404:
        capabilities = ServerCapabilities()
    elif status == 200:
        capabilities = ServerCapabilities.from_json(body)
    else:
        logger.warning("Capabilities answered HTTP %s, using the older calls", status)
        return None
    with contextlib.suppress(TypeError):  # a client that cannot be weakly referenced is asked each time
        _capabilities[api_client] = capabilities
    return capabilities


def server_offers(api_client: ApiClient, feature_group: str, area: str | None = None) -> bool:
    """Whether the server lists ``feature_group`` (and serves ``area``); ``False`` when it cannot be asked."""
    capabilities = server_capabilities(api_client)
    return capabilities is not None and capabilities.offers(feature_group, area)


def server_offers_v2_run_control(api_client: ApiClient) -> bool:
    """Whether the server lists :data:`RUN_CONTROL_FEATURE_GROUP` in ``GET /api/v2/capabilities``."""
    return server_offers(api_client, RUN_CONTROL_FEATURE_GROUP)


def _cached_capabilities(api_client: ApiClient) -> ServerCapabilities | None:
    try:
        return _capabilities.get(api_client)
    except TypeError:
        return None


def use_v2_run_control(api_client: ApiClient) -> bool:
    """Whether to start, follow and stop runs through ``/api/v2`` for this API client (module docstring)."""
    mode = run_control_mode()
    if mode != "auto":
        return mode == "v2"
    return server_offers_v2_run_control(api_client)


def forget_capabilities(api_client: ApiClient | None = None) -> None:
    """Forget the cached capability answer for ``api_client`` (all clients when ``None``)."""
    if api_client is None:
        _capabilities.clear()
    else:
        with contextlib.suppress(TypeError):
            _capabilities.pop(api_client, None)


# --------------------------------------------------------------------------------------------------------------------
# The v2 calls
# --------------------------------------------------------------------------------------------------------------------


class RunControlV2:
    """The ``/api/v2`` run endpoints, through the generated client, with problems raised as exceptions."""

    def __init__(self, api_client: ApiClient) -> None:
        self._api = SimulationsApi(api_client)

    @staticmethod
    def _json(response: Any, expected: tuple[int, ...], action: str) -> dict[str, Any]:
        status, raw = response.status, response.data
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw or "")
        try:
            body = json.loads(text) if text else None
        except ValueError:
            body = None
        if status in expected and isinstance(body, dict):
            return body
        if isinstance(body, dict) and "type" in body:
            raise problem_error(Problem.from_dict(body), action)
        raise problem_error(Problem(type="about:blank", status=status, detail=f"HTTP {status}: {text[:200]}"), action)

    def start(self, simulation_id: str) -> RunRequest:
        """Ask for a new run (``202``); raises :class:`SimulationRunningError` on ``409 simulation-running``."""
        response = self._api.start_simulation_run_without_preload_content(simulation_id=simulation_id)
        return RunRequest.from_dict(self._json(response, (202,), f"start simulation {simulation_id}"))

    def get_request(self, simulation_id: str, request_id: str) -> RunRequest:
        response = self._api.get_simulation_run_request_without_preload_content(
            simulation_id=simulation_id, request_id=request_id
        )
        return RunRequest.from_dict(
            self._json(response, (200,), f"read run request {request_id} of simulation {simulation_id}")
        )

    def get_run(self, simulation_id: str, run_id: str) -> SimulationRun:
        response = self._api.get_simulation_run_without_preload_content(simulation_id=simulation_id, run_id=run_id)
        return SimulationRun.from_dict(self._json(response, (200,), f"read run {run_id} of simulation {simulation_id}"))

    def get_status(self, simulation_id: str) -> RunStatus:
        response = self._api.get_simulation_run_status_without_preload_content(simulation_id=simulation_id)
        return RunStatus.from_dict(self._json(response, (200,), f"read the run status of simulation {simulation_id}"))

    def stop(self, simulation_id: str, run_id: str) -> SimulationRun:
        """Ask to stop the run (``202``), or read it if it had already ended (``200``)."""
        response = self._api.stop_simulation_run_without_preload_content(simulation_id=simulation_id, run_id=run_id)
        return SimulationRun.from_dict(
            self._json(response, (200, 202), f"stop run {run_id} of simulation {simulation_id}")
        )

    def wait_for_run_id(
        self,
        simulation_id: str,
        request_id: str,
        poll_interval: float,
        deadline: float | None,
        on_progress: Callable[[str], None] | None = None,
    ) -> str:
        """Read the start request until it is decided; return the accepted run's id.

        Raises:
            RunRejectedError: the scheduler rejected the start.
            SimulationRunningError: rejected because the simulation is already running.
            RunCancelledError: a stop cancelled the start before it ran.
            RuntimeError: the deadline passed first.
        """
        while True:
            request = self.get_request(simulation_id, request_id)
            if request.state == "accepted" and request.run_id is not None:
                if on_progress:
                    on_progress(f"Start accepted: run {request.run_id}")
                return request.run_id
            if request.state == "rejected":
                problem = request.problem or Problem(type="about:blank", detail="rejected without a reason")
                message = f"The start of simulation {simulation_id} was rejected: {problem.describe()}"
                if problem.slug == "simulation-running":
                    raise SimulationRunningError(message, problem)
                raise RunRejectedError(message, problem)
            if request.state == "cancelled":
                raise RunCancelledError(
                    f"The start of simulation {simulation_id} was cancelled by a stop before it ran"
                )
            if on_progress:
                on_progress(f"Start request {request_id}: {request.state}")
            _sleep_or_time_out(
                poll_interval,
                deadline,
                f"waiting for start request {request_id} of simulation {simulation_id} ({request.state})",
            )

    def wait_for_run(
        self,
        simulation_id: str,
        run_id: str,
        poll_interval: float,
        deadline: float | None,
        on_progress: Callable[[str], None] | None = None,
    ) -> SimulationRun:
        """Read the run until it ends; return it if it completed with data, else raise ``RuntimeError``."""
        while True:
            run = self.get_run(simulation_id, run_id)
            if on_progress:
                on_progress(f"Status: {run.state}, Details: {run.detail}")
            if run.state in TERMINAL_RUN_STATES:
                check_run_succeeded(run.state, run.has_data, run.detail, simulation_id)
                return run
            _sleep_or_time_out(
                poll_interval,
                deadline,
                f"waiting for run {run_id} of simulation {simulation_id} (last status: {run.state})",
            )


def check_run_succeeded(state: str, has_data: bool, detail: str | None, simulation_id: str) -> None:
    """Raise ``RuntimeError`` unless an ended run completed with data (design §4.2: success needs ``hasData``)."""
    if state != "completed":
        raise RuntimeError(f"Simulation ended with status: {state}, details: {detail}")
    if not has_data:
        raise RuntimeError(f"Simulation {simulation_id} completed but has no data to read (details: {detail})")


def _sleep_or_time_out(poll_interval: float, deadline: float | None, what: str) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise RuntimeError(f"Simulation timed out {what}")
    time.sleep(poll_interval if deadline is None else max(0.0, min(poll_interval, deadline - time.monotonic())))
