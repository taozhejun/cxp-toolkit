"""Evidence-scoped model preflight with per-model memory bounds checking.

Compilation evidence is recorded separately from runtime verification.
"""
from __future__ import annotations

import json
from pathlib import Path
import re

from memory_map import MODEL_MEMORY, check_operand_for_model

ROOT = Path(__file__).resolve().parent
TABLE = ROOT / 'model_capabilities.json'

_RE_MSKS_INTERVAL = re.compile(r'^(?:#[0-9A-Fa-f]{4}|&(?:0|[1-9][0-9]{0,4})|[DWHA](?:0|[1-9][0-9]{0,4}))$')


def opcode(text: str) -> str:
    match = re.match(r'^(?:LD|AND|OR)\s+TSTN?\b', text, re.IGNORECASE)
    mnemonic = match[0] if match else text.split()[0]
    return re.sub(r'\(\d+\)$', '', mnemonic).upper()


def model_from_source(source: bytes | str) -> str:
    text = source.decode('gbk') if isinstance(source, bytes) else source
    config = re.search(r'Config:="([^"]+)";', text)
    if not config:
        raise ValueError('Missing native Config')
    dev = re.search(r'DEV:([^;]+);', config[1])[1]
    cpu = re.search(r'CPU:([^;]+);', config[1])[1]
    return f'{dev}/{cpu}'


def source_instructions(source: bytes | str):
    text = source.decode('gbk') if isinstance(source, bytes) else source
    lines = text.replace('\r', '').splitlines()
    program, rung = '?', '?'
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        match = re.fullmatch(r'Program\[(\d+)\]:=', line)
        if match:
            program = match[1]
        match = re.fullmatch(r'R\[(\d+)\]:=', line)
        if match:
            rung = match[1]
        if line == 'SL:=':
            index += 1
            while index < len(lines) and not lines[index].strip():
                index += 1
            if index >= len(lines):
                raise ValueError('Missing SL delimiter')
            marker = lines[index].strip()
            index += 1
            while index < len(lines) and lines[index].strip() != marker:
                instruction = lines[index].strip()
                if instruction and not instruction.startswith(("'", '//')):
                    yield f'Program[{program}]/R[{rung}]/line {index + 1}', instruction
                index += 1
            if index >= len(lines):
                raise ValueError('Unclosed SL string')
        index += 1


def _program_tasks(text: str) -> list[int]:
    """Extract non-cyclic Program TaskIDs ONLY from the Programs:= block.

    FunctionBlockWrapper blocks also carry TaskID:=0/1/... which must not be
    confused with PLC interrupt tasks.
    """
    marker = ' Programs:='
    idx = text.find(marker)
    if idx < 0:
        return []
    programs_section = text[idx:]
    return [int(n) for n in re.findall(r'TaskID:=(\d+);', programs_section) if int(n) < 256]


def _check_fb_features_in_source(text: str, model: str, issues: list[dict]) -> None:
    """Check model-specific FB language / variable limitations (e.g. VAR_IN_OUT, STRING, LREAL)."""
    mem = MODEL_MEMORY.get(model)
    if not mem:
        return
    fb_start = text.find(' FunctionBlocks:=')
    prog_start = text.find(' Programs:=', fb_start if fb_start >= 0 else 0)
    if fb_start < 0:
        return
    fb_section = text[fb_start:prog_start if prog_start > fb_start else len(text)]
    for m in re.finditer(r'PouVarList:=\r?\n\s*BEGIN_LIST_\$#\[\d+\]\r?\n(.*?)\s*END_LIST', fb_section, re.S):
        for raw_line in m[1].splitlines():
            parts = [p.strip() for p in raw_line.strip().rstrip(';').split(',')]
            if len(parts) < 3:
                continue
            direction, name, tcode = parts[0], parts[1], parts[2]
            if direction == '4' and not mem.get('fb_inout_supported', False):
                issues.append(dict(
                    level='error', code='fb_inout_unsupported', location=f'FB/{name}',
                    message=f'{model} 单元版本不支持功能块 VAR_IN_OUT 参数 ({name})',
                    evidence='Native CX-Programmer compiler unit version 1.0 check',
                ))
            if tcode == '15' and not mem.get('fb_string_supported', False):
                issues.append(dict(
                    level='error', code='fb_string_unsupported', location=f'FB/{name}',
                    message=f'{model} 单元版本不支持功能块 STRING 类型 ({name})',
                    evidence='Native CX-Programmer compiler unit version 1.0 check',
                ))
            if tcode == '11' and not mem.get('fb_lreal_supported', False):
                issues.append(dict(
                    level='error', code='fb_lreal_unsupported', location=f'FB/{name}',
                    message=f'{model} 不支持功能块 LREAL 类型 ({name})',
                    evidence='Native CX-Programmer compiler check',
                ))


