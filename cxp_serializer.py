"""Clean, template-native CXP text serializer for ladder, multi-FB, and mixed projects.

Builds directly onto a target PLC's native template (or a clean CJ2M/CPU35 base)
without any legacy FB_DEMO.cxp monkey-patching, preserving the target model's
genuine Config, FBMemory, IOTable, UnitSetup, and ProgramCheckOptions verbatim.
"""
from __future__ import annotations

import re
from pathlib import Path

from cxp_project_codec import unpack
from memory_map import MODEL_MEMORY, format_symbol_address, get_memory_profile

# Native CX-Programmer PouVarList type codes verified against CX-P 9.73 F7 compiler.
FB_TYPE_CODES = {
    'BOOL': (0, 'FALSE', 0),
    'INT': (1, '0', 1),
    'UINT': (2, '0', 1),
    'DINT': (3, '0', 2),
    'UDINT': (4, '0', 2),
    'LINT': (5, '0', 4),
    'ULINT': (6, '0', 4),
    'WORD': (7, '0', 1),
    'DWORD': (8, '0', 2),
    'LWORD': (9, '0', 4),
    'REAL': (10, '0.0', 2),
    'LREAL': (11, '0.0', 4),
    'COUNTER': (12, '', 0),
    'TIMER': (13, '', 0),
    'STRING': (15, '', 16),
}
FB_CODE_TO_TYPE = {code: name for name, (code, _, _) in FB_TYPE_CODES.items()}

FB_DIR_CODES = {
    'locals': 0,
    'inputs': 1,
    'outputs': 2,
    'inouts': 4,
}
FB_CODE_TO_DIR = {v: k for k, v in FB_DIR_CODES.items()}

CJ2M_DEFAULT_CONFIG = (
    '[PROJECT]HANDLE:3;KEY:!D0001;'
    '[DEV]DEV:CJ2M;CPU:CPU35;'
    '[NET]NET:SYSWAY;TMO:2000;FRAME:540;'
    '[DRVR]PORT:COM1,19200,Even,7,2;'
)


def extract_template_info(template_bytes: bytes) -> dict:
    """Parse native metadata and FBMemory pool parameters from a template .cxp."""
    text = unpack(template_bytes).decode('gbk')
    config_m = re.search(r'Config:="([^"]+)";', text)
    if not config_m:
        raise ValueError('Template has no native Config:="..."; field')
    config_val = config_m[1]
    dev_m = re.search(r'(?:\[DEV\]|;)DEV:([^;]+);', config_val)
    cpu_m = re.search(r';CPU:([^;]+);', config_val)
    net_m = re.search(r';NET:([^;]+);', config_val)
    if not dev_m or not cpu_m:
        raise ValueError(f'Template Config missing DEV/CPU: {config_val!r}')
    model = f'{dev_m[1]}/{cpu_m[1]}'

    # Parse target template FBMemory pool if present so instance BR0..BR4 match hardware.
    fb_mem = None
    fbm_m = re.search(r' FBMemory:=\r?\n BEGIN\r?\n(.*?)\r?\n END;', text, re.S)
    if fbm_m:
        body = fbm_m[1]
        br0 = re.search(r'BR\[0\]:="T(\d+),(\d+)";', body)
        br1 = re.search(r'BR\[1\]:="C(\d+),(\d+)";', body)
        br3 = re.search(r'BR\[3\]:="H(\d+),(\d+)";', body)
        br4 = re.search(r'BR\[4\]:="H(\d+),(\d+)";', body)
        if br0 and br1 and br3 and br4:
            fb_mem = dict(
                t_base=int(br0[1]), t_size=int(br0[2]),
                c_base=int(br1[1]), c_size=int(br1[2]),
                h_base=int(br3[1]), h_size=int(br3[2]),
                h_ret_base=int(br4[1]), h_ret_size=int(br4[2]),
            )
    if fb_mem is None and model in MODEL_MEMORY and MODEL_MEMORY[model]['default_fb_memory']:
        d = MODEL_MEMORY[model]['default_fb_memory']
        fb_mem = {k: d[k] for k in ('t_base', 't_size', 'c_base', 'c_size',
                                    'h_base', 'h_size', 'h_ret_base', 'h_ret_size')}
    tc_m = re.search(r'TCSettingBinary:=(\d+);', text)
    return dict(
        text=text,
        config=config_m[0],
        config_value=config_val,
        plc=dev_m[1],
        cpu=cpu_m[1],
        network=net_m[1] if net_m else None,
        model=model,
        fb_memory=fb_mem,
        tc_binary=bool(tc_m and int(tc_m[1])),
    )


