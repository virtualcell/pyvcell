from __future__ import annotations

import logging
import os
import re
import sys
import tempfile
from collections.abc import Callable
from os import PathLike
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pyvcell._internal.api.vcell_client.api_client import ApiClient
    from pyvcell.sbml.sbml_spatial_model import SbmlSpatialModel
from pathlib import Path

from pyvcell._internal.simdata.simdata_models import VariableType
from pyvcell.vcml.models import Application, Biomodel, VCMLDocument
from pyvcell.vcml.vcml_reader import VcmlReader
from pyvcell.vcml.vcml_writer import VcmlWriter


def update_biomodel(bio_model: Biomodel) -> Biomodel:
    """
    Update the BioModel object with the latest changes.

    Args:
        bio_model (Biomdel): The Biomodel object to parse and update (e.g. regenerating math and geometry).

    Returns:
        BioModel: The updated BioModel object.
    """
    return load_vcml_str(to_vcml_str(bio_model=bio_model))


def _from_sbml_object(sbml_spatial_model: SbmlSpatialModel) -> Biomodel:
    """
    Import an SBML Spatial model and return a VCell Biomodel.

    Args:
        sbml_spatial_model (SbmlSpatialModel): The SBML model object to import

    Returns:
        BioModel: The imported model as a BioModel object.
    """
    from libvcell import sbml_to_vcml

    with tempfile.TemporaryDirectory() as tmp_dir_name:
        tmp_dir_path = Path(tmp_dir_name)
        tmp_dir_path.mkdir(parents=True, exist_ok=True)

        sbml_file_path = tmp_dir_path / "model.sbml"
        sbml_spatial_model.export(sbml_file_path)
        with open(sbml_file_path, encoding="utf-8") as f:
            sbml_content = f.read()

        vcml_file_path = tmp_dir_path / "model.vcml"
        success, error_message = sbml_to_vcml(sbml_content=sbml_content, vcml_file_path=vcml_file_path)

        if not success:
            raise ValueError(f"Failed to import SBML: {error_message}")
        new_bio_model = VcmlReader.biomodel_from_file(vcml_file_path)
        return new_bio_model


def _to_sbml_object(bio_model: Biomodel, application_name: str, round_trip_validation: bool) -> SbmlSpatialModel:
    """
    Export an SBML Spatial model from an application within a VCell Biomodel.

    Args:
        sbml_spatial_model (SbmlSpatialModel): The SBML model object to import

    Returns:
        SbmlSpatialModel: The VCell Biomodel as a SBML Spatial Model.
    """
    from libvcell import vcml_to_sbml

    from pyvcell.sbml.sbml_spatial_model import SbmlSpatialModel

    if application_name not in [app.name for app in bio_model.applications]:
        raise ValueError(f"Application name '{application_name}' not found in the Biomodel.")

    vcml_writer = VcmlWriter()
    vcml_content: str = vcml_writer.write_vcml(document=VCMLDocument(biomodel=bio_model))
    with tempfile.TemporaryDirectory() as tmp_dir_name:
        tmp_dir_path = Path(tmp_dir_name)
        tmp_dir_path.mkdir(parents=True, exist_ok=True)
        sbml_file_path = tmp_dir_path / "model.sbml"

        success, error_message = vcml_to_sbml(
            vcml_content=vcml_content,
            application_name=application_name,
            sbml_file_path=sbml_file_path,
            round_trip_validation=round_trip_validation,
        )

        if not success:
            raise ValueError(f"Failed to import SBML: {error_message}")
        sbml_spatial_model = SbmlSpatialModel(filepath=sbml_file_path)
        return sbml_spatial_model


_FIELD_CALL = re.compile(r"(?<![\w.])vcField\s*\(")
#: A dataset, variable or type name, with or without quotes. Dataset and variable names become part of a file name,
#: so they cannot contain path separators.
_FIELD_NAME = r"""\s*(?:'([^'"/\\]+)'|"([^'"/\\]+)"|([A-Za-z_][\w.]*))\s*"""
_FIELD_TIME = r"\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*"
_FIELD_ARGS = re.compile(rf"{_FIELD_NAME},{_FIELD_NAME},{_FIELD_TIME},{_FIELD_NAME}\)")


