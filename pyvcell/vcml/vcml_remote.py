from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlparse

if TYPE_CHECKING:
    from pyvcell.vcml.session import VCellSession

from tensorstore._tensorstore import TensorStore  # type: ignore[import-not-found]

from pyvcell._internal.api.vcell_client.api.bio_model_resource_api import BioModelResourceApi
from pyvcell._internal.api.vcell_client.api.export_resource_api import ExportResourceApi
from pyvcell._internal.api.vcell_client.api.simulation_resource_api import SimulationResourceApi
from pyvcell._internal.api.vcell_client.api_client import ApiClient
from pyvcell._internal.api.vcell_client.exceptions import ApiException
from pyvcell._internal.api.vcell_client.models.exportable_data_type import ExportableDataType
from pyvcell._internal.api.vcell_client.models.n5_export_request import N5ExportRequest
from pyvcell._internal.api.vcell_client.models.standard_export_info import StandardExportInfo
from pyvcell._internal.api.vcell_client.models.status import Status
from pyvcell._internal.api.vcell_client.models.time_mode import TimeMode
from pyvcell._internal.api.vcell_client.models.time_specs import TimeSpecs
from pyvcell._internal.api.vcell_client.models.variable_mode import VariableMode
from pyvcell._internal.api.vcell_client.models.variable_specs import VariableSpecs
from pyvcell._internal.client_identification import identify
from pyvcell._internal.simdata.n5_data import vcell_n5_datastore
from pyvcell.vcml.dataset_info import (
    DATASET_INFO_FEATURE_GROUP,
    NONSPATIAL,
    VOLUME,
    DatasetInfo,
    DatasetInfoNotSupportedError,
    read_dataset_info,
    server_offers_dataset_info,
)
from pyvcell.vcml.models import Application, Biomodel, Simulation
from pyvcell.vcml.run_control import (
    TERMINAL_RUN_STATES,
    Problem,
    RunCancelledError,
    RunControlV2,
    RunRejectedError,
    check_run_succeeded,
    problem_error,
    use_v2_run_control,
)
from pyvcell.vcml.utils import load_vcml_str, to_vcml_str

_TERMINAL_STATUSES = {Status.COMPLETED, Status.FAILED, Status.STOPPED}

# The VCell server ``connect()`` uses when no ``api_base_url`` is given.
#
# Temporarily the DEV site, so pyvcell exercises VCell's REST API migration (v0 RPC -> /api/v2) as a second
# client while it happens. Those intermediate server changes are deployed only to dev. **Set this back to
# "https://vcell.cam.uchc.edu" (production) before the next pyvcell release**: released pyvcell talks to prod.
# The release workflow (.github/workflows/on-release-main.yml) refuses to publish until it is.
# Pass ``api_base_url`` explicitly to use another site.
DEFAULT_API_BASE_URL = "https://vcell-dev.cam.uchc.edu"

_cached_api_client: ApiClient | None = None


@dataclass
class _V2Start:
    """A start made through ``/api/v2`` by :func:`save_and_start`: its request, and its run once accepted."""

    request_id: str
    run_id: str | None = None


# Simulation key -> the v2 start that save_and_start made of it in this process. Every save_and_start saves a new
# simulation (a new key), so a key has at most one start here; wait_for_simulation and stop_simulation use it to
# follow that start's own run rather than whatever run is latest.
_v2_starts: dict[str, _V2Start] = {}


def _resolve_api_client(api_client: ApiClient | None) -> ApiClient:
    """Return the given client, or fall back to the cached client from login()."""
    if api_client is not None:
        return api_client
    if _cached_api_client is not None:
        return _cached_api_client
    raise RuntimeError("No API client provided and not logged in. Call vc.login() first or pass api_client explicitly.")


