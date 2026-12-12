"""Generate an ST function block from a JSON-declared interface.

Note: For clean multi-FB, multi-instance, or mixed ladder+FB projects without
legacy demo definitions, prefer fb_projects.py / generate_cxp.py / run_generate.py.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
if (ROOT / '.deps').is_dir():
    sys.path.insert(0, str(ROOT / '.deps'))
from cxp_project_codec import pack, unpack
from cxp_serializer import FB_TYPE_CODES
from memory_map import (
    DEFAULT_MODEL,
    is_word_address,
    validate_bit_address,
    validate_contact_address,
    word_span,
)
from generate_fb_st_while_repeat import build_while_repeat

NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,31}')
KEYWORDS = {
    'and', 'or', 'xor', 'not', 'if', 'then', 'else', 'elsif', 'end_if',
    'case', 'of', 'end_case', 'for', 'to', 'do', 'end_for', 'while',
    'end_while', 'repeat', 'until', 'end_repeat', 'exit', 'true', 'false',
    'step', 'return', 'var', 'var_input', 'var_output', 'var_in_out', 'end_var',
    'mod', 'by', 'at', 'retain',
}


def prose(value, label, *, allow_empty: bool = False):
    if not isinstance(value, str):
        raise ValueError(f'{label} must be a string')
    if not allow_empty and not value.strip():
        raise ValueError(f'{label} must be a nonempty string')
    if any(c in value for c in '";\r\n') or any(ord(c) < 32 for c in value):
        raise ValueError(f'{label} cannot contain quotes, semicolons or line breaks')
    value.encode('gbk')
    return value


def validate_fb_binding_address(address: str, var_type: str, direction: str,
                                *, model: str | None = None, array_size: int = 0) -> None:
    """Validate an external PLC address bound to an FB input, output, or inout parameter."""
    writable = direction in ('outputs', 'inouts')
    if var_type == 'BOOL':
        if writable:
            validate_bit_address(address, model=model, writable=True)
        else:
            validate_contact_address(address, model=model)
        return
    if var_type in ('TIMER', 'COUNTER'):
        raise ValueError(f'{var_type} variables are internal-only and cannot bind to external pins')
    _, _, elem_words = FB_TYPE_CODES[var_type]
    total_words = max(1, elem_words) * (array_size if array_size > 0 else 1)
    if not is_word_address(address, model=model, writable=writable):
        raise ValueError(
            f'{var_type} parameter requires a valid {"writable " if writable else ""}word address '
            f'(D/W/H/A/CIO/EM), got {address!r}'
        )
    word_span(address, total_words, model=model, writable=writable)


def variable(entry, direction, kind='MIXED', *, require_address: bool = True, model: str | None = None):
    if not isinstance(entry, dict):
        raise ValueError(f'{direction} entries must be objects')
    optional = {'comment', 'array_size', 'retain', 'initial'}
    if direction == 'locals':
        required = {'name', 'type'}
        allowed = required | optional
    else:
        required = {'name', 'type'} | ({'address'} if require_address else set())
        allowed = required | optional | {'address'}
    if not required <= set(entry) or set(entry) - allowed:
        raise ValueError(f'{direction} entries require {sorted(required)} (optional: {sorted(allowed - required)})')
    name = entry['name']
    if not isinstance(name, str) or not NAME.fullmatch(name) or name.casefold() in KEYWORDS:
        raise ValueError(f'Invalid or reserved variable name: {name!r}')
    vtype = entry['type']
    if vtype not in FB_TYPE_CODES:
        raise ValueError(f'Unsupported FB variable type: {vtype!r}; supported: {sorted(FB_TYPE_CODES)}')
    if kind != 'MIXED' and vtype != kind:
        raise ValueError(f'Variable type {vtype!r} does not match interface kind {kind!r}')
    if direction != 'locals' and vtype in ('TIMER', 'COUNTER'):
        raise ValueError(f'{vtype} is only allowed in locals, not {direction}')
    arr_size = entry.get('array_size', 0)
    if type(arr_size) is not int or not 0 <= arr_size <= 1024:
        raise ValueError('array_size must be an integer from 0 through 1024')
    if 'retain' in entry and type(entry['retain']) is not bool:
        raise ValueError('retain must be Boolean')
    if direction != 'locals' and 'address' in entry and entry['address'] is not None:
        validate_fb_binding_address(entry['address'], vtype, direction, model=model, array_size=arr_size)
    prose(entry.get('comment', ''), 'Variable comment', allow_empty=True)
    return entry


def load_interface(path, *, model: str | None = None):
    path = Path(path)
    spec = json.loads(path.read_text(encoding='utf-8-sig'))
    allowed_top = {'comment', 'source', 'inputs', 'outputs', 'inouts', 'locals', 'storage_words', 'enable_address'}
    if not isinstance(spec, dict) or not {'comment', 'source', 'inputs', 'outputs'} <= set(spec) or set(spec) - allowed_top:
        raise ValueError('Expected comment, source, inputs, outputs and optional inouts/locals/storage_words/enable_address')
    prose(spec['comment'], 'Comment')
    if not isinstance(spec['source'], str) or not spec['source']:
        raise ValueError('source must be a UTF-8 ST file path relative to the interface file')
    groups = {}
    for direction in ('inputs', 'outputs', 'inouts', 'locals'):
        entries = spec.get(direction, [])
        if not isinstance(entries, list):
            raise ValueError(f'{direction} must be a list')
        limit = 256 if direction == 'locals' else 128
        if len(entries) > limit:
            raise ValueError(f'{direction} supports at most {limit} entries')
        for entry in entries:
            if not isinstance(entry, dict) or entry.get('type') not in FB_TYPE_CODES:
                raise ValueError(f'Unsupported FB variable type in {direction}')
        groups[direction] = entries
    if not groups['inputs'] and not groups['outputs'] and not groups['inouts']:
        raise ValueError('FB interface requires at least one parameter')
    types = {entry['type'] for entries in groups.values() for entry in entries}
    kind = next(iter(types)) if len(types) == 1 else 'MIXED'
    for direction, entries in groups.items():
        for entry in entries:
            variable(entry, direction, kind, require_address=(direction != 'locals'), model=model)
    names = [entry['name'].casefold() for entries in groups.values() for entry in entries]
    if len(set(names)) != len(names):
        raise ValueError('Variable names must be unique, ignoring case')
    addresses = [entry['address'] for direction in ('inputs', 'outputs', 'inouts') for entry in groups[direction]]
    if len(set(addresses)) != len(addresses):
        raise ValueError('Parameter addresses must be unique')
    validate_enable(spec.get('enable_address'), addresses, model=model)
    allocation_words(groups, kind, spec.get('storage_words'))
    source_path = (path.parent / spec['source']).resolve()
    source = source_path.read_text(encoding='utf-8-sig').replace('\r\n', '\n').replace('\r', '\n').rstrip() + '\n'
    if not source.strip() or '$?St$Bk?_#' in source or any(ord(c) < 32 and c not in '\n\t' for c in source):
        raise ValueError('Empty source, reserved block delimiter or control character')
    return spec, groups, kind, source, source_path


def replace_rung(text, rung):
    pattern = re.compile(r'^      R\[\d+\]:=\r\n.*?(?=^      R\[|^     END;)', re.M | re.S)
    matches = [m for m in pattern.finditer(text) if '\x11FBCALL\x11boolpair\x11' in m.group()]
    if len(matches) != 1:
        raise ValueError('Expected one BoolPair call')
    match = matches[0]
    return text[:match.start()] + rung + text[match.end():]


def estimate_minimum_words(groups: dict) -> int:
    """Compute a conservative lower bound on FB instance word usage across all types."""
    bool_count = 0
    word_count = 0
    for entries in groups.values():
        for entry in entries:
            arr = entry.get('array_size', 0)
            mult = arr if arr > 0 else 1
            vtype = entry['type']
            if vtype == 'BOOL':
                bool_count += mult
            elif vtype in ('TIMER', 'COUNTER'):
                continue
            else:
                _, _, elem_words = FB_TYPE_CODES[vtype]
                word_count += max(1, elem_words) * mult
    return max(1, word_count + (bool_count + 15) // 16)


def allocation_words(groups, kind='MIXED', requested=None, *, max_words: int = 894, allow_auto: bool = False):
    minimum = estimate_minimum_words(groups)
    if requested is None:
        if allow_auto:
            return 0
        if kind == 'MIXED':
            # Still compute a safe non-zero candidate if called from legacy APIs unless explicit required
            return minimum
        return minimum
    if requested == 0 and allow_auto:
        return 0
    if type(requested) is not int or not minimum <= requested <= max_words:
        raise ValueError(f'storage_words must be an integer from {minimum} through {max_words}')
    return requested


def validate_enable(address, bindings, *, model: str | None = None, allow_shared: bool = False):
    if address is not None and address != 'P_On':
        validate_contact_address(address, model=model)
        if not allow_shared and address in bindings:
            raise ValueError('EN address must not overlap a parameter binding')


def build(template, groups, kind, st_source, comment, storage_words=None, enable_address=None):
    """Legacy BoolPair-alongside-BoolPass builder retained for check_examples.py / test_model_fb.py."""
    for direction in ('inputs', 'outputs', 'locals'):
        for entry in groups.get(direction, []):
            variable(entry, direction, kind)
    if len(groups.get('inputs', [])) < 1 or len(groups.get('outputs', [])) < 1:
        raise ValueError('At least one input and one output are required')
    addresses = [entry['address'] for direction in ('inputs', 'outputs') for entry in groups[direction]]
    if len(set(addresses)) != len(addresses):
        raise ValueError('Parameter addresses must be unique')
    validate_enable(enable_address, addresses)
    words = allocation_words(groups, kind, storage_words)
    text = build_while_repeat(template).decode('gbk')
    retained = set(re.findall(r'(?m)^     ,([^,\r\n]+),[A-Z]+,', text)) - {'D200', 'D201', 'D210', 'D211'}
    if retained.intersection(addresses + ([enable_address] if enable_address is not None else [])):
        raise ValueError('Binding overlaps retained symbol addresses')
    a = text.index('  FunctionBlockWrapper[1]:=')
    b = text.index(' Programs:=', a)
    block = text[a:b]
    rows = []
    for direction, code in (('inputs', 1), ('outputs', 2), ('inouts', 4), ('locals', 0)):
        for entry in groups.get(direction, []):
            tcode, default_init, _ = FB_TYPE_CODES[entry['type']]
            arr = entry.get('array_size', 0)
            init = '' if entry['type'] in ('TIMER', 'COUNTER') or direction == 'inouts' else str(entry.get('initial', default_init))
            retain = 1 if entry.get('retain', False) else 0
            rows.append(f"      {code},{entry['name']},{tcode},,{arr},{init},{retain},{entry.get('comment', '')},0,;\r\n")
    pattern = re.compile(r'(     PouVarList:=\r\n     BEGIN_LIST_\$#\[900\]\r\n).*?(     END_LIST_\$#\[900\];)', re.S)
    block, count = pattern.subn(lambda m: m[1] + ''.join(rows) + m[2], block)
    if count != 1:
        raise ValueError('Expected one parameter table')
    total_vars = sum(len(groups.get(d, [])) for d in ('inputs', 'outputs', 'inouts', 'locals'))
    block = re.sub(r'PouVarCount:=\d+;', f'PouVarCount:={total_vars};', block)
    pattern = r'(STBodyText:=\r\n\$\?St\$Bk\?_#\[901\]\r\n).*?(\$\?St\$Bk\?_#\[901\])'
    block, n = re.subn(pattern, lambda m: m[1] + st_source.replace('\n', '\r\n') + m[2], block, flags=re.S)
    if n != 1:
        raise ValueError('Expected one ST body')
    block = re.sub(r'(?:Comment|FBSpecification):="[^"\r\n]*";', lambda m: m[0].split(':=', 1)[0] + ':="' + comment + '";', block)
    text = text[:a] + block + text[b:]

    pins = []
    for direction, opcode, terminator, entries in (
            ('inputs', 'FB_INPUT', 10, groups['inputs'] + groups.get('inouts', [])),
            ('outputs', 'FB_OUTPUT', 11, groups['outputs'])):
        for i, entry in enumerate(entries):
            index = len(pins) + 2
            pins.append(f'       [{index}]:="{1 if direction == "inputs" else 4}\x11{i + 2}\x118\x111\x111\x11{opcode}\x11{entry["address"]}\x11{terminator}";\r\n'
                        f'       AtCom[{index}]:="{entry.get("comment", "")}";\r\n')
    rung = ('      R[2]:=\r\n      BEGIN\r\n'
            f'       Com:="{comment}";\r\n'
            '       Flags:="0,0";\r\n       FBversion:="2026/11/12 00:00:01";\r\n'
            f'       HasRCmts:=1;\r\n       TotEl:={3 + len(pins)};\r\n'
            f'       [0]:="0\x111\x111\x111\x111\x11LD\x11{enable_address if enable_address is not None else "P_On"}\x111";\r\n'
            f'       AtCom[0]:="{"功能块EN使能 ON执行 OFF停用" if enable_address is not None else ""}";\r\n'
            '       [1]:="2\x110\x117\x111\x111\x11FBCALL\x11boolpair\x119";\r\n       AtCom[1]:="";\r\n'
            + ''.join(pins)
            + f'       [{2 + len(pins)}]:="1\x111\x113";\r\n'
            + f'       AtCom[{2 + len(pins)}]:="";\r\n'
            + '       UCmts[0]:="";\r\n      END;\r\n')
    text = replace_rung(text, rung)
    table = re.compile(r'(    BEGIN_LIST_\$#\[231\]\r\n)(.*?)(    END_LIST_\$#\[231\];\r\n    VariableCount:=)(\d+)(;)', re.S)

    def symbols(match):
        rows = [line for line in match[2].splitlines(keepends=True)
                if not re.match(r'^     ,(D200|D201|D210|D211),', line)]
        for direction in ('inputs', 'outputs', 'inouts'):
            for entry in groups.get(direction, []):
                rows.append(f"     ,{entry['address']},{entry['type']},,,,{entry.get('comment', '')};\r\n")
        if enable_address is not None:
            rows.append(f'     ,{enable_address},BOOL,,,,功能块EN使能 ON执行 OFF停用;\r\n')
        return match[1] + ''.join(rows) + match[3] + str(len(rows)) + match[5]

    text, n = table.subn(symbols, text)
    if n != 1:
        raise ValueError('Expected one symbol table')
    text, n = re.subn(r'BR3:="H514,\d+";', f'BR3:="H514,{words}";', text)
    if n != 1:
        raise ValueError('Expected one instance allocation')
    if text.count('\x11FB_INPUT\x11') != len(groups['inputs']) + len(groups.get('inouts', [])) + 2 or text.count('\x11FB_OUTPUT\x11') != len(groups['outputs']) + 2:
        raise ValueError('Unexpected FB call pin count')
    return text.encode('gbk')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--interface', type=Path, required=True, help='JSON interface declaration')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--force', '--overwrite', dest='force', action='store_true')
    args = parser.parse_args()
    spec, groups, kind, st_source, source_path = load_interface(args.interface)
    source = build((ROOT / 'generated/FB_DEMO.cxp').read_bytes(), groups, kind, st_source, spec['comment'], spec.get('storage_words'), spec.get('enable_address'))
    encoded = pack(source)
    if unpack(encoded) != source:
        raise ValueError('Encoding round-trip failed')
    paths = [args.output, args.output.with_suffix('.source.txt'), args.output.with_suffix('.validation.json')]
    if not args.force and any(path.exists() for path in paths):
        raise FileExistsError('Output or sidecar already exists (pass --force to overwrite)')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    paths[0].write_bytes(encoded)
    paths[1].write_bytes(source)
    paths[2].write_text(json.dumps(dict(
        content_roundtrip=True, interface_file=str(args.interface.resolve()),
        source_file=str(source_path), data_type=kind,
        inputs=groups['inputs'], outputs=groups['outputs'], locals=groups['locals'],
        enable_address=spec.get('enable_address'),
        storage_words=allocation_words(groups, kind, spec.get('storage_words')),
        sha256=hashlib.sha256(encoded).hexdigest(), application_compile_verified=False,
        logic_verified_by_user=False,
    ), ensure_ascii=False, indent=2), encoding='utf-8')
    print(args.output)


if __name__ == '__main__':
    main()
