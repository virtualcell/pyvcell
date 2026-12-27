import contextlib
from pathlib import Path

import pytest

from pyvcell._internal.simdata.simdata_models import VariableType
from pyvcell.sbml.sbml_spatial_model import SbmlSpatialModel
from pyvcell.vcml import Biomodel, VcmlReader
from pyvcell.vcml.utils import _from_sbml_object, _to_sbml_object, field_data_refs, to_vcml_str, update_biomodel


def test_update(vcml_spatial_model_1d_path: Path) -> None:
    assert vcml_spatial_model_1d_path.is_file()

    with open(vcml_spatial_model_1d_path) as f:
        xml_string = f.read()

    biomodel = VcmlReader.biomodel_from_str(xml_string)
    updated_biomodel: Biomodel = update_biomodel(bio_model=biomodel)
    assert updated_biomodel is not None


def test_to_sbml_1(vcml_spatial_model_1d_path: Path) -> None:
    assert vcml_spatial_model_1d_path.is_file()

    with open(vcml_spatial_model_1d_path) as f:
        xml_string = f.read()

    raw_biomodel = VcmlReader.biomodel_from_str(xml_string)
    updated_biomodel: Biomodel = update_biomodel(bio_model=raw_biomodel)

    assert [app.name for app in updated_biomodel.applications] == ["unnamed_spatialGeom"]
    sbml_spatial_model: SbmlSpatialModel = _to_sbml_object(
        bio_model=updated_biomodel, application_name="unnamed_spatialGeom", round_trip_validation=True
    )
    assert sbml_spatial_model is not None


def test_to_sbml_2(vcml_spatial_small_3d_path: Path) -> None:
    assert vcml_spatial_small_3d_path.is_file()

    with open(vcml_spatial_small_3d_path) as f:
        xml_string = f.read()

    raw_biomodel = VcmlReader.biomodel_from_str(xml_string)
    updated_biomodel: Biomodel = update_biomodel(bio_model=raw_biomodel)

    assert [app.name for app in updated_biomodel.applications] == ["unnamed_spatialGeom"]
    sbml_spatial_model: SbmlSpatialModel = _to_sbml_object(
        bio_model=updated_biomodel, application_name="unnamed_spatialGeom", round_trip_validation=True
    )
    assert sbml_spatial_model is not None


def test_to_sbml_3(vcml_spatial_bunny_3d_path: Path) -> None:
    assert vcml_spatial_bunny_3d_path.is_file()

    with open(vcml_spatial_bunny_3d_path) as f:
        xml_string = f.read()

    raw_biomodel = VcmlReader.biomodel_from_str(xml_string)
    updated_biomodel: Biomodel = update_biomodel(bio_model=raw_biomodel)

    assert [app.name for app in updated_biomodel.applications] == ["Application0", "Copy of Application0"]
    sbml_spatial_model: SbmlSpatialModel = _to_sbml_object(
        bio_model=updated_biomodel, application_name="Application0", round_trip_validation=True
    )
    assert sbml_spatial_model is not None


def test_to_sbml_bad_app_name(vcml_spatial_model_1d_path: Path) -> None:
    assert vcml_spatial_model_1d_path.is_file()

    with open(vcml_spatial_model_1d_path) as f:
        xml_string = f.read()

    biomodel = VcmlReader.biomodel_from_str(xml_string)
    with pytest.raises(ValueError, match="Application name 'my_app_name' not found in the Biomodel."):
        _sbml_spatial_model: SbmlSpatialModel = _to_sbml_object(
            bio_model=biomodel, application_name="my_app_name", round_trip_validation=True
        )


def test_from_sbml(sbml_spatial_model_1d_path: Path) -> None:
    assert sbml_spatial_model_1d_path.is_file()

    sbml_spatial_model = SbmlSpatialModel(sbml_spatial_model_1d_path)
    bio_model: Biomodel = _from_sbml_object(sbml_spatial_model=sbml_spatial_model)
    assert bio_model is not None


def test_extract_field_data_refs(vcml_field_data_demo_path: Path) -> None:
    assert vcml_field_data_demo_path.is_file()

    bio_model: Biomodel = VcmlReader.biomodel_from_file(vcml_path=vcml_field_data_demo_path)
    assert bio_model.model is not None
    refs = field_data_refs(bio_model=bio_model, simulation_name="Simulation0")
    assert refs == {
        ("test2_lsm_DEMO", "species0_cyt", VariableType.VOLUME, 0.5),
        ("test2_lsm_DEMO", "species0_ec", VariableType.VOLUME, 0.5),
    }