def _find_balanced_block(text: str, header_prefix: str, start: int = 0) -> tuple[int, int] | None:
    """Locate a `Header:=\r\n BEGIN\r\n ... \r\n END;\r\n` block by indentation depth."""
    idx = text.find(header_prefix, start)
    if idx < 0:
        return None
    line_start = text.rfind('\n', 0, idx)
    line_start = 0 if line_start < 0 else line_start + 1
    header_eol = text.find('\n', idx)
    if header_eol < 0:
        return None
    header_line = text[line_start:header_eol].rstrip('\r')
    indent = len(header_line) - len(header_line.lstrip(' '))
    begin_line = ' ' * indent + 'BEGIN'
    end_line = ' ' * indent + 'END;'
    pos = header_eol + 1
    depth = 0
    while pos < len(text):
        eol = text.find('\n', pos)
        if eol < 0:
            eol = len(text)
        line = text[pos:eol].rstrip('\r')
        if line == begin_line:
            depth += 1
        elif line == end_line:
            depth -= 1
            if depth == 0:
                return line_start, min(eol + 1, len(text))
        pos = eol + 1
    return None


def _max_marker_id(text: str) -> int:
    ids = [int(x) for x in re.findall(r'(?:\$\?St\$Bk\?_#|BEGIN_LIST_\$#)\[(\d+)\]', text)]
    return max(ids, default=100)


def _render_fb_memory_block(model: str) -> str:
    profile = get_memory_profile(model)
    fbm = profile['default_fb_memory']
    if not fbm:
        return ''
    extra = ''
    num_regs = 5
    if model == 'CJ2M/CPU35':
        extra = (
            '  BR[5]:="A958,1";\r\n'
            '  BR[6]:="A959,1";\r\n'
            '  BR[7]:=",-1";\r\n'
            '  BR[8]:=",-1";\r\n'
        )
        num_regs = 9
    return (
        ' FBMemory:=\r\n'
        ' BEGIN\r\n'
        f'  BR[0]:="T{fbm["t_base"]},{fbm["t_size"]}";\r\n'
        f'  BR[1]:="C{fbm["c_base"]},{fbm["c_size"]}";\r\n'
        f'  BR[3]:="H{fbm["h_base"]},{fbm["h_size"]}";\r\n'
        f'  BR[4]:="H{fbm["h_ret_base"]},{fbm["h_ret_size"]}";\r\n'
        f'{extra}'
        f'  NumRegisters:={num_regs};\r\n'
        '  StackSettings:=\r\n'
        '  BEGIN\r\n'
        f'   StartAddress:="{fbm["stack_start"]}";\r\n'
        f'   WordSize:={fbm["stack_words"]};\r\n'
        f'   BitSize:={fbm["stack_bits"]};\r\n'
        '  END;\r\n'
        '  ShareSFCMemoryWithFBNonRetain:=true;\r\n'
        ' END;\r\n'
    )


def _default_br2(model: str) -> str:
    # Observed in native CX-Programmer saves: CP2E uses #000001FF,0; CJ2M/CP1H use #00009FFF,0.
    return '#000001FF,0' if model.startswith(('CP2E/', 'CP2E-N/')) else '#00009FFF,0'


