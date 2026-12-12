"""Generate OMRON CXP projects (ladder, multi-FB, or mixed) offline without GUI or COM.

Supports CJ2M/CPU35 directly and CP1E / CP1H / CP2E / CJ2M via --template.
Requires Python with dclimplode installed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from cxp_project_codec import pack, unpack
from memory_map import (
    DEFAULT_MODEL,
    format_mnemonic_operand,
    format_symbol_address,
    get_memory_profile,
    is_indirect_word,
    is_tc_address,
    is_word_address,
    normalize_model,
    validate_bit_address,
    validate_contact_address,
    validate_word_address,
    word_span as _mm_word_span,
)


def rung(index, instructions, comment, marker=None):
    marker = f'$?St$Bk?_#[{(marker if marker is not None else index) + 10}]'
    body = '\n'.join(instructions)
    return f'''      R[{index}]:=
      BEGIN
       Com:="{comment}";
       Flags:="1,0";
       FBversion:="";
       SL:=
{marker}
{body}
{marker}
       AtchCmts:=
       BEGIN
        CC:=0;
       END;
      END;
'''


def empty_rung(index, marker=None):
    return f'''      R[{index}]:=
      BEGIN
       Com:="";
       Flags:="1,0";
       FBversion:="";
       SL:="";
       AtchCmts:=
       BEGIN
        CC:=0;
       END;
      END;
'''


def validate_address(address, model=None, *, writable=False):
    """Validate a bit address (CIO/W/H/A/EM) for the target model."""
    validate_bit_address(address, model=model, writable=writable)


def validate_contact(address, model=None):
    """Validate a contact operand (system flag, T/C bit, or CIO/W/H/A/EM bit)."""
    validate_contact_address(address, model=model)


def dm(value, model=None):
    """Check whether value is a valid direct word address (D/W/H/A/CIO/EM) for model."""
    return is_word_address(value, model=model)


def indirect_word(value, model=None):
    return is_indirect_word(value, model=model)


def word_span(address, words, model=None, *, writable=False):
    return _mm_word_span(address, words, model=model, writable=writable)


def _fmt(operand):
    return format_mnemonic_operand(operand)


# Function code, input width, complete output width, numeric representation.
ARITHMETIC_SPECS = {
    '+': (400, 1, 1, 'binary'), '+L': (401, 2, 2, 'binary'),
    '+C': (402, 1, 1, 'binary'), '+CL': (403, 2, 2, 'binary'),
    '+B': (404, 1, 1, 'bcd'), '+BL': (405, 2, 2, 'bcd'),
    '+BC': (406, 1, 1, 'bcd'), '+BCL': (407, 2, 2, 'bcd'),
    '-': (410, 1, 1, 'binary'), '-L': (411, 2, 2, 'binary'),
    '-C': (412, 1, 1, 'binary'), '-CL': (413, 2, 2, 'binary'),
    '-B': (414, 1, 1, 'bcd'), '-BL': (415, 2, 2, 'bcd'),
    '-BC': (416, 1, 1, 'bcd'), '-BCL': (417, 2, 2, 'bcd'),
    '*': (420, 1, 2, 'binary'), '*L': (421, 2, 4, 'binary'),
    '*U': (422, 1, 2, 'binary'), '*UL': (423, 2, 4, 'binary'),
    '*B': (424, 1, 2, 'bcd'), '*BL': (425, 2, 4, 'bcd'),
    '/': (430, 1, 2, 'binary'), '/L': (431, 2, 4, 'binary'),
    '/U': (432, 1, 2, 'binary'), '/UL': (433, 2, 4, 'binary'),
    '/B': (434, 1, 2, 'bcd'), '/BL': (435, 2, 4, 'bcd'),
    '+F': (454, 2, 2, 'float'), '-F': (455, 2, 2, 'float'),
    '*F': (456, 2, 2, 'float'), '/F': (457, 2, 2, 'float'),
}
CARRY_ARITHMETIC = {'+C', '+CL', '-C', '-CL', '+BC', '+BCL', '-BC', '-BCL'}
SYMBOL_WORDS = {
    'WORD': 1, 'INT': 1, 'UINT': 1, 'DINT': 2, 'UDINT': 2, 'DWORD': 2,
    'LINT': 4, 'ULINT': 4, 'LWORD': 4, 'REAL': 2, 'LREAL': 4,
    'UINT_BCD': 1, 'UDINT_BCD': 2, 'ULINT_BCD': 4,
}

DATA_SPECS = {
    'MOVL': {'code': 498, 'kind': 'move', 'source_words': 2, 'destination_words': 2},
    'XFER': {'code': 70, 'kind': 'transfer'},
    'BSET': {'code': 71, 'kind': 'fill'},
    'XCHG': {'code': 73, 'kind': 'exchange', 'source_words': 1, 'destination_words': 1},
    'BIN': {'code': 23, 'kind': 'convert', 'source_words': 1, 'destination_words': 1,
            'source_types': ('UINT_BCD',), 'destination_types': ('UINT', 'INT')},
    'BCD': {'code': 24, 'kind': 'convert', 'source_words': 1, 'destination_words': 1,
            'source_types': ('UINT',), 'destination_types': ('UINT_BCD',)},
    'FLT': {'code': 452, 'kind': 'convert', 'source_words': 1, 'destination_words': 2,
            'source_types': ('INT',), 'destination_types': ('REAL',)},
    'FLTL': {'code': 453, 'kind': 'convert', 'source_words': 2, 'destination_words': 2,
             'source_types': ('DINT',), 'destination_types': ('REAL',)},
    'FIX': {'code': 450, 'kind': 'convert', 'source_words': 2, 'destination_words': 1,
            'source_types': ('REAL',), 'destination_types': ('INT',)},
    'FIXL': {'code': 451, 'kind': 'convert', 'source_words': 2, 'destination_words': 2,
             'source_types': ('REAL',), 'destination_types': ('DINT',)},
}

LOGIC_SPECS = {
    'ANDW': (34, 3), 'ORW': (35, 3), 'XORW': (36, 3), 'XNRW': (37, 3),
    'COM': (29, 1),
}
SHIFT_SPECS = {
    'ASL': (25, 'word', 'one'), 'ASR': (26, 'word', 'one'),
    'ROL': (27, 'word', 'one'), 'ROR': (28, 'word', 'one'),
    'RLNC': (574, 'word', 'one'), 'RRNC': (575, 'word', 'one'),
    'ASLL': (570, 'long', 'one'), 'ASRL': (571, 'long', 'one'),
    'SLD': (74, 'word', 'range'), 'SRD': (75, 'word', 'range'),
    'NSLL': (582, 'long', 'control'), 'NSRL': (583, 'long', 'control'),
    'NASL': (580, 'word', 'control'), 'NASR': (581, 'word', 'control'),
    'WSFT': (16, 'word', 'word_range'), 'ASFT': (17, 'word', 'async_range'),
}
CARRY_SHIFT = {'ROL', 'ROR'}

COMPARE_RELATIONS = ('>', '=', '<', '>=', '<=', '<>')
COMPARE_SUFFIXES = ('', 'L', 'S', 'SL', 'F')
COMPARE_SUFFIX_WORDS = {'': 1, 'S': 1, 'L': 2, 'SL': 2, 'F': 2}


def _is_word_const(value, *, words=1, signed=False, bcd=False):
    if not isinstance(value, str):
        return False
    digits = words * 4
    if bcd:
        return bool(re.fullmatch(r'#[0-9]{' + str(digits) + '}', value))
    if re.fullmatch(r'#[0-9A-Fa-f]{' + str(digits) + '}', value):
        return True
    if re.fullmatch(r'&(0|[1-9][0-9]*)', value):
        return int(value[1:]) < (1 << (16 * words))
    if signed and re.fullmatch(r'[+-](0|[1-9][0-9]*)', value):
        lo = -(1 << (16 * words - 1))
        hi = (1 << (16 * words - 1)) - 1
        return lo <= int(value) <= hi
    return False


def arithmetic_types(instruction):
    _, source_words, result_words, encoding = ARITHMETIC_SPECS[instruction]
    if encoding == 'bcd':
        types = {1: 'UINT_BCD', 2: 'UDINT_BCD', 4: 'ULINT_BCD'}
    elif encoding == 'float':
        types = {2: 'REAL'}
    elif instruction in ('*U', '*UL', '/U', '/UL'):
        types = {1: 'UINT', 2: 'UDINT', 4: 'ULINT'}
    else:
        types = {1: 'INT', 2: 'DINT', 4: 'LINT'}
    parts = 2 if instruction.startswith('/') and encoding != 'float' else 1
    return types[source_words], types[result_words // parts], parts


def validate_arithmetic_symbols(spec, declarations, model=None):
    instruction, (_, _, result_words, _) = arithmetic_spec(spec)
    source_type, result_type, parts = arithmetic_types(instruction)
    operands = [(spec['left'], source_type), (spec['right'], source_type)]
    dest_span = word_span(spec['destination'], result_words, model=model, writable=True)
    stride = result_words // parts
    operands.extend((dest_span[i * stride], result_type) for i in range(parts))
    for address, required in operands:
        declared = declarations.get(address)
        if declared is not None and declared != required:
            raise ValueError(f'{instruction} operand {address} declares {declared}, '
                             f'but the native instruction requires {required}')


def arithmetic_spec(spec):
    if not isinstance(spec, dict):
        raise ValueError('arithmetic must be an object')
    instruction = spec.get('instruction')
    if not isinstance(instruction, str) or instruction not in ARITHMETIC_SPECS:
        raise ValueError('Unsupported arithmetic instruction')
    required = {'instruction', 'left', 'right', 'destination'}
    if instruction in CARRY_ARITHMETIC:
        required.add('carry_in')
    if set(spec) != required:
        raise ValueError(f'{instruction} requires {sorted(required)}')
    if 'carry_in' in spec and (type(spec['carry_in']) is not int or spec['carry_in'] not in (0, 1)):
        raise ValueError('carry_in must be the integer 0 or 1')
    return instruction, ARITHMETIC_SPECS[instruction]


def arithmetic_instructions(spec, model=None):
    instruction, (code, source_words, result_words, encoding) = arithmetic_spec(spec)
    for field in ('left', 'right'):
        value = spec[field]
        if dm(value, model=model):
            word_span(value, source_words, model=model)
            continue
        valid = False
        if isinstance(value, str) and encoding != 'float':
            signed = encoding == 'binary' and instruction not in ('*U', '*UL', '/U', '/UL')
            valid = _is_word_const(value, words=source_words, signed=signed, bcd=(encoding == 'bcd'))
        if not valid:
            raise ValueError(f'Invalid {encoding} {source_words}-word {field} operand: {value!r}')
    word_span(spec['destination'], result_words, model=model, writable=True)
    instructions = []
    if instruction in CARRY_ARITHMETIC:
        instructions.append('STC(040)' if spec['carry_in'] else 'CLC(041)')
    return instructions + [
        f'{instruction}({code:03d}) {_fmt(spec["left"])} {_fmt(spec["right"])} {_fmt(spec["destination"])}'
    ]


def data_spec(spec):
    if not isinstance(spec, dict):
        raise ValueError('data must be an object')
    instruction = spec.get('instruction')
    if not isinstance(instruction, str) or instruction not in DATA_SPECS:
        raise ValueError('Unsupported data instruction')
    expected = {'instruction', 'source', 'destination'}
    if DATA_SPECS[instruction]['kind'] in ('transfer', 'fill'):
        expected.add('count')
    if set(spec) != expected:
        raise ValueError(f'{instruction} requires {sorted(expected)}')
    return instruction, DATA_SPECS[instruction]


def transfer_count(value):
    if not isinstance(value, str) or not re.fullmatch(r'#[0-9]{4}', value):
        raise ValueError('XFER/BSET count must be a four-digit BCD constant #0001-#2048')
    count = int(value[1:])
    if not 1 <= count <= 2048:
        raise ValueError('XFER/BSET count must be 1 through 2048 words')
    return count


def data_instructions(spec, model=None):
    instruction, definition = data_spec(spec)
    kind = definition['kind']
    source, destination = spec['source'], spec['destination']
    if kind == 'transfer':
        if not dm(source, model=model) or not dm(destination, model=model):
            raise ValueError('XFER source and destination must be valid word addresses')
        count = transfer_count(spec['count'])
        if set(word_span(source, count, model=model)) & set(word_span(destination, count, model=model, writable=True)):
            raise ValueError('XFER source and destination ranges overlap')
        return [f'XFER(070) {spec["count"]} {_fmt(source)} {_fmt(destination)}']
    if kind == 'fill':
        if not dm(destination, model=model):
            raise ValueError('BSET destination must be a valid word address')
        count = transfer_count(spec['count'])
        destination_words = word_span(destination, count, model=model, writable=True)
        if dm(source, model=model):
            if source in destination_words:
                raise ValueError('BSET source must be outside the filled range')
        elif not _is_word_const(source, words=1):
            raise ValueError('BSET source must be a word register, #0000-#FFFF or &0-&65535')
        return [f'BSET(071) {_fmt(source)} {_fmt(destination)} {_fmt(destination_words[-1])}']
    if not dm(source, model=model) or not dm(destination, model=model):
        raise ValueError(f'{instruction} source and destination must be valid word addresses')
    source_words = word_span(source, definition['source_words'], model=model,
                             writable=(kind == 'exchange'))
    destination_words = word_span(destination, definition['destination_words'], model=model, writable=True)
    if set(source_words) & set(destination_words):
        raise ValueError(f'{instruction} source and destination overlap')
    if kind == 'exchange' and source == destination:
        raise ValueError('XCHG requires two different addresses')
    return [f'{instruction}({definition["code"]:03d}) {_fmt(source)} {_fmt(destination)}']


def validate_data_symbols(spec, declarations, model=None):
    instruction, definition = data_spec(spec)
    kind = definition['kind']
    if kind == 'move':
        checks = [(spec['source'], 2), (spec['destination'], 2)]
    elif kind in ('transfer', 'fill'):
        checks = [(spec['destination'], 1)]
        if dm(spec['source'], model=model):
            checks.append((spec['source'], 1))
    elif kind == 'exchange':
        checks = [(spec['source'], 1), (spec['destination'], 1)]
    else:
        checks = [(spec['source'], definition['source_types']),
                  (spec['destination'], definition['destination_types'])]
    for address, required in checks:
        if not dm(address, model=model):
            continue
        declared = declarations.get(address)
        if declared is None:
            continue
        if isinstance(required, int):
            if SYMBOL_WORDS[declared] != required:
                raise ValueError(f'{instruction} operand {address} declares {declared}, '
                                 f'but the native instruction requires a {required}-word type')
        elif declared not in required:
            raise ValueError(f'{instruction} operand {address} declares {declared}, '
                             f'but the native instruction requires {" or ".join(required)}')


def data_destination_words(spec, model=None):
    instruction, definition = data_spec(spec)
    kind = definition['kind']
    if kind in ('transfer', 'fill'):
        return word_span(spec['destination'], transfer_count(spec['count']), model=model, writable=True)
    if kind == 'exchange':
        return [spec['source'], spec['destination']]
    return word_span(spec['destination'], definition['destination_words'], model=model, writable=True)


def logic_spec(spec):
    if not isinstance(spec, dict):
        raise ValueError('logic must be an object')
    instruction = spec.get('instruction')
    if not isinstance(instruction, str) or instruction not in LOGIC_SPECS:
        raise ValueError('Unsupported word logic instruction')
    code, operands = LOGIC_SPECS[instruction]
    expected = {'instruction', 'source'} if operands == 1 else {
        'instruction', 'source', 'second', 'destination'}
    if set(spec) != expected:
        raise ValueError(f'{instruction} requires {sorted(expected)}')
    return instruction, (code, operands)


def logic_instructions(spec, model=None):
    instruction, (code, operands) = logic_spec(spec)
    if operands == 1:
        validate_word_address(spec['source'], model=model, writable=True)
        return [f'{instruction}({code:03d}) {_fmt(spec["source"])}']
    for field in ('source', 'second'):
        if not dm(spec[field], model=model) and not _is_word_const(spec[field], words=1):
            raise ValueError(f'{instruction} {field} must be a word address or 16-bit constant')
    validate_word_address(spec['destination'], model=model, writable=True)
    return [f'{instruction}({code:03d}) {_fmt(spec["source"])} {_fmt(spec["second"])} {_fmt(spec["destination"])}']


def validate_logic_symbols(spec, declarations, model=None):
    instruction, (_, operands) = logic_spec(spec)
    fields = ('source',) if operands == 1 else ('source', 'second', 'destination')
    for field in fields:
        if not dm(spec[field], model=model):
            continue
        declared = declarations.get(spec[field])
        if declared is not None and SYMBOL_WORDS[declared] != 1:
            raise ValueError(f'{instruction} operand {spec[field]} declares {declared}, '
                             'but the native instruction requires a 1-word type')


def shift_spec(spec):
    if not isinstance(spec, dict):
        raise ValueError('shift must be an object')
    instruction = spec.get('instruction')
    if not isinstance(instruction, str) or instruction not in SHIFT_SPECS:
        raise ValueError('Unsupported shift instruction')
    code, width, mode = SHIFT_SPECS[instruction]
    expected = {'instruction'}
    if mode == 'async_range':
        expected |= {'control', 'start', 'end'}
    elif mode == 'word_range':
        expected |= {'source', 'start', 'end'}
    elif mode == 'range':
        expected |= {'source', 'end'}
    elif mode == 'control':
        expected |= {'source', 'control'}
    else:
        expected.add('source')
    if instruction in CARRY_SHIFT:
        expected.add('carry_in')
    if set(spec) != expected:
        raise ValueError(f'{instruction} requires {sorted(expected)}')
    if instruction in CARRY_SHIFT and (type(spec['carry_in']) is not int or spec['carry_in'] not in (0, 1)):
        raise ValueError('carry_in must be the integer 0 or 1')
    return instruction, (code, width, mode)


def _same_area_ascending(start, end, model=None):
    from memory_map import parse_word_address
    p1, p2 = parse_word_address(start), parse_word_address(end)
    if p1 is None or p2 is None:
        return False
    validate_word_address(start, model=model, writable=True)
    validate_word_address(end, model=model, writable=True)
    return p1[0] == p2[0] and p1[1] == p2[1] and p2[2] >= p1[2]


def shift_instructions(spec, model=None):
    from memory_map import parse_word_address
    instruction, (code, width, mode) = shift_spec(spec)
    if mode in ('word_range', 'async_range'):
        start, end = spec['start'], spec['end']
        if not _same_area_ascending(start, end, model=model):
            raise ValueError(f'{instruction} range requires valid same-area word addresses with end >= start')
        if mode == 'word_range':
            source = spec['source']
            if dm(source, model=model):
                word_span(source, 1, model=model)
            elif not _is_word_const(source, words=1):
                raise ValueError('WSFT source must be a word register, #0000-#FFFF or &0-&65535')
            return [f'WSFT(016) {_fmt(source)} {_fmt(start)} {_fmt(end)}']
        control = spec['control']
        if not dm(control, model=model):
            raise ValueError('ASFT control must be a word register outside the shifted range')
        pc, ps, pe = parse_word_address(control), parse_word_address(start), parse_word_address(end)
        if pc[0] == ps[0] and pc[1] == ps[1] and ps[2] <= pc[2] <= pe[2]:
            raise ValueError('ASFT control must be outside the shifted range')
        word_span(control, 1, model=model)
        return [f'ASFT(017) {_fmt(control)} {_fmt(start)} {_fmt(end)}']
    source = spec['source']
    if not dm(source, model=model):
        raise ValueError(f'{instruction} source must be a valid word address')
    word_span(source, 2 if width == 'long' else 1, model=model, writable=True)
    if mode == 'range':
        end = spec['end']
        if not _same_area_ascending(source, end, model=model):
            raise ValueError('SLD/SRD range requires same-area word addresses with end >= source')
    elif mode == 'control':
        control = spec['control']
        if not dm(control, model=model) or control == source:
            raise ValueError('NASL/NASR/NSLL/NSRL control must be a word address different from source')
        word_span(control, 1, model=model)
    instructions = []
    if instruction in CARRY_SHIFT:
        instructions.append('STC(040)' if spec['carry_in'] else 'CLC(041)')
    if mode == 'range':
        operand = f'{_fmt(source)} {_fmt(spec["end"])}'
    elif mode == 'control':
        operand = f'{_fmt(source)} {_fmt(spec["control"])}'
    else:
        operand = _fmt(source)
    return instructions + [f'{instruction}({code:03d}) {operand}']


def validate_shift_symbols(spec, declarations, model=None):
    instruction, (_, width, mode) = shift_spec(spec)
    if mode == 'async_range':
        declared = declarations.get(spec['control'])
        if declared is not None and SYMBOL_WORDS[declared] != 1:
            raise ValueError(f'{instruction} control {spec["control"]} declares {declared}, '
                             'but the native instruction requires a 1-word type')
        return
    if mode == 'word_range' and dm(spec['source'], model=model):
        declared = declarations.get(spec['source'])
        if declared is not None and SYMBOL_WORDS[declared] != 1:
            raise ValueError(f'{instruction} source {spec["source"]} declares {declared}, '
                             'but the native instruction requires a 1-word type')
        return
    declared = declarations.get(spec['source'])
    required = 2 if width == 'long' else 1
    if declared is not None and SYMBOL_WORDS[declared] != required:
        raise ValueError(f'{instruction} operand {spec["source"]} declares {declared}, '
                         f'but the native instruction requires a {required}-word type')
    if mode == 'control':
        declared = declarations.get(spec['control'])
        if declared is not None and SYMBOL_WORDS[declared] != 1:
            raise ValueError(f'{instruction} control {spec["control"]} declares {declared}, '
                             'but the native instruction requires a 1-word type')


def _parse_compare_op(op_str: str, allowed_prefixes: tuple[str, ...]):
    """Parse comparison op like 'LD>', 'AND>=', 'OR<S', 'LD=L', 'AND<F', or bare '>='."""
    if not isinstance(op_str, str):
        raise ValueError(f'Comparison op must be a string: {op_str!r}')
    for prefix in allowed_prefixes:
        if op_str.startswith(prefix):
            rest = op_str[len(prefix):]
            for rel in ('>=', '<=', '<>', '>', '=', '<'):
                if rest.startswith(rel):
                    suffix = rest[len(rel):]
                    if suffix in COMPARE_SUFFIXES:
                        return prefix, rel, suffix
    raise ValueError(f'Unsupported comparison op {op_str!r}; expected {allowed_prefixes} + {COMPARE_RELATIONS} + optional L/S/SL/F')


def _validate_compare_operand(value, suffix, model=None):
    words = COMPARE_SUFFIX_WORDS[suffix]
    if dm(value, model=model):
        word_span(value, words, model=model)
        return
    if suffix != 'F':
        signed = suffix in ('S', 'SL')
        if _is_word_const(value, words=words, signed=signed):
            return
    raise ValueError(f'Invalid {words}-word comparison operand ({suffix or "unsigned"}): {value!r}')


def _compile_contact_tree(node, prefix: str, model=None) -> list[str]:
    """Compile a structured boolean contact tree ({all}, {any}, leaf contact/compare) to LD/AND/OR/ANDLD/ORLD."""
    if not isinstance(node, dict):
        raise ValueError('Contact tree node must be an object')
    if 'all' in node:
        items = node['all']
        if not isinstance(items, list) or not items:
            raise ValueError('all contact group must be a nonempty list')
        if prefix == 'OR':
            return _compile_contact_tree(node, 'LD', model=model) + ['ORLD']
        if prefix == 'AND':
            out = []
            for item in items:
                out.extend(_compile_contact_tree(item, 'AND', model=model))
            return out
        # prefix == 'LD'
        out = _compile_contact_tree(items[0], 'LD', model=model)
        for item in items[1:]:
            if 'all' in item or 'any' in item:
                out.extend(_compile_contact_tree(item, 'LD', model=model))
                out.append('ANDLD')
            else:
                out.extend(_compile_contact_tree(item, 'AND', model=model))
        return out
    if 'any' in node:
        items = node['any']
        if not isinstance(items, list) or not items:
            raise ValueError('any contact group must be a nonempty list')
        if prefix == 'AND':
            return _compile_contact_tree(node, 'LD', model=model) + ['ANDLD']
        if prefix == 'OR':
            out = []
            for item in items:
                out.extend(_compile_contact_tree(item, 'OR', model=model))
            return out
        # prefix == 'LD'
        out = _compile_contact_tree(items[0], 'LD', model=model)
        for item in items[1:]:
            if 'all' in item or 'any' in item:
                out.extend(_compile_contact_tree(item, 'LD', model=model))
                out.append('ORLD')
            else:
                out.extend(_compile_contact_tree(item, 'OR', model=model))
        return out
    if set(node) == {'op', 'left', 'right'}:
        # Allow bare relation like '>=', '>S', '<L' inside tree nodes, or prefixed LD/AND/OR.
        op_raw = node['op']
        if any(op_raw.startswith(p) for p in ('LD', 'AND', 'OR')):
            _, rel, suffix = _parse_compare_op(op_raw, ('LD', 'AND', 'OR'))
        else:
            _, rel, suffix = _parse_compare_op('LD' + op_raw, ('LD',))
        _validate_compare_operand(node['left'], suffix, model=model)
        _validate_compare_operand(node['right'], suffix, model=model)
        return [f'{prefix}{rel}{suffix} {_fmt(node["left"])} {_fmt(node["right"])}']
    if 'address' in node and set(node) <= {'address', 'not', 'op'}:
        validate_contact(node['address'], model=model)
        neg = node.get('not', False)
        if 'op' in node and str(node['op']).endswith('NOT'):
            neg = True
        op = f'{prefix}NOT' if neg else prefix
        return [f'{op} {node["address"]}']
    raise ValueError(f'Unsupported contact tree node: {node!r}')


def contact_instructions(contacts, model=None):
    # Support structured nested contact trees ({all: [...]} or {any: [...]}) for ANDLD/ORLD!
    if isinstance(contacts, dict):
        return _compile_contact_tree(contacts, 'LD', model=model)
    if not isinstance(contacts, list) or not 1 <= len(contacts) <= 128:
        raise ValueError('Expected 1-128 contacts or a structured contact tree')
    result = []
    for i, contact in enumerate(contacts):
        if isinstance(contact, dict) and ('all' in contact or 'any' in contact):
            if i == 0:
                result.extend(_compile_contact_tree(contact, 'LD', model=model))
            else:
                combine = contact.get('combine', 'AND')
                if combine not in ('AND', 'OR'):
                    raise ValueError('Nested group combine must be AND or OR')
                tree = {k: v for k, v in contact.items() if k != 'combine'}
                result.extend(_compile_contact_tree(tree, combine, model=model))
            continue
        if isinstance(contact, dict) and set(contact) == {'op', 'left', 'right'}:
            prefixes = ('LD',) if i == 0 else ('AND', 'OR')
            prefix, rel, suffix = _parse_compare_op(contact['op'], prefixes)
            _validate_compare_operand(contact['left'], suffix, model=model)
            _validate_compare_operand(contact['right'], suffix, model=model)
            result.append(f'{prefix}{rel}{suffix} {_fmt(contact["left"])} {_fmt(contact["right"])}')
            continue
        if not isinstance(contact, dict) or set(contact) != {'op', 'address'}:
            raise ValueError('Contact requires op and address')
        allowed = ('LD', 'LDNOT') if i == 0 else ('AND', 'ANDNOT', 'OR', 'ORNOT')
        if contact['op'] not in allowed:
            raise ValueError(f'Contact {i} requires one of {allowed}')
        validate_contact(contact['address'], model=model)
        result.append(f'{contact["op"]} {contact["address"]}')
    return result


COUNTER_OPCODES = {'CNT': 'CNT', 'CNTX': 'CNTX(546)',
                   'CNTR': 'CNTR(012)', 'CNTRX': 'CNTRX(548)'}
TIMER_OPCODES = {'TIM': 'TIM', 'TIMX': 'TIMX(550)',
                 'TIMH': 'TIMH(015)', 'TIMHX': 'TIMHX(551)',
                 'TMHH': 'TMHH(540)', 'TMHHX': 'TMHHX(552)',
                 'TTIM': 'TTIM(087)', 'TTIMX': 'TTIMX(555)'}


def validate_preset(preset, binary, model=None):
    if dm(preset, model=model):
        return
    if not isinstance(preset, str):
        valid = False
    elif binary:
        valid = _is_word_const(preset, words=1)
    else:
        valid = _is_word_const(preset, words=1, bcd=True)
    if not valid:
        raise ValueError('Preset requires four BCD digits for BCD instructions, '
                         '&0-&65535 or #0000-#FFFF for binary instructions, or a valid word register')


def counter_instructions(counter, model=None):
    if not isinstance(counter, dict):
        raise ValueError('counter must be an object')
    instruction = counter.get('instruction')
    if not isinstance(instruction, str) or instruction not in COUNTER_OPCODES:
        raise ValueError('Counter instruction must be CNT, CNTX, CNTR or CNTRX')
    circuits = ('count', 'reset') if instruction in ('CNT', 'CNTX') else ('up', 'down', 'reset')
    if set(counter) != {'instruction', 'number', 'preset', *circuits}:
        raise ValueError(f'{instruction} requires instruction, number, preset and {circuits}')
    number = counter['number']
    c_max = get_memory_profile(model)['c_max']
    if type(number) is not int or not 0 <= number <= c_max:
        raise ValueError(f'Counter number must be an integer from 0 through {c_max}')
    preset = counter['preset']
    validate_preset(preset, instruction in ('CNTX', 'CNTRX'), model=model)
    result = []
    for circuit in circuits:
        result.extend(contact_instructions(counter[circuit], model=model))
    return result + [f'{COUNTER_OPCODES[instruction]} {number:04d} {_fmt(preset)}']


def timer_instructions(timer, contacts=None, model=None):
    if not isinstance(timer, dict):
        raise ValueError('timer must be an object')
    if set(timer) == {'number', 'bcd'}:
        if contacts is None or not isinstance(timer['bcd'], str) or not re.fullmatch(r'#[0-9]{4}', timer['bcd']):
            raise ValueError('Legacy TIM requires contacts, number and a four-digit BCD preset')
        instruction, number, preset = 'TIM', timer['number'], timer['bcd']
    else:
        instruction = timer.get('instruction')
        if not isinstance(instruction, str) or instruction not in TIMER_OPCODES:
            raise ValueError('Unsupported timer instruction')
        expected = {'instruction', 'number', 'preset'}
        if contacts is None:
            expected.add('enable')
        if instruction in ('TTIM', 'TTIMX'):
            expected.add('reset')
        if set(timer) != expected:
            raise ValueError(f'{instruction} timer requires {sorted(expected)}')
        number, preset = timer['number'], timer['preset']
        validate_preset(preset, instruction.endswith('X'), model=model)
    t_max = get_memory_profile(model)['t_max']
    if type(number) is not int or not 0 <= number <= t_max:
        raise ValueError(f'Timer number must be an integer from 0 through {t_max}')
    result = contact_instructions(contacts if contacts is not None else timer['enable'], model=model)
    if instruction in ('TTIM', 'TTIMX'):
        result.extend(contact_instructions(timer['reset'], model=model))
    return result + [f'{TIMER_OPCODES[instruction]} {number:04d} {_fmt(preset)}']


def reset_range_instruction(spec, model=None):
    if not isinstance(spec, dict) or set(spec) != {'instruction', 'first', 'last'}:
        raise ValueError('reset_range requires instruction, first and last')
    instruction = spec['instruction']
    if instruction not in ('CNR', 'CNRX'):
        raise ValueError('Reset instruction must be CNR or CNRX')
    first, last = spec['first'], spec['last']
    profile = get_memory_profile(model)
    for address in (first, last):
        if not isinstance(address, str) or not re.fullmatch(r'[TC][0-9]{4}', address):
            raise ValueError('Reset endpoints require Tnnnn or Cnnnn')
        limit = profile['t_max'] if address[0] == 'T' else profile['c_max']
        if int(address[1:]) > limit:
            raise ValueError(f'Reset endpoint {address} exceeds {address[0]}{limit:04d}')
    if first[0] != last[0] or int(first[1:]) > int(last[1:]):
        raise ValueError('Reset range must be ascending and use one timer or counter area')
    return f'{"CNR(545)" if instruction == "CNR" else "CNRX(547)"} {first} {last}'


def msks_instruction(spec, model=None):
    if not isinstance(spec, dict) or set(spec) != {'n1', 'data'}:
        raise ValueError('msks requires n1 and data')
    n1 = spec['n1']
    if type(n1) is not int or not 0 <= n1 <= 15:
        raise ValueError('MSKS n1 must be an integer from 0 through 15')
    data = spec['data']
    if not dm(data, model=model) and not _is_word_const(data, words=1):
        raise ValueError('MSKS data must be a valid word address, #0000-#FFFF or &0-&65535')
    return f'MSKS(690) {n1} {_fmt(data)}'


def _action_instructions(action_entry: dict, model=None) -> list[str]:
    """Serialize the right-hand action portion of a rung (without leading contacts)."""
    differentiated = action_entry.get('differentiated', False)
    if not isinstance(differentiated, bool):
        raise ValueError('differentiated must be true or false')
    e = {k: v for k, v in action_entry.items() if k not in ('comment', 'contacts', 'differentiated')}
    if len(e) != 1:
        raise ValueError(f'Action must specify exactly one operation, got {sorted(e)}')
    key = next(iter(e))
    if differentiated and key not in DIFFERENTIABLE_ACTIONS:
        raise ValueError(f'Action {key!r} has no differentiated instruction form')

    if key == 'interlock':
        if e['interlock'] is not True:
            raise ValueError('interlock must be true')
        lines = ['IL(002)']
    elif key == 'jump':
        number = e['jump']
        if type(number) is not int or not 0 <= number <= 255:
            raise ValueError('Jump number must be an integer from 0 through 255')
        lines = [f'JMP(004) #{number:X}']
    elif key == 'reset_range':
        lines = [reset_range_instruction(e['reset_range'], model=model)]
    elif key == 'arithmetic':
        lines = arithmetic_instructions(e['arithmetic'], model=model)
    elif key == 'data':
        lines = data_instructions(e['data'], model=model)
    elif key == 'logic':
        lines = logic_instructions(e['logic'], model=model)
    elif key == 'shift':
        lines = shift_instructions(e['shift'], model=model)
    elif key == 'call':
        number = e['call']
        if type(number) is not int or not 0 <= number <= 1023:
            raise ValueError('Subroutine number must be an integer from 0 through 1023')
        lines = [f'SBS(091) {number}']
    elif key == 'msks':
        lines = [msks_instruction(e['msks'], model=model)]
    elif key in ('increment', 'decrement'):
        validate_word_address(e[key], model=model, writable=True)
        opcode = '++(590)' if key == 'increment' else '--(592)'
        lines = [f'{opcode} {_fmt(e[key])}']
    elif key in ('set', 'reset', 'pulse', 'falling_pulse'):
        validate_address(e[key], model=model, writable=True)
        opcode = {'set': 'SET', 'reset': 'RSET', 'pulse': 'DIFU(013)', 'falling_pulse': 'DIFD(014)'}[key]
        lines = [f'{opcode} {e[key]}']
    elif key in ('add', 'subtract'):
        add = e[key]
        if not isinstance(add, dict) or set(add) != {'left', 'right', 'destination'}:
            raise ValueError('Arithmetic requires left, right and destination')
        for side in ('left', 'right'):
            if not dm(add[side], model=model) and not _is_word_const(add[side], words=1, signed=True):
                raise ValueError(f'Arithmetic {side} must be a word address or 16-bit constant')
        validate_word_address(add['destination'], model=model, writable=True)
        opcode = '+(400)' if key == 'add' else '-(410)'
        lines = [f'{opcode} {_fmt(add["left"])} {_fmt(add["right"])} {_fmt(add["destination"])}']
    elif key == 'move':
        move = e['move']
        if not isinstance(move, dict) or set(move) != {'source', 'destination'}:
            raise ValueError('Move requires source and destination')
        destination = move['destination']
        if dm(destination, model=model):
            validate_word_address(destination, model=model, writable=True)
        elif not indirect_word(destination, model=model):
            raise ValueError('MOV destination must be a valid word address or indirect *D/@D')
        source = move['source']
        if not (dm(source, model=model) or is_tc_address(source, model=model)
                or _is_word_const(source, words=1, signed=True) or indirect_word(source, model=model)):
            raise ValueError('MOV source must be a word address, indirect *D/@D, T/C PV, or 16-bit constant')
        lines = [f'MOV(021) {_fmt(source)} {_fmt(destination)}']
    elif key == 'output':
        validate_address(e['output'], model=model, writable=True)
        lines = [f'OUT {e["output"]}']
    else:
        raise ValueError(f'Unsupported rung action: {key!r}')

    if differentiated:
        lines[-1] = '@' + lines[-1]
    return lines


def _rung_instructions(entry, model=None):
    if not isinstance(entry, dict):
        raise ValueError('Each rung must be an object')
    entry = {key: value for key, value in entry.items() if key != 'comment'}
    if set(entry) == {'interlock_end'}:
        if entry['interlock_end'] is not True:
            raise ValueError('interlock_end must be true')
        return ['ILC(003)']
    if set(entry) == {'jump_end'}:
        number = entry['jump_end']
        if type(number) is not int or not 0 <= number <= 255:
            raise ValueError('Jump number must be an integer from 0 through 255')
        return [f'JME(005) #{number:X}']
    if set(entry) == {'input', 'output'}:
        validate_contact(entry['input'], model=model)
        validate_address(entry['output'], model=model, writable=True)
        return [f'LD {entry["input"]}', f'OUT {entry["output"]}']
    if set(entry) == {'counter'}:
        return counter_instructions(entry['counter'], model=model)
    if set(entry) == {'keep'}:
        keep = entry['keep']
        if not isinstance(keep, dict) or set(keep) != {'set', 'reset', 'destination'}:
            raise ValueError('keep requires set, reset and destination')
        validate_address(keep['destination'], model=model, writable=True)
        return (contact_instructions(keep['set'], model=model)
                + contact_instructions(keep['reset'], model=model)
                + [f'KEEP(011) {keep["destination"]}'])
    if set(entry) == {'timer'}:
        return timer_instructions(entry['timer'], model=model)
    if set(entry) == {'contacts', 'timer'}:
        return timer_instructions(entry['timer'], entry['contacts'], model=model)
    if set(entry) == {'contacts', 'actions'}:
        actions = entry['actions']
        if not isinstance(actions, list) or not 1 <= len(actions) <= 32:
            raise ValueError('actions must be a list of 1-32 action objects')
        base_contacts = contact_instructions(entry['contacts'], model=model)
        has_sub_contacts = any(isinstance(a, dict) and 'contacts' in a for a in actions)
        result = list(base_contacts)
        if has_sub_contacts and len(actions) > 1:
            result.append('OUT TR0')
            for idx, act in enumerate(actions):
                if idx > 0:
                    result.append('LD TR0')
                if 'contacts' in act:
                    sub = contact_instructions(act['contacts'], model=model)
                    # Combine branch condition with TR0 using AND / ANDLD.
                    if len(sub) == 1 and sub[0].startswith('LD'):
                        result.append('AND' + sub[0][2:])
                    else:
                        result.extend(sub)
                        result.append('ANDLD')
                result.extend(_action_instructions(act, model=model))
        else:
            for act in actions:
                if 'contacts' in act:
                    sub = contact_instructions(act['contacts'], model=model)
                    if len(sub) == 1 and sub[0].startswith('LD'):
                        result.append('AND' + sub[0][2:])
                    else:
                        result.extend(sub)
                        result.append('ANDLD')
                result.extend(_action_instructions(act, model=model))
        return result
    if 'contacts' in entry and len(entry) == 2:
        return contact_instructions(entry['contacts'], model=model) + _action_instructions(entry, model=model)
    raise ValueError('Expected input/output, a counter/timer/keep, or contacts with an action or actions list')


DIFFERENTIABLE_ACTIONS = {
    'move', 'add', 'subtract', 'arithmetic', 'data', 'logic', 'shift',
    'counter', 'timer', 'increment', 'decrement', 'call',
}


def rung_instructions(entry, model=None):
    if not isinstance(entry, dict):
        raise ValueError('Each rung must be an object')
    differentiated = entry.get('differentiated', False)
    if not isinstance(differentiated, bool):
        raise ValueError('differentiated must be true or false')
    keys = set(entry) - {'comment', 'differentiated'}
    if differentiated:
        if 'actions' in keys:
            raise ValueError('Place differentiated: true on individual items inside actions')
        if not keys & DIFFERENTIABLE_ACTIONS:
            raise ValueError('This rung has no differentiated instruction form')
        if keys & {'input', 'output', 'set', 'reset', 'pulse', 'falling_pulse'}:
            raise ValueError('This action has no differentiated instruction form')
    instructions = _rung_instructions(
        {key: value for key, value in entry.items() if key != 'differentiated'},
        model=model,
    )
    if differentiated:
        instructions[-1] = '@' + instructions[-1]
    return instructions


CONTROL_ACTIONS = {'interlock', 'interlock_end', 'jump', 'jump_end'}


def validate_control_pairs(rungs, jump_numbers, model=None):
    """Validate IL/ILC (OMRON allows multiple IL closed by one ILC) and JMP/JME pairings."""
    il_open = False
    open_jumps: dict[int, bool] = {}
    for entry in rungs:
        if isinstance(entry, dict) and 'fb_call' in entry:
            continue
        rung_instructions(entry, model=model)
        if 'interlock' in entry:
            il_open = True
        elif 'interlock_end' in entry:
            if not il_open:
                raise ValueError('ILC requires a preceding IL in the same body')
            il_open = False
        elif 'jump' in entry:
            number = entry['jump']
            if number in open_jumps or number in jump_numbers:
                raise ValueError(f'Duplicate jump number in program: {number}')
            jump_numbers.add(number)
            open_jumps[number] = il_open
        elif 'jump_end' in entry:
            number = entry['jump_end']
            if number not in open_jumps:
                raise ValueError('JME requires a preceding JMP with the same number in the same body')
            if open_jumps.pop(number) != il_open:
                raise ValueError('JMP/JME cannot cross an unclosed IL boundary')
    if il_open or open_jumps:
        raise ValueError('Unclosed IL or JMP region')


def _validate_comment(comment, label='Comment', *, allow_empty=False):
    if not isinstance(comment, str):
        raise ValueError(f'{label} must be a string')
    if not allow_empty and not comment.strip():
        raise ValueError(f'{label} must be nonempty single-line text')
    if any(ord(c) < 32 or c == '"' for c in comment):
        raise ValueError(f'{label} cannot contain quotes or control characters')
    comment.encode('gbk')


def _validate_entry_symbols_and_writes(entry, declarations, tc_defs, write_tracker, warnings,
                                       *, model=None, strict_unique_writes=False):
    if 'fb_call' in entry:
        return
    if 'comment' in entry:
        _validate_comment(entry['comment'], 'Comment', allow_empty=True)
    if 'actions' in entry:
        for act in entry['actions']:
            _validate_entry_symbols_and_writes(
                act, declarations, tc_defs, write_tracker, warnings,
                model=model, strict_unique_writes=strict_unique_writes,
            )
        return
    if 'reset_range' in entry or 'call' in entry or 'msks' in entry or CONTROL_ACTIONS & set(entry):
        return
    if 'arithmetic' in entry:
        validate_arithmetic_symbols(entry['arithmetic'], declarations, model=model)
    if 'data' in entry:
        validate_data_symbols(entry['data'], declarations, model=model)
    if 'logic' in entry:
        validate_logic_symbols(entry['logic'], declarations, model=model)
    if 'shift' in entry:
        validate_shift_symbols(entry['shift'], declarations, model=model)
    if 'keep' in entry:
        target = entry['keep']['destination']
        declared = declarations.get(target)
        if declared is not None and declared != 'BOOL':
            raise ValueError(f'KEEP destination {target} must declare BOOL')

    # Hard error: duplicate Timer or Counter definitions are always illegal in OMRON PLCs.
    if 'counter' in entry:
        cid = f'C{entry["counter"]["number"]:04d}'
        if cid in tc_defs:
            raise ValueError(f'Duplicate counter definition: {cid}')
        tc_defs.add(cid)
        return
    if 'timer' in entry:
        tid = f'T{entry["timer"]["number"]:04d}'
        if tid in tc_defs:
            raise ValueError(f'Duplicate timer definition: {tid}')
        tc_defs.add(tid)
        return

    if entry.get('differentiated'):
        return

    # Track non-TC writes: warn by default, error only if strict_unique_writes=True.
    targets: list[tuple[str, str]] = []
    if 'arithmetic' in entry:
        math = entry['arithmetic']
        _, (_, _, result_words, _) = arithmetic_spec(math)
        targets = [(w, 'write') for w in word_span(math['destination'], result_words, model=model, writable=True)]
    elif 'data' in entry:
        data = entry['data']
        if DATA_SPECS[data['instruction']]['kind'] != 'exchange':
            targets = [(w, 'write') for w in data_destination_words(data, model=model)]
    elif 'logic' in entry:
        logic = entry['logic']
        if LOGIC_SPECS[logic['instruction']][1] != 1:
            targets = [(logic['destination'], 'write')]
    elif 'shift' in entry:
        return
    elif 'keep' in entry:
        targets = [(entry['keep']['destination'], 'write')]
    elif 'increment' in entry:
        targets = [(entry['increment'], 'write')]
    elif 'decrement' in entry:
        targets = [(entry['decrement'], 'write')]
    elif 'falling_pulse' in entry:
        targets = [(entry['falling_pulse'], 'write')]
    elif 'pulse' in entry:
        targets = [(entry['pulse'], 'write')]
    elif 'set' in entry:
        targets = [(entry['set'], 'set')]
    elif 'reset' in entry:
        targets = [(entry['reset'], 'reset')]
    elif 'add' in entry:
        targets = [(entry['add']['destination'], 'write')]
    elif 'subtract' in entry:
        targets = [(entry['subtract']['destination'], 'write')]
    elif 'move' in entry:
        dst = entry['move']['destination']
        if not indirect_word(dst, model=model):
            targets = [(dst, 'write')]
    elif 'output' in entry:
        targets = [(entry['output'], 'write')]

    for target, action in targets:
        previous = write_tracker.get(target, set())
        is_set_reset_pair = bool(previous) and (previous | {action} == {'set', 'reset'}) and action not in previous
        if previous and not is_set_reset_pair:
            if strict_unique_writes:
                raise ValueError(f'Duplicate output, timer or counter: {target}')
            warnings.append(f'Multiple writes to {target} (verify mutual exclusion or priority)')
        write_tracker.setdefault(target, set()).add(action)


def _check_subroutine_cycles(sub_calls: dict[int, set[int]]):
    visiting: set[int] = set()
    visited: set[int] = set()

    def dfs(num: int):
        if num in visiting:
            raise ValueError(f'Recursive subroutine call cycle involving SBN {num}')
        if num in visited:
            return
        visiting.add(num)
        for callee in sub_calls.get(num, ()):
            if callee not in sub_calls:
                raise ValueError(f'Subroutine {num} calls undefined subroutine {callee}')
            dfs(callee)
        visiting.remove(num)
        visited.add(num)

    for num in sub_calls:
        dfs(num)


def _collect_calls(entries) -> set[int]:
    calls: set[int] = set()
    for e in entries:
        if not isinstance(e, dict):
            continue
        if 'call' in e:
            calls.add(e['call'])
        if 'actions' in e and isinstance(e['actions'], list):
            calls.update(_collect_calls(e['actions']))
    return calls


def validate_spec_with_warnings(spec, *, model=None, strict_unique_writes: bool | None = None):
    """Validate project spec for the target model; return (spec, warnings)."""
    allowed_top = {
        'name', 'plc_name', 'rungs', 'symbols', 'subroutines', 'interrupts',
        'function_blocks', 'tc_mode', 'strict_unique_writes', 'comment',
    }
    if not isinstance(spec, dict) or not {'name'} <= set(spec) or set(spec) - allowed_top:
        raise ValueError(f'Unexpected project fields; allowed: {sorted(allowed_top)}')
    if 'rungs' not in spec and 'function_blocks' not in spec:
        raise ValueError('Project requires rungs and/or function_blocks')
    if strict_unique_writes is None:
        strict_unique_writes = bool(spec.get('strict_unique_writes', False))
    if 'tc_mode' in spec and spec['tc_mode'] not in ('bcd', 'binary'):
        raise ValueError('tc_mode must be "bcd" or "binary"')
    if not isinstance(spec['name'], str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', spec['name']):
        raise ValueError('Name must be an ASCII identifier, 1-64 characters')
    if 'plc_name' in spec:
        if not isinstance(spec['plc_name'], str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', spec['plc_name']):
            raise ValueError('plc_name must be an ASCII identifier, 1-64 characters')

    symbols = spec.get('symbols', [])
    if not isinstance(symbols, list):
        raise ValueError('Symbols must be a list')
    names, addresses = set(), set()
    for symbol in symbols:
        if not isinstance(symbol, dict) or not {'address', 'type'} <= set(symbol) or set(symbol) - {'name', 'address', 'type', 'comment'}:
            raise ValueError('Symbol requires address, type, and optional name/comment')
        name = symbol.get('name', '')
        address = symbol['address']
        if not isinstance(name, str) or (name and (not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', name) or name.lower() in names)):
            raise ValueError('Invalid or duplicate symbol name')
        if symbol['type'] == 'BOOL':
            validate_contact(address, model=model)
        elif symbol['type'] in SYMBOL_WORDS:
            word_span(address, SYMBOL_WORDS[symbol['type']], model=model)
        else:
            raise ValueError('Unsupported symbol type; use BOOL or a supported numeric type')
        if address in addresses:
            raise ValueError('Duplicate symbol address')
        comment = symbol.get('comment', '')
        if not isinstance(comment, str) or any(ord(c) < 32 or c in ',;"' for c in comment):
            raise ValueError('Symbol comment cannot contain delimiters (, ; ") or control characters')
        comment.encode('gbk')
        if name:
            names.add(name.lower())
        addresses.add(address)

    rungs = spec.get('rungs', [])
    if not isinstance(rungs, list) or len(rungs) > 2000:
        raise ValueError('rungs must be a list of at most 2000 entries')
    if not rungs and not spec.get('function_blocks'):
        raise ValueError('Expected at least 1 rung')

    warnings: list[str] = []
    jump_numbers: set[int] = set()
    validate_control_pairs(rungs, jump_numbers, model=model)
    tc_defs: set[str] = set()
    write_tracker: dict[str, set[str]] = {}
    declarations = {symbol['address']: symbol['type'] for symbol in symbols}
    for entry in rungs:
        if isinstance(entry, dict) and 'fb_call' in entry:
            continue
        rung_instructions(entry, model=model)
        _validate_entry_symbols_and_writes(
            entry, declarations, tc_defs, write_tracker, warnings,
            model=model, strict_unique_writes=strict_unique_writes,
        )

    subroutines = spec.get('subroutines', [])
    if not isinstance(subroutines, list) or len(subroutines) > 128:
        raise ValueError('Subroutines must be a list of at most 128 entries')
    sub_calls: dict[int, set[int]] = {}
    for sub in subroutines:
        if not isinstance(sub, dict) or not {'number', 'rungs'} <= set(sub) or set(sub) - {'number', 'rungs', 'comment'}:
            raise ValueError('Subroutine requires number, rungs and optional comment')
        number = sub['number']
        if type(number) is not int or not 0 <= number <= 1023:
            raise ValueError('Subroutine number must be an integer from 0 through 1023')
        if number in sub_calls:
            raise ValueError(f'Duplicate subroutine number: {number}')
        if 'comment' in sub:
            _validate_comment(sub['comment'], 'Subroutine comment', allow_empty=True)
        body = sub['rungs']
        if not isinstance(body, list) or not 1 <= len(body) <= 1000:
            raise ValueError('Subroutine body requires 1-1000 rungs')
        validate_control_pairs(body, jump_numbers, model=model)
        sub_calls[number] = _collect_calls(body)
        for entry in body:
            rung_instructions(entry, model=model)
            _validate_entry_symbols_and_writes(
                entry, declarations, tc_defs, write_tracker, warnings,
                model=model, strict_unique_writes=strict_unique_writes,
            )
    _check_subroutine_cycles(sub_calls)
    for callee in _collect_calls(rungs):
        if callee not in sub_calls:
            raise ValueError(f'Call references undefined subroutine {callee}')

    interrupts = spec.get('interrupts', [])
    if not isinstance(interrupts, list) or len(interrupts) > 16:
        raise ValueError('Interrupts must be a list of at most 16 entries')
    tasks = set()
    for intr in interrupts:
        if not isinstance(intr, dict) or not {'task', 'name', 'rungs'} <= set(intr) or set(intr) - {'task', 'name', 'rungs', 'comment'}:
            raise ValueError('Interrupt requires task, name, rungs and optional comment')
        task = intr['task']
        if type(task) is not int or not 0 <= task <= 255:
            raise ValueError('Interrupt task number must be an integer from 0 through 255')
        if task in tasks:
            raise ValueError(f'Duplicate interrupt task number: {task}')
        tasks.add(task)
        name = intr['name']
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', name):
            raise ValueError('Interrupt program name must be an ASCII identifier')
        if 'comment' in intr:
            _validate_comment(intr['comment'], 'Interrupt comment', allow_empty=True)
        body = intr['rungs']
        if not isinstance(body, list) or not 1 <= len(body) <= 1000:
            raise ValueError('Interrupt body requires 1-1000 rungs')
        validate_control_pairs(body, set(), model=model)
        for entry in body:
            rung_instructions(entry, model=model)
            if _collect_calls([entry]):
                raise ValueError('Subroutine calls inside interrupt tasks are not supported')
            _validate_entry_symbols_and_writes(
                entry, declarations, tc_defs, write_tracker, warnings,
                model=model, strict_unique_writes=strict_unique_writes,
            )
    return spec, warnings


def validate_spec(spec, *, model=None, strict_unique_writes: bool | None = None):
    validated, _ = validate_spec_with_warnings(spec, model=model, strict_unique_writes=strict_unique_writes)
    return validated


def expand_entry(entry, model=None):
    """Expand one input rung into one or more serialized native rungs."""
    instructions = rung_instructions(entry, model=model)
    comment = entry.get('comment', '逻辑：' + '；'.join(instructions))
    result = []
    if 'arithmetic' in entry and entry['arithmetic']['instruction'] in CARRY_ARITHMETIC:
        contacts = contact_instructions(entry['contacts'], model=model)
        result.append((contacts + [instructions[len(contacts)]],
                       f'进位输入准备 CY={entry["arithmetic"]["carry_in"]}：{comment}'))
        instructions = contacts + instructions[len(contacts) + 1:]
    if 'shift' in entry and entry['shift']['instruction'] in CARRY_SHIFT:
        contacts = contact_instructions(entry['contacts'], model=model)
        result.append((contacts + [instructions[len(contacts)]],
                       f'循环移位前设置 CY={entry["shift"]["carry_in"]}：{comment}'))
        instructions = contacts + instructions[len(contacts) + 1:]
    result.append((instructions, comment))
    return result


def infer_tc_binary(spec: dict) -> bool | None:
    """Return explicit tc_mode if provided, or infer BCD/binary timer/counter mode from spec."""
    if 'tc_mode' in spec:
        return spec['tc_mode'] == 'binary'
    bcd_ops = {'TIM', 'TIMH', 'TMHH', 'TTIM', 'CNT', 'CNTR', 'CNR'}
    bin_ops = {'TIMX', 'TIMHX', 'TMHHX', 'TTIMX', 'CNTX', 'CNTRX', 'CNRX'}
    uses_bcd, uses_bin = False, False

    def scan(entries):
        nonlocal uses_bcd, uses_bin
        for e in entries:
            if not isinstance(e, dict):
                continue
            if 'timer' in e:
                op = e['timer'].get('instruction', 'TIM')
                if op in bin_ops:
                    uses_bin = True
                elif op in bcd_ops:
                    uses_bcd = True
            if 'counter' in e:
                op = e['counter'].get('instruction', '')
                if op in bin_ops:
                    uses_bin = True
                elif op in bcd_ops:
                    uses_bcd = True
            if 'reset_range' in e:
                op = e['reset_range'].get('instruction', '')
                if op in bin_ops:
                    uses_bin = True
                elif op in bcd_ops:
                    uses_bcd = True
            if 'actions' in e:
                scan(e['actions'])

    scan(spec.get('rungs', []))
    for sub in spec.get('subroutines', []):
        scan(sub.get('rungs', []))
    for intr in spec.get('interrupts', []):
        scan(intr.get('rungs', []))
    if uses_bin and not uses_bcd:
        return True
    if uses_bcd and not uses_bin:
        return False
    return None


def render_program(index, name, task_id, lines, comments, symbols, program_comment, op_start):
    base = index * 1000
    body = ''.join(rung(i, instructions, comments[i], marker=base + i)
                   for i, instructions in enumerate(lines))
    body += empty_rung(len(lines), marker=base + len(lines))
    end_rung = rung(0, ['END(001)'], '程序结束', marker=base + len(lines) + 1)
    end_rung += empty_rung(1, marker=base + len(lines) + 2)
    symbol_lines = ''.join(
        f'     {s.get("name", "")},{format_symbol_address(s["address"])},{s["type"]},,{s.get("comment", "")};\n'
        for s in symbols
    )
    op_start_line = '   OpStart:=1;\n' if op_start else ''
    list_id = 10 + index * 2
    multi_id = list_id + 1
    return f'''  Program[{index}]:=
  BEGIN
   CompileInline:=0;
   Name:="{name}";
   FileType:=2;
   Protection:=
   BEGIN
    Enabled:=0;
   END;
   LocalVariables:=
   BEGIN
    VariableList:=
    BEGIN_LIST_$#[{list_id}]
{symbol_lines}    END_LIST_$#[{list_id}];
    VariableCount:={len(symbols)};
    VariableMultiCommentList:=
    BEGIN_LIST_$#[{multi_id}]
    END_LIST_$#[{multi_id}];
    VariableMultiCommentCount:=0;
    VariableMultiCommentTypeCount:=16;
    POUInstances:=
    BEGIN
     NumInstances:=0;
    END;
   END;
   TaskID:={task_id};
{op_start_line}   Sections:=
   BEGIN
    SC:=2;
    Sec[0]:=
    BEGIN
     IEC1131Type:=11;
     CompileInline:=0;
     SecType:=0;
     SecName:="段1";
     ProgramData:=
     BEGIN
      RC:={len(lines) + 1};
{body}     END;
    END;
    Sec[1]:=
    BEGIN
     IEC1131Type:=11;
     CompileInline:=0;
     SecType:=0;
     SecName:="END";
     ProgramData:=
     BEGIN
      RC:=2;
{end_rung}     END;
    END;
   END;
  END;
'''


def render_interrupt_program(index, name, task_id, lines, comments, program_comment):
    return render_program(index, name, task_id, lines, comments, [], program_comment, False)


def build_unified(spec: dict, *, template_bytes: bytes | None = None, base_dir: Path | None = None):
    """Build a unified project supporting ladder rungs, multiple ST/Ladder FBs, subroutines, and interrupts."""
    from cxp_serializer import assemble_project, extract_template_info
    from fb_projects import normalize_fb_blocks_from_spec

    model = extract_template_info(template_bytes)['model'] if template_bytes is not None else DEFAULT_MODEL
    spec, warnings = validate_spec_with_warnings(spec, model=model)
    fb_defs, fb_instances, fb_symbols, fb_warnings = normalize_fb_blocks_from_spec(
        spec, base_dir=base_dir, model=model,
    )
    warnings.extend(fb_warnings)
    inst_map = {inst['name']: inst for inst in fb_instances}

    # Build Main rungs: interleave SL rungs and explicit fb_call rungs; append any uncalled instances automatically.
    main_rungs: list[dict] = []
    called_instances: set[str] = set()
    for entry in spec.get('rungs', []):
        if isinstance(entry, dict) and 'fb_call' in entry:
            inst_name = entry['fb_call']
            if inst_name not in inst_map:
                raise ValueError(f'fb_call references unknown FB instance: {inst_name!r}')
            called_instances.add(inst_name)
            main_rungs.append({'kind': 'fb_call', 'instance_name': inst_name})
        else:
            for instructions, comment in expand_entry(entry, model=model):
                main_rungs.append({'kind': 'sl', 'instructions': instructions, 'comment': comment})
    for inst in fb_instances:
        if inst['name'] not in called_instances:
            main_rungs.append({'kind': 'fb_call', 'instance_name': inst['name']})

    for sub in spec.get('subroutines', []):
        number = sub['number']
        main_rungs.append({'kind': 'sl', 'instructions': [f'SBN(092) {number}'],
                           'comment': f'子程序 {number} 入口'})
        for entry in sub['rungs']:
            for instructions, comment in expand_entry(entry, model=model):
                main_rungs.append({'kind': 'sl', 'instructions': instructions, 'comment': comment})
        main_rungs.append({'kind': 'sl', 'instructions': ['RET(093)'],
                           'comment': f'子程序 {number} 返回'})

    # Merge explicit symbols with auto-derived FB binding symbols (explicit takes precedence).
    merged_symbols: list[dict] = list(spec.get('symbols', []))
    seen_addrs = {format_symbol_address(s['address']) for s in merged_symbols}
    for sym in fb_symbols:
        addr = format_symbol_address(sym['address'])
        if addr not in seen_addrs:
            merged_symbols.append(sym)
            seen_addrs.add(addr)

    interrupt_programs = []
    for intr in spec.get('interrupts', []):
        intr_rungs = []
        for entry in intr['rungs']:
            for instructions, comment in expand_entry(entry, model=model):
                intr_rungs.append({'instructions': instructions, 'comment': comment})
        interrupt_programs.append({'name': intr['name'], 'task': intr['task'], 'rungs': intr_rungs})

    tc_binary = infer_tc_binary(spec)
    if tc_binary is None and template_bytes is None:
        tc_binary = None
    project_bytes, meta = assemble_project(
        project_name=spec['name'],
        plc_name=spec.get('plc_name', spec['name']),
        template_bytes=template_bytes,
        fb_defs=fb_defs,
        fb_instances=fb_instances,
        main_rungs=main_rungs,
        main_symbols=merged_symbols,
        interrupt_programs=interrupt_programs,
        tc_binary=tc_binary,
        comment=spec.get('comment', 'Generated offline by cxp_toolkit'),
    )
    meta['warnings'] = warnings
    return project_bytes, meta


def build(spec=None, *, base_dir: Path | None = None):
    spec = spec if spec is not None else {
        'name': 'TwoRungDemo', 'rungs': [
            {'input': '0.00', 'output': '100.00'},
            {'input': '1.00', 'output': '101.00'}]}
    if isinstance(spec, dict) and spec.get('function_blocks'):
        project_bytes, _ = build_unified(spec, template_bytes=None, base_dir=base_dir)
        return project_bytes
    spec = validate_spec(spec)
    lines, comments = [], []
    for entry in spec['rungs']:
        for instructions, comment in expand_entry(entry):
            lines.append(instructions)
            comments.append(comment)
    for sub in spec.get('subroutines', []):
        number = sub['number']
        lines.append([f'SBN(092) {number}'])
        comments.append(f'子程序 {number} 入口')
        for entry in sub['rungs']:
            for instructions, comment in expand_entry(entry):
                lines.append(instructions)
                comments.append(comment)
        lines.append(['RET(093)'])
        comments.append(f'子程序 {number} 返回')
    interrupts = spec.get('interrupts', [])
    programs = [render_program(0, 'Main', 256, lines, comments,
                               spec.get('symbols', []),
                               'Generated contact-coil logic', True)]
    for index, intr in enumerate(interrupts, start=1):
        intr_lines, intr_comments = [], []
        for entry in intr['rungs']:
            for instructions, comment in expand_entry(entry):
                intr_lines.append(instructions)
                intr_comments.append(comment)
        programs.append(render_program(index, intr['name'], intr['task'],
                                       intr_lines, intr_comments, [],
                                       intr.get('comment', 'Interrupt task'), False))
    programs_text = '\n'.join(programs)
    program_count = f'  ProgramCount:={len(programs)};\n' if len(programs) > 1 else ''
    plc_name = spec.get('plc_name', 'CJ2M_Demo')
    tc_line = ''
    if 'tc_mode' in spec:
        tc_line = f' TCSettingBinary:={1 if spec["tc_mode"] == "binary" else 0};\n'
    text = '''CXProgVer:="1.5";
WrittenByCXPVersion:="9.73";
FileType:=1;
Name:="TwoRungDemo";
Comment:="Generated offline - application validation pending";
Core:=
BEGIN
 CDMPath:="";
END;
ResourceCount:=1;
Resource[0]:=
BEGIN
 Name:="Resource1";
''' + tc_line + f''' PLC:=
 BEGIN
  Name:="{plc_name}";
  Config:="[PROJECT]HANDLE:3;KEY:!D0001;[DEV]DEV:CJ2M;CPU:CPU35;[NET]NET:SYSWAY;TMO:2000;FRAME:540;[DRVR]PORT:COM1,19200,Even,7,2;";
  Comment:="";
 END;
 GlobalVariables:=
 BEGIN
  VariableList:=
  BEGIN_LIST_$#[3]
  END_LIST_$#[3];
  VariableCount:=0;
 END;
 Programs:=
 BEGIN
PROGRAM_BLOCK_PLACEHOLDER
''' + program_count + ''' END;
END;
'''
    text = text.replace('Name:="TwoRungDemo";', f'Name:="{spec["name"]}";')
    text = text.replace('PROGRAM_BLOCK_PLACEHOLDER', programs_text)
    return text.replace('\n', '\r\n').encode('gbk')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--input', type=Path, help='Unified project JSON (ladder, multi-FB, or mixed)')
    parser.add_argument('--template', type=Path, help='Native CP1E/CP1H/CP2E/CJ2M template .cxp')
    parser.add_argument('--force', '--overwrite', dest='force', action='store_true',
                        help='Overwrite existing output and sidecar files')
    parser.add_argument('--kbase', action='store_true',
                        help='Run optional OMRON KBaseEngine COM instruction validation (requires py32)')
    args = parser.parse_args()
    spec = json.loads(args.input.read_text(encoding='utf-8-sig')) if args.input else None
    base_dir = args.input.parent if args.input else None
    metadata = dict(plc='CJ2M', cpu='CPU35')
    if args.template:
        from plc_templates import build_from_template
        project, metadata = build_from_template(
            spec, args.template, rung, empty_rung, rung_instructions,
            base_dir=base_dir, use_kbase=args.kbase,
        )
    else:
        if spec is not None and spec.get('function_blocks'):
            project, metadata = build_unified(spec, template_bytes=None, base_dir=base_dir)
        else:
            project = build(spec, base_dir=base_dir)
            if args.kbase:
                from model_capabilities import check_source
                metadata['capability_preflight'] = check_source(project, use_kbase=True)
    data = pack(project)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    targets = (args.output, args.output.with_suffix('.source.txt'), args.output.with_suffix('.validation.json'))
    if not args.force:
        for target in targets:
            if target.exists():
                raise FileExistsError(f'Refusing to overwrite {target} (pass --force to overwrite)')
    args.output.write_bytes(data)
    readback = unpack(args.output.read_bytes())
    assert readback == project
    args.output.with_suffix('.source.txt').write_bytes(project)
    report = dict(
        **metadata,
        output=str(args.output.resolve()),
        bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        content_roundtrip=readback == project,
        application_open_verified=False,
        application_compile_verified=False,
        limitations=['Offline generation; compile with CX-Programmer and PLC runtime tests before production use'],
    )
    args.output.with_suffix('.validation.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8'
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
