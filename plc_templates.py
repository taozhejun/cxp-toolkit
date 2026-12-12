"""Full multi-model native-template generation for CP1E, CP1H, CP2E and CJ2M.

Preserves target template Config, FBMemory, IOTable, UnitSetup and
ProgramCheckOptions verbatim while unlocking full ladder instructions,
W/H/A/CIO/D/E addressing, symbols, subroutines, interrupts, CP1H TCSettingBinary,
and unified ST/Ladder function blocks gated by model_capabilities + memory_map.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from cxp_serializer import extract_template_info
from model_capabilities import check_source, check_spec, require_compatible

SUPPORTED = {
    ('CJ2M', 'CPU35'),
    ('CP1E', 'N40'), ('CP1E', 'N60'),
    ('CP1H', 'X'), ('CP1H', 'XA'), ('CP1H', 'Y'),
    ('CP2E', 'E'), ('CP2E', 'S'), ('CP2E-N', 'N'),
}


def build_from_template(spec: dict, path: Path | str, render_rung=None, render_empty=None,
                        instructions_for=None, *, base_dir: Path | None = None,
                        use_kbase: bool = False):
    """Build a complete project directly onto an onboarded native template .cxp."""
    from generate_cxp import build_unified, infer_tc_binary, rung_instructions, validate_spec_with_warnings

    path = Path(path)
    original = path.read_bytes()
    tpl = extract_template_info(original)
    if (tpl['plc'], tpl['cpu']) not in SUPPORTED:
        raise ValueError(f'Template device/CPU {tpl["plc"]}/{tpl["cpu"]} has not been onboarded')

    model = tpl['model']
    validated, warnings = validate_spec_with_warnings(spec, model=model)
    inferred_binary = infer_tc_binary(validated)
    effective_binary = inferred_binary if inferred_binary is not None else tpl['tc_binary']

    instr_fn = instructions_for or rung_instructions
    capability_report = check_spec(
        validated, model, instr_fn, binary=effective_binary, use_kbase=use_kbase,
    )
    require_compatible(capability_report)

    project_bytes, meta = build_unified(validated, template_bytes=original, base_dir=base_dir)
    # Run post-serialization source check (catches FB VAR_IN_OUT / STRING / LREAL restrictions too).
    source_check = check_source(project_bytes, model=model, use_kbase=False)
    require_compatible(source_check)

    return project_bytes, {
        'plc': tpl['plc'],
        'cpu': tpl['cpu'],
        'model': model,
        'network': tpl['network'],
        'template': str(path.resolve()),
        'template_sha256': hashlib.sha256(original).hexdigest(),
        'device_config_preserved': True,
        'native_template_preserved': True,
        'tc_binary': effective_binary,
        'function_block_count': meta['function_block_count'],
        'fb_instance_count': meta['fb_instance_count'],
        'warnings': meta.get('warnings', warnings),
        'support_scope': 'Full model-capability & memory-map gated ladder + FB generation on native template',
        'capability_preflight': capability_report,
        'source_preflight': source_check,
    }
