import logging
from os import PathLike

from lxml import etree
from lxml.etree import _Element

import pyvcell.vcml.models as vc
import pyvcell.vcml.models_app as vca
import pyvcell.vcml.models_geometry as vcg
import pyvcell.vcml.models_math as vcm

logger = logging.getLogger(__name__)


def float_or_formula(text: str) -> str | float:
    try:
        return float(text)
    except ValueError:
        return text


def float_or_formula_or_none(text: str | None) -> str | float | None:
    if text is None:
        return None
    try:
        return float(text)
    except ValueError:
        return text


def strip_namespace(tag: str) -> str:
    return tag.replace("{http://sourceforge.net/projects/vcell/vcml}", "")


def _text(element: _Element) -> str | None:
    """Return an element's text content (stripped), or None if empty."""
    if element.text is None:
        return None
    text = element.text.strip()
    return text or None


class VcmlReader:
    @staticmethod
    def biomodel_from_file(vcml_path: PathLike[str] | str) -> vc.Biomodel:
        with open(vcml_path, encoding="utf-8") as file:
            bio_model = VcmlReader().biomodel_from_str(file.read())
        return bio_model

    @staticmethod
    def biomodel_from_str(vcml_str: str) -> vc.Biomodel:
        vcml_str = vcml_str.replace('<?xml version="1.0" encoding="UTF-8"?>', "")
        vcml_str = vcml_str.replace("<?xml version='1.0' encoding='UTF-8'?>", "")
        root = etree.fromstring(vcml_str)
        document = vc.VCMLDocument()
        visitor = BiomodelVisitor(document)
        visitor.visit(root, document)
        if visitor.document.biomodel is None:
            raise ValueError("No biomodel found")
        return visitor.document.biomodel

    @classmethod
    def print_biomodel(cls, xml_string: str) -> None:
        xml_string = xml_string.replace('<?xml version="1.0" encoding="UTF-8"?>', "")
        root = etree.fromstring(xml_string)
        document = vc.VCMLDocument()
        visitor = PrintVisitor()
        visitor.visit(root, document)


class XMLVisitor:
    def visit(self, element: _Element, node: vc.VcmlNode) -> None:
        method_name = "visit_" + strip_namespace(element.tag)
        method = getattr(self, method_name, self.generic_visit_children)
        method(element=element, node=node)

    def generic_visit_children(self, element: _Element, node: vc.VcmlNode) -> None:
        for child in element:
            # Best-effort parse: an unmodeled or malformed physiology subtree should
            # cost us that subtree, not abort the whole document (and in particular not
            # the SimulationSpec's MathDescription/Geometry, which parse independently).
            try:
                self.visit(child, node)
            except Exception:
                logger.debug("skipping unparsable <%s> element", strip_namespace(child.tag), exc_info=True)


