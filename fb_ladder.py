"""2D grid serializer for OMRON CX-Programmer ladder function blocks (FBLadder).

Supports:
- Legacy single-rung formats: {"logic": {...}} and {"move": {...}}
- Multi-rung format: {"rungs": [...]}
- True parallel (OR) and series (AND) branches, plus arbitrary nested series/parallel
  contact networks ({"all": [...]}, {"any": [...]}, contacts, inline comparisons)
- Multiple right-hand outputs/instructions per rung (coils, SET, RSET, MOV, TIM/TIMX,
  CNT/CNTX, arithmetic, increment/decrement, or generic functional instructions)
- Automatic collision-free 2D grid layout with strict cell-overlap verification.
"""
from __future__ import annotations

import re

from generate_st_interface import prose

# Native CX-Programmer inline comparison opcodes inside FBLadder (etype=5, inline=1).
INLINE_COMPARE_OPCODES = {
    '=': '=(300)', '<>': '<>(305)', '<': '<(310)', '<=': '<=(315)', '>': '>(320)', '>=': '>=(325)',
    '=L': '=L(301)', '<>L': '<>L(306)', '<L': '<L(311)', '<=L': '<=L(316)', '>L': '>L(321)', '>=L': '>=L(326)',
    '=S': '=S(302)', '<>S': '<>S(307)', '<S': '<S(312)', '<=S': '<=S(317)', '>S': '>S(322)', '>=S': '>=S(327)',
    '=F': '=F(329)', '<>F': '<>F(330)', '<F': '<F(331)', '<=F': '<=F(332)', '>F': '>F(333)', '>=F': '>=F(334)',
}

# Built-in FB system bits usable inside any FBLadder without explicit declaration.
FB_BUILTIN_BOOLS = frozenset({
    'EN', 'ENO', 'P_On', 'P_Off', 'P_CY', 'P_ER', 'P_EQ', 'P_OF', 'P_UF',
    'P_First_Cycle', 'P_1s', 'P_0_1s', 'P_0_2s', 'P_0_02s', 'P_1min',
})

NUMERIC_TYPES = frozenset({
    'INT', 'UINT', 'DINT', 'UDINT', 'LINT', 'ULINT', 'WORD', 'DWORD', 'LWORD', 'REAL', 'LREAL',
})

_RE_CONST = re.compile(r'^(?:#[0-9A-Fa-f]{1,16}|&(?:0|[1-9][0-9]*)|[+-]?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?)$')
_RE_INDEXED = re.compile(r'^([A-Za-z_][A-Za-z0-9_]*)\[([A-Za-z0-9_]+)\]$')


def _var_maps(groups: dict):
    all_vars = {entry['name']: entry for entries in groups.values() for entry in entries}
    outputs = {entry['name'] for entry in groups.get('outputs', [])}
    locals_ = {entry['name'] for entry in groups.get('locals', [])}
    inouts = {entry['name'] for entry in groups.get('inouts', [])}
    writable = outputs | locals_ | inouts | {'ENO'}
    return all_vars, outputs, writable


def _is_bool_ref(name: str, all_vars: dict) -> bool:
    if name in FB_BUILTIN_BOOLS:
        return True
    m = _RE_INDEXED.fullmatch(name)
    base = m[1] if m else name
    entry = all_vars.get(base)
    return entry is not None and entry['type'] in ('BOOL', 'TIMER', 'COUNTER')


def _is_operand_ref(token: str, all_vars: dict, allowed_types=None) -> bool:
    if not isinstance(token, str) or not token.strip():
        return False
    if _RE_CONST.fullmatch(token):
        return True
    if token in FB_BUILTIN_BOOLS:
        return allowed_types is None or 'BOOL' in allowed_types
    m = _RE_INDEXED.fullmatch(token)
    base = m[1] if m else token
    entry = all_vars.get(base)
    if entry is None:
        return False
    return allowed_types is None or entry['type'] in allowed_types


