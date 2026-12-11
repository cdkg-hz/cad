"""Inspect length declarations in the parsed STEP representation contexts."""
import math

from OCP.STEPConstruct import STEPConstruct_UnitContext
from OCP.StepBasic import (
    StepBasic_ConversionBasedUnitAndLengthUnit,
    StepBasic_LengthUnit,
    StepBasic_SiUnitAndLengthUnit,
)
from OCP.StepData import StepData_Factors
from OCP.StepRepr import StepRepr_GlobalUnitAssignedContext, StepRepr_Representation
from OCP.StepShape import StepShape_ShapeRepresentation


# OCCT's system length unit is expressed in millimetres.
SYSTEM_LENGTH_MM = 1.0
UNIT_MESSAGES = {
    'missing': 'STEP 几何表示缺少明确的长度单位，不能自动放行，请核查原模型并重新导出。',
    'mixed': 'STEP 几何表示声明了不同的长度单位，不能自动放行，请核查原模型并统一单位。',
    'unresolved': 'STEP 长度单位或换算依据无法确认，不能自动放行，请核查原模型并重新导出。',
}


def _si_length(unit):
    name = unit.Name().name.removeprefix('StepBasic_sun')
    prefix = unit.Prefix().name.removeprefix('StepBasic_sp') if unit.HasPrefix() else ''
    prefix_token = f'.{prefix.upper()}.' if prefix else '$'
    syntax = f'SI_UNIT({prefix_token},.{name.upper()}.)'
    # Only metre and its SI prefixes constitute a declared SI length unit.
    scale = None
    if name == 'Metre':
        scale = 1000 * (STEPConstruct_UnitContext.ConvertSiPrefix_s(unit.Prefix()) if prefix else 1)
    return (prefix + name).lower(), syntax, scale


def _length_declaration(unit):
    """Return the declaration and the OCCT conversion factor, if verified."""
    expected = None
    conversion_evidence = None
    if isinstance(unit, StepBasic_SiUnitAndLengthUnit):
        declaration, raw, expected = _si_length(unit)
    elif isinstance(unit, StepBasic_ConversionBasedUnitAndLengthUnit):
        name = unit.Name()
        declaration = name.ToCString() if name is not None else ''
        raw = f"CONVERSION_BASED_UNIT({declaration!r})"
        # A name alone does not verify the physical scale in its declaration.
        if declaration.strip().casefold() in {'in', 'inch', 'inches'}:
            expected = 25.4
        conversion = unit.ConversionFactor()
        base = conversion.UnitComponent().NamedUnit() if conversion is not None else None
        if isinstance(base, StepBasic_SiUnitAndLengthUnit):
            base_name, base_syntax, base_scale = _si_length(base)
            value = conversion.ValueComponent()
            conversion_evidence = dict(value=value if math.isfinite(value) else None,
                                       unit=base_name, syntax=base_syntax)
            if base_scale is None:
                expected = None
        else:
            expected = None
    elif isinstance(unit, StepBasic_LengthUnit):
        declaration = 'LENGTH_UNIT'
        raw = declaration
    else:
        return None
    factors = STEPConstruct_UnitContext()
    scale = None
    if expected is not None and factors.ComputeFactors(unit, StepData_Factors()) == 0 and factors.LengthDone():
        value = factors.LengthFactor()
        if math.isclose(value, expected, rel_tol=1e-10, abs_tol=0):
            scale = value
    result = dict(declaration=declaration, syntax=raw, scale_to_mm=scale)
    if conversion_evidence is not None:
        result['conversion_factor'] = conversion_evidence
    return result


def inspect_source_units(reader):
    """Verify every shape context before transfer can fall back to a default."""
    model = reader.StepModel()
    contexts = {}
    context_indices = {}
    for index in range(1, model.NbEntities() + 1):
        entity = model.Value(index)
        if isinstance(entity, StepRepr_Representation):
            context = entity.ContextOfItems()
            geometric = hasattr(context, 'CoordinateSpaceDimension') and context.CoordinateSpaceDimension() == 3
            if geometric or isinstance(entity, StepShape_ShapeRepresentation):
                contexts.setdefault(context, []).append(index)
        elif isinstance(entity, StepRepr_GlobalUnitAssignedContext) or hasattr(entity, 'CoordinateSpaceDimension'):
            context_indices[entity] = index

    evidence = []
    for context, representations in contexts.items():
        assigned = (context.GlobalUnitAssignedContext() if hasattr(context, 'GlobalUnitAssignedContext') else
                    context if isinstance(context, StepRepr_GlobalUnitAssignedContext) else None)
        declarations = []
        malformed = False
        if assigned is not None and assigned.Units() is not None:
            for index in range(1, assigned.NbUnits() + 1):
                unit = assigned.UnitsValue(index)
                malformed |= unit is None
                if declaration := _length_declaration(unit):
                    declarations.append(declaration)
        if malformed or len(declarations) > 1 or any(d['scale_to_mm'] is None for d in declarations):
            status = 'unresolved'
        else:
            status = 'verified' if declarations else 'missing'
        evidence.append(dict(entity_index=context_indices.get(context),
                             representation_entity_indices=representations,
                             status=status, declarations=declarations))

    declarations = [d for row in evidence for d in row['declarations']]
    scales = {d['scale_to_mm'] for d in declarations if d['scale_to_mm'] is not None}
    different_scales = len(scales) > 1 and not math.isclose(min(scales), max(scales), rel_tol=1e-10, abs_tol=0)
    if different_scales:
        status = 'mixed'
    elif any(row['status'] == 'unresolved' for row in evidence):
        status = 'unresolved'
    elif not evidence or any(row['status'] == 'missing' for row in evidence):
        status = 'missing'
    else:
        status = 'verified'
    verified = status == 'verified'
    return dict(status=status,
                declared_units=list(dict.fromkeys(d['declaration'] for d in declarations)),
                normalized_unit='mm', scale_to_mm=min(scales) if verified else None,
                basis='occt-step-representation-context', contexts=evidence,
                automatic_release_allowed=verified, reason=UNIT_MESSAGES.get(status, ''))