def _parse_field_data_refs(expression: str) -> set[tuple[str, str, VariableType, float]]:
    """The ``vcField(...)`` references in a VCell expression. The expression comes from the model file, so it is only
    matched as text: it must never be evaluated, which includes sympy's ``parse_expr`` and ``sympify``."""
    refs: set[tuple[str, str, VariableType, float]] = set()
    for call in _FIELD_CALL.finditer(expression):
        args = _FIELD_ARGS.match(expression, call.end())
        if args is None:
            raise ValueError(
                f"Invalid field data reference in '{expression}', expected vcField('dataset', 'variable', time, 'Volume')"
            )
        groups = args.groups()
        data_name = groups[0] or groups[1] or groups[2]
        varname = groups[3] or groups[4] or groups[5]
        data_type = groups[7] or groups[8] or groups[9]
        if data_type.upper() != VariableType.VOLUME.name:
            raise ValueError(f"Invalid field data type: {data_type}, expected 'Volume'")
        refs.add((data_name, varname, VariableType.VOLUME, float(groups[6])))
    return refs


def field_data_refs(bio_model: Biomodel, simulation_name: str) -> set[tuple[str, str, VariableType, float]]:
    """
    Extract field data references from the VCML model and return them as a list of tuples.
    Each tuple contains the following elements:
    - field_data_name: str
    - field_data_varname: str
    - field_data_type: VariableType
    - field_data_time: float
    """
    application: Application | None = None
    for app in bio_model.applications:
        for sim in app.simulations:
            if sim.name == simulation_name:
                application = app
                break

    if application is None:
        raise ValueError(f"Simulation name '{simulation_name}' not found in VCML model")

    # Extract field data references from the application (look in species mapping only for now)
    field_data_refs: set[tuple[str, str, VariableType, float]] = set()
    for species_mapping in application.species_mappings:
        for exp_str in species_mapping.expressions:
            field_data_refs.update(_parse_field_data_refs(exp_str))

    return field_data_refs


#: What ``assume_units`` may name: how to read a model whose SBML leaves its units undefined.
ASSUME_UNITS = ("vcell", "sbml_l2")
_SBML_MODEL_UNITS = ("Substance", "Extent", "Volume", "Area", "Length", "Time")
#: VCell's default unit system, as VCML writes it (concentrations in µM, membrane densities in molecules/µm²).
_VCELL_UNIT_SYSTEM = {
    "VolumeSubstanceUnit": "uM.um3",
    "MembraneSubstanceUnit": "molecules",
    "LumpedReactionSubstanceUnit": "molecules",
    "VolumeUnit": "um3",
    "AreaUnit": "um2",
    "LengthUnit": "um",
    "TimeUnit": "s",
}


def _undefined_sbml_units(sbml_str: str) -> list[str]:
    """The model-level units an SBML document leaves undefined. Levels 1 and 2 have built-in defaults, so only a
    Level 3 model (what Antimony writes) can leave them undefined, which VCell imports as dimensionless."""
    import libsbml  # type: ignore[import-untyped]

    document = libsbml.readSBMLFromString(sbml_str)
    model = document.getModel()
    if model is None or document.getLevel() < 3:
        return []
    return [unit.lower() for unit in _SBML_MODEL_UNITS if not getattr(model, f"isSet{unit}Units")()]


def _with_sbml_l2_default_units(sbml_str: str) -> str:
    """The SBML with each undefined model-level unit set to SBML Level 2's default (substance and extent: mole,
    volume: litre, area: square metre, length: metre, time: second); declared units are left as they are."""
    import libsbml

    document = libsbml.readSBMLFromString(sbml_str)
    model = document.getModel()
    for attribute, unit in {
        "SubstanceUnits": "mole", "ExtentUnits": "mole", "VolumeUnits": "litre", "LengthUnits": "metre",
        "TimeUnits": "second",
    }.items():  # fmt: skip
        if not getattr(model, f"isSet{attribute}")():
            getattr(model, f"set{attribute}")(unit)
    if not model.isSetAreaUnits():
        if model.getUnitDefinition("square_metre") is None:
            area = model.createUnitDefinition()
            area.setId("square_metre")
            metre = area.createUnit()
            metre.setKind(libsbml.UNIT_KIND_METRE)
            metre.setExponent(2)
            metre.setScale(0)
            metre.setMultiplier(1.0)
        model.setAreaUnits("square_metre")
    return str(libsbml.writeSBMLToString(document))