def _normalize_contact_node(node: dict, all_vars: dict) -> dict:
    if not isinstance(node, dict):
        raise ValueError('Ladder network node must be an object')
    if 'all' in node:
        items = node['all']
        if not isinstance(items, list) or not items:
            raise ValueError('all node requires a nonempty list')
        return {'kind': 'series', 'items': [_normalize_contact_node(x, all_vars) for x in items]}
    if 'any' in node:
        items = node['any']
        if not isinstance(items, list) or not items:
            raise ValueError('any node requires a nonempty list')
        return {'kind': 'parallel', 'items': [_normalize_contact_node(x, all_vars) for x in items]}
    if 'compare' in node:
        cmp = node['compare']
        if not isinstance(cmp, dict) or set(cmp) != {'op', 'left', 'right'}:
            raise ValueError('compare node requires op, left and right')
        if cmp['op'] not in INLINE_COMPARE_OPCODES:
            raise ValueError(f'Unsupported inline comparison op: {cmp["op"]!r}')
        for side in ('left', 'right'):
            if not _is_operand_ref(cmp[side], all_vars, NUMERIC_TYPES | {'TIMER', 'COUNTER'}):
                raise ValueError(f'Invalid comparison operand {side}: {cmp[side]!r}')
        return {'kind': 'compare', 'opcode': INLINE_COMPARE_OPCODES[cmp['op']],
                'left': cmp['left'], 'right': cmp['right']}
    allowed = {'name', 'not', 'and', 'edge'}
    if not {'name'} <= set(node) or set(node) - allowed:
        raise ValueError('Contact requires name and optional not/and/edge')
    name = node['name']
    if not _is_bool_ref(name, all_vars):
        raise ValueError(f'Ladder contact must reference a declared BOOL/TIMER/COUNTER variable: {name!r}')
    neg = node.get('not', False)
    if type(neg) is not bool:
        raise ValueError('Contact not flag must be Boolean')
    if 'and' in node and type(node['and']) is not bool:
        raise ValueError('Contact and flag must be Boolean')
    edge = node.get('edge')
    if edge not in (None, 'up', 'down'):
        raise ValueError('Contact edge must be up or down')
    flag = 8 if neg else 0
    if edge == 'up':
        flag |= 1
    elif edge == 'down':
        flag |= 2
    return {'kind': 'contact', 'name': name, 'flag': flag}


def _contacts_list_to_network(contacts: list, all_vars: dict, *, max_contacts: int = 32) -> dict:
    """Convert flat contact list with 'and' flags into a true OR-of-ANDs network.

    Item 0 starts the first series branch. For each subsequent item:
      - and=True  -> append in series to the current branch
      - and=False -> start a new parallel (OR) branch from the left rail
    """
    if not isinstance(contacts, list) or not 1 <= len(contacts) <= max_contacts:
        raise ValueError(f'Ladder logic requires 1-{max_contacts} contacts')
    branches: list[list[dict]] = []
    for index, raw in enumerate(contacts):
        node = _normalize_contact_node(raw, all_vars)
        if index == 0 or not raw.get('and', False):
            branches.append([node])
        else:
            branches[-1].append(node)
    branch_nodes = [
        b[0] if len(b) == 1 else {'kind': 'series', 'items': b}
        for b in branches
    ]
    return branch_nodes[0] if len(branch_nodes) == 1 else {'kind': 'parallel', 'items': branch_nodes}