def render_fb_definitions(fb_defs: list[dict], marker_start: int) -> tuple[str, dict[str, str], int]:
    """Serialize FunctionBlocks:= block for 1..N ST and/or Ladder FB definitions.

    Returns (block_text, version_by_def_name, next_marker_id).
    """
    if not fb_defs:
        return ' FunctionBlocks:=\r\n BEGIN\r\n END;\r\n', {}, marker_start
    marker = marker_start
    wrappers = []
    versions: dict[str, str] = {}
    for task_id, fb in enumerate(fb_defs):
        name = fb['name']
        language = fb.get('language', 'st')
        comment = fb.get('comment', name)
        spec_text = fb.get('specification', comment)
        inst_id = f'2026/11/13 12:{task_id // 60:02d}:{task_id % 60:02d}'
        versions[name] = inst_id

        groups = fb['groups']
        rows = []
        for direction in ('inputs', 'outputs', 'inouts', 'locals'):
            dcode = FB_DIR_CODES[direction]
            for entry in groups.get(direction, []):
                tcode, default_init, _ = FB_TYPE_CODES[entry['type']]
                arr_size = entry.get('array_size', 0)
                if entry['type'] in ('TIMER', 'COUNTER') or direction == 'inouts':
                    init = ''
                else:
                    init = str(entry.get('initial', default_init))
                retain = 1 if entry.get('retain', False) else 0
                var_comment = entry.get('comment', '')
                rows.append(
                    f'      {dcode},{entry["name"]},{tcode},,{arr_size},{init},{retain},{var_comment},0,;\r\n'
                )

        var_list_id = marker
        marker += 1
        if language == 'st':
            fb_type = 'FBST'
            iec_type = 4
            file_type = 4
            body_id = marker
            marker += 1
            st_norm = fb['st_source'].replace('\r\n', '\n').replace('\r', '\n').rstrip() + '\n'
            st_crlf = st_norm.replace('\n', '\r\n')
            body_block = (
                '    STBodyText:=\r\n'
                f'$?St$Bk?_#[{body_id}]\r\n'
                f'{st_crlf}'
                f'$?St$Bk?_#[{body_id}]\r\n'
            )
            display_line = ''
        elif language == 'ladder':
            from fb_ladder import render_fb_ladder_pou_body
            fb_type = 'FBLadder'
            iec_type = 3
            file_type = 3
            body_block = render_fb_ladder_pou_body(groups, fb['ladder'])
            display_line = '    CanDisplayFBContents:=0;\r\n'
        else:
            raise ValueError(f'Unsupported FB language: {language!r}')

        wrappers.append(
            f'  FunctionBlockWrapper[{task_id}]:=\r\n'
            '  BEGIN\r\n'
            f'   FBType:="{fb_type}";\r\n'
            '   FunctionBlock:=\r\n'
            '   BEGIN\r\n'
            f'    IEC1131Type:={iec_type};\r\n'
            '    CompileInline:=0;\r\n'
            f'    Name:="{name}";\r\n'
            f'    Comment:="{comment}";\r\n'
            f'    FileType:={file_type};\r\n'
            '    Author:="cxp_toolkit";\r\n'
            '    Created:="13 11 2026 12 00 00";\r\n'
            '    Modified:="13 11 2026 12 00 00";\r\n'
            '    Protection:=\r\n'
            '    BEGIN\r\n'
            '     Enabled:=0;\r\n'
            '    END;\r\n'
            '    FBDefVer:="1.9";\r\n'
            f'    Comment:="{comment}";\r\n'
            '    OnlineReserveMemory:=\r\n'
            '    BEGIN\r\n'
            '     BR[0]:="0,0";\r\n'
            '     BR[1]:="0,0";\r\n'
            '     BR[2]:="0,0";\r\n'
            '     BR[3]:="0,0";\r\n'
            '     BR[4]:="0,0";\r\n'
            '     NumRegisters:=5;\r\n'
            '    END;\r\n'
            '    POUHeader:=\r\n'
            '    BEGIN\r\n'
            '     PouVarList:=\r\n'
            f'     BEGIN_LIST_$#[{var_list_id}]\r\n'
            + ''.join(rows)
            + f'     END_LIST_$#[{var_list_id}];\r\n'
            f'     InstanceID:="{inst_id}";\r\n'
            f'     PouVarCount:={len(rows)};\r\n'
            '    END;\r\n'
            + body_block
            + display_line
            + f'    TaskID:={task_id};\r\n'
            f'    FBName:="{name}";\r\n'
            f'    FBSpecification:="{spec_text}";\r\n'
            '    Version:="1.00";\r\n'
            '   END;\r\n'
            '  END;\r\n'
        )

    block = (
        ' FunctionBlocks:=\r\n'
        ' BEGIN\r\n'
        f'  FunctionBlockCount:={len(wrappers)};\r\n'
        + ''.join(wrappers)
        + ' END;\r\n'
    )
    return block, versions, marker


