"""CP1H/CP2E FB generation using native target templates cleanly.

Replaces the legacy Config-only string swap with full template transplanting so
CP1H/CP2E projects keep their own native FBMemory (T/C/H/Stack), IOTable, and
UnitSetup without leaking CJ2M binary structures.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import re

from cxp_serializer import transplant_into_template
from model_capabilities import check_source, require_compatible

FB_MODELS = {
    ('CP1H', 'X'), ('CP1H', 'XA'), ('CP1H', 'Y'),
    ('CP2E', 'E'), ('CP2E', 'S'), ('CP2E-N', 'N'),
}


def adapt_fb_source(source: bytes | str, template: bytes | Path | str, *,
                    allow_cj2m: bool = False):
    """Transplant FB definitions, instances, and programs onto a clean native template."""
    source_bytes = source.encode('gbk') if isinstance(source, str) else source
    template_path = Path(template) if isinstance(template, (str, Path)) else None
    template_bytes = template_path.read_bytes() if template_path is not None else template

    allowed = set(FB_MODELS)
    if allow_cj2m:
        allowed.add(('CJ2M', 'CPU35'))
    result_bytes, tpl = transplant_into_template(source_bytes, template_bytes, allow_models=allowed)
    capability_report = check_source(result_bytes)
    require_compatible(capability_report)
    return result_bytes, {
        'plc': tpl['plc'],
        'cpu': tpl['cpu'],
        'model': tpl['model'],
        'template': str(template_path.resolve()) if template_path else None,
        'template_sha256': hashlib.sha256(template_bytes).hexdigest(),
        'device_config_preserved': True,
        'native_template_preserved': True,
        'capability_preflight': capability_report,
        'scope': 'Clean native-template FB/ST serializer preserving target FBMemory/IOTable/Config',
        'limitations': [
            'Native compile and structural readback required before production use',
            'No PLC runtime, simulation, download or execution verification',
        ],
    }


def inspect_fb_source(source: bytes | str, groups: dict, st_source: str, storage_words: int):
    """Read back the serialized FB interface, ST body, calls and allocation."""
    from cxp_serializer import FB_CODE_TO_TYPE
    text = source.decode('gbk') if isinstance(source, bytes) else source
    definition = text.split('FBType:="FBST";', 1)[1].split(' Programs:=', 1)[0]
    rows = re.findall(
        r'^      ([0124]),(\w+),(\d+),,(\d+),[^,]*,\d+,([^,]*)(?:,0,)?;',
        definition, re.M,
    )
    actual = [(int(code), name, FB_CODE_TO_TYPE.get(int(kind), kind), comment)
              for code, name, kind, _arr, comment in rows]
    codes = {'inputs': 1, 'outputs': 2, 'inouts': 4, 'locals': 0}
    wanted = [(codes[direction], entry['name'], entry['type'], entry.get('comment', ''))
              for direction in ('inputs', 'outputs', 'inouts', 'locals')
              for entry in groups.get(direction, [])]
    if actual != wanted:
        raise ValueError(f'FB interface readback mismatch: {actual!r} != {wanted!r}')
    match = re.search(r'STBodyText:=\r?\n(\$\?St\$Bk\?_#\[\d+\])\r?\n(.*?)\1', definition, re.S)
    if not match or match[2] != st_source.replace('\n', '\r\n'):
        raise ValueError('ST body readback mismatch')
    call_text = '      R[' + text.rsplit('      R[', 1)[0].rsplit('      R[', 1)[1]
    calls = re.findall(r'FBCALL\x11boolpair\x11', call_text)
    if len(calls) != 1:
        raise ValueError(f'Expected one BoolPair call, found {len(calls)}')
    for direction, opcode in (('inputs', 'FB_INPUT'), ('outputs', 'FB_OUTPUT')):
        actual_addresses = re.findall(opcode + r'\x11([^\x11]+)\x11', call_text)
        wanted_addresses = [entry['address'] for entry in groups[direction]]
        if actual_addresses != wanted_addresses:
            raise ValueError(f'{direction} call binding readback mismatch: {actual_addresses} != {wanted_addresses}')
    allocation = re.findall(r'BR3:="H(\d+),(\d+)";', text)
    if allocation != [('512', '1'), ('513', '1'), ('514', str(storage_words))]:
        raise ValueError(f'FB instance allocation readback mismatch: {allocation}')
    call_text = text.split('FBCALL\x11boolpair\x11', 1)[1].split('      R[', 1)[0]
    inputs = re.findall(r'FB_INPUT\x11([^\x11]+)\x11', call_text)
    outputs = re.findall(r'FB_OUTPUT\x11([^\x11]+)\x11', call_text)
    enable_match = re.search(r'LD\x11([^\x11]+)\x111', '      R[' + text.rsplit('      R[', 1)[0].rsplit('      R[', 1)[1])
    if not enable_match:
        raise ValueError('FB enable binding readback missing')
    enable = enable_match[1]
    return dict(
        definition='BoolPair', interface=actual,
        st_sha256=hashlib.sha256(st_source.encode('utf-8')).hexdigest(),
        inputs=inputs, outputs=outputs, enable=enable,
        instances=[dict(base=int(base), words=int(words)) for base, words in allocation],
    )