def _normalize_action(action: dict, all_vars: dict, outputs: set, writable: set) -> dict:
    if not isinstance(action, dict) or not action:
        raise ValueError('Ladder output action must be a nonempty object')
    if 'coil' in action or 'output' in action:
        target = action.get('coil', action.get('output'))
        neg = action.get('not', False)
        if type(neg) is not bool:
            raise ValueError('Coil not flag must be Boolean')
        if target not in writable or not _is_bool_ref(target, all_vars):
            raise ValueError(f'Ladder coil must reference a writable BOOL variable: {target!r}')
        return {'kind': 'coil', 'target': target, 'flag': 8 if neg else 0, 'height': 1}
    if 'set' in action:
        target = action['set']
        if target not in writable or not _is_bool_ref(target, all_vars):
            raise ValueError(f'SET target must be a writable BOOL variable: {target!r}')
        return {'kind': 'inst', 'opcode': 'SET', 'args': [target], 'height': 2}
    if 'reset' in action:
        target = action['reset']
        if target not in writable or not _is_bool_ref(target, all_vars):
            raise ValueError(f'RSET target must be a writable BOOL variable: {target!r}')
        return {'kind': 'inst', 'opcode': 'RSET', 'args': [target], 'height': 2}
    if 'move' in action:
        mv = action['move']
        if not isinstance(mv, dict) or not {'source', 'destination'} <= set(mv):
            raise ValueError('move action requires source and destination')
        if not _is_operand_ref(mv['source'], all_vars, NUMERIC_TYPES | {'TIMER', 'COUNTER'}):
            raise ValueError(f'Invalid MOV source: {mv["source"]!r}')
        dst = mv['destination']
        base_dst = _RE_INDEXED.fullmatch(dst)[1] if _RE_INDEXED.fullmatch(dst) else dst
        if base_dst not in writable or not _is_operand_ref(dst, all_vars, NUMERIC_TYPES):
            raise ValueError(f'Invalid MOV destination: {dst!r}')
        return {'kind': 'inst', 'opcode': 'MOV(021)', 'args': [mv['source'], dst], 'height': 3}
    if 'instruction' in action:
        inst = action['instruction']
        if not isinstance(inst, dict) or not {'opcode', 'operands'} <= set(inst):
            raise ValueError('instruction action requires opcode and operands')
        op = inst['opcode']
        ops = inst['operands']
        if not isinstance(op, str) or not op.strip() or any(c in op for c in '",;\r\n'):
            raise ValueError(f'Invalid instruction opcode: {op!r}')
        if not isinstance(ops, list) or not 0 <= len(ops) <= 6:
            raise ValueError('instruction operands must be a list of 0-6 entries')
        for operand in ops:
            if not _is_operand_ref(operand, all_vars):
                raise ValueError(f'Invalid instruction operand: {operand!r}')
        height = max(2, 1 + len(ops))
        return {'kind': 'inst', 'opcode': op, 'args': list(ops), 'height': height}
    raise ValueError(f'Unsupported ladder action: {sorted(action)}')