def _with_vcell_unit_system(vcml_str: str) -> str:
    """The VCML with its (dimensionless) ``<ModelUnitSystem>`` relabelled as VCell's defaults: the numbers are kept
    and read as µM, µm, s and molecules/µm²."""
    from lxml import etree

    root = etree.fromstring(vcml_str.encode())
    for element in root.iter("{*}ModelUnitSystem"):
        for name, unit in _VCELL_UNIT_SYSTEM.items():
            element.set(name, unit)
    return str(etree.tostring(root, encoding="unicode"))


def _resolve_undefined_units(sbml_str: str, assume_units: str | None) -> tuple[str, bool]:
    """The SBML to import, and whether to relabel the imported model as VCell's units (``assume_units="vcell"``)."""
    if assume_units is not None and assume_units not in ASSUME_UNITS:
        raise ValueError(f"assume_units must be one of {ASSUME_UNITS}, not {assume_units!r}")
    undefined = _undefined_sbml_units(sbml_str)
    if not undefined:
        return sbml_str, False
    if assume_units is None:
        raise ValueError(
            f"the model leaves its {', '.join(undefined)} units undefined, so its numbers have no units: say which "
            'they are with assume_units="vcell" (µM, µm, s; molecules/µm² on membranes) or assume_units="sbml_l2" '
            "(SBML Level 2's defaults: mol, litre, m², m, s), or declare them in the model"
        )
    if assume_units == "sbml_l2":
        return _with_sbml_l2_default_units(sbml_str), False
    if len(undefined) < len(_SBML_MODEL_UNITS):
        raise ValueError(
            f"the model declares some units but leaves its {', '.join(undefined)} units undefined; "
            'assume_units="vcell" relabels a model with no units at all. Use assume_units="sbml_l2" to fill in the '
            "undefined ones, or declare them"
        )
    return sbml_str, True


def load_antimony_str(antimony_str: str, unit_system: str | None = None, assume_units: str | None = None) -> Biomodel:
    """Load an Antimony model (converted to SBML, then imported by VCell; see :func:`load_sbml_str`).

    Antimony writes SBML Level 3, which has no default units: an Antimony model that declares none fails to load
    unless ``assume_units`` says what its numbers are (``"vcell"``: µM, µm, s; ``"sbml_l2"``: mol, litre, m², m, s).
    ``unit_system="vcell"`` then converts the model to VCell's units explicitly.
    """
    import antimony  # type: ignore[import-untyped]

    antimony_success = antimony.loadAntimonyString(antimony_str)
    if antimony_success != -1:
        sbml_str = antimony.getSBMLString()
        sbml_str = sbml_str.replace("sboTerm", "metaid")
        logging.info(f"Hack - introduced a metaid in place of sboTerm to SBML string:\n{sbml_str}")
        return load_sbml_str(sbml_str, unit_system=unit_system, assume_units=assume_units)
    else:
        raise ValueError("Error loading model:", antimony.getLastError())


def load_antimony_file(
    antimony_file: PathLike[str] | str, unit_system: str | None = None, assume_units: str | None = None
) -> Biomodel:
    """Load an Antimony file; see :func:`load_antimony_str`."""
    import antimony  # ignore

    antimony_success = antimony.loadAntimonyFile(antimony_file)
    if antimony_success != -1:
        sbml_str = antimony.getSBMLString()
        return load_sbml_str(sbml_str, unit_system=unit_system, assume_units=assume_units)
    else:
        raise ValueError("Error loading model:", antimony.getLastError())


def to_antimony_str(
    bio_model: Biomodel, application_name: str | None = None, round_trip_validation: bool = True
) -> str:
    sbml_str = to_sbml_str(bio_model, application_name, round_trip_validation=round_trip_validation)
    import antimony

    antimony_success = antimony.loadSBMLString(sbml_str)
    if antimony_success != -1:
        antimony_str = str(antimony.getAntimonyString())
        return antimony_str
    else:
        raise ValueError("Error converting SBML to Antimony:", antimony.getLastError())


def write_antimony_file(bio_model: Biomodel, antimony_file: PathLike[str] | str) -> None:
    antimony_str = to_antimony_str(bio_model)
    with open(antimony_file, "w", encoding="utf-8") as f:
        f.write(antimony_str)