def render_global_variables(fb_instances: list[dict], fb_memory: dict | None, model: str,
                            marker_start: int, global_symbols: list[dict] | None = None) -> tuple[str, int]:
    """Serialize GlobalVariables:= including FB instance declarations & POUInstances."""
    var_id, mc_id, pmc_id = marker_start, marker_start + 1, marker_start + 2
    next_marker = marker_start + 3
    var_rows = []
    for sym in (global_symbols or []):
        addr = format_symbol_address(sym['address'])
        var_rows.append(f'   {sym.get("name", "")},{addr},{sym["type"]},,,,{sym.get("comment", "")};\r\n')
    for inst in fb_instances:
        var_rows.append(f'   {inst["name"]},,FUNCTION BLOCK,{inst["definition"]},A,,;\r\n')

    t_base = fb_memory['t_base'] if fb_memory else 3072
    c_base = fb_memory['c_base'] if fb_memory else 3072
    h_base = fb_memory['h_base'] if fb_memory else 512
    h_limit = h_base + (fb_memory['h_size'] if fb_memory else 896)
    h_ret_base = fb_memory['h_ret_base'] if fb_memory else 1408
    br2 = _default_br2(model)

    inst_blocks = []
    cur_h = h_base
    for idx, inst in enumerate(fb_instances):
        words = inst.get('storage_words')
        if words is None or words == 0:
            # Native CX-Programmer auto-allocation convention (matches Save As output).
            br3 = f'H{h_base},0'
        else:
            if cur_h + words > h_limit:
                raise ValueError(
                    f'FB instance {inst["name"]} reservation ({words} words at H{cur_h}) '
                    f'exceeds target FBMemory H{h_base}..H{h_limit - 1}'
                )
            br3 = f'H{cur_h},{words}'
            cur_h += words
        inst_blocks.append(
            f'   Instance[{idx}]:=\r\n'
            '   BEGIN\r\n'
            '    InstanceType:="FB";\r\n'
            f'    Name:="{inst["name"]}";\r\n'
            f'    POUType:="{inst["definition"]}";\r\n'
            f'    InstanceNum:={idx};\r\n'
            '    OnlineEditDiffExpand:=0;\r\n'
            f'    BR0:="T{t_base},0";\r\n'
            f'    BR1:="C{c_base},0";\r\n'
            f'    BR2:="{br2}";\r\n'
            f'    BR3:="{br3}";\r\n'
            f'    BR4:="H{h_ret_base},0";\r\n'
            '    MemoryAllocated:=true;\r\n'
            '   END;\r\n'
        )
    block = (
        ' GlobalVariables:=\r\n'
        ' BEGIN\r\n'
        '  VariableList:=\r\n'
        f'  BEGIN_LIST_$#[{var_id}]\r\n'
        + ''.join(var_rows)
        + f'  END_LIST_$#[{var_id}];\r\n'
        f'  VariableCount:={len(var_rows)};\r\n'
        '  VariableMultiCommentList:=\r\n'
        f'  BEGIN_LIST_$#[{mc_id}]\r\n'
        f'  END_LIST_$#[{mc_id}];\r\n'
        '  VariableMultiCommentCount:=0;\r\n'
        '  VariableMultiCommentTypeCount:=16;\r\n'
        '  VariablePredefinedMultiCommentList:=\r\n'
        f'  BEGIN_LIST_$#[{pmc_id}]\r\n'
        f'  END_LIST_$#[{pmc_id}];\r\n'
        '  VariablePredefinedMultiCommentCount:=0;\r\n'
        '  POUInstances:=\r\n'
        '  BEGIN\r\n'
        + ''.join(inst_blocks)
        + f'   NumInstances:={len(inst_blocks)};\r\n'
        '  END;\r\n'
        ' END;\r\n'
    )
    return block, next_marker


def render_fb_call_rung(index: int, instance: dict, fb_def: dict, fb_version: str) -> str:
    """Serialize a single graphical FBCALL rung for Main."""
    groups = fb_def['groups']
    bindings = instance['bindings']
    enable = instance.get('enable', 'P_On')
    enable_comment = '功能块EN使能 ON执行 OFF停用' if enable != 'P_On' else ''
    comment = instance.get('comment', f'{fb_def["name"]} {instance["name"]}')

    pins = []
    # Inputs and VAR_IN_OUT pins go on the left side (x=1, y=2,3,...), outputs on right (x=4, y=2,3,...).
    left_entries = list(groups.get('inputs', [])) + list(groups.get('inouts', []))
    right_entries = list(groups.get('outputs', []))
    for i, entry in enumerate(left_entries):
        pin_idx = len(pins) + 2
        bound = format_symbol_address(bindings[entry['name']])
        pins.append(
            f'       [{pin_idx}]:="1\x11{i + 2}\x118\x111\x111\x11FB_INPUT\x11{bound}\x1110";\r\n'
            f'       AtCom[{pin_idx}]:="{entry.get("comment", "")}";\r\n'
        )
    for i, entry in enumerate(right_entries):
        pin_idx = len(pins) + 2
        bound = format_symbol_address(bindings[entry['name']])
        pins.append(
            f'       [{pin_idx}]:="4\x11{i + 2}\x118\x111\x111\x11FB_OUTPUT\x11{bound}\x1111";\r\n'
            f'       AtCom[{pin_idx}]:="{entry.get("comment", "")}";\r\n'
        )
    wire_idx = 2 + len(pins)
    return (
        f'      R[{index}]:=\r\n'
        '      BEGIN\r\n'
        f'       Com:="{comment}";\r\n'
        '       Flags:="0,0";\r\n'
        f'       FBversion:="{fb_version}";\r\n'
        '       HasRCmts:=1;\r\n'
        f'       TotEl:={3 + len(pins)};\r\n'
        f'       [0]:="0\x111\x111\x111\x111\x11LD\x11{enable}\x111";\r\n'
        f'       AtCom[0]:="{enable_comment}";\r\n'
        f'       [1]:="2\x110\x117\x111\x111\x11FBCALL\x11{instance["name"]}\x119";\r\n'
        '       AtCom[1]:="";\r\n'
        + ''.join(pins)
        + f'       [{wire_idx}]:="1\x111\x113";\r\n'
        + f'       AtCom[{wire_idx}]:="";\r\n'
        '       UCmts[0]:="";\r\n'
        '      END;\r\n'
    )