def _normalize_rungs(groups: dict, body: dict) -> list[dict]:
    """Validate and normalize legacy or multi-rung ladder specs into canonical rung dicts."""
    if not isinstance(body, dict) or not body:
        raise ValueError('ladder requires exactly one logic, move, or rungs body')
    all_vars, outputs, writable = _var_maps(groups)

    # Legacy single-rung forms: strictly preserve backwards compatibility & error messages.
    if 'rungs' not in body:
        if len(body) != 1 or not {'logic', 'move'} & set(body):
            raise ValueError('ladder requires exactly one logic or move body, or rungs list')
        if 'logic' in body:
            logic = body['logic']
            if not isinstance(logic, dict) or set(logic) != {'output', 'contacts', 'comment'}:
                raise ValueError('logic requires output, contacts and comment')
            output = logic['output']
            if output not in outputs or all_vars[output]['type'] != 'BOOL':
                raise ValueError('Ladder logic output must be a declared BOOL output')
            if not isinstance(logic['contacts'], list) or not 1 <= len(logic['contacts']) <= 8:
                raise ValueError('Ladder logic requires 1-8 contacts')
            for contact in logic['contacts']:
                if not isinstance(contact, dict) or set(contact) != {'name', 'not', 'and'}:
                    raise ValueError('Each contact requires name, not and and')
                if contact['name'] not in all_vars or all_vars[contact['name']]['type'] != 'BOOL':
                    raise ValueError('Ladder contacts must reference declared BOOL variables')
                if type(contact['not']) is not bool or type(contact['and']) is not bool:
                    raise ValueError('Contact not/and flags must be Boolean')
            prose(logic['comment'], 'Ladder rung comment')
            net = _contacts_list_to_network(logic['contacts'], all_vars, max_contacts=8)
            return [{'comment': logic['comment'], 'network': net,
                     'actions': [{'kind': 'coil', 'target': output, 'flag': 0, 'height': 1}]}]
        move = body['move']
        if not isinstance(move, dict) or set(move) != {'enable', 'source', 'destination', 'comment'}:
            raise ValueError('move requires enable, source, destination and comment')
        if move['enable'] not in all_vars or all_vars[move['enable']]['type'] != 'BOOL':
            raise ValueError('MOV enable must be BOOL and source must be UINT')
        if move['source'] not in all_vars or all_vars[move['source']]['type'] != 'UINT':
            raise ValueError('MOV enable must be BOOL and source must be UINT')
        if move['destination'] not in outputs or all_vars[move['destination']]['type'] != 'UINT':
            raise ValueError('MOV destination must be a declared UINT output')
        prose(move['comment'], 'Ladder rung comment')
        net = {'kind': 'contact', 'name': move['enable'], 'flag': 0}
        return [{'comment': move['comment'], 'network': net,
                 'actions': [{'kind': 'inst', 'opcode': 'MOV(021)',
                              'args': [move['source'], move['destination']], 'height': 3}]}]

    if set(body) != {'rungs'}:
        raise ValueError('rungs cannot be combined with legacy logic/move keys')
    rungs = body['rungs']
    if not isinstance(rungs, list) or not 1 <= len(rungs) <= 200:
        raise ValueError('ladder.rungs requires 1-200 rung entries')
    normalized = []
    for idx, entry in enumerate(rungs):
        if not isinstance(entry, dict):
            raise ValueError(f'ladder.rungs[{idx}] must be an object')
        comment = entry.get('comment', f'梯级{idx + 1}')
        prose(comment, f'ladder.rungs[{idx}].comment')
        if 'network' in entry:
            net = _normalize_contact_node(entry['network'], all_vars)
        elif 'contacts' in entry:
            net = _contacts_list_to_network(entry['contacts'], all_vars)
        elif 'enable' in entry:
            en = entry['enable']
            if not _is_bool_ref(en, all_vars):
                raise ValueError(f'Invalid enable variable: {en!r}')
            net = {'kind': 'contact', 'name': en, 'flag': 0}
        elif entry.get('always') is True:
            net = {'kind': 'contact', 'name': 'EN', 'flag': 0}
        else:
            raise ValueError(f'ladder.rungs[{idx}] requires network, contacts, enable, or always:true')
        if 'outputs' in entry:
            raw_actions = entry['outputs']
            if not isinstance(raw_actions, list) or not raw_actions:
                raise ValueError(f'ladder.rungs[{idx}].outputs must be a nonempty list')
            actions = [_normalize_action(a, all_vars, outputs, writable) for a in raw_actions]
        else:
            action_keys = {k: v for k, v in entry.items()
                           if k in ('coil', 'output', 'not', 'set', 'reset', 'move', 'instruction')}
            actions = [_normalize_action(action_keys, all_vars, outputs, writable)]
        normalized.append({'comment': comment, 'network': net, 'actions': actions})
    return normalized


def validate_ladder(groups: dict, body: dict):
    """Validate ladder body; returns normalized rungs."""
    return _normalize_rungs(groups, body)


def _measure(node: dict) -> tuple[int, int]:
    """Return (width, height) in grid cells for a contact network node."""
    kind = node['kind']
    if kind == 'contact':
        return 1, 1
    if kind == 'compare':
        return 1, 3
    if kind == 'series':
        dims = [_measure(item) for item in node['items']]
        return sum(w for w, _ in dims), max(h for _, h in dims)
    if kind == 'parallel':
        dims = [_measure(item) for item in node['items']]
        return max(w for w, _ in dims), sum(h for _, h in dims)
    raise ValueError(f'Unknown network node kind: {kind}')