FIELD_REF = "vcField('test2_lsm_DEMO', 'species0_cyt', 0.5, 'Volume')"


def _refs_with_init_conc(vcml_path: Path, expression: str) -> set[tuple[str, str, VariableType, float]]:
    bio_model: Biomodel = VcmlReader.biomodel_from_file(vcml_path=vcml_path)
    for species_mapping in bio_model.applications[0].species_mappings:
        species_mapping.init_conc = expression
    return field_data_refs(bio_model=bio_model, simulation_name="Simulation0")


@pytest.mark.parametrize(
    "expression",
    [
        FIELD_REF[:-1] + ", print(1))",
        FIELD_REF + " * print(1)",
        FIELD_REF.replace("0.5", "print(1)"),
        # sympy also evaluates the text of string arguments
        FIELD_REF.replace("test2_lsm_DEMO", "print(1)"),
    ],
)
def test_field_data_refs_does_not_run_code(
    vcml_field_data_demo_path: Path, capsys: pytest.CaptureFixture[str], expression: str
) -> None:
    # https://github.com/virtualcell/pyvcell/issues/82
    with contextlib.suppress(ValueError):
        _refs_with_init_conc(vcml_field_data_demo_path, expression)
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("1.0 + 2.0 * x", set()),
        ("vcField(data, s0, 17.0, Volume) * exp(2.0)", {("data", "s0", 17.0)}),
        (
            "vcField('data','s0',0.0,'Volume') / vcField('data','s1',1.5E-3,'Volume')",
            {("data", "s0", 0.0), ("data", "s1", 0.0015)},
        ),
        # VCell's operators are not all Python operators
        ("(vcField('data', 's0', 0.5, 'Volume') ^ 2.0) * ((x > 1.0) && !(y > 2.0))", {("data", "s0", 0.5)}),
        # names that are expressions or constants to sympy
        ("vcField('my-data', 'S', 0.5, 'Volume')", {("my-data", "S", 0.5)}),
    ],
)
def test_field_data_refs_expressions(
    vcml_field_data_demo_path: Path, expression: str, expected: set[tuple[str, str, float]]
) -> None:
    refs = _refs_with_init_conc(vcml_field_data_demo_path, expression)
    assert refs == {(data_name, var_name, VariableType.VOLUME, time) for data_name, var_name, time in expected}


@pytest.mark.parametrize(
    "expression",
    [
        "vcField('data', 's0', 0.5)",
        "vcField('data', 's0', t, 'Volume')",
        "vcField('data', 's0', 0.5, 'Membrane')",
        "vcField('../data', 's0', 0.5, 'Volume')",
        "vcField('data', 's0', 0.5, 'Volume'",
    ],
)
def test_field_data_refs_invalid(vcml_field_data_demo_path: Path, expression: str) -> None:
    with pytest.raises(ValueError, match="Invalid field data"):
        _refs_with_init_conc(vcml_field_data_demo_path, expression)


def test_load_sbml_in_vcell_units(sbml_spatial_model_3d_path: Path) -> None:
    import libvcell

    from pyvcell.vcml.utils import convert_vcml_units, load_sbml_file

    if not hasattr(libvcell, "vcml_convert_units"):
        pytest.skip("libvcell without vcml_convert_units")
    imported = load_sbml_file(sbml_spatial_model_3d_path)
    in_vcell_units = load_sbml_file(sbml_spatial_model_3d_path, unit_system="vcell")
    # the SBML is in dm, so VCell's units scale lengths by 1e5 (dm -> um)
    old, new = imported.applications[0].geometry, in_vcell_units.applications[0].geometry
    assert new.extent == pytest.approx(tuple(e * 1e5 for e in old.extent))

    vcml = to_vcml_str(in_vcell_units, regenerate=False)
    assert 'LengthUnit="dm"' in convert_vcml_units(convert_vcml_units(vcml, "vcell"), "sbml")
    with pytest.raises(ValueError, match="furlongs"):
        convert_vcml_units(vcml, "furlongs")