def check_instructions(model: str, instructions, *, binary: bool = False, tasks=(),
                       function_blocks: bool = False, st: bool = False,
                       check_addresses: bool = True, use_kbase: bool = False):
    table = json.loads(TABLE.read_text(encoding='utf-8'))
    profile = table['models'].get(model)
    issues = []

    def issue(level, code, location, message, evidence=None):
        issues.append(dict(level=level, code=code, location=location, message=message, evidence=evidence))

    if profile is None:
        if model == 'CJ2M/CPU35':
            # CJ2M/CPU35 is the baseline validated PLC; validate memory bounds directly.
            profile = dict(unsupported={}, compiler_rejected_unverified={}, compile_observed={},
                           features=dict(fb_st=dict(status='compile_verified', evidence='CJ2M baseline'),
                                         scheduled_interrupt=dict(status='compile_verified', task=2, evidence='CJ2M baseline'),
                                         timer_mode=dict(status='compile_verified', evidence='CJ2M supports mixed BCD/binary')),
                           address_ranges=dict(status='verified'))
        else:
            issue('error', 'unknown_model', 'model', f'型号 {model} 尚未接入能力表')
            return dict(model=model, can_proceed=False, issues=issues)

    if function_blocks or st:
        feature = profile['features']['fb_st']
        if feature['status'] == 'manual_unsupported':
            issue('error', 'fb_st_unsupported', 'programs',
                  '官方P150替代指南第20页：CP1E不提供功能块容量，仅支持梯形图；不能生成FB/ST', feature['evidence'])
        elif feature['status'] != 'compile_verified':
            issue('error', 'fb_st_unverified', 'programs',
                  '该型号FB/ST尚未取得适用的编译证据；当前禁止按已支持功能生成，不宣称硬件不支持', feature['evidence'])

    bcd = {'TIM', 'TIMH', 'TMHH', 'TTIM', 'CNT', 'CNTR', 'CNR'}
    binops = {'TIMX', 'TIMHX', 'TMHHX', 'TTIMX', 'CNTX', 'CNTRX', 'CNRX'}
    uses_interrupt = False
    instruction_list = list(instructions)
    for location, instruction in instruction_list:
        op = opcode(instruction)
        base = op.lstrip('@')
        if check_addresses and model in MODEL_MEMORY:
            parts = instruction.split()
            for token in parts[1:]:
                ok, err = check_operand_for_model(token, model)
                if not ok:
                    issue('error', 'address_out_of_range', location, f'{model}：{instruction}；{err}',
                          'memory_map.py (manual + native F7 verified bounds)')
        unsupported = profile['unsupported'].get(op)
        if unsupported is None and op not in profile['compile_observed']:
            unsupported = profile['unsupported'].get(base)
        if unsupported:
            issue('error', 'unsupported_instruction', location,
                  f'{model}：{instruction}；官方手册明确不支持（{unsupported["evidence"]}）', unsupported['evidence'])
            continue
        rejected = profile['compiler_rejected_unverified'].get(base)
        if rejected:
            issue('error', 'instruction_unverified', location,
                  f'{model}：{instruction} 原生编译拒绝，且未收录于W483指令表；保守阻断，但不宣称厂家明确不支持',
                  rejected['evidence'])
            continue
        if model.startswith('CP1H/') and ((binary and base in bcd) or (not binary and base in binops)):
            issue('error', 'timer_mode_mismatch', location,
                  f'{instruction} 与资源级 TCSettingBinary={int(binary)} 不兼容；BCD与二进制案例须分开',
                  profile['features']['timer_mode']['evidence'])
        if base == 'MSKS':
            uses_interrupt = True
            operands = instruction.split()[1:]
            if model != 'CJ2M/CPU35':
                if len(operands) != 2 or operands[0] != '4':
                    issue('error', 'msks_unverified_parameters', location,
                          '当前仅验证 MSKS 4 非零间隔启动、MSKS 4 #0000停止；其他参数未开放，不能沿用CJ2M的N=5',
                          profile['features']['scheduled_interrupt']['evidence'])
                elif not _RE_MSKS_INTERVAL.fullmatch(operands[1]):
                    issue('error', 'msks_invalid_interval', location,
                          f'MSKS 4 间隔操作数格式非法: {operands[1]!r}',
                          profile['features']['scheduled_interrupt']['evidence'])
                elif operands[1].startswith('&') and int(operands[1][1:]) > 9999:
                    issue('error', 'msks_invalid_interval', location,
                          f'MSKS 4 十进制间隔超出 0..9999 范围: {operands[1]!r}',
                          profile['features']['scheduled_interrupt']['evidence'])
                elif operands[1].startswith('#') and operands[1] != '#0000':
                    try:
                        val = int(operands[1][1:], 10)
                    except ValueError:
                        val = -1
                    if not 1 <= val <= 9999:
                        issue('warning', 'msks_interval_unverified', location,
                              'MSKS 4 十六进制/非标准间隔需按型号手册确认单位与范围')
        if model != 'CJ2M/CPU35' and op not in profile['compile_observed']:
            issue('warning', 'instruction_unverified', location,
                  f'{instruction} 尚无该型号的无错误编译案例，不能宣称已支持')

    if uses_interrupt:
        expected = profile['features']['scheduled_interrupt']['task']
        if set(tasks) != {expected}:
            issue('error', 'interrupt_task_mismatch', 'interrupts',
                  f'当前已验证定时中断任务为 {expected}，实际为 {list(tasks)}',
                  profile['features']['scheduled_interrupt']['evidence'])
    elif tasks:
        issue('warning', 'task_unverified', 'interrupts', '非本轮定时中断结构的任务配置未验证')

    if model in MODEL_MEMORY:
        # Keep advisory notice for compatibility with capability tests while noting bounds check ran.
        if profile.get('address_ranges', {}).get('status') == 'unverified':
            issue('warning', 'address_ranges_unverified', 'addresses',
                  '已按 memory_map 执行型号主存区边界检查；特殊I/O单元与扩展地址仍需原生编译确认')

    kbase_result = None
    if use_kbase and instruction_list and '/' in model:
        from env_tools import validate_instructions_with_kbase
        plc, cpu = model.split('/', 1)
        kbase_result = validate_instructions_with_kbase(plc, cpu, instruction_list)
        if kbase_result.get('available'):
            for item in kbase_result.get('issues', []):
                issue(item['level'], 'kbase_diagnostic', item['location'],
                      f'KBase: {item["message"]} ({item["instruction"]})', 'OMRON KBaseComp2')

    report = dict(
        model=model,
        can_proceed=not any(i['level'] == 'error' for i in issues),
        scope='manual restrictions, memory bounds and compile evidence; not runtime verification',
        address_bounds_checked=model in MODEL_MEMORY and check_addresses,
        issues=issues,
    )
    if kbase_result is not None:
        report['kbase_validation'] = kbase_result
    return report