def _layout_node(node: dict, x0: int, y0: int, cells: list, vwires: set):
    """Place a contact network node at top-left (x0, y0); return (width, height)."""
    kind = node['kind']
    if kind == 'contact':
        cells.append((x0, y0, f'1,1,1,1,{node["name"]}, {node["flag"]}'))
        return 1, 1
    if kind == 'compare':
        cells.append((x0, y0, f'1,1,3,5,{node["opcode"]}, 0,{node["left"]}, 0,{node["right"]}, 0'))
        return 1, 3
    if kind == 'series':
        cur_x = x0
        max_h = 1
        for item in node['items']:
            w, h = _layout_node(item, cur_x, y0, cells, vwires)
            cur_x += w
            if h > max_h:
                max_h = h
        return cur_x - x0, max_h
    if kind == 'parallel':
        dims = [_measure(item) for item in node['items']]
        max_w = max(w for w, _ in dims)
        cur_y = y0
        branch_ys = []
        for item, (w, h) in zip(node['items'], dims):
            _layout_node(item, x0, cur_y, cells, vwires)
            # Pad shorter parallel branches horizontally to reach the merge column.
            for px in range(x0 + w, x0 + max_w):
                cells.append((px, cur_y, '1,1,0,3'))
            branch_ys.append(cur_y)
            cur_y += h
        last_y = branch_ys[-1]
        # Left split vertical wire needed when branching does not start directly on the left rail (x0 > 0).
        if x0 > 0:
            for vy in range(y0, last_y):
                vwires.add((x0, vy))
        # Right merge vertical wire connects all branches back to row y0 at x0 + max_w.
        merge_x = x0 + max_w
        for vy in range(y0, last_y):
            vwires.add((merge_x, vy))
        return max_w, cur_y - y0
    raise ValueError(f'Unknown network node kind: {kind}')


def _layout_rung(rung_spec: dict) -> tuple[str, str, list[str]]:
    """Lay out one canonical rung into collision-free FBR[i] element lines."""
    cells: list[tuple[int, int, str]] = []
    vwires: set[tuple[int, int]] = set()
    net_w, _ = _layout_node(rung_spec['network'], 0, 0, cells, vwires)
    # Place coils/instructions at column 7 by default (matching native CX-P layout),
    # or widen dynamically if the contact chain exceeds 7 columns.
    coil_x = max(7, net_w)

    actions = rung_spec['actions']
    cur_y = 0
    action_ys = []
    for action in actions:
        action_ys.append(cur_y)
        # Connect net_w -> coil_x - 1 horizontally on this output row.
        for hx in range(net_w, coil_x):
            cells.append((hx, cur_y, '1,1,0,3'))
        if action['kind'] == 'coil':
            cells.append((coil_x, cur_y, f'1,1,1,2,{action["target"]}, {action["flag"]}'))
        else:
            args = action['args']
            arg_str = ''.join(f',{a}, 0' for a in args)
            cells.append((coil_x, cur_y, f'1,0,{1 + len(args)},5,{action["opcode"]}, 0{arg_str}'))
        cur_y += action['height']

    # If multiple parallel right-hand outputs exist, add vertical distribution wire at net_w.
    if len(action_ys) > 1:
        for vy in range(0, action_ys[-1]):
            vwires.add((net_w, vy))

    elements: list[str] = []
    idx = 0
    for x, y, payload in cells:
        elements.append(f'       [{idx}]:="{x},{y},{payload}";')
        idx += 1
    for vx, vy in sorted(vwires):
        elements.append(f'       [{idx}]:="{vx},{vy},1,1,0,4";')
        idx += 1

    assert_no_grid_collisions(elements)
    return rung_spec['comment'], 'Flags:="1,0"', elements


def assert_no_grid_collisions(elements: list[str]) -> None:
    """Verify every FBR element has valid coordinates and zero cell collisions."""
    occupied_cells: dict[tuple[int, int], str] = {}
    occupied_vwires: set[tuple[int, int]] = set()
    seen_indices: list[int] = []
    for line in elements:
        m = re.match(r'^\s*\[(\d+)\]:="([^"]+)";$', line)
        if not m:
            raise ValueError(f'Malformed FBR element line: {line!r}')
        seen_indices.append(int(m[1]))
        parts = m[2].split(',')
        if len(parts) < 6:
            raise ValueError(f'Too few fields in FBR element: {line!r}')
        x, y, etype = int(parts[0]), int(parts[1]), int(parts[5])
        if x < 0 or y < 0:
            raise ValueError(f'Negative grid coordinates ({x},{y}) in {line!r}')
        if etype == 4:
            if (x, y) in occupied_vwires:
                raise ValueError(f'Duplicate vertical wire at ({x},{y})')
            occupied_vwires.add((x, y))
        else:
            if (x, y) in occupied_cells:
                raise ValueError(
                    f'Grid cell collision at ({x},{y}): {occupied_cells[(x, y)]!r} vs {m[2]!r}'
                )
            occupied_cells[(x, y)] = m[2]
    if seen_indices != list(range(len(elements))):
        raise ValueError(f'Element indices not contiguous 0..{len(elements) - 1}: {seen_indices}')