def connect(
    api_base_url: str = DEFAULT_API_BASE_URL,
    login: bool = False,
    client_id: str = "cjoWhd7W8A8znf7Z7vizyvKJCiqTgRtf",
    issuer_url: str = "https://dev-dzhx7i2db3x3kkvq.us.auth0.com",
    insecure: bool = False,
) -> VCellSession:
    """Connect to the VCell server and return a session.

    By default, creates an anonymous session that can browse and load
    public BioModels. Pass ``login=True`` to authenticate via OAuth2
    (opens a browser window), which enables running simulations and
    saving models.

    Args:
        api_base_url: VCell server URL. Defaults to :data:`DEFAULT_API_BASE_URL` (currently the dev site).
        login: If ``True``, open a browser for interactive OAuth2 login.
        client_id: OAuth2 client ID (only used when ``login=True``).
        issuer_url: OAuth2 issuer URL (only used when ``login=True``).
        insecure: Disable SSL verification (only used when ``login=True``).

    Returns:
        A :class:`VCellSession` — anonymous or authenticated depending on *login*.
    """
    from pyvcell.vcml.session import VCellSession as _VCellSession

    if login:
        global _cached_api_client
        from pyvcell._internal.api.vcell_client.auth.auth_utils import login_interactive

        client = identify(
            login_interactive(
                api_base_url=api_base_url,
                client_id=client_id,
                issuer_url=issuer_url,
                insecure=insecure,
            )
        )
        _cached_api_client = client
        ApiClient.set_default(client)  # type: ignore[no-untyped-call]
        return _VCellSession(api_client=client, authenticated=True)
    else:
        from pyvcell._internal.api.vcell_client.configuration import Configuration

        client = identify(ApiClient(configuration=Configuration(host=api_base_url)))
        return _VCellSession(api_client=client, authenticated=False)


def logout() -> None:
    """Clear the cached API client.

    After calling this, authenticated session features will be unavailable
    until :func:`connect` is called again with ``login=True``.
    """
    global _cached_api_client
    _cached_api_client = None
    ApiClient.set_default(None)  # type: ignore[no-untyped-call]


def _find_simulation(biomodel: Biomodel, sim_name: str) -> tuple[Application, Simulation]:
    """Find a simulation by name across all applications."""
    for app in biomodel.applications:
        for sim in app.simulations:
            if sim.name == sim_name:
                return app, sim
    raise ValueError(f"Simulation '{sim_name}' not found in biomodel '{biomodel.name}'")


def _find_app_for_simulation(biomodel: Biomodel, simulation: Simulation) -> Application:
    """Find the application that contains a simulation."""
    for app in biomodel.applications:
        for sim in app.simulations:
            if sim.name == simulation.name:
                return app
    raise ValueError(f"Simulation '{simulation.name}' not found in biomodel '{biomodel.name}'")


def _submit_export(export_api: ExportResourceApi, request: N5ExportRequest) -> int:
    """Submit an N5 export request and return the job ID."""
    job_id: int = export_api.export_n5(n5_export_request=request)
    return job_id