def _download_url(url: str) -> str:
    import requests

    response = requests.get(url=url, timeout=10)
    if response.status_code == 200:
        return response.text
    else:
        raise ValueError(f"Failed to download file from {url}: {response.status_code}")


def list_biomodels(api_client: ApiClient | None = None) -> list[dict[str, str | None]]:
    """Return a list of accessible BioModels from the VCell server.

    Each entry is a dictionary with ``"id"``, ``"name"``, and ``"owner"`` keys.
    Requires an authenticated *api_client*.

    Args:
        api_client: A pre-configured, authenticated :class:`ApiClient`.

    Returns:
        A list of dictionaries, e.g.
        ``[{"id": "279851639", "name": "My Model", "owner": "jsmith"}, ...]``
    """
    from pyvcell._internal.api.vcell_client.api_client import ApiClient
    from pyvcell._internal.api.vcell_client.configuration import Configuration

    if api_client is None:
        from pyvcell._internal.client_identification import identify
        from pyvcell.vcml.vcml_remote import _cached_api_client

        api_client = (
            _cached_api_client if _cached_api_client is not None else identify(ApiClient(configuration=Configuration()))
        )

    host = api_client.configuration.host
    from pyvcell._internal.client_identification import identification_headers

    headers: dict[str, str] = {"Accept": "application/json", **identification_headers()}
    token = api_client.configuration.access_token
    if token:
        headers["Authorization"] = f"Bearer {token}"

    import requests as _requests

    resp = _requests.get(f"{host}/api/v1/bioModel/summaries", headers=headers, timeout=30)
    if resp.status_code != 200:
        raise ValueError(f"Failed to list BioModels: {resp.status_code} {resp.text[:200]}")

    results: list[dict[str, str | None]] = []
    for item in resp.json():
        v = item.get("version")
        if v is None:
            continue
        owner_info = v.get("owner")
        results.append({
            "id": v.get("versionKey"),
            "name": v.get("name"),
            "owner": owner_info.get("userName") if owner_info else None,
        })
    return results


def load_biomodel(
    biomodel_id: str | None = None,
    *,
    name: str | None = None,
    owner: str | None = None,
    api_client: ApiClient | None = None,
) -> Biomodel:
    """Load a VCell BioModel by database key or by name/owner lookup.

    Provide either *biomodel_id* **or** *name* (optionally with *owner*)
    to identify the model.  When searching by name, the VCell server is
    queried for all accessible BioModel summaries and filtered
    client-side.

    For public models loaded by *biomodel_id*, no *api_client* is needed —
    an anonymous client is created automatically.  Searching by *name*
    requires an authenticated :class:`ApiClient`.

    Args:
        biomodel_id: The BioModel database key (e.g. ``"279851639"``).
        name: BioModel name to search for (case-insensitive substring match).
            Requires an authenticated *api_client*.
        owner: Owner username to narrow the search (exact, case-insensitive).
        api_client: Optional pre-configured :class:`ApiClient` for
            accessing private models or searching by name.

    Returns:
        A parsed :class:`Biomodel` instance.

    Raises:
        ValueError: If no matching model is found or if the arguments are
            ambiguous.
    """
    from pyvcell._internal.api.vcell_client.api.bio_model_resource_api import BioModelResourceApi
    from pyvcell._internal.api.vcell_client.api_client import ApiClient
    from pyvcell._internal.api.vcell_client.configuration import Configuration

    if biomodel_id is None and name is None:
        raise ValueError("Provide either biomodel_id or name to identify the model")
    if biomodel_id is not None and name is not None:
        raise ValueError("Provide either biomodel_id or name, not both")

    if api_client is None:
        from pyvcell._internal.client_identification import identify
        from pyvcell.vcml.vcml_remote import _cached_api_client

        api_client = (
            _cached_api_client if _cached_api_client is not None else identify(ApiClient(configuration=Configuration()))
        )

    bm_api = BioModelResourceApi(api_client)

    if biomodel_id is not None:
        vcml_str: str = bm_api.get_bio_model_vcml(biomodel_id, _headers={"Accept": "text/xml"})
        return load_vcml_str(vcml_str)

    # Search by name (and optionally owner) — name is guaranteed non-None here
    # because we checked (biomodel_id is None and name is None) above.
    name_lower = name.lower()  # type: ignore[union-attr]
    owner_lower = owner.lower() if owner else None

    all_models = list_biomodels(api_client=api_client)
    matches = []
    for m in all_models:
        m_name = m.get("name")
        if m_name is None:
            continue
        if name_lower not in m_name.lower():
            continue
        if owner_lower is not None:
            m_owner = m.get("owner")
            if m_owner is None or m_owner.lower() != owner_lower:
                continue
        matches.append(m)

    if len(matches) == 0:
        msg = f"No BioModel found with name containing '{name}'"
        if owner:
            msg += f" owned by '{owner}'"
        raise ValueError(msg)
    if len(matches) > 1:
        match_desc = ", ".join(f"'{m['name']}' (id={m['id']}, owner={m['owner']})" for m in matches)
        raise ValueError(f"Multiple BioModels match name '{name}': {match_desc}. Use biomodel_id or owner to narrow.")

    found_id = matches[0]["id"]
    if found_id is None:
        raise ValueError("Matched BioModel has no version key")
    vcml_str = bm_api.get_bio_model_vcml(found_id, _headers={"Accept": "text/xml"})
    return load_vcml_str(vcml_str)


