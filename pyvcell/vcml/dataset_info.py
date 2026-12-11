"""A remote dataset's metadata, from VCell's ``GET /api/v2/data/simulations/{id}/jobs/{jobIndex}/info``.

A *dataset* is the results of one job of a simulation: one point of its parameter scan (job index ``0`` for a
simulation without a scan). Its metadata lists the saved times, the variables and the functions stored with the
results, and, for spatial results, the domain and the meshes (vcell ``docs/api-v2-dataset-metadata-design.md``).

The endpoint is used only when the server advertises it: ``GET /api/v2/capabilities`` must list the feature group
:data:`DATASET_INFO_FEATURE_GROUP` in the ``data`` area (:data:`DATA_AREA`). Callers that have an older way to do
their work (:func:`~pyvcell.vcml.vcml_remote.export_n5`) use it on a server that does not.

Records are read leniently: the server's enums may gain values (vcell ``docs/api-style-guide.md`` §2.2 rule 1), so
kinds and formats are kept as strings, and fields this version does not know are ignored.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pyvcell._internal.api.vcell_client.api.simulation_data_api import SimulationDataApi
from pyvcell.vcml.run_control import Problem, VCellProblemError, problem_error, server_offers

if TYPE_CHECKING:
    from pyvcell._internal.api.vcell_client.api_client import ApiClient

#: The ``/api/v2/capabilities`` feature group of the dataset-info endpoint.
DATASET_INFO_FEATURE_GROUP = "data.dataset-info"

#: The API area that serves the dataset-info endpoint (``/api/v2/data/...``).
DATA_AREA = "data"

#: The variable kind of values on volume elements, the only kind VCell's N5 export writes.
VOLUME = "volume"

#: The results format of non-spatial results (ODE, stochastic, rule-based, Langevin batch).
NONSPATIAL = "nonspatial"


class NoResultsError(VCellProblemError):
    """The simulation and job exist and are readable, but have no results: not run yet, or nothing saved yet."""


class DatasetInfoNotSupportedError(RuntimeError):
    """The server does not offer the dataset-info endpoint (it does not advertise ``data.dataset-info``)."""


@dataclass(frozen=True)
class DatasetVariable:
    """One variable, or one function stored with the results (``DatasetVariable``)."""

    name: str
    display_name: str
    #: Where its values live: ``volume``, ``membrane``, ``contour``, ``volume-region``, ``membrane-region``,
    #: ``contour-region``, ``nonspatial``, ``point``, ``post-processing``, ``undetermined``, or a newer kind.
    kind: str
    #: The subdomain or membrane it is defined on; ``None`` when defined everywhere or not spatial.
    domain: str | None = None
    #: ``True`` for a function of the stored variables.
    is_function: bool = False
    #: ``True`` for an internal name viewers do not show (``zzz_IF_...``).
    hidden: bool = False
    #: Functions only: the expression, in VCell's infix syntax.
    expression: str | None = None
    #: Functions only: ``predefined``, ``legacy-user-defined``, ``output-function``, ``post-processing``, or newer.
    function_origin: str | None = None
    #: Functions only: the error stored with the function, if it could not be evaluated.
    error: str | None = None

    @staticmethod
    def from_dict(d: dict[str, Any]) -> DatasetVariable:
        name = str(d["name"])
        return DatasetVariable(
            name=name,
            display_name=str(d.get("displayName") or name),
            kind=str(d.get("kind") or "unknown"),
            domain=_optional_str(d.get("domain")),
            is_function=bool(d.get("function", False)),
            hidden=bool(d.get("hidden", False)),
            expression=_optional_str(d.get("expression")),
            function_origin=_optional_str(d.get("functionOrigin")),
            error=_optional_str(d.get("error")) or None,  # servers send "" for "no error"
        )


@dataclass(frozen=True)
class DatasetOutputs:
    """Which outputs exist besides the variables (``DatasetOutputs``); their content is read elsewhere."""

    particles: bool = False
    nfsim_molecular_configurations: bool = False

    @staticmethod
    def from_dict(d: dict[str, Any]) -> DatasetOutputs:
        return DatasetOutputs(
            particles=bool(d.get("particles", False)),
            nfsim_molecular_configurations=bool(d.get("nfsimMolecularConfigurations", False)),
        )


@dataclass(frozen=True)
class MeshSummary:
    """One mesh of a spatial dataset and the saved times it indexes (``MeshSummary``)."""

    mesh_id: str
    #: ``cartesian``, ``moving-boundary``, ``chombo``, or a newer kind.
    kind: str
    #: The first saved time it covers, an index into :attr:`DatasetInfo.times`.
    from_time_index: int
    #: The last saved time it covers (inclusive), an index into :attr:`DatasetInfo.times`.
    to_time_index: int

    @staticmethod
    def from_dict(d: dict[str, Any]) -> MeshSummary:
        return MeshSummary(
            mesh_id=str(d["meshId"]),
            kind=str(d.get("kind") or "unknown"),
            from_time_index=int(d["fromTimeIndex"]),
            to_time_index=int(d["toTimeIndex"]),
        )


@dataclass(frozen=True)
class DatasetInfo:
    """The metadata of one dataset: the results of one job of a simulation (``DatasetInfo``)."""

    #: The simulation as the request named it.
    simulation_id: str
    #: The job's index, from 0: its parameter scan point.
    job_index: int
    #: The simulation whose stored results answer: the named one, or, while it has never been started, the
    #: same-owner parent it was saved as equivalent to.
    data_simulation_id: str
    #: Opaque version of these results; changes whenever they do (the response's ETag).
    results_version: str
    #: ``True`` once the job has ended: the results change only if the simulation is run again.
    results_final: bool
    #: How the results are stored: ``finite-volume``, ``chombo``, ``moving-boundary``, ``comsol``, ``nonspatial``,
    #: or a newer format.
    format: str
    #: The saved times, ascending.
    times: tuple[float, ...]
    #: The variables and the functions stored with the results, in the server's order.
    variables: tuple[DatasetVariable, ...]
    outputs: DatasetOutputs
    #: Spatial results only: the spatial dimension (1, 2 or 3).
    dimension: int | None = None
    #: Spatial results only: the origin of the domain, ``(x, y, z)``, in :attr:`length_unit`.
    origin: tuple[float, ...] | None = None
    #: Spatial results only: the extent of the domain, ``(x, y, z)``, in :attr:`length_unit`.
    extent: tuple[float, ...] | None = None
    #: Spatial results only: the unit of lengths (``um``).
    length_unit: str | None = None
    #: Spatial results only: the meshes the results are indexed by.
    meshes: tuple[MeshSummary, ...] = ()

    @property
    def is_spatial(self) -> bool:
        """Whether the results are spatial (any format but ``nonspatial``)."""
        return self.format != NONSPATIAL

    @property
    def variable_names(self) -> list[str]:
        """The names of the stored variables (not functions), in the server's order."""
        return [v.name for v in self.variables if not v.is_function]

    @property
    def function_names(self) -> list[str]:
        """The names of the functions stored with the results, in the server's order."""
        return [v.name for v in self.variables if v.is_function]

    def variable(self, name: str) -> DatasetVariable:
        """The variable or function called ``name``; ``KeyError`` if the dataset has none."""
        for v in self.variables:
            if v.name == name:
                return v
        raise KeyError(f"dataset of simulation {self.simulation_id} job {self.job_index} has no variable {name!r}")

    @staticmethod
    def from_dict(d: dict[str, Any]) -> DatasetInfo:
        simulation_id = str(d["simulationId"])
        origin, extent = d.get("origin"), d.get("extent")
        return DatasetInfo(
            simulation_id=simulation_id,
            job_index=int(d.get("jobIndex", 0)),
            data_simulation_id=str(d.get("dataSimulationId") or simulation_id),
            results_version=str(d.get("resultsVersion") or ""),
            results_final=bool(d.get("resultsFinal", False)),
            format=str(d.get("format") or "unknown"),
            times=tuple(float(t) for t in d.get("times") or []),
            variables=tuple(DatasetVariable.from_dict(v) for v in d.get("variables") or [] if isinstance(v, dict)),
            outputs=DatasetOutputs.from_dict(d.get("outputs") or {}),
            dimension=int(d["dimension"]) if isinstance(d.get("dimension"), int) else None,
            origin=tuple(float(x) for x in origin) if isinstance(origin, list) else None,
            extent=tuple(float(x) for x in extent) if isinstance(extent, list) else None,
            length_unit=_optional_str(d.get("lengthUnit")),
            meshes=tuple(MeshSummary.from_dict(m) for m in d.get("meshes") or [] if isinstance(m, dict)),
        )