def ladder_rungs(groups: dict, body: dict) -> list[tuple[str, str, list[str]]]:
    """Render all ladder rungs for an FBLadder body."""
    return [_layout_rung(spec) for spec in _normalize_rungs(groups, body)]


def ladder_body(groups: dict, body: dict) -> tuple[str, str, list[str]]:
    """Backwards-compatible single-rung helper returning (comment, flags, elements)."""
    rendered = ladder_rungs(groups, body)
    if len(rendered) != 1:
        raise ValueError('ladder_body() expects a single-rung body; use ladder_rungs() for multi-rung')
    return rendered[0]


def render_fb_ladder_pou_body(groups: dict, body: dict) -> str:
    """Serialize the complete POUBody block for an FBLadder definition."""
    rendered = ladder_rungs(groups, body)
    blocks = []
    for idx, (comment, flags, elements) in enumerate(rendered):
        blocks.append(
            f'      FBR[{idx}]:=\r\n'
            '      BEGIN\r\n'
            f'       Com:="{comment}";\r\n'
            f'       {flags};\r\n'
            f'       TotEl:={len(elements)};\r\n'
            + '\r\n'.join(elements)
            + '\r\n      END;\r\n'
        )
    return (
        '    POUBody:=\r\n'
        '    BEGIN\r\n'
        '     FBProgramData:=\r\n'
        '     BEGIN\r\n'
        f'      FBRC:={len(rendered)};\r\n'
        + ''.join(blocks)
        + '     END;\r\n'
        '    END;\r\n'
    )


def replace_definition_with_ladder(source: bytes | str, groups: dict, body: dict) -> bytes:
    """Replace FunctionBlockWrapper[0] ST body with the serialized FBLadder body."""
    text = source.decode('gbk') if isinstance(source, bytes) else source
    a = text.index('  FunctionBlockWrapper[0]:=')
    b = text.index(' Programs:=', a)
    block = text[a:b]
    block = block.replace('FBType:="FBST";', 'FBType:="FBLadder";', 1)
    block = block.replace('IEC1131Type:=4;', 'IEC1131Type:=3;', 1)
    block = block.replace('FileType:=4;', 'FileType:=3;', 1)
    body_start = block.index('    STBodyText:=')
    body_end = block.index('    TaskID:=', body_start)
    serialized = render_fb_ladder_pou_body(groups, body)
    block = block[:body_start] + serialized + block[body_end:]
    if 'CanDisplayFBContents:=' not in block:
        block = block.replace('    TaskID:=', '    CanDisplayFBContents:=0;\r\n    TaskID:=', 1)
    return (text[:a] + block + text[b:]).encode('gbk')


def inspect_ladder_definition(source: bytes | str, groups: dict, body: dict, *,
                              allow_mixed_st: bool = False) -> dict:
    text = source.decode('gbk') if isinstance(source, bytes) else source
    if not allow_mixed_st:
        if text.count('FBType:="FBLadder";') != 1 or 'FBType:="FBST";' in text or 'STBodyText:=' in text:
            raise ValueError('Expected one ladder FB and no retained ST definition')
    rendered = ladder_rungs(groups, body)
    if f'FBRC:={len(rendered)};' not in text:
        raise ValueError(f'Expected FBRC:={len(rendered)}; in ladder definition')
    total_elements = 0
    for comment, _, elements in rendered:
        assert_no_grid_collisions(elements)
        if f'TotEl:={len(elements)};' not in text:
            raise ValueError(f'Missing TotEl:={len(elements)}; in ladder definition')
        for element in elements:
            if element.strip() not in text:
                raise ValueError(f'Missing ladder element: {element}')
        total_elements += len(elements)
    return dict(
        language='ladder',
        comment=rendered[0][0],
        elements=total_elements,
        rungs=len(rendered),
    )
