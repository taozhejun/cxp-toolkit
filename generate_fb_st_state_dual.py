"""Generate two independent instances of the verified UINT edge accumulator.

This entry point is specific to the eight-variable accumulator interface. Native
compilation and state isolation are validated by the user.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_st_interface import ROOT, build, load_interface
from generate_fb_multiport import replace_once
from cxp_project_codec import pack, unpack


BINDINGS = {'D340': 'D360', 'D341': 'D361', 'D342': 'D362',
            'D350': 'D370', 'D351': 'D371'}
# The native-saved dual-instance project allocates nine words per instance.
# Declared UINT variables alone do not include the compiler's extra storage.
INSTANCE_WORDS = 9


def build_state_dual(template):
    spec, groups, kind, st_source, _ = load_interface(
        ROOT / 'examples/st_edge_accumulator_interface.json')
    if kind != 'UINT' or sum(map(len, groups.values())) != 8:
        raise ValueError('This candidate requires the eight-variable UINT accumulator')
    text = build(template, groups, kind, st_source, spec['comment']).decode('gbk')
    instance = re.search(r'(?m)^   Instance\[2\]:=\r\n   BEGIN\r\n.*?^   END;\r\n', text, re.S)
    if not instance or 'BR3:="H514,8";' not in instance[0]:
        raise ValueError('Unexpected first accumulator instance allocation')
    first = replace_once(instance[0], 'BR3:="H514,8";', f'BR3:="H514,{INSTANCE_WORDS}";')
    copy = replace_once(first, 'Instance[2]', 'Instance[3]')
    copy = replace_once(copy, 'Name:="boolpair";', 'Name:="boolpair_2";')
    copy = replace_once(copy, 'InstanceNum:=2;', 'InstanceNum:=3;')
    copy = replace_once(copy, f'BR3:="H514,{INSTANCE_WORDS}";',
                        f'BR3:="H{514 + INSTANCE_WORDS},{INSTANCE_WORDS}";')
    text = text[:instance.start()] + first + copy + text[instance.end():]
    text = replace_once(text, '   NumInstances:=3;', '   NumInstances:=4;')
    text = replace_once(text, '   boolpair,,FUNCTION BLOCK,BoolPair,A,,;',
                        '   boolpair,,FUNCTION BLOCK,BoolPair,A,,;\r\n'
                        '   boolpair_2,,FUNCTION BLOCK,BoolPair,A,,;')
    text = replace_once(text, '  VariableCount:=3;', '  VariableCount:=4;')

    pattern = re.compile(r'^      R\[\d+\]:=\r\n.*?(?=^      R\[|^     END;)', re.M | re.S)
    rungs = list(pattern.finditer(text))
    calls = [rung for rung in rungs if '\x11FBCALL\x11boolpair\x11' in rung[0]]
    if len(calls) != 1 or len(rungs) != 4:
        raise ValueError('Expected three existing calls followed by END')
    call = replace_once(calls[0][0], 'R[2]:=', 'R[3]:=')
    call = replace_once(call, '\x11boolpair\x11', '\x11boolpair_2\x11')
    call = re.sub(r'(?<![\w.])D(?:340|341|342|350|351)(?![\d.])',
                  lambda match: BINDINGS[match[0]], call)
    call = call.replace('ST状态测试', 'ST第二实例状态测试')
    end = replace_once(rungs[-1][0], 'R[3]:=', 'R[4]:=')
    text = text[:rungs[-1].start()] + call + end + text[rungs[-1].end():]
    text = replace_once(text, '      RC:=4;', '      RC:=5;')

    table = re.compile(r'(    BEGIN_LIST_\$#\[231\]\r\n)(.*?)'
                       r'(    END_LIST_\$#\[231\];\r\n    VariableCount:=)(\d+)(;)', re.S)
    def add_symbols(match):
        rows = ''.join(f"     ,{BINDINGS[entry['address']]},UINT,,,,第二实例 {entry['comment']};\r\n"
                       for direction in ('inputs', 'outputs') for entry in groups[direction])
        return match[1] + match[2] + rows + match[3] + str(int(match[4]) + 5) + match[5]
    text, count = table.subn(add_symbols, text)
    if count != 1:
        raise ValueError('Expected one program symbol table')
    return text.encode('gbk')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    paths = [args.output, args.output.with_suffix('.source.txt'),
             args.output.with_suffix('.validation.json')]
    if any(path.exists() for path in paths):
        raise FileExistsError('Output or sidecar already exists')
    source = build_state_dual((ROOT / 'generated/FB_DEMO.cxp').read_bytes())
    encoded = pack(source)
    if unpack(encoded) != source:
        raise ValueError('Encoding round-trip failed')
    report = dict(content_roundtrip=True, sha256=hashlib.sha256(encoded).hexdigest(),
                  application_compile_verified=False, logic_verified_by_user=False,
                  definition='BoolPair',
                  allocation_evidence='Native-saved FB_ST_state_dual.cxp assigns nine words to each BoolPair instance; eight declared UINT variables do not account for all compiled storage',
                  instances=[dict(name='boolpair', storage=f'H514,{INSTANCE_WORDS}',
                                  inputs=['D340', 'D341', 'D342'], outputs=['D350', 'D351']),
                             dict(name='boolpair_2', storage=f'H{514 + INSTANCE_WORDS},{INSTANCE_WORDS}',
                                  inputs=['D360', 'D361', 'D362'], outputs=['D370', 'D371'])],
                  limitations=['Specific to this eight-variable UINT edge accumulator; nine-word size observed in native-saved project',
                               'Two retained BoolPass instances remain at H512 and H513',
                               'Native compilation and independent state behavior pending user validation'])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    paths[0].write_bytes(encoded)
    paths[1].write_bytes(source)
    paths[2].write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(args.output)


if __name__ == '__main__':
    main()