def _optional_str(value: Any) -> str | None:
    return None if value is None else str(value)


def server_offers_dataset_info(api_client: ApiClient) -> bool:
    """Whether the server advertises :data:`DATASET_INFO_FEATURE_GROUP` in the :data:`DATA_AREA` area.

    Read once per API client (``GET /api/v2/capabilities``); a server without the endpoint offers nothing.
    """
    return server_offers(api_client, DATASET_INFO_FEATURE_GROUP, DATA_AREA)


def read_dataset_info(api_client: ApiClient, simulation_id: str, job_index: int = 0) -> DatasetInfo:
    """Read one dataset's metadata, without checking the server's capabilities first.

    Raises:
        ValueError: ``job_index`` is negative.
        NoResultsError: the job has no results (``404 no-results``).
        VCellProblemError: any other refusal or failure, with the server's problem (``404 not-found`` for a
            simulation that does not exist or that the caller cannot read, ``401``, ``503`` and so on).
    """
    if job_index < 0:
        raise ValueError(f"job_index must be 0 or more, not {job_index}")
    action = f"read the results metadata of simulation {simulation_id} job {job_index}"
    response = SimulationDataApi(api_client).get_dataset_info_without_preload_content(
        simulation_id=str(simulation_id), job_index=str(job_index)
    )
    status, raw = response.status, response.data
    text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw or "")
    try:
        body = json.loads(text) if text else None
    except ValueError:
        body = None
    if status == 200 and isinstance(body, dict):
        return DatasetInfo.from_dict(body)
    if isinstance(body, dict) and "type" in body:
        problem = Problem.from_dict(body)
    else:
        problem = Problem(type="about:blank", status=status, detail=f"HTTP {status}: {text[:200]}")
    if problem.slug == "no-results":
        raise NoResultsError(f"Could not {action}: {problem.describe()}", problem)
    raise problem_error(problem, action)