def check_source(source: bytes | str, model: str | None = None, *, use_kbase: bool = False):
    text = source.decode('gbk') if isinstance(source, bytes) else source
    model = model or model_from_source(text)
    mode = re.search(r'TCSettingBinary:=(\d+);', text)
    tasks = _program_tasks(text)
    report = check_instructions(
        model, source_instructions(text),
        binary=bool(mode and int(mode[1])),
        tasks=tasks,
        function_blocks='FBType:=' in text,
        st='FBType:="FBST"' in text,
        use_kbase=use_kbase,
    )
    if 'FBType:=' in text:
        _check_fb_features_in_source(text, model, report['issues'])
        report['can_proceed'] = not any(i['level'] == 'error' for i in report['issues'])
    return report


def check_spec(spec: dict, model: str, instructions_for, binary: bool = False, *, use_kbase: bool = False):
    instructions = []
    bodies = [('main', spec.get('rungs', []))]
    bodies += [(f'subroutine[{s["number"]}]', s['rungs']) for s in spec.get('subroutines', [])]
    bodies += [(f'interrupt[{s["task"]}]', s['rungs']) for s in spec.get('interrupts', [])]
    for name, rungs in bodies:
        for index, rung in enumerate(rungs):
            if isinstance(rung, dict) and 'fb_call' in rung:
                continue
            instructions.extend((f'{name}/rungs[{index}]', line) for line in instructions_for(rung, model=model))
    fbs = spec.get('function_blocks', [])
    has_fb = bool(fbs) or bool(spec.get('definition'))
    has_st = any(fb.get('language', 'st') == 'st' for fb in fbs) or (
        bool(spec.get('definition')) and spec.get('language', 'st') == 'st'
    )
    return check_instructions(
        model, instructions, binary=binary,
        tasks=[s['task'] for s in spec.get('interrupts', [])],
        function_blocks=has_fb, st=has_st, use_kbase=use_kbase,
    )


def require_compatible(report: dict) -> None:
    errors = [f"{i['location']}: {i['message']}" for i in report['issues'] if i['level'] == 'error']
    if errors:
        raise ValueError('型号能力检查未通过：\n' + '\n'.join(errors))
