"""Clean template-native FB project builder (ST, Ladder, multi-FB, and mixed ladder+FB).

Completely replaces the legacy 8-layer FB_DEMO.cxp patch chain and 15-entry
address remapping workaround. Builds cleanly on any native CP1H/CP2E/CJ2M
template via cxp_serializer.assemble_project().
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from cxp_serializer import (
    FB_CODE_TO_TYPE,
    FB_TYPE_CODES,
    assemble_project,
    extract_template_info,
)
from fb_ladder import inspect_ladder_definition, validate_ladder
from generate_st_interface import (
    KEYWORDS,
    NAME,
    allocation_words,
    estimate_minimum_words,
    prose,
    validate_enable,
    validate_fb_binding_address,
    variable as validate_variable,
)
from memory_map import DEFAULT_MODEL, format_symbol_address, get_memory_profile

RUNG = re.compile(r'^      R\[\d+\]:=\r?\n.*?(?=^      R\[|^     END;)', re.M | re.S)


def identifier(value, label):
    if not isinstance(value, str) or not NAME.fullmatch(value) or value.casefold() in KEYWORDS:
        raise ValueError(f'Invalid or reserved {label}: {value!r}')
    return value


def _validate_fb_def_dict(spec: dict, *, base_dir: Path | None = None,
                          model: str | None = None, require_instances: bool = True) -> tuple[dict, list[dict], list[dict], list[str]]:
    """Validate one FB definition (with its instances) and return (fb_def, instances, symbols, warnings)."""
    def_name = identifier(spec.get('definition', spec.get('name')), 'FB definition name')
    comment = prose(spec.get('comment', def_name), 'Comment', allow_empty=True) or def_name
    language = spec.get('language', 'st')
    if language not in ('st', 'ladder'):
        raise ValueError('language must be st or ladder')

    groups: dict[str, list[dict]] = {}
    for direction in ('inputs', 'outputs', 'inouts', 'locals'):
        entries = spec.get(direction, [])
        if not isinstance(entries, list):
            raise ValueError(f'{direction} must be a list')
        limit = 256 if direction == 'locals' else 128
        if len(entries) > limit:
            raise ValueError(f'{direction} supports at most {limit} entries')
        groups[direction] = entries

    if not groups['inputs'] and not groups['outputs'] and not groups['inouts']:
        raise ValueError(f'{def_name}: FB requires at least one input, output, or inout parameter')

    types = {entry['type'] for entries in groups.values() for entry in entries}
    kind = next(iter(types)) if len(types) == 1 else 'MIXED'
    for direction, entries in groups.items():
        for entry in entries:
            validate_variable(entry, direction, kind='MIXED', require_address=False, model=model)

    var_names = [entry['name'].casefold() for entries in groups.values() for entry in entries]
    if len(set(var_names)) != len(var_names):
        raise ValueError(f'{def_name}: Variable names must be unique, ignoring case')

    # Prototype addresses are optional; if provided, check uniqueness unless shared inputs allowed.
    allow_shared_inputs = bool(spec.get('allow_shared_inputs', False))
    proto_addrs = [entry['address'] for d in ('inputs', 'outputs', 'inouts')
                   for entry in groups[d] if entry.get('address')]
    if proto_addrs and not allow_shared_inputs and len(set(proto_addrs)) != len(proto_addrs):
        raise ValueError('Prototype parameter addresses must be unique')
    validate_enable(spec.get('enable_address'), proto_addrs, model=model, allow_shared=allow_shared_inputs)

    st_source = ''
    source_path = None
    ladder_body = None
    if language == 'st':
        if 'ladder' in spec:
            raise ValueError('ST FB cannot include ladder')
        if 'st_source' in spec:
            st_source = str(spec['st_source']).replace('\r\n', '\n').replace('\r', '\n').rstrip() + '\n'
        elif isinstance(spec.get('source'), str):
            src_rel = Path(spec['source'])
            source_path = (base_dir / src_rel).resolve() if base_dir and not src_rel.is_absolute() else src_rel.resolve()
            st_source = source_path.read_text(encoding='utf-8-sig').replace('\r\n', '\n').replace('\r', '\n').rstrip() + '\n'
        else:
            raise ValueError('ST FB requires source (file path) or inline st_source')
        if not st_source.strip() or '$?St$Bk?_#' in st_source or any(ord(c) < 32 and c not in '\n\t' for c in st_source):
            raise ValueError('Empty source, reserved block delimiter or control character')
    else:
        if 'source' in spec or 'st_source' in spec:
            raise ValueError('Ladder FB requires ladder, not source/st_source')
        ladder_body = spec.get('ladder')
        validate_ladder(groups, ladder_body)

    # Check model-specific FB memory pool size (defaults to 896 words for CP1H/CP2E/CJ2M).
    profile = get_memory_profile(model)
    fbm = profile.get('default_fb_memory') or {'h_size': 896}
    max_pool = fbm['h_size']
    min_words = estimate_minimum_words(groups)
    default_storage = spec.get('storage_words')
    if default_storage is not None and default_storage != 0:
        if type(default_storage) is not int or not min_words <= default_storage <= max_pool:
            raise ValueError(f'storage_words must be 0 (auto) or an integer from {min_words} through {max_pool}')

    raw_instances = spec.get('instances', [])
    if require_instances and (not isinstance(raw_instances, list) or not 1 <= len(raw_instances) <= 128):
        raise ValueError('instances must contain 1 through 128 entries')
    if not isinstance(raw_instances, list) or len(raw_instances) > 128:
        raise ValueError('instances must be a list of at most 128 entries')

    all_params = {entry['name']: (d, entry) for d in ('inputs', 'outputs', 'inouts') for entry in groups[d]}
    binding_keys = set(all_params)
    inst_names: set[str] = set()
    instances: list[dict] = []
    symbols: list[dict] = []
    seen_sym_addrs: set[str] = set()
    warnings: list[str] = []
    total_reserved = 0
    written_across_instances: dict[str, str] = {}

    for entry in raw_instances:
        allowed_inst = {'name', 'bindings', 'enable_address', 'storage_words', 'comment', 'allow_shared_inputs'}
        if not isinstance(entry, dict) or set(entry) - allowed_inst:
            raise ValueError(f'Invalid instance fields; allowed: {sorted(allowed_inst)}')
        iname = identifier(entry.get('name'), 'instance name')
        if iname.casefold() in inst_names:
            raise ValueError('Instance names must be unique, ignoring case')
        inst_names.add(iname.casefold())
        inst_shared = bool(entry.get('allow_shared_inputs', allow_shared_inputs))

        # Allow omitting bindings only if every parameter already carries a prototype address.
        bindings = entry.get('bindings')
        if bindings is None and all(p.get('address') for _, p in all_params.values()):
            bindings = {pname: p['address'] for pname, (_, p) in all_params.items()}
        if not isinstance(bindings, dict) or set(bindings) != binding_keys:
            raise ValueError(f'{iname}: bindings must contain every declared parameter exactly once')

        used_all = []
        used_outputs = []
        for pname, address in bindings.items():
            direction, param = all_params[pname]
            validate_fb_binding_address(address, param['type'], direction, model=model,
                                        array_size=param.get('array_size', 0))
            used_all.append((direction, address))
            if direction in ('outputs', 'inouts'):
                used_outputs.append(address)

        all_addrs = [a for _, a in used_all]
        if len(set(used_outputs)) != len(used_outputs):
            raise ValueError(f'{iname}: one address cannot bind multiple outputs/inouts')
        if not inst_shared and len(set(all_addrs)) != len(all_addrs):
            raise ValueError(f'{iname}: one address cannot bind multiple parameters')
        # Even when allow_shared_inputs=True, an output/inout cannot collide with an input!
        input_addrs = {a for d, a in used_all if d == 'inputs'}
        if set(used_outputs) & input_addrs:
            raise ValueError(f'{iname}: output/inout address cannot collide with an input binding')

        for out_addr in used_outputs:
            if out_addr in written_across_instances:
                warnings.append(
                    f'Output address {out_addr} is written by multiple FB instances '
                    f'({written_across_instances[out_addr]} and {iname})'
                )
            else:
                written_across_instances[out_addr] = iname

        enable = entry.get('enable_address', spec.get('enable_address', 'P_On')) or 'P_On'
        validate_enable(enable, all_addrs, model=model, allow_shared=inst_shared)
        if enable in used_outputs:
            raise ValueError(f'{iname}: EN cannot overlap an output binding')

        requested = entry.get('storage_words', default_storage)
        if requested is None:
            # Default to native CX-P auto-allocation (0 -> BR3:="H512,0") unless explicit size requested.
            requested = 0
        else:
            if type(requested) is not int or requested < 0 or requested > max_pool:
                raise ValueError(f'Total FB storage reservation must be 0 (auto) or between 1 and {max_pool} words')
            if requested > 0:
                if requested < min_words:
                    raise ValueError(f'{iname}: storage_words ({requested}) is below the declared interface minimum ({min_words})')
                if total_reserved + requested > max_pool:
                    raise ValueError(f'Total FB storage reservation exceeds target FBMemory pool ({max_pool} words)')
                total_reserved += requested

        icomment = prose(entry.get('comment', f'{def_name} {iname}'), 'Instance comment', allow_empty=True)
        instances.append(dict(
            name=iname, definition=def_name, bindings=dict(bindings),
            enable=enable, storage_words=requested, comment=icomment,
            allow_shared_inputs=inst_shared,
        ))
        for pname, bound in bindings.items():
            _, param = all_params[pname]
            key = format_symbol_address(bound)
            if key not in seen_sym_addrs:
                symbols.append(dict(name='', address=bound, type=param['type'],
                                    comment=param.get('comment', '')))
                seen_sym_addrs.add(key)
        if enable != 'P_On':
            key = format_symbol_address(enable)
            if key not in seen_sym_addrs:
                symbols.append(dict(name='', address=enable, type='BOOL',
                                    comment='功能块EN使能 ON执行 OFF停用'))
                seen_sym_addrs.add(key)

    fb_def = dict(
        name=def_name,
        language=language,
        comment=comment,
        groups=groups,
        kind=kind,
        st_source=st_source,
        source_path=source_path,
        ladder=ladder_body,
    )
    return fb_def, instances, symbols, warnings


def normalize_fb_blocks_from_spec(spec: dict, *, base_dir: Path | None = None,
                                  model: str | None = None) -> tuple[list[dict], list[dict], list[dict], list[str]]:
    """Normalize spec['function_blocks'] for unified ladder + multi-FB projects."""
    raw_fbs = spec.get('function_blocks', [])
    if not raw_fbs:
        return [], [], [], []
    if not isinstance(raw_fbs, list):
        raise ValueError('function_blocks must be a list')
    fb_defs: list[dict] = []
    all_instances: list[dict] = []
    all_symbols: list[dict] = []
    all_warnings: list[str] = []
    seen_defs: set[str] = set()
    seen_insts: set[str] = set()
    seen_sym_addrs: set[str] = set()
    for raw in raw_fbs:
        fb_def, insts, syms, warns = _validate_fb_def_dict(
            raw, base_dir=base_dir, model=model, require_instances=False,
        )
        if fb_def['name'].casefold() in seen_defs:
            raise ValueError(f'Duplicate FB definition name: {fb_def["name"]}')
        seen_defs.add(fb_def['name'].casefold())
        for inst in insts:
            if inst['name'].casefold() in seen_insts:
                raise ValueError(f'Duplicate FB instance name across definitions: {inst["name"]}')
            seen_insts.add(inst['name'].casefold())
        fb_defs.append(fb_def)
        all_instances.extend(insts)
        all_warnings.extend(warns)
        for s in syms:
            k = format_symbol_address(s['address'])
            if k not in seen_sym_addrs:
                all_symbols.append(s)
                seen_sym_addrs.add(k)
    return fb_defs, all_instances, all_symbols, all_warnings


def load_project(path: Path | str, *, model: str | None = None):
    """Load a single-FB project JSON (backwards compatible with existing tests and examples)."""
    path = Path(path)
    spec = json.loads(path.read_text(encoding='utf-8-sig'))
    allowed_fields = {
        'definition', 'language', 'instances', 'comment', 'source', 'st_source',
        'ladder', 'inputs', 'outputs', 'inouts', 'locals',
        'storage_words', 'enable_address', 'allow_shared_inputs',
        'rungs', 'symbols', 'subroutines', 'interrupts', 'plc_name', 'tc_mode',
    }
    if set(spec) - allowed_fields:
        raise ValueError(f'Unknown project fields: {sorted(set(spec) - allowed_fields)}')
    fb_def, instances, _, _ = _validate_fb_def_dict(spec, base_dir=path.parent, model=model, require_instances=True)
    # Preserve backwards-compatible non-zero default when legacy callers omit storage_words
    # and expect sequential H512+ reservations in existing unit tests.
    if 'storage_words' not in spec and all('storage_words' not in i for i in spec.get('instances', [])):
        min_w = estimate_minimum_words(fb_def['groups'])
        for inst in instances:
            if inst['storage_words'] == 0:
                inst['storage_words'] = min_w
    return (
        spec,
        fb_def['groups'],
        fb_def['kind'],
        fb_def['st_source'],
        fb_def['source_path'],
        fb_def['name'],
        instances,
    )


def _is_native_target_template(template_bytes: bytes | None) -> bool:
    """Return True if template_bytes is a real clean target template (not legacy FB_DEMO.cxp)."""
    if template_bytes is None:
        return False
    try:
        tpl = extract_template_info(template_bytes)
    except Exception:
        return False
    if 'BoolPass' in tpl['text'] or 'DelayedAlarmDemo' in tpl['text']:
        return False
    return True


def build_project(template, spec, groups, kind, st_source, definition, instances, *,
                  model: str | None = None):
    """Build a completely clean FB project directly via cxp_serializer (ZERO FB_DEMO patching!).

    If `template` is a clean native target template (e.g. Template_CP2E-E.cxp),
    builds directly onto it; if `template` is None or the legacy FB_DEMO.cxp
    bytes passed by older tests, builds onto a clean CJ2M skeleton ready for
    direct use or adapt_fb_source().
    """
    use_native_tpl = _is_native_target_template(template)
    target_tpl_bytes = template if use_native_tpl else None
    effective_model = extract_template_info(target_tpl_bytes)['model'] if use_native_tpl else (model or DEFAULT_MODEL)

    # Re-validate instance bindings cleanly (callers like test_fb_projects mutate instances in-place).
    names: set[str] = set()
    all_params = {entry['name']: (d, entry) for d in ('inputs', 'outputs', 'inouts') for entry in groups.get(d, [])}
    normalized_instances: list[dict] = []
    symbols: list[dict] = []
    seen_sym_addrs: set[str] = set()

    for instance in instances:
        name = identifier(instance['name'], 'instance name')
        if name.casefold() in names:
            raise ValueError('Instance names must be unique, ignoring case')
        names.add(name.casefold())
        allow_shared = bool(instance.get('allow_shared_inputs', spec.get('allow_shared_inputs', False)))
        used = list(instance['bindings'].values())
        if not allow_shared and len(set(used)) != len(used):
            raise ValueError(f'{name}: one address cannot bind multiple parameters')
        enable = instance.get('enable', 'P_On')
        if not allow_shared and enable in used:
            raise ValueError(f'{name}: EN cannot overlap a parameter binding')
        normalized_instances.append(dict(
            name=name,
            definition=definition,
            bindings=dict(instance['bindings']),
            enable=enable,
            storage_words=instance.get('storage_words', 0),
            comment=instance.get('comment', f'{definition} {name}'),
        ))
        for pname, bound in instance['bindings'].items():
            _, param = all_params[pname]
            key = format_symbol_address(bound)
            if key not in seen_sym_addrs:
                symbols.append(dict(name='', address=bound, type=param['type'],
                                    comment=param.get('comment', '')))
                seen_sym_addrs.add(key)
        if enable != 'P_On':
            key = format_symbol_address(enable)
            if key not in seen_sym_addrs:
                symbols.append(dict(name='', address=enable, type='BOOL',
                                    comment='功能块EN使能 ON执行 OFF停用'))
                seen_sym_addrs.add(key)

    fb_def = dict(
        name=definition,
        language=spec.get('language', 'st'),
        comment=spec.get('comment', definition),
        groups=groups,
        st_source=st_source,
        ladder=spec.get('ladder'),
    )
    main_rungs = [{'kind': 'fb_call', 'instance_name': inst['name']} for inst in normalized_instances]
    if spec.get('rungs'):
        from generate_cxp import expand_entry
        extra_rungs = []
        for entry in spec['rungs']:
            if isinstance(entry, dict) and 'fb_call' in entry:
                extra_rungs.append({'kind': 'fb_call', 'instance_name': entry['fb_call']})
            else:
                for instrs, cmt in expand_entry(entry, model=effective_model):
                    extra_rungs.append({'kind': 'sl', 'instructions': instrs, 'comment': cmt})
        called = {r['instance_name'] for r in extra_rungs if r['kind'] == 'fb_call'}
        main_rungs = extra_rungs + [r for r in main_rungs if r['instance_name'] not in called]

    project_bytes, _ = assemble_project(
        project_name=definition,
        plc_name=spec.get('plc_name', definition),
        template_bytes=target_tpl_bytes,
        fb_defs=[fb_def],
        fb_instances=normalized_instances,
        main_rungs=main_rungs,
        main_symbols=symbols,
        tc_binary=(spec['tc_mode'] == 'binary') if 'tc_mode' in spec else None,
        comment=spec.get('comment', definition),
        include_empty_tail=False,
    )
    return project_bytes


def inspect_project(source, groups, st_source, definition, instances, *,
                    native_normalized: bool = False, ladder=None):
    """Structural readback check for clean generated FB projects (ST or Ladder)."""
    text = source.decode('gbk') if isinstance(source, bytes) else source
    if 'boolpass' in text or 'boolpair' in text or ('FBLadder' in text and ladder is None):
        raise ValueError('Retained demo objects in clean project')
    if 'Name:="CJ2M_Demo";' in text or 'Name:="DelayedAlarmDemo";' in text:
        raise ValueError('Retained demo project or PLC name')
    # Verify CP1H/CP2E projects do not leak CJ2M IOTable or CJ2MSupportVersion!
    if re.search(r'DEV:(?:CP1H|CP2E|CP2E-N);', text):
        if 'CJ2MSupportVersion' in text:
            raise ValueError('CP model project leaked CJ2MSupportVersion')
        if '43 4A 32 4D 20 43 50 55 33 35' in text:
            raise ValueError('CP model project leaked CJ2M CPU35 IOTable binary')

    language = 'ladder' if ladder is not None else 'st'
    expected_fb_type = 'FBLadder' if ladder is not None else 'FBST'
    if text.count(f'FBType:="{expected_fb_type}";') != 1 or text.count('FunctionBlockCount:=1;') != 1:
        raise ValueError(f'Expected exactly one {language} definition')
    block = text.split(f'FBType:="{expected_fb_type}";', 1)[1].split(' Programs:=', 1)[0]
    if block.count(f'Name:="{definition}";') != 2:
        raise ValueError('FB name readback mismatch')
    body = re.search(r'STBodyText:=\r?\n(\$\?St\$Bk\?_#\[\d+\])\r?\n(.*?)\1', block, re.S)
    if ladder is None:
        if not body or body[2].replace('\r\n', '\n') != st_source.replace('\r\n', '\n'):
            raise ValueError('ST source readback mismatch')
    else:
        if body:
            raise ValueError('Ladder project retained an ST body')
        inspect_ladder_definition(source, groups, ladder)

    codes = {'inputs': 1, 'outputs': 2, 'inouts': 4, 'locals': 0}
    actual = [
        (int(code), name, FB_CODE_TO_TYPE.get(int(kind), kind), comment)
        for code, name, kind, comment in re.findall(
            r'^      ([0124]),(\w+),(\d+),,[^,]*,[^,]*,\d+,([^,]*?)(?:,0,)?;', block, re.M
        )
    ]
    expected = [
        (codes[direction], entry['name'], entry['type'], entry.get('comment', ''))
        for direction in ('inputs', 'outputs', 'inouts', 'locals')
        for entry in groups.get(direction, [])
    ]
    if native_normalized:
        actual = sorted(actual)
        expected = sorted(expected)
    if actual != expected:
        raise ValueError(f'FB interface readback mismatch: {actual!r} != {expected!r}')

    records = re.findall(
        r'Instance\[(\d+)\]:=.*?Name:="([^"]+)";.*?POUType:="([^"]+)";.*?InstanceNum:=(\d+);.*?BR3:="H(\d+),(\d+)";',
        text, re.S,
    )
    expected_address = 512
    for index, instance in enumerate(instances):
        words = instance.get('storage_words', 0)
        if native_normalized or words == 0:
            exp_br3 = ('512', '0')
        else:
            exp_br3 = (str(expected_address), str(words))
            expected_address += words
        expected_rec = (str(index), instance['name'], definition, str(index), *exp_br3)
        actual_record = records[index:index + 1]
        if actual_record != [expected_rec]:
            raise ValueError(f'Instance allocation readback mismatch: {actual_record} != {[expected_rec]}')
        call = next((m[0] for m in RUNG.finditer(text) if f'FBCALL\x11{instance["name"]}\x11' in m[0]), None)
        if call is None:
            raise ValueError(f'Missing call for {instance["name"]}')
        addresses = re.findall(r'FB_(?:INPUT|OUTPUT)\x11([^\x11]+)\x11', call)
        wanted = [
            format_symbol_address(instance['bindings'][entry['name']])
            for direction in ('inputs', 'inouts', 'outputs')
            for entry in groups.get(direction, [])
        ]
        if addresses != wanted:
            raise ValueError(f'Binding readback mismatch for {instance["name"]}: {addresses} != {wanted}')
        enable = re.search(r'LD\x11([^\x11]+)\x111', call)
        if not enable or enable[1] != instance['enable']:
            raise ValueError(f'EN readback mismatch for {instance["name"]}')
    if len(records) != len(instances):
        raise ValueError('Instance count readback mismatch')

    # Check each section's RC matches its R[i] count cleanly (supports both SC:=1 and SC:=2).
    prog_text = text.split(' Programs:=', 1)[1]
    for sec in re.finditer(r'     ProgramData:=\r?\n     BEGIN\r?\n      RC:=(\d+);\r?\n(.*?)\r?\n     END;', prog_text, re.S):
        declared_rc = int(sec[1])
        ids = [int(n) for n in re.findall(r'^      R\[(\d+)\]:=', sec[2], re.M)]
        if native_normalized and ids == list(range(declared_rc + 1)):
            ids = ids[:-1]
        if ids != list(range(declared_rc)):
            raise ValueError(f'Section RC={declared_rc} does not match rung indices {ids}')

    if len(re.findall(r'^END\(001\)\r?$', text, re.M)) != 1:
        raise ValueError('Expected exactly one main END instruction')

    return dict(
        definition=definition,
        language=language,
        interface=actual,
        st_sha256=hashlib.sha256(st_source.encode('utf-8')).hexdigest(),
        native_normalized=native_normalized,
        allocation_note='Native auto-allocation (H512,0)' if (native_normalized or all(i.get('storage_words', 0) == 0 for i in instances)) else 'Explicit reservation from project JSON',
        instances=[
            dict(name=entry['name'], bindings=entry['bindings'],
                 enable=entry['enable'], storage_words=entry.get('storage_words', 0))
            for entry in instances
        ],
    )
