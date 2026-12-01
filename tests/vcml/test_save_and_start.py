"""save_and_start saves the simulation it runs as independent, as the VCell desktop does before a run."""

from types import SimpleNamespace
from typing import Any

import pytest

import pyvcell.vcml.vcml_remote as remote
from pyvcell.vcml.run_control import RUN_CONTROL_ENV


def test_save_and_start_saves_the_run_simulation_as_independent(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: dict[str, Any] = {}

    class FakeBioModelApi:
        def __init__(self, api_client: object) -> None:
            pass

        def save_bio_model(self, **kwargs: Any) -> str:
            calls["save"] = kwargs
            return "<saved/>"

    class FakeSimulationApi:
        def __init__(self, api_client: object) -> None:
            pass

        def start_simulation(self, sim_id: str) -> None:
            calls["start"] = sim_id

    saved_sim = SimpleNamespace(name="Simulation0", version=SimpleNamespace(key="123"))
    monkeypatch.setenv(RUN_CONTROL_ENV, "v1")
    monkeypatch.setattr(remote, "BioModelResourceApi", FakeBioModelApi)
    monkeypatch.setattr(remote, "SimulationResourceApi", FakeSimulationApi)
    monkeypatch.setattr(remote, "_resolve_api_client", lambda api_client: object())
    monkeypatch.setattr(remote, "to_vcml_str", lambda biomodel: "<vcml/>")
    monkeypatch.setattr(remote, "load_vcml_str", lambda vcml: SimpleNamespace())
    monkeypatch.setattr(remote, "_find_simulation", lambda biomodel, name: (None, saved_sim))

    biomodel: Any = SimpleNamespace(name="model")
    remote.save_and_start(biomodel, "Simulation0")

    assert calls["save"]["sims_requiring_updates"] == ["Simulation0"]
    assert calls["start"] == "123"
