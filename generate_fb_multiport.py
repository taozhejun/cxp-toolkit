"""Candidate: existing BoolPass instances plus a two-channel BoolPair definition.

Multiport pin geometry and BOOL packing require native compilation validation.
"""
import hashlib
import argparse
import json
import re
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_fb_dual import ROOT, build_dual
from cxp_project_codec import pack, unpack
from generate_cxp import validate_address


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError('Unexpected template layout: ' + repr(old))
    return text.replace(old, new, 1)


def build_multiport(template, inputs=('2.00', '2.01'), outputs=('202.00', '202.01')):
    if len(inputs) != 2 or len(outputs) != 2:
        raise ValueError('Exactly two inputs and outputs are required')
    addresses = [*inputs, *outputs]
    for address in addresses:
        validate_address(address)
    if len(set(addresses)) != 4:
        raise ValueError('Use four distinct addresses for this independent-channel demo')
    if set(addresses) & {'1.00', '1.01', '201.00', '201.01'}:
        raise ValueError('Addresses overlap the retained BoolPass channels')
    text = build_dual(template).decode('gbk')
    # Clone the complete native wrapper, leaving the original definition intact.
    start = text.index('  FunctionBlockWrapper[0]:=')
    stop = text.index(' Programs:=', start)
    region = text[start:stop]
    wrapper = region[:region.rfind(' END;')]
    pair = wrapper.replace('FunctionBlockWrapper[0]', 'FunctionBlockWrapper[1]')
    # Native working v5 assigns a distinct TaskID to the new definition.
    # Instances of one definition share its ID; different definitions must not
    # inherit the template's compiled-body ID.
    pair = replace_once(pair, 'TaskID:=0;', 'TaskID:=1;')
    pair = replace_once(pair, 'IEC1131Type:=3;', 'IEC1131Type:=3;\r\n    CompileInline:=0;')
    pair = pair.replace('BoolPass', 'BoolPair').replace('2026/11/12 00:00:00', '2026/11/12 00:00:01')
    pair = re.sub(r'Comment:="[^"\r\n]*";', 'Comment:="双通道布尔映射 两路输入输出互不影响";', pair)
    pair = re.sub(r'FBSpecification:="[^"\r\n]*";', 'FBSpecification:="输入Input对应Output 输入Input2对应Output2";', pair)
    header = re.compile(r'(BEGIN_LIST_\$#\[)(\d+)(\]\r\n)(.*?)( *END_LIST_\$#\[)\2(\];)', re.S)
    def parameters(m):
        rows = ('      1,Input,0,,0,FALSE,0,第一通道输入,0,;\r\n'
                '      1,Input2,0,,0,FALSE,0,第二通道输入,0,;\r\n'
                '      2,Output,0,,0,FALSE,0,第一通道输出,0,;\r\n'
                '      2,Output2,0,,0,FALSE,0,第二通道输出,0,;\r\n')
        return m[1]+'900'+m[3]+rows+m[5]+'900'+m[6]
    if '[900]' in text:
        raise ValueError('List identifier already occupied')
    pair, count = header.subn(parameters, pair)
    if count != 1:
        raise ValueError('Expected one FB parameter table')
    pair = replace_once(pair, 'PouVarCount:=2;', 'PouVarCount:=4;')
    rung = re.search(r'(?m)^      FBR\[0\]:=\r\n.*?^      END;\r\n', pair, re.S)
    if not rung:
        raise ValueError('Missing FB ladder body')
    first = re.sub(r'Com:="[^"]*";', 'Com:="第一通道 Input驱动Output";', rung.group())
    second = first.replace('FBR[0]', 'FBR[1]').replace('Input', 'Input2').replace('Output', 'Output2').replace('第一', '第二')
    pair = pair[:rung.start()] + first + second + pair[rung.end():]
    pair = replace_once(pair, 'FBRC:=1;', 'FBRC:=2;')
    text = text[:start] + wrapper + pair + region[len(wrapper):] + text[stop:]
    text = replace_once(text, 'FunctionBlockCount:=1;', 'FunctionBlockCount:=2;')
    instance = re.search(r'   Instance\[0\]:=\r\n   BEGIN\r\n.*?   END;\r\n', text, re.S)
    copy = instance.group().replace('Instance[0]', 'Instance[2]').replace('"boolpass"', '"boolpair"').replace('"BoolPass"', '"BoolPair"').replace('InstanceNum:=0;', 'InstanceNum:=2;').replace('H512,1', 'H514,1')
    last_instance = re.search(r'   Instance\[1\]:=\r\n   BEGIN\r\n.*?   END;\r\n', text, re.S)
    if not last_instance:
        raise ValueError('Missing second instance')
    text = text[:last_instance.end()] + copy + text[last_instance.end():]
    text = replace_once(text, '   NumInstances:=2;', '   NumInstances:=3;')
    text = replace_once(text, '   boolpass_2,,FUNCTION BLOCK,BoolPass,A,,;', '   boolpass_2,,FUNCTION BLOCK,BoolPass,A,,;\r\n   boolpair,,FUNCTION BLOCK,BoolPair,A,,;')
    text = replace_once(text, '  VariableCount:=2;', '  VariableCount:=3;')
    pattern = re.compile(r'^      R\[\d+\]:=\r\n.*?(?=^      R\[|^     END;)', re.M | re.S)
    blocks = list(pattern.finditer(text))
    call = blocks[0].group().replace('R[0]', 'R[2]').replace('\x11boolpass\x11', '\x11boolpair\x11').replace('2026/11/12 00:00:00', '2026/11/12 00:00:01')
    call = re.sub(r'Com:="[^"\r\n]*";', 'Com:="双通道功能块 2.00对应202.00 2.01对应202.01 EN常通";', call, count=1)
    call = call.replace('\x111.00\x11', '\x112.00\x11').replace('\x11201.00\x11', '\x11202.00\x11')
    call = replace_once(call, 'TotEl:=5;', 'TotEl:=7;')
    pins = ('       [5]:="1\x113\x118\x111\x111\x11FB_INPUT\x112.01\x1110";\r\n'
            '       AtCom[5]:="第二通道输入";\r\n'
            '       [6]:="4\x113\x118\x111\x111\x11FB_OUTPUT\x11202.01\x1111";\r\n'
            '       AtCom[6]:="第二通道输出";\r\n')
    call = replace_once(call, '       UCmts[0]', pins+'       UCmts[0]')
    end = blocks[-1].group().replace('R[2]', 'R[3]')
    text = text[:blocks[-1].start()] + call + end + text[blocks[-1].end():]
    text = replace_once(text, '      RC:=3;', '      RC:=4;')
    table = re.compile(r'(    BEGIN_LIST_\$#\[(\d+)\]\r\n)(.*?)(    END_LIST_\$#\[\2\];\r\n    VariableCount:=)(\d+)(;)', re.S)
    def symbols(m):
        rows = m[3]
        for address, comment in [('2.00','双通道第一输入'),('2.01','双通道第二输入'),('202.00','双通道第一输出'),('202.01','双通道第二输出')]:
            rows += f'     ,{address},BOOL,,,,{comment};\r\n'
        return m[1]+rows+m[4]+str(int(m[5])+4)+m[6]
    text, count = table.subn(symbols, text)
    if count != 1:
        raise ValueError('Expected one local symbol table')
    records = re.findall(r'   Instance\[(\d+)\]:=\r\n   BEGIN\r\n.*?Name:="([^"]+)";.*?InstanceNum:=(\d+);.*?BR3:="([^"]+)";', text, re.S)
    expected = [('0', 'boolpass', '0', 'H512,1'),
                ('1', 'boolpass_2', '1', 'H513,1'),
                ('2', 'boolpair', '2', 'H514,1')]
    if records != expected:
        raise ValueError('Instance order or allocation mismatch: ' + repr(records))
    definitions = text[text.index(' FunctionBlocks:='):text.index(' Programs:=')]
    task_ids = re.findall(r'TaskID:=(\d+);', definitions)
    if len(task_ids) != 2 or len(set(task_ids)) != 2:
        raise ValueError('Function block definitions have duplicate TaskIDs')
    # Simultaneous replacement prevents cascading when addresses are swapped.
    mapping = dict(zip(('2.00','2.01','202.00','202.01'), addresses))
    text = re.sub(r'(?<![\w.])(?:202\.00|202\.01|2\.00|2\.01)(?![\d.])',
                  lambda m: mapping[m[0]], text)
    return text.encode('gbk')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--template', type=Path, default=ROOT/'generated/FB_DEMO.cxp')
    parser.add_argument('--inputs', nargs=2, default=['2.00','2.01'])
    parser.add_argument('--outputs', nargs=2, default=['202.00','202.01'])
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    template = args.template.read_bytes()
    source = build_multiport(template, args.inputs, args.outputs)
    encoded = pack(source)
    assert unpack(encoded) == source
    assert source.count(b'\x11FBCALL\x11') == 3
    assert source.count(b'\x11FB_INPUT\x11') == 4
    assert source.count(b'\x11FB_OUTPUT\x11') == 4
    output = args.output
    targets = [output, output.with_suffix('.source.txt'), output.with_suffix('.validation.json')]
    if any(p.exists() for p in targets):
        raise FileExistsError('Output or sidecar already exists')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(encoded)
    targets[1].write_bytes(source)
    targets[2].write_text(json.dumps(dict(content_roundtrip=True,
        template_sha256=hashlib.sha256(template).hexdigest(),
        application_compile_verified=False, logic_verified_by_user=False,
        instances=['boolpass','boolpass_2','boolpair'], instance_order_verified=True,
        inputs=args.inputs, outputs=args.outputs,
        definition_task_ids={'BoolPass':0, 'BoolPair':1},
        evidence='Native working FB_multiport_v5.cxp: test TaskID=1, CompileInline=0',
        limitations=['TaskID collision correction pending native compilation and runtime validation']), indent=2), encoding='utf-8')
    print(output)


if __name__ == '__main__':
    main()