def render_sl_rung(index: int, instructions: list[str], comment: str, marker: int) -> str:
    tag = f'$?St$Bk?_#[{marker}]'
    body = '\r\n'.join(instructions)
    return (
        f'      R[{index}]:=\r\n'
        '      BEGIN\r\n'
        f'       Com:="{comment}";\r\n'
        '       Flags:="1,0";\r\n'
        '       FBversion:="";\r\n'
        '       SL:=\r\n'
        f'{tag}\r\n'
        f'{body}\r\n'
        f'{tag}\r\n'
        '       AtchCmts:=\r\n'
        '       BEGIN\r\n'
        '        CC:=0;\r\n'
        '       END;\r\n'
        '      END;\r\n'
    )


def render_empty_rung(index: int) -> str:
    return (
        f'      R[{index}]:=\r\n'
        '      BEGIN\r\n'
        '       Com:="";\r\n'
        '       Flags:="1,0";\r\n'
        '       FBversion:="";\r\n'
        '       SL:="";\r\n'
        '       AtchCmts:=\r\n'
        '       BEGIN\r\n'
        '        CC:=0;\r\n'
        '       END;\r\n'
        '      END;\r\n'
    )


def render_program_block(index: int, name: str, task_id: int, rung_blocks: list[str],
                         symbols: list[dict], op_start: bool, marker_start: int, *,
                         has_fb: bool = False, include_empty_tail: bool = True,
                         section_name: str = 'Main') -> tuple[str, int]:
    """Serialize a Program[index] block with Sec[0] body and Sec[1] END."""
    list_id, multi_id = marker_start, marker_start + 1
    next_marker = marker_start + 2
    end_marker = next_marker
    next_marker += 1

    rows = []
    for sym in symbols:
        addr = format_symbol_address(sym['address'])
        sname = sym.get('name', '')
        scomment = sym.get('comment', '')
        if has_fb:
            # v2.2 symbol rows use 7 comma-separated fields.
            rows.append(f'     {sname},{addr},{sym["type"]},,,,{scomment};\r\n')
        else:
            rows.append(f'     {sname},{addr},{sym["type"]},,{scomment};\r\n')

    body_rungs = list(rung_blocks)
    if include_empty_tail:
        body_rungs.append(render_empty_rung(len(body_rungs)))
    end_rungs = [render_sl_rung(0, ['END(001)'], '程序结束', end_marker)]
    if include_empty_tail:
        end_rungs.append(render_empty_rung(1))

    file_type = 3 if (has_fb and op_start) else 2
    op_start_line = '   OpStart:=1;\r\n' if op_start else ''
    block = (
        f'  Program[{index}]:=\r\n'
        '  BEGIN\r\n'
        '   CompileInline:=0;\r\n'
        f'   Name:="{name}";\r\n'
        f'   FileType:={file_type};\r\n'
        '   Protection:=\r\n'
        '   BEGIN\r\n'
        '    Enabled:=0;\r\n'
        '   END;\r\n'
        '   LocalVariables:=\r\n'
        '   BEGIN\r\n'
        '    VariableList:=\r\n'
        f'    BEGIN_LIST_$#[{list_id}]\r\n'
        + ''.join(rows)
        + f'    END_LIST_$#[{list_id}];\r\n'
        f'    VariableCount:={len(rows)};\r\n'
        '    VariableMultiCommentList:=\r\n'
        f'    BEGIN_LIST_$#[{multi_id}]\r\n'
        f'    END_LIST_$#[{multi_id}];\r\n'
        '    VariableMultiCommentCount:=0;\r\n'
        '    VariableMultiCommentTypeCount:=16;\r\n'
        '    POUInstances:=\r\n'
        '    BEGIN\r\n'
        '     NumInstances:=0;\r\n'
        '    END;\r\n'
        '   END;\r\n'
        f'   TaskID:={task_id};\r\n'
        + op_start_line
        + '   Sections:=\r\n'
        '   BEGIN\r\n'
        '    SC:=2;\r\n'
        '    Sec[0]:=\r\n'
        '    BEGIN\r\n'
        '     IEC1131Type:=11;\r\n'
        '     CompileInline:=0;\r\n'
        '     SecType:=0;\r\n'
        f'     SecName:="{section_name}";\r\n'
        '     ProgramData:=\r\n'
        '     BEGIN\r\n'
        f'      RC:={len(body_rungs)};\r\n'
        + ''.join(body_rungs)
        + '     END;\r\n'
        '    END;\r\n'
        '    Sec[1]:=\r\n'
        '    BEGIN\r\n'
        '     IEC1131Type:=11;\r\n'
        '     CompileInline:=0;\r\n'
        '     SecType:=0;\r\n'
        '     SecName:="END";\r\n'
        '     ProgramData:=\r\n'
        '     BEGIN\r\n'
        f'      RC:={len(end_rungs)};\r\n'
        + ''.join(end_rungs)
        + '     END;\r\n'
        '    END;\r\n'
        '   END;\r\n'
        '  END;\r\n'
    )
    return block, next_marker