def load_vcml_url(vcml_url: str) -> Biomodel:
    """
    Load a VCML model from a URL.
    """
    vcml_str = _download_url(vcml_url)
    return load_vcml_str(vcml_str)


def load_vcml_str(vcml_str: str) -> Biomodel:
    return VcmlReader.biomodel_from_str(vcml_str)


def load_vcml_file(vcml_file: PathLike[str] | str) -> Biomodel:
    return VcmlReader.biomodel_from_file(vcml_file)


def to_vcml_str(bio_model: Biomodel, regenerate: bool = True) -> str:
    """
    Convert a Biomodel object to a VCML string, after refreshing its content with a round trip to libvcell
    """
    vcml_document = VCMLDocument(biomodel=bio_model)
    vcml_str: str = VcmlWriter().write_vcml(document=vcml_document)
    if not regenerate:
        return vcml_str

    import libvcell

    with tempfile.TemporaryDirectory() as tempdir:
        vcml_path = Path(tempdir) / "model.vcml"
        vc_success, vc_errmsg = libvcell.vcml_to_vcml(vcml_content=vcml_str, vcml_file_path=vcml_path)
        if not vc_success:
            raise ValueError("Error converting VCML to VCML:", vc_errmsg)
        with open(vcml_path, encoding="utf-8") as f:
            vcml_str = f.read()
    return vcml_str


def convert_vcml_units(vcml_str: str, unit_system: str = "vcell") -> str:
    """
    VCML text rewritten in another model unit system, with every quantity (geometry included) converted by VCell.

    ``unit_system`` is ``"vcell"`` (µm, µM, s: VCell's default units, which its spatial and stochastic math assumes)
    or ``"sbml"`` (the units VCell writes SBML in: dm, µmol, l, s). This works on the VCML text, whose ``<ModelUnitSystem>``
    a pyvcell ``Biomodel`` keeps as ``Model.unit_system`` (and writes back unchanged). To load SBML in VCell's units, use
    ``load_sbml_str(sbml_str, unit_system="vcell")``.
    """
    import libvcell

    # in libvcell since virtualcell/libvcell#26; looked up so older libvcell releases still type-check
    vcml_convert_units: Callable[..., tuple[bool, str]] | None = getattr(libvcell, "vcml_convert_units", None)
    if vcml_convert_units is None:
        raise NotImplementedError("unit conversion needs a libvcell with vcml_convert_units")
    with tempfile.TemporaryDirectory() as tempdir:
        vcml_path = Path(tempdir) / "model.vcml"
        success, msg = vcml_convert_units(vcml_content=vcml_str, unit_system=unit_system, vcml_file_path=vcml_path)
        if not success:
            raise ValueError(f"Error converting units to '{unit_system}': {msg}")
        return vcml_path.read_text(encoding="utf-8")


def write_vcml_file(bio_model: Biomodel, vcml_file: PathLike[str] | str, regenerate: bool = True) -> None:
    with open(vcml_file, "w", encoding="utf-8") as f:
        f.write(to_vcml_str(bio_model=bio_model, regenerate=regenerate))


def load_sbml_url(sbml_url: str, unit_system: str | None = None, assume_units: str | None = None) -> Biomodel:
    """Load an SBML model from a URL; see :func:`load_sbml_str`."""
    sbml_str = _download_url(sbml_url)
    return load_sbml_str(sbml_str, unit_system=unit_system, assume_units=assume_units)


