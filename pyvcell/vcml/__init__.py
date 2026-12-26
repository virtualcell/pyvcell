"""Public API for ``pyvcell.vcml``.

The lightweight data layer is eager: the data models (``models``,
``models_geometry``, ``models_math``) and ``VcmlReader`` import with only the
core dependencies (pydantic, lxml, numpy, numexpr). Everything that needs a
heavy optional dependency — ``VcmlWriter``, ``Field``, ``SegmentedImageGeometry``,
the remote ``VCellSession`` / ``connect`` / ``simulate`` API, and the ``utils`` /
``workspace`` helpers — is imported lazily (PEP 562) on first access. If the
optional dependency is missing, the lazy import raises a clear error naming the
extra to install (e.g. ``pip install pyvcell[viz]``).
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING

# --- eager, lightweight: data models + VCML reader (core deps only) ---
from pyvcell.vcml.models import (
    Application,
    Biomodel,
    BoundaryType,
    Compartment,
    Event,
    EventAssignment,
    EventParameter,
    EventParameterRole,
    EventTriggerType,
    FluxOption,
    FrontVelocity,
    Kinetics,
    KineticsParameter,
    MathOverride,
    Model,
    ModelParameter,
    MovingBoundarySolverOptions,
    Reaction,
    Simulation,
    SmoldynSimulationOptions,
    Species,
    SpeciesMapping,
    SpeciesReference,
    SpeciesRefType,
    VCMLDocument,
    Version,
)
from pyvcell.vcml.models_geometry import (
    Geometry,
    Image,
    PixelClass,
    SubVolume,
    SubVolumeType,
    SurfaceClass,
)
from pyvcell.vcml.models_math import (
    Boundaries,
    CompartmentSubDomain,
    Constant,
    Effect,
    JumpCondition,
    JumpProcess,
    MathBoundaryType,
    MathDescription,
    MathFunction,
    MathVariable,
    MathVariableType,
    MembraneRegionEquation,
    MembraneSubDomain,
    OdeEquation,
    ParticleInitialCount,
    ParticleJumpProcess,
    ParticleProperties,
    PdeEquation,
    VariableInitialCount,
    Velocity,
    VolumeRegionEquation,
)
from pyvcell.vcml.vcml_reader import VcmlReader

if TYPE_CHECKING:
    # Heavy names — eager only for type checkers / IDE autocomplete.
    from pyvcell._internal.geometry import SegmentedImageGeometry
    from pyvcell.sim_results.moving_boundary_result import MovingBoundaryResult
    from pyvcell.sim_results.ode_result import OdeResult
    from pyvcell.vcml.dataset_info import (
        DatasetInfo,
        DatasetInfoNotSupportedError,
        DatasetOutputs,
        DatasetVariable,
        MeshSummary,
        NoResultsError,
    )
    from pyvcell.vcml.field import Field
    from pyvcell.vcml.run_control import RunCancelledError, RunRejectedError, SimulationRunningError, VCellProblemError
    from pyvcell.vcml.session import SimulationJob, VCellSession
    from pyvcell.vcml.utils import (
        field_data_refs,
        load_antimony_file,
        load_antimony_str,
        load_sbml_file,
        load_sbml_str,
        load_sbml_url,
        load_vcml_file,
        load_vcml_str,
        load_vcml_url,
        restore_stdout,
        suppress_stdout,
        to_antimony_str,
        to_sbml_str,
        to_vcml_str,
        update_biomodel,
        write_antimony_file,
        write_sbml_file,
        write_vcml_file,
    )
    from pyvcell.vcml.vcml_mb_simulation import simulate_moving_boundary
    from pyvcell.vcml.vcml_ode_simulation import simulate_ode, simulate_ode_vcml
    from pyvcell.vcml.vcml_remote import connect, get_dataset_info, logout
    from pyvcell.vcml.vcml_simulation import cartesian_mesh_from_geometry, simulate
    from pyvcell.vcml.vcml_writer import VcmlWriter
    from pyvcell.vcml.workspace import get_workspace_dir, set_workspace_dir


# Heavy public name -> the submodule that defines it (imported on first access).
_LAZY_IMPORTS: dict[str, str] = {
    "SegmentedImageGeometry": "pyvcell._internal.geometry",
    "Field": "pyvcell.vcml.field",
    "VcmlWriter": "pyvcell.vcml.vcml_writer",
    **dict.fromkeys(["SimulationJob", "VCellSession"], "pyvcell.vcml.session"),
    **dict.fromkeys(
        ["RunCancelledError", "RunRejectedError", "SimulationRunningError", "VCellProblemError"],
        "pyvcell.vcml.run_control",
    ),
    **dict.fromkeys(
        [
            "DatasetInfo",
            "DatasetInfoNotSupportedError",
            "DatasetOutputs",
            "DatasetVariable",
            "MeshSummary",
            "NoResultsError",
        ],
        "pyvcell.vcml.dataset_info",
    ),
    **dict.fromkeys(["connect", "get_dataset_info", "logout"], "pyvcell.vcml.vcml_remote"),
    **dict.fromkeys(["simulate", "cartesian_mesh_from_geometry"], "pyvcell.vcml.vcml_simulation"),
    "simulate_moving_boundary": "pyvcell.vcml.vcml_mb_simulation",
    "MovingBoundaryResult": "pyvcell.sim_results.moving_boundary_result",
    **dict.fromkeys(["simulate_ode", "simulate_ode_vcml"], "pyvcell.vcml.vcml_ode_simulation"),
    "OdeResult": "pyvcell.sim_results.ode_result",
    **dict.fromkeys(["get_workspace_dir", "set_workspace_dir"], "pyvcell.vcml.workspace"),
    **dict.fromkeys(
        [
            "convert_vcml_units",
            "field_data_refs",
            "load_antimony_file",
            "load_antimony_str",
            "load_sbml_file",
            "load_sbml_str",
            "load_sbml_url",
            "load_vcml_file",
            "load_vcml_str",
            "load_vcml_url",
            "restore_stdout",
            "suppress_stdout",
            "to_antimony_str",
            "to_sbml_str",
            "to_vcml_str",
            "update_biomodel",
            "write_antimony_file",
            "write_sbml_file",
            "write_vcml_file",
        ],
        "pyvcell.vcml.utils",
    ),
}

# Missing optional top-level module -> the extra that provides it, for a clear hint.
_EXTRA_FOR_MODULE: dict[str, str] = {
    "libvcell": "native",
    "pyvcell_fvsolver": "solver",
    "fvsolver": "solver",
    "pyvcell_mbsolver": "mb",
    "vtk": "viz",
    "pyvista": "viz",
    "matplotlib": "viz",
    "imageio": "viz",
    "trame": "viz",
    "trame_server": "viz",
    "trame_vtk": "viz",
    "trame_vuetify": "viz",
    "requests": "remote",
    "requests_oauth2client": "remote",
    "urllib3": "remote",
    "dateutil": "remote",
    "overrides": "remote",
    "tensorstore": "io",
    "zarr": "io",
    "h5py": "io",
    "orjson": "io",
    "typer": "io",
    "antimony": "convert",
    "libsbml": "convert",
    "sympy": "convert",
}


def __getattr__(name: str) -> object:
    module_path = _LAZY_IMPORTS.get(name)
    if module_path is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    try:
        module = importlib.import_module(module_path)
    except ModuleNotFoundError as exc:
        missing = (exc.name or "").split(".")[0]
        extra = _EXTRA_FOR_MODULE.get(missing)
        hint = f"pip install pyvcell[{extra}]" if extra else "pip install pyvcell[all]"
        raise ModuleNotFoundError(
            f"pyvcell.vcml.{name} requires the optional dependency '{missing}', which is not installed. "
            f"Install it with `{hint}`."
        ) from exc
    value = getattr(module, name)
    globals()[name] = value  # cache so __getattr__ is not consulted again for this name
    return value


def __dir__() -> list[str]:
    return sorted(__all__)


__all__ = [
    "Application",
    "Biomodel",
    "Boundaries",
    "BoundaryType",
    "Compartment",
    "CompartmentSubDomain",
    "Constant",
    "DatasetInfo",
    "DatasetInfoNotSupportedError",
    "DatasetOutputs",
    "DatasetVariable",
    "Effect",
    "Event",
    "EventAssignment",
    "EventParameter",
    "EventParameterRole",
    "EventTriggerType",
    "Field",
    "FluxOption",
    "FrontVelocity",
    "Geometry",
    "Image",
    "JumpCondition",
    "JumpProcess",
    "Kinetics",
    "KineticsParameter",
    "MathBoundaryType",
    "MathDescription",
    "MathFunction",
    "MathOverride",
    "MathVariable",
    "MathVariableType",
    "MembraneRegionEquation",
    "MembraneSubDomain",
    "MeshSummary",
    "Model",
    "ModelParameter",
    "MovingBoundaryResult",
    "MovingBoundarySolverOptions",
    "NoResultsError",
    "OdeEquation",
    "OdeResult",
    "ParticleInitialCount",
    "ParticleJumpProcess",
    "ParticleProperties",
    "PdeEquation",
    "PixelClass",
    "Reaction",
    "RunCancelledError",
    "RunRejectedError",
    "SegmentedImageGeometry",
    "Simulation",
    "SimulationJob",
    "SimulationRunningError",
    "SmoldynSimulationOptions",
    "Species",
    "SpeciesMapping",
    "SpeciesRefType",
    "SpeciesReference",
    "SubVolume",
    "SubVolumeType",
    "SurfaceClass",
    "VCMLDocument",
    "VCellProblemError",
    "VCellSession",
    "VariableInitialCount",
    "VcmlReader",
    "VcmlWriter",
    "Velocity",
    "Version",
    "VolumeRegionEquation",
    "cartesian_mesh_from_geometry",
    "connect",
    "convert_vcml_units",
    "field_data_refs",
    "get_dataset_info",
    "get_workspace_dir",
    "load_antimony_file",
    "load_antimony_str",
    "load_sbml_file",
    "load_sbml_str",
    "load_sbml_url",
    "load_vcml_file",
    "load_vcml_str",
    "load_vcml_url",
    "logout",
    "restore_stdout",
    "set_workspace_dir",
    "simulate",
    "simulate_moving_boundary",
    "simulate_ode",
    "simulate_ode_vcml",
    "suppress_stdout",
    "to_antimony_str",
    "to_sbml_str",
    "to_vcml_str",
    "update_biomodel",
    "write_antimony_file",
    "write_sbml_file",
    "write_vcml_file",
]