class BiomodelVisitor(XMLVisitor):
    document: vc.VCMLDocument

    def __init__(self, document: vc.VCMLDocument) -> None:
        self.document = document

    def visit_BioModel(self, element: _Element, node: vc.VCMLDocument) -> None:
        name = element.get("Name", default="unnamed")
        node.biomodel = vc.Biomodel(name=name, version=self._parse_version(element))
        self.generic_visit_children(element, node.biomodel)

    def _parse_version(self, element: _Element) -> vc.Version | None:
        """Extract a Version child element, if present."""
        ns = element.nsmap.get(None, "")
        version_tag = f"{{{ns}}}Version" if ns else "Version"
        version_elem = element.find(version_tag)
        if version_elem is None:
            return None
        key = version_elem.get("KeyValue")
        if key is None:
            return None
        owner_elem = version_elem.find(f"{{{ns}}}Owner" if ns else "Owner")
        return vc.Version(
            key=key,
            name=version_elem.get("Name"),
            branch_id=version_elem.get("BranchId"),
            date=version_elem.get("Date"),
            owner_name=owner_elem.get("Name") if owner_elem is not None else None,
            owner_id=owner_elem.get("Identifier") if owner_elem is not None else None,
        )

    def visit_Model(self, element: _Element, node: vc.Biomodel) -> None:
        name: str = element.get("Name", default="unnamed")
        node.model = vc.Model(name=name)
        self.generic_visit_children(element, node.model)

    def visit_ModelUnitSystem(self, element: _Element, node: vc.Model) -> None:
        node.unit_system = {str(k): str(v) for k, v in element.attrib.items()}

    def visit_SimpleReaction(self, element: _Element, node: vc.Model) -> None:
        name: str = element.get("Name", default="unnamed")
        compartment_name: str = element.get("Structure", default="unknown")
        reaction = vc.Reaction(
            name=name, is_flux=False, compartment_name=compartment_name, flux_option=self._flux_option(element)
        )
        node.reactions.append(reaction)
        self.generic_visit_children(element, reaction)

    def visit_FluxStep(self, element: _Element, node: vc.Model) -> None:
        name: str = element.get("Name", default="unnamed")
        compartment_name: str = element.get("Structure", default="unknown")
        reaction = vc.Reaction(
            name=name, is_flux=True, compartment_name=compartment_name, flux_option=self._flux_option(element)
        )
        node.reactions.append(reaction)
        self.generic_visit_children(element, reaction)

    @staticmethod
    def _flux_option(element: _Element) -> vc.FluxOption | None:
        text = element.get("FluxOption")
        if text is None:
            return None
        try:
            return vc.FluxOption(text)
        except ValueError:  # raising here would skip the whole reaction
            logger.warning("ignoring unknown FluxOption %r of reaction %r", text, element.get("Name"))
            return None

    def visit_Reactant(self, element: _Element, node: vc.Reaction) -> None:
        compound_ref: str = element.get("LocalizedCompoundRef", default="unknown")
        stoichiometry: int = int(element.get("Stoichiometry", default="1"))
        reaction = vc.SpeciesReference(
            name=compound_ref, stoichiometry=stoichiometry, species_ref_type=vc.SpeciesRefType.reactant
        )
        node.reactants.append(reaction)
        self.generic_visit_children(element, reaction)

    def visit_Product(self, element: _Element, node: vc.Reaction) -> None:
        compound_ref: str = element.get("LocalizedCompoundRef", default="unknown")
        stoichiometry: int = int(element.get("Stoichiometry", default="1"))
        reaction = vc.SpeciesReference(
            name=compound_ref, stoichiometry=stoichiometry, species_ref_type=vc.SpeciesRefType.product
        )
        node.products.append(reaction)
        self.generic_visit_children(element, reaction)

    def visit_Kinetics(self, element: _Element, node: vc.VcmlNode) -> None:
        # Only attach kinetics to an actual reaction. A <Kinetics> reached with a
        # non-Reaction node (its reaction-container isn't modeled) is skipped.
        if not isinstance(node, vc.Reaction):
            return
        kinetics_type: str = element.get("KineticsType", default="GeneralKinetics")
        kinetics = vc.Kinetics(kinetics_type=kinetics_type)
        node.kinetics = kinetics
        self.generic_visit_children(element, kinetics)

    def visit_Feature(self, element: _Element, node: vc.Model) -> None:
        name = element.get("Name", default="unnamed")
        compartment = vc.Compartment(name=name, dim=3)
        node.compartments.append(compartment)

    def visit_Membrane(self, element: _Element, node: vc.Model) -> None:
        name = element.get("Name", default="unnamed")
        compartment = vc.Compartment(
            name=name,
            dim=2,
            voltage_name=element.get("MembraneVoltage"),
            inside_compartment_name=element.get("InsideFeature"),
            outside_compartment_name=element.get("OutsideFeature"),
            positive_compartment_name=element.get("PositiveFeature"),
            negative_compartment_name=element.get("NegativeFeature"),
        )
        node.compartments.append(compartment)

    def visit_LocalizedCompound(self, element: _Element, node: vc.Model) -> None:
        name = element.get("Name", default="unnamed")
        structure = element.get("Structure", default="unknown")
        species = vc.Species(name=name, compartment_name=structure)
        node.species.append(species)

    def visit_Parameter(self, element: _Element, node: vc.VcmlNode) -> None:
        parent: _Element | None = element.getparent()
        if parent is None:
            return
        parent_tag = strip_namespace(parent.tag)
        text: str = element.text or ""
        value: str | float = float_or_formula(text)
        name: str = element.get("Name", default="unnamed")
        role = element.get("Role", default="user defined")
        unit = element.get("Unit", default="tbd")
        parameter: vc.ModelParameter | vc.KineticsParameter | vc.ApplicationParameter
        if parent_tag == "ModelParameters" and isinstance(node, vc.Model):
            model_parameter = vc.ModelParameter(name=name, value=value, role=role, unit=unit)
            node.model_parameters.append(model_parameter)
            parameter = model_parameter
        elif parent_tag == "Kinetics" and isinstance(node, vc.Kinetics):
            reaction_node = parent.getparent()
            reaction_name = reaction_node.get("Name", default="unknown") if reaction_node is not None else "unknown"
            kinetics_parameter = vc.KineticsParameter(
                name=name, value=value, role=role, unit=unit, reaction_name=reaction_name
            )
            node.kinetics_parameters.append(kinetics_parameter)
            parameter = kinetics_parameter
        elif parent_tag == "ApplicationParameters" and isinstance(node, vc.Application):
            application_parameter = vc.ApplicationParameter(name=name, value=value, role=role, unit=unit)
            node.application_parameters.append(application_parameter)
            parameter = application_parameter
        else:
            # A <Parameter> in a context the data model doesn't represent (rate rules,
            # structure/species-context mappings, electrical params, …) — skip it.
            return
        self.generic_visit_children(element, parameter)

    def visit_SimulationSpec(self, element: _Element, node: vc.Biomodel) -> None:
        name: str = element.get("Name", default="unnamed")
        stochastic: bool = element.get("Stochastic", default="false").lower() == "true"
        default_geometry = vcg.Geometry(name="default", dim=3)
        reduction = element.get("MassConservationModelReduction")
        application = vc.Application(
            name=name,
            stochastic=stochastic,
            geometry=default_geometry,
            mass_conservation_model_reduction=None if reduction is None else reduction.lower() == "true",
        )
        node.applications.append(application)
        self.generic_visit_children(element, application)

    def visit_BioEvent(self, element: _Element, node: vc.Application) -> None:
        """An application's event, read as VCell's XmlReader.getBioEvents reads it: the current form (TriggerType,
        role-tagged Parameters), or the legacy <Trigger>/<Delay> forms, which VCell reads as general triggers."""
        if not isinstance(node, vc.Application):
            return
        name = element.get("Name", default="unnamed")
        children = {strip_namespace(c.tag): c for c in element}
        parameters: list[vc.EventParameter] = []
        trigger_element = children.get("Trigger")
        if trigger_element is not None:
            # VCell 5.3: <Trigger>(t > 3.0)</Trigger>; first-pass 5.4: <Trigger><TriggerParameters triggerClass=..>
            text = (trigger_element.text or "").strip()
            if not text:
                trigger_parameters = next(
                    (c for c in trigger_element if strip_namespace(c.tag) == "TriggerParameters"), None
                )
                general = trigger_parameters is not None and trigger_parameters.get("triggerClass") == "TriggerGeneral"
                # VCell turns a non-general legacy trigger into one that never has a rising edge
                text = (trigger_parameters.text or "").strip() if general and trigger_parameters is not None else ""
                text = text or "(t > -1.0)"
            parameters.append(
                vc.EventParameter(name="triggerFunction", role=vc.EventParameterRole.trigger_function, expression=text)
            )
            delay_element = children.get("Delay")
            use_values = True
            if delay_element is not None:
                # Boolean.valueOf(null) is false: a <Delay> without the attribute does not use trigger-time values
                use_values = (delay_element.get("UseValuesFromTriggerTime") or "").lower() == "true"
                parameters.append(
                    vc.EventParameter(
                        name="delay",
                        role=vc.EventParameterRole.trigger_delay,
                        expression=(delay_element.text or "").strip(),
                    )
                )
            trigger_type = vc.EventTriggerType.general
        else:
            trigger_type = vc.EventTriggerType(element.get("TriggerType", default="GeneralTrigger"))
            # Boolean.parseBoolean(null) is false
            use_values = (element.get("UseValuesFromTriggerTime") or "").lower() == "true"
            for child in element:
                if strip_namespace(child.tag) == "Parameter":
                    parameters.append(
                        vc.EventParameter(
                            name=child.get("Name", default="unnamed"),
                            role=vc.EventParameterRole(child.get("Role", default="UserDefined")),
                            expression=(child.text or "").strip(),
                            unit=child.get("Unit"),
                        )
                    )
        assignments = [
            vc.EventAssignment(variable=c.get("Variable", default=""), expression=(c.text or "").strip())
            for c in element
            if strip_namespace(c.tag) == "EventAssignment"
        ]
        node.events.append(
            vc.Event(
                name=name,
                trigger_type=trigger_type,
                use_values_from_trigger_time=use_values,
                parameters=parameters,
                assignments=assignments,
            )
        )

    def visit_AnnotatedFunction(self, element: _Element, node: vc.Application) -> None:
        name: str = str(element.get("Name", default="unnamed"))
        error_string: str = str(element.get("ErrorString", default=""))
        domain: str = str(element.get("Domain", default="unknown"))
        function_type: str = str(element.get("FunctionType", default="unknown"))
        text: str = str(element.text)
        annotated_function = vca.AnnotatedFunction(
            name=name, error_string=error_string, domain=domain, function_type=function_type, text=text
        )
        node.output_functions.append(annotated_function)

    def visit_Simulation(self, element: _Element, node: vc.Application) -> None:
        name: str = element.get("Name", default="unnamed")
        duration: float | None = None
        output_time_step: float | None = None
        mesh_size: tuple[int, int, int] | None = None
        solver: str = vc.Simulation.model_fields["solver"].default
        moving_boundary_options: vc.MovingBoundarySolverOptions | None = None
        smoldyn_options: vc.SmoldynSimulationOptions | None = None
        time_step: float = vc.Simulation.model_fields["time_step"].default
        max_time_step: float = vc.Simulation.model_fields["max_time_step"].default
        absolute_tolerance: float = vc.Simulation.model_fields["absolute_tolerance"].default
        relative_tolerance: float = vc.Simulation.model_fields["relative_tolerance"].default
        keep_every: int | None = None
        keep_at_most: int | None = None
        output_times: list[float] | None = None
        math_overrides: list[vca.MathOverride] = []
        for sim_child in element:
            if strip_namespace(sim_child.tag) == "SolverTaskDescription":
                solver_task_description_element = sim_child
                solver = solver_task_description_element.get("Solver", default=solver)
                for child in solver_task_description_element:
                    if strip_namespace(child.tag) == "TimeBound":
                        duration = float(child.get("EndTime", default="5.0"))
                    elif strip_namespace(child.tag) == "OutputOptions":
                        # one of: OutputTimeStep (uniform), KeepEvery + KeepAtMost (VCell's ODE default),
                        # or OutputTimes (an explicit, comma-separated list)
                        if child.get("OutputTimeStep") is not None:
                            output_time_step = float(child.get("OutputTimeStep", default="0.1"))
                        elif child.get("KeepEvery") is not None:
                            keep_every = int(child.get("KeepEvery", default="1"))
                            keep_at_most = int(child.get("KeepAtMost", default="1000"))
                        elif child.get("OutputTimes") is not None:
                            output_times = [float(t) for t in child.get("OutputTimes", default="").split(",") if t]
                    elif strip_namespace(child.tag) == "TimeStep":
                        if child.get("DefaultTime") is not None:
                            time_step = float(child.get("DefaultTime", default="0.05"))
                        if child.get("MaxTime") is not None:
                            max_time_step = float(child.get("MaxTime", default="0.1"))
                    elif strip_namespace(child.tag) == "ErrorTolerance":
                        absolute_tolerance = float(child.get("Absolut", default=str(absolute_tolerance)))
                        relative_tolerance = float(child.get("Relative", default=str(relative_tolerance)))
                    elif strip_namespace(child.tag) == "MovingBoundarySolverOptions":
                        moving_boundary_options = self._parse_moving_boundary_options(child)
                    elif strip_namespace(child.tag) == "SmoldynSimulationOptions":
                        smoldyn_options = self._parse_smoldyn_options(child)
            elif strip_namespace(sim_child.tag) == "MathOverrides":
                for override in sim_child:
                    if strip_namespace(override.tag) == "Constant":
                        math_overrides.append(
                            vca.MathOverride(
                                name=override.get("Name", default=""),
                                expression=(override.text or "").strip(),
                                array_spec=override.get("ConstantArraySpec"),
                            )
                        )
            elif strip_namespace(sim_child.tag) == "MeshSpecification":
                mesh_specification_element = sim_child
                for mesh_child in mesh_specification_element:
                    if strip_namespace(mesh_child.tag) == "Size":
                        mesh_x = int(mesh_child.get("X", default="1"))
                        mesh_y = int(mesh_child.get("Y", default="1"))
                        mesh_z = int(mesh_child.get("Z", default="1"))
                        mesh_size = (mesh_x, mesh_y, mesh_z)
        # mesh_size None: a non-spatial simulation (no MeshSpecification)
        if duration is None or (output_time_step is None and keep_every is None and output_times is None):
            return  # incomplete simulation spec — skip this Simulation, keep the rest
        simulation = vc.Simulation(
            name=name,
            duration=duration,
            output_time_step=output_time_step,
            keep_every=keep_every,
            keep_at_most=keep_at_most,
            output_times=output_times,
            mesh_size=mesh_size,
            solver=solver,
            time_step=time_step,
            max_time_step=max_time_step,
            absolute_tolerance=absolute_tolerance,
            relative_tolerance=relative_tolerance,
            math_overrides=math_overrides,
            moving_boundary_options=moving_boundary_options,
            smoldyn_options=smoldyn_options,
            version=self._parse_version(element),
        )
        node.simulations.append(simulation)

    @staticmethod
    def _parse_moving_boundary_options(element: _Element) -> "vc.MovingBoundarySolverOptions":
        defaults = vc.MovingBoundarySolverOptions()
        values: dict[str, str] = {strip_namespace(child.tag): (child.text or "").strip() for child in element}
        return vc.MovingBoundarySolverOptions(
            front_to_node_ratio=float(values.get("FrontToNodeRatio", defaults.front_to_node_ratio)),
            redistribution_mode=values.get("RedistributionMode") or defaults.redistribution_mode,
            redistribution_version=values.get("RedistributionVersion") or defaults.redistribution_version,
            redistribution_frequency=int(values.get("RedistributionFrequency", defaults.redistribution_frequency)),
            extrapolation_method=values.get("ExtrapolationMethod") or defaults.extrapolation_method,
        )

    @staticmethod
    def _parse_smoldyn_options(element: _Element) -> "vc.SmoldynSimulationOptions":
        defaults = vc.SmoldynSimulationOptions()
        values: dict[str, str] = {strip_namespace(child.tag): (child.text or "").strip() for child in element}
        seed = values.get("RandomSeed")
        return vc.SmoldynSimulationOptions(
            random_seed=int(seed) if seed else None,
            accuracy=float(values.get("Accuracy") or defaults.accuracy),
            step_multiplier=int(values.get("SmoldynStepMultiplier") or defaults.step_multiplier),
            high_resolution_sample=(values.get("HighResolutionSample") or str(defaults.high_resolution_sample)).lower()
            == "true",
            save_particle_files=(values.get("saveParticleFiles") or str(defaults.save_particle_files)).lower()
            == "true",
            gaussian_table_size=int(values.get("gaussianTableSize") or defaults.gaussian_table_size),
        )

    def visit_MathDescription(self, element: _Element, node: vc.Application) -> None:
        name: str = element.get("Name", default="unnamed")
        math = vcm.MathDescription(name=name)
        var_tags = {t.value: t for t in vcm.MathVariableType}
        for child in element:
            tag = strip_namespace(child.tag)
            if tag == "Constant":
                math.constants.append(vcm.Constant(name=child.get("Name", default="unnamed"), exp=_text(child) or ""))
            elif tag == "Function":
                math.functions.append(
                    vcm.MathFunction(
                        name=child.get("Name", default="unnamed"), exp=_text(child) or "", domain=child.get("Domain")
                    )
                )
            elif tag in var_tags:
                math.variables.append(
                    vcm.MathVariable(
                        name=child.get("Name", default="unnamed"), var_type=var_tags[tag], domain=child.get("Domain")
                    )
                )
            elif tag == "CompartmentSubDomain":
                math.compartment_subdomains.append(self._parse_compartment_subdomain(child))
            elif tag == "MembraneSubDomain":
                math.membrane_subdomains.append(self._parse_membrane_subdomain(child))
            # other tags (Version, Annotation, FastSystem, Event, RandomVariable, ...) are not modeled
        # Ignore empty placeholders (e.g. the "dummy_math_description" written for
        # in-memory biomodels); a real generated math always has constants/subdomains.
        if (
            math.constants
            or math.functions
            or math.variables
            or math.compartment_subdomains
            or math.membrane_subdomains
        ):
            node.math_description = math

    def _parse_boundary_types(self, element: _Element) -> list[vcm.MathBoundaryType]:
        boundary_types: list[vcm.MathBoundaryType] = []
        for child in element:
            if strip_namespace(child.tag) == "BoundaryType":
                boundary_types.append(
                    vcm.MathBoundaryType(boundary=child.get("Boundary", default=""), type=child.get("Type", default=""))
                )
        return boundary_types

    def _parse_compartment_subdomain(self, element: _Element) -> vcm.CompartmentSubDomain:
        subdomain = vcm.CompartmentSubDomain(
            name=element.get("Name", default="unnamed"), boundary_types=self._parse_boundary_types(element)
        )
        for child in element:
            tag = strip_namespace(child.tag)
            if tag == "OdeEquation":
                subdomain.ode_equations.append(self._parse_ode_equation(child))
            elif tag == "PdeEquation":
                subdomain.pde_equations.append(self._parse_pde_equation(child))
            elif tag == "VolumeRegionEquation":
                subdomain.volume_region_equations.append(
                    vcm.VolumeRegionEquation.model_validate(
                        self._parse_region_equation(child, "VolumeRate", "volume_rate")
                    )
                )
            elif tag in ("VariableInitialCount", "VariableInitialPoissonExpectedCount"):
                subdomain.variable_initial_counts.append(
                    vcm.VariableInitialCount(
                        name=child.get("Name", default="unnamed"),
                        count=_text(child) or "",
                        poisson=(tag == "VariableInitialPoissonExpectedCount"),
                    )
                )
            elif tag == "JumpProcess":
                subdomain.jump_processes.append(self._parse_jump_process(child))
            elif tag in ("ParticleJumpProcess", "LangevinParticleJumpProcess"):
                subdomain.particle_jump_processes.append(self._parse_particle_jump_process(child))
            elif tag == "ParticleProperties":
                subdomain.particle_properties.append(self._parse_particle_properties(child))
        return subdomain

    def _parse_membrane_subdomain(self, element: _Element) -> vcm.MembraneSubDomain:
        subdomain = vcm.MembraneSubDomain(
            name=element.get("Name", default="unnamed"),
            inside_compartment=element.get("InsideCompartment"),
            outside_compartment=element.get("OutsideCompartment"),
            boundary_types=self._parse_boundary_types(element),
            dilution=(element.get("Dilution") or "").lower() == "true",
        )
        for child in element:
            tag = strip_namespace(child.tag)
            if tag == "Velocity":
                components = {strip_namespace(c.tag): (c.text or "").strip() for c in child}
                subdomain.velocity = vcm.Velocity(x=components.get("X"), y=components.get("Y"), z=components.get("Z"))
            elif tag == "OdeEquation":
                subdomain.ode_equations.append(self._parse_ode_equation(child))
            elif tag == "PdeEquation":
                subdomain.pde_equations.append(self._parse_pde_equation(child))
            elif tag == "MembraneRegionEquation":
                subdomain.membrane_region_equations.append(
                    vcm.MembraneRegionEquation.model_validate(
                        self._parse_region_equation(child, "MembraneRate", "membrane_rate")
                    )
                )
            elif tag == "JumpCondition":
                subdomain.jump_conditions.append(self._parse_jump_condition(child))
            elif tag in ("ParticleJumpProcess", "LangevinParticleJumpProcess"):
                subdomain.particle_jump_processes.append(self._parse_particle_jump_process(child))
            elif tag == "ParticleProperties":
                subdomain.particle_properties.append(self._parse_particle_properties(child))
        return subdomain

    def _parse_region_equation(self, element: _Element, rate_tag: str, rate_field: str) -> dict[str, str | None]:
        """The fields of a ``VolumeRegionEquation`` / ``MembraneRegionEquation``: ``UniformRate``, the
        region's own rate (``rate_tag``), ``Initial``, and ``<SolutionType Type="unknown|exact">`` whose
        text is the exact solution."""
        fields: dict[str, str | None] = {"name": element.get("Name", default="unnamed")}
        for child in element:
            tag = strip_namespace(child.tag)
            if tag == "UniformRate":
                fields["uniform_rate"] = _text(child)
            elif tag == rate_tag:
                fields[rate_field] = _text(child)
            elif tag == "Initial":
                fields["initial"] = _text(child)
            elif tag == "SolutionType":
                fields["solution_type"] = child.get("Type")
                if child.get("Type") == "exact":
                    fields["solution"] = _text(child)
        return fields

    def _parse_ode_equation(self, element: _Element) -> vcm.OdeEquation:
        equation = vcm.OdeEquation(
            name=element.get("Name", default="unnamed"), solution_type=element.get("SolutionType")
        )
        for child in element:
            tag = strip_namespace(child.tag)
            if tag == "Rate":
                equation.rate = _text(child)
            elif tag == "Initial":
                equation.initial = _text(child)
            elif tag == "Solution":
                equation.solution = _text(child)
        return equation

    def _parse_pde_equation(self, element: _Element) -> vcm.PdeEquation:
        equation = vcm.PdeEquation(
            name=element.get("Name", default="unnamed"),
            solution_type=element.get("SolutionType"),
            steady=element.get("Steady", default="0") == "1",
        )
        for child in element:
            tag = strip_namespace(child.tag)
            if tag == "Rate":
                equation.rate = _text(child)
            elif tag == "Diffusion":
                equation.diffusion = _text(child)
            elif tag == "Initial":
                equation.initial = _text(child)
            elif tag == "Solution":
                equation.solution = _text(child)
            elif tag == "Boundaries":
                equation.boundaries = vcm.Boundaries(
                    xm=child.get("Xm"),
                    xp=child.get("Xp"),
                    ym=child.get("Ym"),
                    yp=child.get("Yp"),
                    zm=child.get("Zm"),
                    zp=child.get("Zp"),
                )
            elif tag == "Velocity":
                equation.velocity = vcm.Velocity(x=child.get("X"), y=child.get("Y"), z=child.get("Z"))
        return equation

    def _parse_jump_condition(self, element: _Element) -> vcm.JumpCondition:
        condition = vcm.JumpCondition(name=element.get("Name", default="unnamed"))
        for child in element:
            tag = strip_namespace(child.tag)
            if tag == "InFlux":
                condition.in_flux = _text(child)
            elif tag == "OutFlux":
                condition.out_flux = _text(child)
        return condition

    def _parse_effects(self, element: _Element) -> list[vcm.Effect]:
        effects: list[vcm.Effect] = []
        for child in element:
            if strip_namespace(child.tag) == "Effect":
                effects.append(
                    vcm.Effect(
                        var_name=child.get("VarName", default=""),
                        operation=child.get("Operation", default=""),
                        exp=_text(child),
                    )
                )
        return effects

    def _parse_jump_process(self, element: _Element) -> vcm.JumpProcess:
        process = vcm.JumpProcess(name=element.get("Name", default="unnamed"), effects=self._parse_effects(element))
        for child in element:
            if strip_namespace(child.tag) == "ProbabilityRate":
                process.probability_rate = _text(child)
        return process

    def _parse_particle_jump_process(self, element: _Element) -> vcm.ParticleJumpProcess:
        process = vcm.ParticleJumpProcess(
            name=element.get("Name", default="unnamed"), effects=self._parse_effects(element)
        )
        for child in element:
            tag = strip_namespace(child.tag)
            if tag == "SelectedParticle":
                process.selected_particles.append(child.get("Name", default=""))
            elif tag in ("MacroscopicRateConstant", "ParticleProbabilityRate"):
                process.macroscopic_rate_constant = _text(child)
            elif tag == "InteractionRadius":
                process.interaction_radius = _text(child)
        return process

    def _parse_particle_properties(self, element: _Element) -> vcm.ParticleProperties:
        properties = vcm.ParticleProperties(name=element.get("Name", default="unnamed"))
        for child in element:
            tag = strip_namespace(child.tag)
            if tag == "ParticleDiffusion":
                properties.diffusion = _text(child)
            elif tag == "ParticleDriftX":
                properties.drift_x = _text(child)
            elif tag == "ParticleDriftY":
                properties.drift_y = _text(child)
            elif tag == "ParticleDriftZ":
                properties.drift_z = _text(child)
            elif tag == "ParticleInitialCount":
                count = vcm.ParticleInitialCount()
                for sub in child:
                    sub_tag = strip_namespace(sub.tag)
                    if sub_tag == "ParticleCount":
                        count.count = _text(sub)
                    elif sub_tag == "ParticleLocationX":
                        count.location_x = _text(sub)
                    elif sub_tag == "ParticleLocationY":
                        count.location_y = _text(sub)
                    elif sub_tag == "ParticleLocationZ":
                        count.location_z = _text(sub)
                properties.initial_count = count
            elif tag == "ParticleInitialConcentration":
                for sub in child:
                    if strip_namespace(sub.tag) == "ParticleDistribution":
                        properties.initial_concentration = _text(sub)
        return properties

    def visit_Geometry(self, element: _Element, node: vc.Application) -> None:
        name: str = element.get("Name", default="unnamed")
        dim = int(element.get("Dimension", default="0"))
        geometry = vcg.Geometry(name=name, dim=dim)
        node.geometry = geometry
        self.generic_visit_children(element, geometry)

    def visit_Extent(self, element: _Element, node: vcg.Geometry) -> None:
        X = float(element.get("X", default="1"))
        Y = float(element.get("Y", default="1"))
        Z = float(element.get("Z", default="1"))
        node.extent = (X, Y, Z)

    def visit_Origin(self, element: _Element, node: vcg.Geometry) -> None:
        X = float(element.get("X", default="1"))
        Y = float(element.get("Y", default="1"))
        Z = float(element.get("Z", default="1"))
        node.origin = (X, Y, Z)

    def visit_Image(self, element: _Element, node: vcg.Geometry) -> None:
        image_name: str = element.get("Name", default="unnamed")
        # parse child elements
        image_size: tuple[int, int, int] = (1, 1, 1)
        compressed_size: int = -1
        compressed_content: str = ""
        pixel_classes: list[vcg.PixelClass] = []
        for image_child in element:
            if strip_namespace(image_child.tag) == "ImageData":
                X = int(image_child.get("X", default="1"))
                Y = int(image_child.get("Y", default="1"))
                Z = int(image_child.get("Z", default="1"))
                image_size = (X, Y, Z)
                compressed_size = int(image_child.get("CompressedSize", default="0"))
                compressed_content = image_child.text or ""
            elif strip_namespace(image_child.tag) == "PixelClass":
                # read attributes Name and ImagePixelValue
                name = image_child.get("Name", default="unnamed")
                pixel_value = int(image_child.get("ImagePixelValue", default="0"))
                pixel_class = vcg.PixelClass(name=name, pixel_value=pixel_value)
                pixel_classes.append(pixel_class)
        image = vcg.Image(
            name=image_name,
            size=image_size,
            uncompressed_size=compressed_size,
            compressed_content=compressed_content,
            pixel_classes=pixel_classes,
        )
        node.image = image

    def visit_SubVolume(self, element: _Element, node: vcg.Geometry) -> None:
        name: str = element.get("Name", default="unnamed")
        handle: int = int(element.get("Handle", default="-1"))
        type_str: str = element.get("Type", default="Analytical")
        image_pixel_str: str | None = element.get("ImagePixelValue", default=None)
        image_pixel_value: int | None = None if image_pixel_str is None else int(image_pixel_str)
        switch = {
            "Analytical": vcg.SubVolumeType.analytic,
            "CSG": vcg.SubVolumeType.csg,
            "Image": vcg.SubVolumeType.image,
            "Compartmental": vcg.SubVolumeType.compartmental,
        }
        subvolume_type = switch.get(type_str, vcg.SubVolumeType.analytic)
        subvolume = vcg.SubVolume(
            name=name, handle=handle, subvolume_type=subvolume_type, image_pixel_value=image_pixel_value
        )
        node.subvolumes.append(subvolume)
        self.generic_visit_children(element, subvolume)

    def visit_AnalyticExpression(self, element: _Element, node: vcg.SubVolume) -> None:
        expr: str | None = element.text
        node.analytic_expr = expr

    def visit_SurfaceClass(self, element: _Element, node: vcg.Geometry) -> None:
        name: str = element.get("Name", default="unnamed")
        subvolume_ref_1: str = element.get("SubVolume1Ref", default="unknown")
        subvolume_ref_2: str = element.get("SubVolume2Ref", default="unknown")
        surface_class = vcg.SurfaceClass(name=name, subvolume_ref_1=subvolume_ref_1, subvolume_ref_2=subvolume_ref_2)
        node.surface_classes.append(surface_class)

    def visit_FeatureMapping(self, element: _Element, node: vc.Application) -> None:
        compartment_name: str = element.get("Feature", default="unknown")
        geometry_class_name: str = element.get("GeometryClass", default="unknown")
        vol_per_unit_vol: float = float(element.get("VolumePerUnitVolume", default="1.0"))
        size_exp: str = element.get("Size", default="1.01")
        mapping = vc.CompartmentMapping(
            compartment_name=compartment_name,
            geometry_class_name=geometry_class_name,
            unit_size_0=vol_per_unit_vol,
            size_exp=size_exp,
        )
        node.compartment_mappings.append(mapping)
        self.generic_visit_children(element, mapping)

    def visit_MembraneMapping(self, element: _Element, node: vc.Application) -> None:
        compartment_name: str = element.get("Membrane", default="unknown")
        geometry_class_name: str = element.get("GeometryClass", default="unknown")
        area_per_unit_area: float = float(element.get("AreaPerUnitArea", default="1.0"))
        size: str = element.get("Size", default="1.0")
        mapping = vc.CompartmentMapping(
            compartment_name=compartment_name,
            geometry_class_name=geometry_class_name,
            unit_size_0=area_per_unit_area,
            size_exp=size,
            calculate_voltage=element.get("CalculateVoltage", default="false").lower() == "true",
            specific_capacitance=float_or_formula(element.get("SpecificCapacitance", default="0.1")),
            initial_voltage=float_or_formula(element.get("InitialVoltage", default="0.0")),
        )
        node.compartment_mappings.append(mapping)
        self.generic_visit_children(element, mapping)

    def visit_BoundariesTypes(self, element: _Element, node: vc.CompartmentMapping) -> None:
        switch = {"Flux": vc.BoundaryType.flux, "Value": vc.BoundaryType.value}
        Xm: vc.BoundaryType = switch[element.get("Xm", default="Flux")]
        Xp: vc.BoundaryType = switch[element.get("Xp", default="Flux")]
        Ym: vc.BoundaryType = switch[element.get("Ym", default="Flux")]
        Yp: vc.BoundaryType = switch[element.get("Yp", default="Flux")]
        Zm: vc.BoundaryType = switch[element.get("Zm", default="Flux")]
        Zp: vc.BoundaryType = switch[element.get("Zp", default="Flux")]
        node.boundary_types = [Xm, Xp, Ym, Yp, Zm, Zp]

    def visit_LocalizedCompoundSpec(self, element: _Element, node: vc.Application) -> None:
        species_name: str = element.get("LocalizedCompoundRef", default="unnamed")
        species_mapping = vc.SpeciesMapping(
            species_name=species_name,
            force_constant=element.get("ForceConstant") == "true",
            well_mixed=element.get("WellMixed") == "true",
            force_continuous=element.get("ForceContinuous") == "true",
        )
        node.species_mappings.append(species_mapping)
        self.generic_visit_children(element, species_mapping)

    def visit_InitialConcentration(self, element: _Element, node: vc.SpeciesMapping) -> None:
        text: str = element.text or "0"
        value: str | float = float_or_formula(text)
        node.init_conc = value

    def visit_InitialCount(self, element: _Element, node: vc.SpeciesMapping) -> None:
        text: str = element.text or "0"
        value: str | float = float_or_formula(text)
        node.init_count = value

    def visit_Boundaries(self, element: _Element, node: vc.SpeciesMapping) -> None:
        parent = element.getparent()
        if parent is not None and strip_namespace(parent.tag) == "LocalizedCompoundSpec":
            Xm: str | float | None = float_or_formula_or_none(element.get("Xm", default=None))
            Xp: str | float | None = float_or_formula_or_none(element.get("Xp", default=None))
            Ym: str | float | None = float_or_formula_or_none(element.get("Ym", default=None))
            Yp: str | float | None = float_or_formula_or_none(element.get("Yp", default=None))
            Zm: str | float | None = float_or_formula_or_none(element.get("Zm", default=None))
            Zp: str | float | None = float_or_formula_or_none(element.get("Zp", default=None))
            node.boundary_values = [Xm, Xp, Ym, Yp, Zm, Zp]

    def visit_ReactionSpec(self, element: _Element, node: vc.Application) -> None:
        reaction_name: str = element.get("ReactionStepRef", default="unnamed")
        included: bool = element.get("ReactionMapping", default="included").lower() == "included"
        reaction_mapping = vc.ReactionMapping(reaction_name=reaction_name, included=included)
        node.reaction_mappings.append(reaction_mapping)

    def visit_Diffusion(self, element: _Element, node: vc.SpeciesMapping) -> None:
        parent = element.getparent()
        if parent is not None and strip_namespace(parent.tag) == "LocalizedCompoundSpec":
            text: str = element.text or "0"
            value: str | float = float_or_formula(text)
            node.diff_coef = value

    def visit_Velocity(self, element: _Element, node: vc.SpeciesMapping) -> None:
        parent = element.getparent()
        if parent is None or strip_namespace(parent.tag) != "LocalizedCompoundSpec":
            return
        values: list[float | str] = [float_or_formula(element.get(dim, default="0.0")) for dim in ["X", "Y", "Z"]]
        node.velocity_x, node.velocity_y, node.velocity_z = tuple(values)


class PrintVisitor(XMLVisitor):
    def visit_root(self, element: _Element, node: vc.VcmlNode) -> None:
        print(f"Visiting root: {element.tag}")
        self.generic_visit_children(element, node)

    def visit_child(self, element: _Element, node: vc.VcmlNode) -> None:
        print(f"Visiting child: {element.tag}")
        self.generic_visit_children(element, node)