def assemble_project(
    *,
    project_name: str,
    plc_name: str | None = None,
    template_bytes: bytes | None = None,
    fb_defs: list[dict] | None = None,
    fb_instances: list[dict] | None = None,
    main_rungs: list[dict] | None = None,
    main_symbols: list[dict] | None = None,
    interrupt_programs: list[dict] | None = None,
    tc_binary: bool | None = None,
    comment: str = 'Generated offline by cxp_toolkit',
    include_empty_tail: bool = True,
) -> tuple[bytes, dict]:
    """Assemble a complete, clean CXP project onto a native template or CJ2M base.

    Each item in main_rungs is either:
      - {'kind': 'sl', 'instructions': [...], 'comment': '...'}
      - {'kind': 'fb_call', 'instance_name': '...'}
    """
    fb_defs = list(fb_defs or [])
    fb_instances = list(fb_instances or [])
    main_rungs = list(main_rungs or [])
    main_symbols = list(main_symbols or [])
    interrupt_programs = list(interrupt_programs or [])
    has_fb = bool(fb_defs)
    plc_name = plc_name or project_name

    if template_bytes is not None:
        tpl = extract_template_info(template_bytes)
        model = tpl['model']
        fb_memory = tpl['fb_memory']
        base_text = tpl['text']
        marker = _max_marker_id(base_text) + 100
    else:
        model = 'CJ2M/CPU35'
        tpl = dict(
            plc='CJ2M', cpu='CPU35', network='SYSWAY', model=model,
            fb_memory=MODEL_MEMORY[model]['default_fb_memory'],
            tc_binary=False,
        )
        fb_memory = tpl['fb_memory']
        marker = 200
        base_text = None

    fb_def_map = {fb['name']: fb for fb in fb_defs}
    fb_inst_map = {inst['name']: inst for inst in fb_instances}
    fb_block, fb_versions, marker = render_fb_definitions(fb_defs, marker)
    gv_block, marker = render_global_variables(fb_instances, fb_memory, model, marker)

    # Render Main program rungs (supporting arbitrary interleaving of SL rungs and FBCALL rungs).
    rendered_main: list[str] = []
    for item in main_rungs:
        ridx = len(rendered_main)
        if item['kind'] == 'sl':
            rendered_main.append(render_sl_rung(ridx, item['instructions'], item['comment'], marker))
            marker += 1
        elif item['kind'] == 'fb_call':
            inst = fb_inst_map[item['instance_name']]
            fb_def = fb_def_map[inst['definition']]
            rendered_main.append(render_fb_call_rung(ridx, inst, fb_def, fb_versions[fb_def['name']]))
        else:
            raise ValueError(f'Unknown rung kind: {item["kind"]!r}')

    prog_blocks = []
    main_prog, marker = render_program_block(
        0, 'Main', 256, rendered_main, main_symbols, True, marker,
        has_fb=has_fb, include_empty_tail=include_empty_tail,
        section_name='Main' if has_fb else '段1',
    )
    prog_blocks.append(main_prog)

    for idx, intr in enumerate(interrupt_programs, start=1):
        intr_rungs = []
        for item in intr['rungs']:
            intr_rungs.append(render_sl_rung(len(intr_rungs), item['instructions'], item['comment'], marker))
            marker += 1
        p_block, marker = render_program_block(
            idx, intr['name'], intr['task'], intr_rungs, intr.get('symbols', []), False, marker,
            has_fb=False, include_empty_tail=True, section_name='段1',
        )
        prog_blocks.append(p_block)

    prog_count_line = f'  ProgramCount:={len(prog_blocks)};\r\n' if len(prog_blocks) > 1 else ''
    programs_block = (
        ' Programs:=\r\n'
        ' BEGIN\r\n'
        + ''.join(prog_blocks)
        + prog_count_line
        + ' END;\r\n'
    )

    if base_text is not None:
        text = base_text
        # Upgrade CXProgVer to 2.2 when FBs are present so CX-P parses v2.2 PouVarList & FBCALL cleanly.
        if has_fb:
            text = re.sub(r'CXProgVer:="[^"]+";', 'CXProgVer:="2.2";', text, count=1)
        # Update project name and PLC name cleanly.
        text = re.sub(r'(?m)^Name:="[^"]*";', f'Name:="{project_name}";', text, count=1)
        plc_span = _find_balanced_block(text, ' PLC:=')
        if plc_span:
            plc_block = text[plc_span[0]:plc_span[1]]
            plc_block = re.sub(r'(?m)^  Name:="[^"]*";', f'  Name:="{plc_name}";', plc_block, count=1)
            if 'ConnectedtoPLCName:=' in plc_block:
                plc_block = re.sub(r'ConnectedtoPLCName:="[^"]*";',
                                   f'ConnectedtoPLCName:="{plc_name}";', plc_block, count=1)
            text = text[:plc_span[0]] + plc_block + text[plc_span[1]:]
        # Ensure UseFunctionBlockFlag:=1 when FBs are used.
        if has_fb and 'UseFunctionBlockFlag:=' not in text:
            text, n = re.subn(r'(?m)^(Resource\[0\]:=\r?\nBEGIN\r?\n Name:="[^"]*";\r?\n)',
                              r'\1 UseFunctionBlockFlag:=1;\r\n', text, count=1)
            if n != 1:
                raise ValueError('Failed to inject UseFunctionBlockFlag into Resource[0]')
        # Inject or update TCSettingBinary when requested.
        if tc_binary is not None:
            val = '1' if tc_binary else '0'
            if 'TCSettingBinary:=' in text:
                text = re.sub(r'TCSettingBinary:=\d+;', f'TCSettingBinary:={val};', text, count=1)
            else:
                text, n = re.subn(r'(?m)^(Resource\[0\]:=\r?\nBEGIN\r?\n Name:="[^"]*";\r?\n)',
                                  rf'\1 TCSettingBinary:={val};\r\n', text, count=1)
                if n != 1:
                    raise ValueError('Failed to inject TCSettingBinary into Resource[0]')
        # Replace GlobalVariables, FunctionBlocks, Programs cleanly while leaving
        # FBMemory, SFCMemory, PLC (Config/IOTable/UnitSetup/ProgramCheckOptions) untouched!
        for header, replacement in (
            (' GlobalVariables:=', gv_block),
            (' FunctionBlocks:=', fb_block),
            (' Programs:=', programs_block),
        ):
            span = _find_balanced_block(text, header)
            if span is None:
                if header == ' FunctionBlocks:=':
                    prog_span = _find_balanced_block(text, ' Programs:=')
                    if prog_span is None:
                        raise ValueError('Template missing Programs:= section')
                    text = text[:prog_span[0]] + replacement + text[prog_span[0]:]
                else:
                    raise ValueError(f'Template missing {header.strip()} section')
            else:
                text = text[:span[0]] + replacement + text[span[1]:]
        # Ensure CRLF line endings consistently.
        text = text.replace('\r\n', '\n').replace('\n', '\r\n')
    else:
        ver = '2.2' if has_fb else '1.5'
        res_flags = ''
        if tc_binary is not None:
            res_flags += f' TCSettingBinary:={1 if tc_binary else 0};\r\n'
        if has_fb:
            res_flags += ' CJ2MSupportVersion:=256;\r\n UseFunctionBlockFlag:=1;\r\n'
        fbm_block = _render_fb_memory_block(model) if has_fb else ''
        text = (
            f'CXProgVer:="{ver}";\r\n'
            'WrittenByCXPVersion:="9.73";\r\n'
            'FileType:=1;\r\n'
            f'Name:="{project_name}";\r\n'
            f'Comment:="{comment}";\r\n'
            'Core:=\r\n'
            'BEGIN\r\n'
            ' CDMPath:="";\r\n'
            'END;\r\n'
            'ResourceCount:=1;\r\n'
            'Resource[0]:=\r\n'
            'BEGIN\r\n'
            ' Name:="Resource1";\r\n'
            + res_flags
            + fbm_block
            + ' PLC:=\r\n'
            ' BEGIN\r\n'
            f'  Name:="{plc_name}";\r\n'
            f'  Config:="{CJ2M_DEFAULT_CONFIG}";\r\n'
            '  Comment:="";\r\n'
            ' END;\r\n'
            + gv_block
            + (fb_block if has_fb else '')
            + programs_block
            + 'END;\r\n'
        )

    metadata = dict(
        plc=tpl['plc'],
        cpu=tpl['cpu'],
        network=tpl['network'],
        model=model,
        device_config_preserved=template_bytes is not None,
        native_template_used=template_bytes is not None,
        tc_binary=tc_binary if tc_binary is not None else tpl['tc_binary'],
        function_block_count=len(fb_defs),
        fb_instance_count=len(fb_instances),
    )
    return text.encode('gbk'), metadata


