"""Membrane potential and currents: read, written back, and accepted by VCell.

Before these were modelled, reading a model and writing it back dropped them, so VCell refused electrical models
("parameter with role 'electrical unit factor' not found in kinetics type ...") or lost their voltages.
"""

from __future__ import annotations

import re

import pytest

import pyvcell.vcml as vc

# a leak current through a membrane held at -65 mV
LEAK_CURRENT_VCML = """
<vcml xmlns="http://sourceforge.net/projects/vcell/vcml" Version="Rel_Version_7.7.0_build_15">
  <BioModel Name="leak">
    <Model Name="leak">
      <Compound Name="K"/>
      <Feature Name="cell"/>
      <Feature Name="outside"/>
      <Membrane Name="plasma membrane" MembraneVoltage="Vm" InsideFeature="cell" OutsideFeature="outside"
                PositiveFeature="cell" NegativeFeature="outside"/>
      <LocalizedCompound Name="K_in" CompoundRef="K" Structure="cell"/>
      <LocalizedCompound Name="K_out" CompoundRef="K" Structure="outside"/>
      <FluxStep Name="leak" Structure="plasma membrane" Reversible="true" FluxOption="MolecularAndElectrical">
        <Reactant LocalizedCompoundRef="K_out" Stoichiometry="1"/>
        <Product LocalizedCompoundRef="K_in" Stoichiometry="1"/>
        <Kinetics KineticsType="GeneralCurrentKinetics">
          <Parameter Name="I" Role="inward current density" Unit="pA.um-2">(g * (E - Vm))</Parameter>
          <Parameter Name="J" Role="reaction rate" Unit="uM.um.s-1">((I / (z * _F_)) * unitFactor)</Parameter>
          <Parameter Name="z" Role="flux carrier valence" Unit="1">1.0</Parameter>
          <Parameter Name="unitFactor" Role="electrical unit factor" Unit="uM.um3.C.s-1.pA-1.mol-1">1.0E9</Parameter>
          <Parameter Name="g" Role="user defined" Unit="1.0E-9 A2.s3.item-1.kg-1.m-2">0.08</Parameter>
          <Parameter Name="E" Role="user defined" Unit="mV">-84.0</Parameter>
        </Kinetics>
      </FluxStep>
    </Model>
    <SimulationSpec Name="app" Stochastic="false">
      <Geometry Name="non-spatial" Dimension="0">
        <Extent X="10.0" Y="10.0" Z="10.0"/>
        <Origin X="0.0" Y="0.0" Z="0.0"/>
        <SubVolume Name="Compartment" Handle="0" Type="Compartmental"/>
      </Geometry>
      <GeometryContext>
        <FeatureMapping Feature="cell" GeometryClass="Compartment" Size="1000.0">
          <BoundariesTypes Xm="Flux" Xp="Flux" Ym="Flux" Yp="Flux" Zm="Flux" Zp="Flux"/>
        </FeatureMapping>
        <FeatureMapping Feature="outside" GeometryClass="Compartment" Size="5000.0">
          <BoundariesTypes Xm="Flux" Xp="Flux" Ym="Flux" Yp="Flux" Zm="Flux" Zp="Flux"/>
        </FeatureMapping>
        <MembraneMapping Membrane="plasma membrane" GeometryClass="Compartment" Size="500.0" CalculateVoltage="false"
                         SpecificCapacitance="0.01" InitialVoltage="-65.0"/>
      </GeometryContext>
      <ReactionContext>
        <LocalizedCompoundSpec LocalizedCompoundRef="K_in"><InitialConcentration>140.0</InitialConcentration></LocalizedCompoundSpec>
        <LocalizedCompoundSpec LocalizedCompoundRef="K_out"><InitialConcentration>5.0</InitialConcentration></LocalizedCompoundSpec>
        <ReactionSpec ReactionStepRef="leak" ReactionMapping="included"/>
      </ReactionContext>
    </SimulationSpec>
  </BioModel>
</vcml>
"""


def _write(biomodel: vc.Biomodel) -> str:
    """pyvcell's own VCML for the biomodel (the writer only, without libvcell's refresh)."""
    return vc.VcmlWriter().write_vcml(document=vc.VCMLDocument(biomodel=biomodel))


def test_membrane_potential_and_flux_option_round_trip() -> None:
    biomodel = vc.VcmlReader.biomodel_from_str(LEAK_CURRENT_VCML)
    assert biomodel.model is not None
    membrane = biomodel.model.get_compartment("plasma membrane")
    assert membrane.voltage_name == "Vm"
    assert (membrane.inside_compartment_name, membrane.outside_compartment_name) == ("cell", "outside")
    assert (membrane.positive_compartment_name, membrane.negative_compartment_name) == ("cell", "outside")
    assert biomodel.model.get_reaction("leak").flux_option == vc.FluxOption.molecular_and_electrical

    mapping = biomodel.applications[0].compartment_mappings[2]
    assert (mapping.calculate_voltage, mapping.specific_capacitance, mapping.initial_voltage) == (False, 0.01, -65.0)
    mapping.calculate_voltage = True

    assert vc.VcmlReader.biomodel_from_str(_write(biomodel)) == biomodel


def test_vcell_accepts_a_rewritten_electrical_model() -> None:
    pytest.importorskip("libvcell")
    vcml = vc.to_vcml_str(vc.VcmlReader.biomodel_from_str(LEAK_CURRENT_VCML))
    math = vcml[vcml.index("<MathDescription") : vcml.index("</MathDescription>")]
    assert re.search(r'<Constant Name="Vm">\s*-65\.0\s*</Constant>', math)


def test_new_membrane_gets_a_valid_voltage_name() -> None:
    biomodel = vc.Biomodel(name="new", model=vc.Model(name="new"))
    assert biomodel.model is not None
    assert biomodel.model.add_compartment("plasma membrane", dim=2).voltage_name == "V_plasma_membrane"
    biomodel.model.compartments.append(vc.models.Compartment(name="nuclear membrane", dim=2))
    written = _write(biomodel)
    assert 'MembraneVoltage="V_plasma_membrane"' in written
    assert 'MembraneVoltage="V_nuclear_membrane"' in written


def test_reaction_with_an_unknown_flux_option_is_kept() -> None:
    biomodel = vc.VcmlReader.biomodel_from_str(LEAK_CURRENT_VCML.replace("MolecularAndElectrical", "Other"))
    assert biomodel.model is not None
    assert biomodel.model.get_reaction("leak").flux_option is None