def load_sbml_str(sbml_str: str, unit_system: str | None = None, assume_units: str | None = None) -> Biomodel:
    """
    Load an SBML model, imported by VCell.

    VCell imports SBML in the SBML's own units (VCell itself writes SBML in dm, µmol, l, s), and the model keeps them.
    A model that leaves its units undefined (SBML Level 3 has no defaults) fails to load unless ``assume_units``
    says what its numbers are: ``"vcell"`` (µM, µm, s; molecules/µm² on membranes) or ``"sbml_l2"`` (SBML Level 2's
    defaults: mol, litre, m², m, s). With ``unit_system="vcell"`` the model is then converted to VCell's units
    (µm, µM, s), geometry included; see :func:`convert_vcml_units`. No unit system changes unless asked.
    """
    import libvcell

    sbml_str, relabel_as_vcell = _resolve_undefined_units(sbml_str, assume_units)
    with tempfile.TemporaryDirectory() as tempdir:
        vcml_path = Path(tempdir) / "model.vcml"
        vc_success, vc_errmsg = libvcell.sbml_to_vcml(sbml_content=sbml_str, vcml_file_path=vcml_path)
        if not vc_success:
            raise ValueError("Error loading model:", vc_errmsg)
        vcml_str = vcml_path.read_text(encoding="utf-8")
        if relabel_as_vcell:
            vcml_str = _with_vcell_unit_system(vcml_str)
        if unit_system is not None:
            vcml_str = convert_vcml_units(vcml_str, unit_system)
        return VcmlReader.biomodel_from_str(vcml_str)


def load_sbml_file(
    sbml_file: PathLike[str] | str, unit_system: str | None = None, assume_units: str | None = None
) -> Biomodel:
    """Load an SBML file; see :func:`load_sbml_str`."""
    with open(sbml_file, encoding="utf-8") as f:
        return load_sbml_str(f.read(), unit_system=unit_system, assume_units=assume_units)


def to_sbml_str(bio_model: Biomodel, application_name: str | None = None, round_trip_validation: bool = True) -> str:
    import libvcell

    if application_name is None:
        if len(bio_model.applications) == 0:
            raise ValueError("sbml export from biomodel needs a biomodel application")
        if len(bio_model.applications) > 1:
            raise ValueError("Application must have exactly one application")
        application_name = bio_model.applications[0].name
    elif application_name not in [app.name for app in bio_model.applications]:
        raise ValueError(f"Application '{application_name}' not found in biomodel")
    vcml_document = VCMLDocument(biomodel=bio_model)
    vcml_str: str = VcmlWriter().write_vcml(document=vcml_document)
    with tempfile.TemporaryDirectory() as tempdir:
        sbml_path = Path(tempdir) / "model.sbml"
        success, msg = libvcell.vcml_to_sbml(
            vcml_content=vcml_str,
            application_name=application_name,
            sbml_file_path=sbml_path,
            round_trip_validation=round_trip_validation,
        )
        if not success:
            raise ValueError("Error converting VCML to SBML:", msg)
        with open(sbml_path, encoding="utf-8") as f:
            sbml_str = f.read()
        return sbml_str


def write_sbml_file(
    bio_model: Biomodel,
    sbml_file: PathLike[str] | str,
    application_name: str | None = None,
    round_trip_validation: bool = True,
) -> None:
    sbml_str = to_sbml_str(bio_model, application_name, round_trip_validation)
    with open(sbml_file, "w", encoding="utf-8") as f:
        f.write(sbml_str)


def refresh_biomodel(bio_model: Biomodel) -> Biomodel:
    with tempfile.TemporaryDirectory() as tempdir:
        vcml_path = Path(tempdir) / "model.vcml"
        write_vcml_file(bio_model=bio_model, vcml_file=vcml_path)
        return VcmlReader.biomodel_from_file(vcml_path=vcml_path)


def suppress_stdout() -> None:
    sys.stdout.flush()  # Ensure all Python-level stdout is flushed
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, sys.stdout.fileno())


def restore_stdout() -> None:
    sys.stdout.flush()
    if sys.__stdout__ is None:
        return
    os.dup2(sys.__stdout__.fileno(), sys.stdout.fileno())
