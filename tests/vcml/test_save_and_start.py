"""save_and_start saves the simulation it runs as independent, as the VCell desktop does before a run."""

from pathlib import Path
from typing import Any

import pytest
from lxml import etree

import pyvcell.vcml.vcml_remote as remote
from pyvcell.vcml.models import Biomodel, Version
from pyvcell.vcml.utils import load_vcml_file, load_vcml_str, to_vcml_str

FIXTURE = Path(__file__).parent.parent / "fixtures" / "data" / "Nonspatial_ODE.vcml"


def _biomodel(parent_sim_ref: str | None) -> Biomodel:
    """Two saved simulations: Simulation0 (to run), with or without a parent link, and Simulation1."""
    biomodel = load_vcml_file(FIXTURE)
    app = biomodel.applications[0]
    sim0 = app.simulations[0]
    assert sim0.name == "Simulation0" and sim0.version is not None
    sim0.version.parent_sim_ref = parent_sim_ref
    other_version = Version(key="814333099", name="Simulation1", branch_id="2", parent_sim_ref="814333098")
    app.simulations.append(sim0.model_copy(deep=True, update={"name": "Simulation1", "version": other_version}))
    return biomodel


def _save_and_start(monkeypatch: pytest.MonkeyPatch, biomodel: Biomodel) -> dict[str, Any]:
    """Run save_and_start against a fake server; return what was sent to it."""
    calls: dict[str, Any] = {}

    class FakeBioModelApi:
        def __init__(self, api_client: object) -> None:
            pass

        def save_bio_model(self, **kwargs: Any) -> str:
            calls["save"] = kwargs
            saved = load_vcml_str(kwargs["body"])
            for app in saved.applications:  # the server keys every simulation it saves
                for i, sim in enumerate(app.simulations):
                    if sim.version is None:
                        sim.version = Version(key=f"9000{i}")
            return to_vcml_str(saved, regenerate=False)

    class FakeSimulationApi:
        def __init__(self, api_client: object) -> None:
            pass

        def start_simulation(self, sim_id: str) -> None:
            calls["start"] = sim_id

    monkeypatch.setattr(remote, "BioModelResourceApi", FakeBioModelApi)
    monkeypatch.setattr(remote, "SimulationResourceApi", FakeSimulationApi)
    monkeypatch.setattr(remote, "_resolve_api_client", lambda api_client: object())
    # without libvcell's regeneration, so the test sees the <Version> elements pyvcell itself writes
    monkeypatch.setattr(remote, "to_vcml_str", lambda biomodel: to_vcml_str(biomodel, regenerate=False))

    remote.save_and_start(biomodel, "Simulation0")
    return calls


def _sent_versions(calls: dict[str, Any]) -> dict[str, Any]:
    root = etree.fromstring(calls["save"]["body"].encode("utf-8"))
    return {str(sim.get("Name")): sim.find("{*}Version") for sim in root.iter("{*}Simulation")}


def test_child_simulation_is_saved_without_its_version(monkeypatch: pytest.MonkeyPatch) -> None:
    biomodel = _biomodel(parent_sim_ref="814333000")
    calls = _save_and_start(monkeypatch, biomodel)

    versions = _sent_versions(calls)
    assert versions["Simulation0"] is None
    # only the simulation to run is cleared: another child keeps its version and its parent link
    assert versions["Simulation1"] is not None
    assert versions["Simulation1"].get("KeyValue") == "814333099"
    assert versions["Simulation1"].find("{*}ParentSimRef").get("KeyValue") == "814333098"
    assert calls["save"]["sims_requiring_updates"] == ["Simulation0"]
    assert calls["start"] == "90000"

    # the caller's biomodel is not changed
    sim0 = biomodel.applications[0].simulations[0]
    assert sim0.version is not None
    assert sim0.version.key == "814333013"
    assert sim0.version.parent_sim_ref == "814333000"


def test_simulation_without_parent_keeps_its_version(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _save_and_start(monkeypatch, _biomodel(parent_sim_ref=None))

    versions = _sent_versions(calls)
    assert versions["Simulation0"] is not None
    assert versions["Simulation0"].get("KeyValue") == "814333013"
    assert versions["Simulation0"].find("{*}ParentSimRef") is None
    assert calls["save"]["sims_requiring_updates"] == ["Simulation0"]
    assert calls["start"] == "814333013"
