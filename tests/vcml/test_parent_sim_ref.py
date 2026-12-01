"""A simulation's parent link (<ParentSimRef> in its <Version>) is read and written back unchanged."""

from pathlib import Path

from pyvcell.vcml.utils import load_vcml_str, to_vcml_str

FIXTURE = Path(__file__).parent.parent / "fixtures" / "data" / "Nonspatial_ODE.vcml"
OWNER = '<Owner Name="temp" Identifier="123" />'


def _child_vcml() -> str:
    """The fixture, with its simulation linked to a parent edition the way the server writes it (Xmlproducer)."""
    vcml = FIXTURE.read_text(encoding="utf-8")
    assert vcml.count(OWNER) == 1
    return vcml.replace(OWNER, OWNER + '\n<ParentSimRef KeyValue="814333000" />')


def test_reader_parses_parent_sim_ref() -> None:
    sim = load_vcml_str(_child_vcml()).applications[0].simulations[0]
    assert sim.version is not None
    assert sim.version.key == "814333013"
    assert sim.version.parent_sim_ref == "814333000"


def test_simulation_without_parent_has_no_parent_sim_ref() -> None:
    sim = load_vcml_str(FIXTURE.read_text(encoding="utf-8")).applications[0].simulations[0]
    assert sim.version is not None
    assert sim.version.parent_sim_ref is None


def test_parent_sim_ref_survives_a_load_save_round_trip() -> None:
    biomodel = load_vcml_str(_child_vcml())
    written = to_vcml_str(biomodel, regenerate=False)
    assert '<ParentSimRef KeyValue="814333000"/>' in written

    reloaded = load_vcml_str(written)
    assert reloaded.applications[0].simulations[0].version == biomodel.applications[0].simulations[0].version