def transplant_into_template(source_bytes: bytes, template_bytes: bytes, *,
                             allow_models: set[tuple[str, str]] | None = None) -> tuple[bytes, dict]:
    """Transplant GlobalVariables, FunctionBlocks, and Programs from source into a native template.

    Replaces the legacy Config-only string substitution in fb_models.py so CP1H/CP2E
    outputs never inherit CJ2M's IOTable, UnitSetup, CJ2MSupportVersion, or E0_0 FBMemory!
    """
    tpl = extract_template_info(template_bytes)
    if allow_models is not None and (tpl['plc'], tpl['cpu']) not in allow_models:
        raise ValueError(
            f'FB generation is currently limited to CP1H X/XA/Y and CP2E E/S/N templates '
            f'(got {tpl["plc"]}/{tpl["cpu"]})'
        )
    src_text = source_bytes.decode('gbk') if isinstance(source_bytes, bytes) else source_bytes
    if src_text.count('Config:="') != 1 or src_text.count('ResourceCount:=1;') != 1:
        raise ValueError('FB source must contain one resource')

    has_fb = 'FBType:=' in src_text
    text = tpl['text']
    if has_fb:
        text = re.sub(r'CXProgVer:="[^"]+";', 'CXProgVer:="2.2";', text, count=1)
        if 'UseFunctionBlockFlag:=' not in text:
            text, n = re.subn(r'(?m)^(Resource\[0\]:=\r?\nBEGIN\r?\n Name:="[^"]*";\r?\n)',
                              r'\1 UseFunctionBlockFlag:=1;\r\n', text, count=1)
            if n != 1:
                raise ValueError('Failed to inject UseFunctionBlockFlag into Resource[0]')

    # Carry over project name and PLC name from source.
    proj_m = re.search(r'(?m)^Name:="([^"]*)";', src_text)
    if proj_m:
        text = re.sub(r'(?m)^Name:="[^"]*";', f'Name:="{proj_m[1]}";', text, count=1)
    src_plc = _find_balanced_block(src_text, ' PLC:=')
    dst_plc = _find_balanced_block(text, ' PLC:=')
    if src_plc and dst_plc:
        src_plc_name = re.search(r'(?m)^  Name:="([^"]*)";', src_text[src_plc[0]:src_plc[1]])
        if src_plc_name:
            plc_blk = text[dst_plc[0]:dst_plc[1]]
            plc_blk = re.sub(r'(?m)^  Name:="[^"]*";', f'  Name:="{src_plc_name[1]}";', plc_blk, count=1)
            text = text[:dst_plc[0]] + plc_blk + text[dst_plc[1]:]

    # Remap POUInstance BR0/BR1/BR2 to the target template's real FBMemory pool!
    gv_span = _find_balanced_block(src_text, ' GlobalVariables:=')
    fb_span = _find_balanced_block(src_text, ' FunctionBlocks:=')
    pr_span = _find_balanced_block(src_text, ' Programs:=')
    if not gv_span or not pr_span:
        raise ValueError('FB source missing GlobalVariables or Programs section')

    gv_text = src_text[gv_span[0]:gv_span[1]]
    if tpl['fb_memory']:
        fbm = tpl['fb_memory']
        gv_text = re.sub(r'BR0:="T\d+,(\d+)";', rf'BR0:="T{fbm["t_base"]},\1";', gv_text)
        gv_text = re.sub(r'BR1:="C\d+,(\d+)";', rf'BR1:="C{fbm["c_base"]},\1";', gv_text)
        gv_text = re.sub(r'BR2:="#[0-9A-Fa-f]+,(\d+)";', f'BR2:="{_default_br2(tpl["model"])}";', gv_text)
        gv_text = re.sub(r'BR4:="H\d+,(\d+)";', rf'BR4:="H{fbm["h_ret_base"]},\1";', gv_text)

    replacements = [(' GlobalVariables:=', gv_text)]
    if fb_span:
        replacements.append((' FunctionBlocks:=', src_text[fb_span[0]:fb_span[1]]))
    replacements.append((' Programs:=', src_text[pr_span[0]:pr_span[1]]))

    for header, block in replacements:
        span = _find_balanced_block(text, header)
        if span is None:
            if header == ' FunctionBlocks:=':
                p_span = _find_balanced_block(text, ' Programs:=')
                text = text[:p_span[0]] + block + text[p_span[0]:]
            else:
                raise ValueError(f'Template missing {header.strip()} section')
        else:
            text = text[:span[0]] + block + text[span[1]:]

    text = text.replace('\r\n', '\n').replace('\n', '\r\n')
    return text.encode('gbk'), tpl