def _await_export(
    export_api: ExportResourceApi,
    job_id: int,
    poll_interval: float = 5.0,
    timeout: float | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> TensorStore:
    """Poll for export completion and return the opened TensorStore."""
    start_time = time.monotonic()
    while True:
        events = export_api.export_status()
        for event in events:
            if event.job_id == job_id:
                if event.event_type == "EXPORT_COMPLETE":
                    if event.location is None:
                        raise RuntimeError("Export completed but no location was returned")
                    if on_progress:
                        on_progress(f"Export complete: {event.location}")
                    return _open_n5_from_export_url(event.location)
                elif event.event_type == "EXPORT_FAILURE":
                    raise RuntimeError(f"Export failed: {event}")

        if timeout is not None and (time.monotonic() - start_time) >= timeout:
            raise RuntimeError(f"Export timed out after {timeout}s")

        time.sleep(poll_interval)


def _open_n5_from_export_url(url: str) -> TensorStore:
    """Parse an N5 export URL and open via TensorStore."""
    parsed = urlparse(url)
    path_parts = parsed.path.strip("/").split("/", 1)
    container_key = path_parts[1]  # "{user}/{hash}.n5"
    base_url = f"{parsed.scheme}://{parsed.netloc}/{path_parts[0]}/{container_key}"
    dataset_name = parse_qs(parsed.query)["dataSetName"][0]
    return vcell_n5_datastore(base_url=base_url, dataset_name=dataset_name)


def save_and_start(
    biomodel: Biomodel,
    simulation: Simulation | str,
    model_name: str | None = None,
    on_progress: Callable[[str], None] | None = None,
    api_client: ApiClient | None = None,
) -> tuple[Biomodel, Simulation]:
    """Save a biomodel to the VCell server and start a simulation.

    Args:
        biomodel: The biomodel to save.
        simulation: Simulation object or name string identifying the simulation to start.
        model_name: Name for the saved model on the server. Defaults to ``biomodel.name``.
        on_progress: Optional callback for status messages.
        api_client: Authenticated API client. If ``None``, uses the client cached by :func:`login`.

    Returns:
        A tuple of (saved_biomodel, saved_simulation) with server-assigned version keys.

    Raises:
        SimulationRunningError: If the server refuses the start because the simulation is running or a start of it
            is already pending (``409``).
        VCellProblemError: If the server refuses the start for another reason (for example ``too-many-jobs``).
    """
    api_client = _resolve_api_client(api_client)
    sim_name = simulation if isinstance(simulation, str) else simulation.name

    # Serialize and save
    vcml_str = to_vcml_str(biomodel)
    if on_progress:
        on_progress("Saving biomodel to server...")

    bm_api = BioModelResourceApi(api_client)
    # Save the simulation to be run as independent, as the VCell desktop does before a run: otherwise the server
    # may link an unchanged simulation to an earlier "equivalent" edition (parentSimRef), and this run would then
    # be recorded apart from the results that the desktop and the server's status reads look at.
    saved_vcml = bm_api.save_bio_model(
        body=vcml_str, new_name=model_name or biomodel.name, sims_requiring_updates=[sim_name]
    )

    # Parse saved model to get version keys
    saved_biomodel = load_vcml_str(saved_vcml)
    _app, saved_sim = _find_simulation(saved_biomodel, sim_name)

    if saved_sim.version is None or saved_sim.version.key is None:
        raise RuntimeError("Server did not assign a version key to the simulation")

    # Start
    if on_progress:
        on_progress("Starting simulation...")
    _start(api_client, saved_sim.version.key, on_progress)

    return saved_biomodel, saved_sim


def _start(api_client: ApiClient, sim_key: str, on_progress: Callable[[str], None] | None) -> None:
    """Start a run of the simulation, through ``/api/v2`` when the server offers it (see :mod:`run_control`)."""
    if use_v2_run_control(api_client):
        # Never retried over v1: a failed v2 start may have taken effect (run_control module docstring).
        request = RunControlV2(api_client).start(sim_key)
        _v2_starts[sim_key] = _V2Start(request_id=request.request_id)
        if on_progress:
            on_progress(f"Start requested (request {request.request_id})")
        return
    try:
        SimulationResourceApi(api_client).start_simulation(sim_id=sim_key)
    except ApiException as e:
        if e.status == 409:
            raise _v1_conflict(e, f"start simulation {sim_key}") from e
        raise


def _v1_conflict(e: ApiException, action: str) -> RuntimeError:
    """The error for a v1 ``409``, whose message starts with the problem slug (``simulation-running: ...``)."""
    try:
        message = str(json.loads(e.body or "{}").get("message") or "")
    except (ValueError, AttributeError):
        message = str(e.body or "")
    slug, sep, detail = message.partition(": ")
    if not sep:
        slug, detail = "conflict", message
    return problem_error(Problem(type=f"/api/problems/{slug}", status=409, detail=detail or None), action)


def wait_for_simulation(
    biomodel: Biomodel,
    simulation: Simulation,
    poll_interval: float = 5.0,
    timeout: float | None = None,
    on_progress: Callable[[str], None] | None = None,
    api_client: ApiClient | None = None,
) -> None:
    """Poll simulation status until it reaches a terminal state.

    Through ``/api/v2`` (see :mod:`pyvcell.vcml.run_control`), a simulation started by :func:`save_and_start` in
    this process is followed by its start request until the server accepts it, and then by the run it names, so an
    earlier run's result is never taken for this one's; success needs the run to complete with data. A simulation
    started elsewhere is followed by its latest run. ``timeout`` covers both waits.

    Args:
        biomodel: Saved biomodel (must have ``version.key``; not needed through ``/api/v2``).
        simulation: Saved simulation (must have ``version.key``).
        poll_interval: Seconds between status polls.
        timeout: Maximum seconds to wait. ``None`` means wait indefinitely.
        on_progress: Optional callback receiving status strings.
        api_client: Authenticated API client. If ``None``, uses the client cached by :func:`login`.

    Raises:
        RuntimeError: If the simulation fails, is stopped, or times out. Through ``/api/v2`` also its subclasses
            :class:`~pyvcell.vcml.run_control.RunRejectedError` (the server rejected the start),
            :class:`~pyvcell.vcml.run_control.SimulationRunningError` (rejected: already running) and
            :class:`~pyvcell.vcml.run_control.RunCancelledError` (a stop cancelled the start).
        ValueError: If the biomodel or simulation is missing version keys.
    """
    api_client = _resolve_api_client(api_client)
    if simulation.version is None or simulation.version.key is None:
        raise ValueError("simulation must have a version key (save it to the server first)")
    sim_key = simulation.version.key
    start = _v2_starts.get(sim_key)
    if start is not None or use_v2_run_control(api_client):
        deadline = None if timeout is None else time.monotonic() + timeout
        rc = RunControlV2(api_client)
        if start is not None:
            # Wait for this start's own run: the request names it once the scheduler accepts it.
            if start.run_id is None:
                start.run_id = rc.wait_for_run_id(sim_key, start.request_id, poll_interval, deadline, on_progress)
            rc.wait_for_run(sim_key, start.run_id, poll_interval, deadline, on_progress)
            return
        # Started elsewhere (no run id known here): follow the simulation's latest run.
        while True:
            run_status = rc.get_status(sim_key)
            if on_progress:
                on_progress(f"Status: {run_status.state}, Details: {run_status.detail}")
            if run_status.state in TERMINAL_RUN_STATES:
                check_run_succeeded(run_status.state, run_status.has_data, run_status.detail, sim_key)
                return
            if deadline is not None and time.monotonic() >= deadline:
                raise RuntimeError(f"Simulation timed out after {timeout}s (last status: {run_status.state})")
            time.sleep(poll_interval)

    if biomodel.version is None or biomodel.version.key is None:
        raise ValueError("biomodel must have a version key (save it to the server first)")
    sim_api = SimulationResourceApi(api_client)
    start_time = time.monotonic()

    while True:
        status_record = sim_api.get_simulation_status(sim_id=sim_key, bio_model_id=biomodel.version.key)
        status = status_record.status
        if on_progress:
            on_progress(f"Status: {status}, Details: {status_record.details}")

        if status in _TERMINAL_STATUSES:
            if status != Status.COMPLETED:
                raise RuntimeError(f"Simulation ended with status: {status}, details: {status_record.details}")
            return

        if timeout is not None and (time.monotonic() - start_time) >= timeout:
            raise RuntimeError(f"Simulation timed out after {timeout}s (last status: {status})")

        time.sleep(poll_interval)


def stop_simulation(
    simulation: Simulation,
    run_id: str | None = None,
    poll_interval: float = 2.0,
    timeout: float | None = 60.0,
    on_progress: Callable[[str], None] | None = None,
    api_client: ApiClient | None = None,
) -> None:
    """Ask the server to stop a run of a simulation; returns once the stop is requested.

    Through ``/api/v2`` a stop names its run: ``run_id`` if given; else the run of the start
    :func:`save_and_start` made in this process (waiting up to ``timeout`` for the server to accept that start,
    which takes a few seconds; a start that was rejected or cancelled has nothing to stop); else the simulation's
    latest run. A simulation that never ran has nothing to stop. Through v1, the simulation's latest run is
    stopped and a pending start is cancelled.

    Args:
        simulation: Saved simulation (must have ``version.key``).
        run_id: The run to stop (``/api/v2`` only). ``None`` chooses as above.
        poll_interval: Seconds between reads of a pending start request.
        timeout: Maximum seconds to wait for a pending start to be accepted. ``None`` means wait indefinitely.
        on_progress: Optional callback receiving status strings.
        api_client: Authenticated API client. If ``None``, uses the client cached by :func:`login`.

    Raises:
        ValueError: If the simulation is missing a version key.
        VCellProblemError: If the server refuses the stop (for example ``wrong-site``, or ``forbidden``).
    """
    api_client = _resolve_api_client(api_client)
    if simulation.version is None or simulation.version.key is None:
        raise ValueError("simulation must have a version key (save it to the server first)")
    sim_key = simulation.version.key
    start = _v2_starts.get(sim_key)
    if run_id is None and start is None and not use_v2_run_control(api_client):
        SimulationResourceApi(api_client).stop_simulation(sim_id=sim_key)
        if on_progress:
            on_progress(f"Stop requested for simulation {sim_key}")
        return

    rc = RunControlV2(api_client)
    if run_id is None and start is not None:
        if start.run_id is None:
            deadline = None if timeout is None else time.monotonic() + timeout
            try:
                start.run_id = rc.wait_for_run_id(sim_key, start.request_id, poll_interval, deadline, on_progress)
            except (RunRejectedError, RunCancelledError) as e:
                if on_progress:
                    on_progress(f"Nothing to stop: {e}")
                return
        run_id = start.run_id
    if run_id is None:
        latest = rc.get_status(sim_key).latest_run
        if latest is None:
            if on_progress:
                on_progress(f"Nothing to stop: simulation {sim_key} never ran")
            return
        run_id = latest.run_id
    run = rc.stop(sim_key, run_id)
    if on_progress:
        on_progress(f"Stop requested for run {run_id}: {run.state}")


def run_id_of(simulation: Simulation) -> str | None:
    """The run id of the ``/api/v2`` start :func:`save_and_start` made of ``simulation``, once it is known.

    Known after :func:`wait_for_simulation` (or :func:`stop_simulation`) has read the accepted start request;
    ``None`` before then, and for a v1 start.
    """
    if simulation.version is None or simulation.version.key is None:
        return None
    start = _v2_starts.get(simulation.version.key)
    return None if start is None else start.run_id


_V2_TO_V1_STATUS = {
    "never-ran": Status.NEVER_RAN,
    "waiting": Status.WAITING,
    "queued": Status.QUEUED,
    "dispatched": Status.DISPATCHED,
    "running": Status.RUNNING,
    "completed": Status.COMPLETED,
    "failed": Status.FAILED,
    "stopped": Status.STOPPED,
}


def _as_status(state: str, stop_requested: bool) -> Status:
    if stop_requested and state not in TERMINAL_RUN_STATES and state != "never-ran":
        return Status.STOP_REQUESTED
    return _V2_TO_V1_STATUS.get(state, Status.UNKNOWN)


def simulation_status(biomodel: Biomodel, simulation: Simulation, api_client: ApiClient | None = None) -> Status:
    """Read the simulation's status once, as the v1 :class:`Status` (``/api/v2`` states are mapped onto it).

    Through ``/api/v2``, a simulation started by :func:`save_and_start` in this process reports that start's own
    run: ``START_REQUESTED`` while the start is pending, ``FAILED`` if it was rejected, ``NEVER_RAN`` if a stop
    cancelled it.
    """
    api_client = _resolve_api_client(api_client)
    if simulation.version is None or simulation.version.key is None:
        raise ValueError("simulation is missing a version key")
    sim_key = simulation.version.key
    start = _v2_starts.get(sim_key)
    if start is not None or use_v2_run_control(api_client):
        rc = RunControlV2(api_client)
        if start is not None and start.run_id is None:
            request = rc.get_request(sim_key, start.request_id)
            if request.state == "accepted" and request.run_id is not None:
                start.run_id = request.run_id
            elif request.state == "rejected":
                return Status.FAILED
            elif request.state == "cancelled":
                return Status.NEVER_RAN
            else:
                return Status.START_REQUESTED
        if start is not None and start.run_id is not None:
            run = rc.get_run(sim_key, start.run_id)
            return _as_status(run.state, run.stop_requested)
        status = rc.get_status(sim_key)
        return _as_status(status.state, status.latest_run is not None and status.latest_run.stop_requested)

    if biomodel.version is None or biomodel.version.key is None:
        raise ValueError("biomodel is missing a version key")
    record = SimulationResourceApi(api_client).get_simulation_status(sim_id=sim_key, bio_model_id=biomodel.version.key)
    result: Status = record.status  # type: ignore[assignment]
    return result


def _simulation_key(simulation: Simulation | str | int) -> str:
    if isinstance(simulation, (str, int)):
        return str(simulation)
    if simulation.version is None or simulation.version.key is None:
        raise ValueError("simulation must have a version key (save it first)")
    return simulation.version.key


def get_dataset_info(
    simulation: Simulation | str | int,
    job_index: int = 0,
    api_client: ApiClient | None = None,
) -> DatasetInfo:
    """Read the metadata of a remote simulation's results: one job (one parameter-scan point) of it.

    Answers the saved times, the variables and the functions stored with the results (with their kinds and
    domains), which other outputs exist (particles, NFSim molecular configurations), and, for spatial results, the
    domain's origin and extent and the meshes. Public simulations can be read without signing in on servers that
    allow anonymous data reads (``VCellSession.get_dataset_info`` on a ``vc.connect()`` session).

    Args:
        simulation: A saved simulation (with ``version.key``), or a simulation key. It may be the simulation whose
            results are wanted or the one that holds them.
        job_index: The job's index, from 0: its parameter-scan point.
        api_client: API client. If ``None``, uses the client cached by :func:`connect` with ``login=True``.

    Returns:
        A :class:`~pyvcell.vcml.dataset_info.DatasetInfo`.

    Raises:
        DatasetInfoNotSupportedError: The server does not advertise ``data.dataset-info``.
        NoResultsError: The job has no results yet (not run, or nothing saved yet).
        VCellProblemError: Any other refusal: ``not-found`` for a simulation that does not exist, that the caller
            cannot read, or a job index past the scan; ``not-authenticated`` where anonymous reads are off;
            ``service-unavailable`` when the server's storage is busy (retry later).
        ValueError: The simulation has no key, or ``job_index`` is negative.
    """
    api_client = _resolve_api_client(api_client)
    sim_key = _simulation_key(simulation)
    if not server_offers_dataset_info(api_client):
        raise DatasetInfoNotSupportedError(
            f"The VCell server at {api_client.configuration.host} does not offer results metadata "
            f"(feature group {DATASET_INFO_FEATURE_GROUP!r}); it needs a newer server"
        )
    return read_dataset_info(api_client, sim_key, job_index)


def _guessed_times(simulation: Simulation) -> list[float]:
    """The output times a simulation's settings imply: the fallback for servers without dataset info."""
    if simulation.output_time_step is not None:
        num_time_points = int(simulation.duration / simulation.output_time_step) + 1
        return [i * simulation.output_time_step for i in range(num_time_points)]
    if simulation.output_times is not None:
        return [0.0, *simulation.output_times]
    raise ValueError(
        f"simulation '{simulation.name}' saves every {simulation.keep_every} solver steps, so its output times "
        "are not known in advance; on this server export needs an output_time_step or output_times"
    )


def _export_plan(
    api_client: ApiClient,
    simulation: Simulation,
    sim_key: str,
    job_index: int,
    biomodel: Biomodel | None,
    variable_names: list[str] | None,
) -> tuple[list[float], list[str]]:
    """The times and variables to export: the dataset's own when the server describes it, else guessed."""
    if server_offers_dataset_info(api_client):
        info = read_dataset_info(api_client, sim_key, job_index)
        if info.format == NONSPATIAL:
            raise ValueError(
                f"simulation '{simulation.name}' has non-spatial results; N5 export writes spatial results only"
            )
        if not info.times:
            raise RuntimeError(f"simulation '{simulation.name}' job {job_index} has no saved times to export yet")
        if variable_names is None:
            variable_names = [v.name for v in info.variables if v.kind == VOLUME and not v.is_function and not v.hidden]
            if not variable_names:
                raise ValueError(
                    f"simulation '{simulation.name}' job {job_index} has no volume variables to export; "
                    "name the variables or functions to export with variable_names"
                )
        else:
            known = {v.name for v in info.variables}
            unknown = [name for name in variable_names if name not in known]
            if unknown:
                raise ValueError(
                    f"simulation '{simulation.name}' job {job_index} has no variable or function named "
                    f"{', '.join(map(repr, unknown))}; it has {', '.join(sorted(known))}"
                )
        return list(info.times), variable_names

    # An older server: guess the times from the settings and the variables from the species mappings.
    all_times = _guessed_times(simulation)
    if variable_names is None:
        if biomodel is None:
            raise ValueError("biomodel is required when variable_names is not specified")
        app = _find_app_for_simulation(biomodel, simulation)
        variable_names = [sm.species_name for sm in app.species_mappings]
    return all_times, variable_names


def export_n5(
    simulation: Simulation,
    biomodel: Biomodel | None = None,
    variable_names: list[str] | None = None,
    dataset_name: str | None = None,
    poll_interval: float = 5.0,
    timeout: float | None = None,
    on_progress: Callable[[str], None] | None = None,
    api_client: ApiClient | None = None,
    job_index: int = 0,
) -> TensorStore:
    """Export simulation results as N5 and open as a TensorStore.

    On a server that describes its datasets (it advertises ``data.dataset-info``), the export covers every
    **saved** time of the job, read from the dataset itself, so simulations that save every N solver steps can be
    exported too; the default variables are the dataset's volume variables; and named variables are checked
    against the dataset before the export starts. On an older server the times are computed from the simulation's
    output settings and the default variables are the application's species.

    Args:
        simulation: Saved simulation (must have ``version.key``).
        biomodel: Saved biomodel. Needed on an older server when ``variable_names`` is ``None``, to derive the
            species names from the application.
        variable_names: Variables (or functions) to export. ``None`` exports the dataset's volume variables (on an
            older server: all species of the application, which needs ``biomodel``).
        dataset_name: Name for the N5 dataset. Defaults to ``None`` (server-assigned).
        poll_interval: Seconds between export status polls.
        timeout: Maximum seconds to wait for the export. ``None`` means wait indefinitely.
        on_progress: Optional callback receiving status strings.
        api_client: Authenticated API client. If ``None``, uses the client cached by :func:`login`.
        job_index: The job to export, from 0: its parameter-scan point.

    Returns:
        A TensorStore pointing to the exported N5 data.

    Raises:
        ValueError: If the simulation is missing a version key; if ``job_index`` is negative; if the results are
            non-spatial, have no volume variables, or lack a named variable; or, on an older server, if
            ``variable_names`` is ``None`` and ``biomodel`` is not provided, or the output times are not known.
        NoResultsError: If the job has no results yet.
        RuntimeError: If the export fails or times out.
    """
    api_client = _resolve_api_client(api_client)
    if simulation.version is None or simulation.version.key is None:
        raise ValueError("simulation must have a version key (save and run it first)")
    if job_index < 0:
        raise ValueError(f"job_index must be 0 or more, not {job_index}")
    sim_key = simulation.version.key

    all_times, variable_names = _export_plan(api_client, simulation, sim_key, job_index, biomodel, variable_names)

    if len(variable_names) == 1:
        var_specs = VariableSpecs(variableNames=variable_names, mode=VariableMode.VARIABLE_ONE)
    else:
        var_specs = VariableSpecs(variableNames=variable_names, mode=VariableMode.VARIABLE_MULTI)

    request = N5ExportRequest(
        standardExportInformation=StandardExportInfo(
            simulationName=simulation.name,
            simulationKey=sim_key,
            simulationJob=job_index,
            variableSpecs=var_specs,
            timeSpecs=TimeSpecs(
                beginTimeIndex=0,
                endTimeIndex=len(all_times) - 1,
                allTimes=all_times,
                mode=TimeMode.TIME_RANGE,
            ),
        ),
        exportableDataType=ExportableDataType.PDE_VARIABLE_DATA,
        datasetName=dataset_name,
    )

    if on_progress:
        on_progress("Starting N5 export...")

    export_api = ExportResourceApi(api_client)
    job_id = _submit_export(export_api, request)

    if on_progress:
        on_progress(f"Export job started: {job_id}")

    return _await_export(export_api, job_id, poll_interval=poll_interval, timeout=timeout, on_progress=on_progress)


def run_remote(
    biomodel: Biomodel,
    simulation: Simulation | str,
    model_name: str | None = None,
    variable_names: list[str] | None = None,
    dataset_name: str | None = None,
    poll_interval: float = 5.0,
    timeout: float | None = None,
    on_progress: Callable[[str], None] | None = None,
    api_client: ApiClient | None = None,
) -> TensorStore:
    """Save, run, and export a simulation in one call.

    This combines :func:`save_and_start`, :func:`wait_for_simulation`, and
    :func:`export_n5` into a single convenience function.

    Args:
        biomodel: The biomodel to save and simulate.
        simulation: Simulation object or name string.
        model_name: Name for the saved model on the server.
        variable_names: Variables to export. ``None`` exports all.
        dataset_name: Name for the N5 dataset.
        poll_interval: Seconds between status polls.
        timeout: Maximum seconds to wait for each phase (simulation and export).
        on_progress: Optional callback receiving status strings.
        api_client: Authenticated API client. If ``None``, uses the client cached by :func:`login`.

    Returns:
        A TensorStore pointing to the exported N5 results.
    """
    api_client = _resolve_api_client(api_client)
    saved_bm, saved_sim = save_and_start(
        biomodel, simulation, model_name=model_name, on_progress=on_progress, api_client=api_client
    )
    wait_for_simulation(
        saved_bm,
        saved_sim,
        poll_interval=poll_interval,
        timeout=timeout,
        on_progress=on_progress,
        api_client=api_client,
    )
    return export_n5(
        saved_sim,
        biomodel=saved_bm,
        variable_names=variable_names,
        dataset_name=dataset_name,
        poll_interval=poll_interval,
        timeout=timeout,
        on_progress=on_progress,
        api_client=api_client,
    )
