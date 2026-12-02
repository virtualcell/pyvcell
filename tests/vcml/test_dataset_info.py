"""Dataset metadata against a fake VCell server: get_dataset_info, and export_n5's real times, variables and job.

The fake server answers the HTTP calls the generated client makes, so these tests cover the generated client's paths
and the parsing of its answers as well as the logic in ``vcml_remote`` and ``dataset_info``. The dataset-info bodies
in ``tests/fixtures/data/dataset_info/`` were recorded from the dev server (vcell-dev.cam.uchc.edu, 2026-12-02,
anonymous reads of public simulations).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import pyvcell.vcml as vc
import pyvcell.vcml.run_control as run_control
import pyvcell.vcml.vcml_remote as remote
from pyvcell._internal.api.vcell_client.api_client import ApiClient
from pyvcell._internal.api.vcell_client.configuration import Configuration
from pyvcell.vcml.dataset_info import (
    DATASET_INFO_FEATURE_GROUP,
    DatasetInfo,
    DatasetInfoNotSupportedError,
    NoResultsError,
)
from pyvcell.vcml.run_control import VCellProblemError
from pyvcell.vcml.session import SimulationJob, VCellSession

RECORDED = Path(__file__).parent.parent / "fixtures" / "data" / "dataset_info"
SPATIAL_SIM = "275382921"  # finite volume, membrane variables only, 314 saved times
ODE_SIM = "301607992"  # non-spatial, 287 adaptive (non-uniform) saved times
NO_RESULTS_SIM = "278015644"  # a public simulation that was never run
VOLUME_SIM = "301234567"  # synthetic: a 2D finite volume dataset with volume variables, a scan, and mesh fields
PROBLEM_JSON = "application/problem+json"


def recorded(name: str) -> dict[str, Any]:
    body: dict[str, Any] = json.loads((RECORDED / name).read_text())
    return body


def volume_dataset(job_index: int) -> dict[str, Any]:
    """A spatial dataset with the fields dev did not send yet (dimension, origin, extent, lengthUnit, meshes)."""
    return {
        "simulationId": VOLUME_SIM,
        "jobIndex": job_index,
        "dataSimulationId": "301234500",  # the parent it inherits results from
        "resultsVersion": "4f9c2a17e0b3d685",
        "resultsFinal": True,
        "format": "finite-volume",
        "times": [0.0, 0.5, 1.25, 3.0],  # saved every N steps: not a fixed output step
        "variables": [
            {
                "name": "Ca_cyt",
                "displayName": "Ca_cyt",
                "kind": "volume",
                "domain": "cyt",
                "function": False,
                "hidden": False,
            },
            {
                "name": "IP3_cyt",
                "displayName": "IP3 (cytosol)",
                "kind": "volume",
                "domain": "cyt",
                "function": False,
                "hidden": False,
            },
            {
                "name": "R_pm",
                "displayName": "R_pm",
                "kind": "membrane",
                "domain": "pm",
                "function": False,
                "hidden": False,
            },
            {
                "name": "Ca_total",
                "displayName": "Ca_total",
                "kind": "volume",
                "domain": "cyt",
                "function": True,
                "hidden": False,
                "expression": "Ca_cyt * 2.0",
                "functionOrigin": "output-function",
                "error": None,
            },
            {
                "name": "zzz_IF_x",
                "displayName": "zzz_IF_x",
                "kind": "volume",
                "function": True,
                "hidden": True,
                "expression": "1.0",
                "functionOrigin": "predefined",
            },
            {
                "name": "Future",
                "displayName": "Future",
                "kind": "tetrahedral",
                "function": False,
                "hidden": False,
                "newField": 1,
            },
        ],
        "outputs": {"particles": True, "nfsimMolecularConfigurations": False, "laterOutput": True},
        "dimension": 2,
        "origin": [0.0, 0.0, 0.0],
        "extent": [10.0, 8.0, 1.0],
        "lengthUnit": "um",
        "meshes": [{"meshId": "0", "kind": "cartesian", "fromTimeIndex": 0, "toTimeIndex": 3}],
        "fieldFromALaterServer": {"x": 1},
    }


def capabilities_body(groups: list[str], areas: list[str]) -> dict[str, Any]:
    return {"serverVersion": "Alpha_Version_8.3.7_build_06", "areas": areas, "featureGroups": groups}


@dataclass
class FakeVCell:
    """What the fake server answers, and what it was asked."""

    # None: the capabilities endpoint answers 404 (an older server)
    feature_groups: list[str] | None = field(
        default_factory=lambda: ["data.dataset-info", "simulations.runs", "users.preferences"]
    )
    areas: list[str] = field(default_factory=lambda: ["core", "data"])
    calls: list[tuple[str, str]] = field(default_factory=list)
    export_requests: list[dict[str, Any]] = field(default_factory=list)
    info_status_override: tuple[int, dict[str, Any]] | None = None

    def answer(self, method: str, path: str, body: bytes) -> tuple[int, str, Any]:
        self.calls.append((method, path))
        if path == "/api/v2/capabilities":
            if self.feature_groups is None:
                return 404, "text/html", "<html>Not Found</html>"
            return 200, "application/json", capabilities_body(self.feature_groups, self.areas)
        if method == "GET" and path.startswith("/api/v2/data/simulations/") and path.endswith("/info"):
            parts = path.split("/")
            sim, job = parts[5], parts[7]
            if self.info_status_override is not None:
                status, problem = self.info_status_override
                return status, PROBLEM_JSON, problem
            if sim == SPATIAL_SIM and job == "0":
                return 200, "application/json", recorded("finite_volume_275382921_job0.json")
            if sim == SPATIAL_SIM:
                return 404, PROBLEM_JSON, recorded("not_found_job_275382921_job5.json")
            if sim == ODE_SIM and job == "0":
                return 200, "application/json", recorded("nonspatial_301607992_job0.json")
            if sim == NO_RESULTS_SIM:
                return 404, PROBLEM_JSON, recorded("no_results_278015644_job0.json")
            if sim == VOLUME_SIM:
                return 200, "application/json", volume_dataset(int(job))
            return 404, PROBLEM_JSON, {"type": "/api/problems/not-found", "title": "Not found", "status": 404}
        if method == "POST" and path == "/api/v1/export/N5":
            self.export_requests.append(json.loads(body))
            return 200, "application/json", 77
        if method == "GET" and path == "/api/v1/export/status":
            location = "https://vcell.example/n5Data/jdoe/abc.n5?dataSetName=77"
            return 200, "application/json", [{"eventType": "EXPORT_COMPLETE", "jobID": 77, "location": location}]
        return 404, PROBLEM_JSON, {"type": "/api/problems/not-found", "detail": f"fake server: no {method} {path}"}

    def info_calls(self) -> list[str]:
        return [path for _, path in self.calls if path.startswith("/api/v2/data/")]


@pytest.fixture
def fake() -> FakeVCell:
    return FakeVCell()


@pytest.fixture
def api_client(fake: FakeVCell) -> Iterator[ApiClient]:
    class Handler(BaseHTTPRequestHandler):
        def _reply(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            request_body = self.rfile.read(length) if length else b""
            status, content_type, body = fake.answer(self.command, self.path.split("?")[0], request_body)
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
    run_control.forget_capabilities()
    # Opening the exported N5 container is not under test: record the URL instead.
    monkeypatch.setattr(remote, "_open_n5_from_export_url", lambda url: ("opened", url))
    yield
    run_control.forget_capabilities()


def saved_sim(key: str, **settings: Any) -> Any:
    defaults: dict[str, Any] = {"output_time_step": None, "output_times": None, "duration": 1.0, "keep_every": 10}
    return SimpleNamespace(name="Simulation0", version=SimpleNamespace(key=key), **{**defaults, **settings})


def saved_biomodel(species: list[str]) -> Any:
    app = SimpleNamespace(
        simulations=[SimpleNamespace(name="Simulation0")],
        species_mappings=[SimpleNamespace(species_name=s) for s in species],
    )
    return SimpleNamespace(name="model", applications=[app])


# --------------------------------------------------------------------------------------------------------------------
# get_dataset_info: capability present
# --------------------------------------------------------------------------------------------------------------------


def test_recorded_finite_volume_dataset(fake: FakeVCell, api_client: ApiClient) -> None:
    info = remote.get_dataset_info(SPATIAL_SIM, api_client=api_client)

    assert isinstance(info, DatasetInfo)
    assert fake.info_calls() == [f"/api/v2/data/simulations/{SPATIAL_SIM}/jobs/0/info"]
    assert (info.simulation_id, info.data_simulation_id, info.job_index) == (SPATIAL_SIM, SPATIAL_SIM, 0)
    assert info.results_version == "8e238ff9de85af70"
    assert info.results_final
    assert info.format == "finite-volume"
    assert info.is_spatial
    assert len(info.times) == 314
    assert info.times[:3] == (0.0, 0.016, 0.032)
    assert info.times[-1] == 5.008
    assert len(info.variables) == 35
    assert info.variable_names[:3] == ["di4ANEPPS", "di4Imm", "NBR"]
    di4 = info.variable("di4ANEPPS")
    assert (di4.kind, di4.domain, di4.is_function) == ("membrane", "subdomain0_subdomain1_membrane", False)
    region = info.variable("vcRegionVolume")
    assert (region.kind, region.domain) == ("volume-region", None)
    flux = info.variable("J_quenching")
    assert flux.is_function
    assert flux.expression == "(di4ANEPPS - (6.0 * q_di4ANEPPS))"
    assert flux.function_origin == "predefined"
    assert flux.error is None  # the server sends "" for "no error"
    assert "J_quenching" in info.function_names
    assert "J_quenching" not in info.variable_names
    assert info.outputs.particles is False
    # dev did not send the spatial fields yet: they are optional
    assert (info.dimension, info.origin, info.extent, info.length_unit, info.meshes) == (None, None, None, None, ())
    with pytest.raises(KeyError, match="no variable 'nope'"):
        info.variable("nope")


def test_recorded_nonspatial_dataset(api_client: ApiClient) -> None:
    info = remote.get_dataset_info(ODE_SIM, api_client=api_client)
    assert info.format == "nonspatial"
    assert not info.is_spatial
    assert len(info.times) == 287
    assert info.times[1] == pytest.approx(4.868072949310981e-16)  # adaptive steps: no fixed output step
    assert info.variable_names == ["Monomer", "Dimer", "J_r0", "Kr"]
    assert {v.kind for v in info.variables} == {"nonspatial"}
    assert all(v.domain is None for v in info.variables)


def test_job_index_mesh_fields_and_unknown_values(fake: FakeVCell, api_client: ApiClient) -> None:
    sim = saved_sim(VOLUME_SIM)
    info = remote.get_dataset_info(sim, job_index=3, api_client=api_client)

    assert fake.info_calls() == [f"/api/v2/data/simulations/{VOLUME_SIM}/jobs/3/info"]
    assert info.job_index == 3
    assert info.data_simulation_id == "301234500"
    assert info.dimension == 2
    assert info.origin == (0.0, 0.0, 0.0)
    assert info.extent == (10.0, 8.0, 1.0)
    assert info.length_unit == "um"
    assert [(m.mesh_id, m.kind, m.from_time_index, m.to_time_index) for m in info.meshes] == [("0", "cartesian", 0, 3)]
    assert info.variable("IP3_cyt").display_name == "IP3 (cytosol)"
    assert info.variable("zzz_IF_x").hidden
    assert info.variable("Future").kind == "tetrahedral"  # a kind this version does not know is kept
    assert info.outputs.particles


def test_anonymous_session_reads_a_public_dataset(fake: FakeVCell, api_client: ApiClient) -> None:
    session = VCellSession(api_client=api_client, authenticated=False)
    info = session.get_dataset_info(SPATIAL_SIM)
    assert len(info.times) == 314


def test_simulation_job_reads_its_dataset(api_client: ApiClient) -> None:
    job = SimulationJob(api_client, saved_biomodel([]), saved_sim(VOLUME_SIM))
    assert job.dataset_info(job_index=1).job_index == 1


def test_capabilities_are_read_once_per_client(fake: FakeVCell, api_client: ApiClient) -> None:
    remote.get_dataset_info(SPATIAL_SIM, api_client=api_client)
    remote.get_dataset_info(ODE_SIM, api_client=api_client)
    assert fake.calls.count(("GET", "/api/v2/capabilities")) == 1


def test_public_names() -> None:
    assert vc.get_dataset_info is remote.get_dataset_info
    assert vc.DatasetInfo is DatasetInfo
    assert vc.NoResultsError is NoResultsError


# --------------------------------------------------------------------------------------------------------------------
# get_dataset_info: refusals
# --------------------------------------------------------------------------------------------------------------------


def test_no_results_is_its_own_error(fake: FakeVCell, api_client: ApiClient) -> None:
    with pytest.raises(NoResultsError, match="no results for job 0") as caught:
        remote.get_dataset_info(NO_RESULTS_SIM, api_client=api_client)
    assert caught.value.problem.slug == "no-results"
    assert caught.value.problem.status == 404


def test_not_found_is_not_no_results(api_client: ApiClient) -> None:
    with pytest.raises(VCellProblemError, match="has no job 5") as caught:
        remote.get_dataset_info(SPATIAL_SIM, job_index=5, api_client=api_client)
    assert not isinstance(caught.value, NoResultsError)
    assert caught.value.problem.slug == "not-found"


@pytest.mark.parametrize(
    ("status", "slug"), [(401, "not-authenticated"), (503, "service-unavailable"), (400, "validation-failed")]
)
def test_other_problems_are_raised_with_the_problem(
    fake: FakeVCell, api_client: ApiClient, status: int, slug: str
) -> None:
    fake.info_status_override = (status, {"type": f"/api/problems/{slug}", "status": status, "detail": "d"})
    with pytest.raises(VCellProblemError) as caught:
        remote.get_dataset_info(SPATIAL_SIM, api_client=api_client)
    assert caught.value.problem.slug == slug
    assert caught.value.problem.status == status


def test_negative_job_index_is_refused_before_asking(fake: FakeVCell, api_client: ApiClient) -> None:
    with pytest.raises(ValueError, match="job_index"):
        remote.get_dataset_info(SPATIAL_SIM, job_index=-1, api_client=api_client)
    assert fake.info_calls() == []


# --------------------------------------------------------------------------------------------------------------------
# get_dataset_info: capability absent
# --------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("groups", "areas"),
    [
        (None, ["core"]),  # no capabilities endpoint: an older server
        (["simulations.runs", "users.preferences"], ["core", "data"]),  # group not listed
        (["data.dataset-info"], ["core"]),  # data area not served here
    ],
)
def test_server_without_dataset_info(
    fake: FakeVCell, api_client: ApiClient, groups: list[str] | None, areas: list[str]
) -> None:
    fake.feature_groups, fake.areas = groups, areas
    with pytest.raises(DatasetInfoNotSupportedError, match=DATASET_INFO_FEATURE_GROUP):
        remote.get_dataset_info(SPATIAL_SIM, api_client=api_client)
    assert fake.info_calls() == []


# --------------------------------------------------------------------------------------------------------------------
# export_n5
# --------------------------------------------------------------------------------------------------------------------


def test_export_uses_the_saved_times_volume_variables_and_job(fake: FakeVCell, api_client: ApiClient) -> None:
    # keep_every: the old code refused this simulation, its output times not being known in advance
    sim = saved_sim(VOLUME_SIM, keep_every=10)
    result = remote.export_n5(sim, api_client=api_client, job_index=2, poll_interval=0.01, timeout=10)

    assert result == ("opened", "https://vcell.example/n5Data/jdoe/abc.n5?dataSetName=77")
    assert fake.info_calls() == [f"/api/v2/data/simulations/{VOLUME_SIM}/jobs/2/info"]
    (request,) = fake.export_requests
    info = request["standardExportInformation"]
    assert info["simulationKey"] == VOLUME_SIM
    assert info["simulationJob"] == 2
    assert info["timeSpecs"]["allTimes"] == [0.0, 0.5, 1.25, 3.0]
    assert (info["timeSpecs"]["beginTimeIndex"], info["timeSpecs"]["endTimeIndex"]) == (0, 3)
    # stored volume variables only: not the membrane one, the functions, or the unknown kind
    assert info["variableSpecs"] == {"variableNames": ["Ca_cyt", "IP3_cyt"], "mode": "VARIABLE_MULTI"}


def test_export_checks_named_variables_against_the_dataset(fake: FakeVCell, api_client: ApiClient) -> None:
    sim = saved_sim(VOLUME_SIM)
    remote.export_n5(sim, variable_names=["Ca_total"], api_client=api_client, poll_interval=0.01, timeout=10)
    assert fake.export_requests[0]["standardExportInformation"]["variableSpecs"] == {
        "variableNames": ["Ca_total"],
        "mode": "VARIABLE_ONE",
    }
    with pytest.raises(ValueError, match="no variable or function named 'Ca_cyto'"):
        remote.export_n5(sim, variable_names=["Ca_cyto"], api_client=api_client)
    assert len(fake.export_requests) == 1  # the bad name never reached the export service


def test_export_of_nonspatial_results_is_refused(fake: FakeVCell, api_client: ApiClient) -> None:
    with pytest.raises(ValueError, match="non-spatial"):
        remote.export_n5(saved_sim(ODE_SIM), api_client=api_client)
    assert fake.export_requests == []


def test_export_without_volume_variables_is_refused(fake: FakeVCell, api_client: ApiClient) -> None:
    # The recorded dataset has membrane variables only, which VCell's N5 export does not write.
    with pytest.raises(ValueError, match="no volume variables"):
        remote.export_n5(saved_sim(SPATIAL_SIM), api_client=api_client)
    assert fake.export_requests == []


def test_export_of_a_job_without_results(fake: FakeVCell, api_client: ApiClient) -> None:
    with pytest.raises(NoResultsError):
        remote.export_n5(saved_sim(NO_RESULTS_SIM), api_client=api_client)
    assert fake.export_requests == []


def test_simulation_job_export_passes_the_job_index(fake: FakeVCell, api_client: ApiClient) -> None:
    job = SimulationJob(api_client, saved_biomodel([]), saved_sim(VOLUME_SIM), poll_interval=0.01, timeout=10)
    job.export(job_index=1)
    assert fake.export_requests[0]["standardExportInformation"]["simulationJob"] == 1


def test_export_on_a_server_without_dataset_info_guesses_as_before(fake: FakeVCell, api_client: ApiClient) -> None:
    fake.feature_groups = None
    sim = saved_sim(VOLUME_SIM, output_time_step=0.25, duration=1.0)
    remote.export_n5(
        sim, biomodel=saved_biomodel(["A", "B"]), api_client=api_client, job_index=1, poll_interval=0.01, timeout=10
    )

    assert fake.info_calls() == []
    info = fake.export_requests[0]["standardExportInformation"]
    assert info["timeSpecs"]["allTimes"] == [0.0, 0.25, 0.5, 0.75, 1.0]
    assert info["timeSpecs"]["endTimeIndex"] == 4
    assert info["variableSpecs"]["variableNames"] == ["A", "B"]
    assert info["simulationJob"] == 1


def test_export_on_a_server_without_dataset_info_still_refuses_keep_every(
    fake: FakeVCell, api_client: ApiClient
) -> None:
    fake.feature_groups = ["simulations.runs"]
    with pytest.raises(ValueError, match="saves every 10 solver steps"):
        remote.export_n5(saved_sim(VOLUME_SIM), biomodel=saved_biomodel(["A"]), api_client=api_client)
    assert fake.export_requests == []
