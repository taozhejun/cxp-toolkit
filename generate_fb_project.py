"""Generate a single BoolPass call using the user-validated FB_DEMO template.

Preserves native PLC settings, FB definition, instance allocation and symbol tables.
Only the validated single-instance BOOL interface is supported.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / '.deps'), str(ROOT)]
from cxp_project_codec import pack, unpack
from generate_cxp import validate_address


def build(template, input_address, output_address):
    validate_address(input_address)
    validate_address(output_address)
    text = unpack(template).decode('gbk')
    pattern = re.compile(r'^      R\[\d+\]:=\r\n.*?(?=^      R\[|^     END;)', re.M | re.S)
    blocks = list(pattern.finditer(text))
    calls = [m.group() for m in blocks if '\x11FBCALL\x11boolpass\x11' in m.group()]
    ends = [m.group() for m in blocks if re.search(r'(?m)^END\(001\)\r?$', m.group())]
    if len(calls) != 1 or len(ends) != 1 or text.count('NumInstances:=1;') != 1:
        raise ValueError('Expected one validated boolpass instance and one END')
    call = re.sub(r'R\[\d+\]', 'R[0]', calls[0], count=1)
    call, n_in = re.subn(r'(\x11FB_INPUT\x11)[^\x11]+', lambda m: m[1]+input_address, call)
    call, n_out = re.subn(r'(\x11FB_OUTPUT\x11)[^\x11]+', lambda m: m[1]+output_address, call)
    if (n_in, n_out) != (1, 1):
        raise ValueError('Expected one BOOL input and one BOOL output binding')
    call = re.sub(r'Com:="[^"\r\n]*";', f'Com:="功能块调用：{input_address}输入映射至{output_address}输出 EN常通";', call, count=1)
    end = re.sub(r'R\[\d+\]', 'R[1]', ends[0], count=1)
    text = text[:blocks[0].start()] + call + end + text[blocks[-1].end():]
    text, count = re.subn(r'(?m)^      RC:=\d+;', '      RC:=2;', text)
    if count != 1:
        raise ValueError('Only a single program section is supported')
    # Native v2.2 symbol rows use seven fields; leave the name blank.
    table = re.compile(r'(    BEGIN_LIST_\$#\[(\d+)\]\r\n)(.*?)(    END_LIST_\$#\[\2\];\r\n    VariableCount:=)(\d+)(;)', re.S)
    def update_symbols(match):
        rows = match[3]
        count = int(match[5])
        for address, comment in ((input_address, '功能块布尔输入'), (output_address, '功能块布尔输出 跟随输入')):
            existing = re.compile(r'(?m)^     ([^,\r\n]*),' + re.escape(address) + r',[^\r\n]*\r\n')
            if existing.search(rows):
                rows = existing.sub(lambda m: f'     {m[1]},{address},BOOL,,,,{comment};\r\n', rows)
            else:
                rows += f'     ,{address},BOOL,,,,{comment};\r\n'
                count += 1
        return match[1] + rows + match[4] + str(count) + match[6]
    text, tables = table.subn(update_symbols, text)
    if tables != 1:
        raise ValueError('Expected one local symbol table')
    return text.encode('gbk')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--template', type=Path, default=ROOT/'generated/FB_DEMO.cxp')
    p.add_argument('--input-address', default='0.00')
    p.add_argument('--output-address', default='200.00')
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    template = args.template.read_bytes()
    source = build(template, args.input_address, args.output_address)
    encoded = pack(source)
    assert unpack(encoded) == source
    for target in (args.output, args.output.with_suffix('.source.txt'), args.output.with_suffix('.validation.json')):
        if target.exists():
            raise FileExistsError(target)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('xb') as stream:
        stream.write(encoded)
    args.output.with_suffix('.source.txt').write_bytes(source)
    report = dict(template_sha256=hashlib.sha256(template).hexdigest(),
                  sha256=hashlib.sha256(encoded).hexdigest(), content_roundtrip=True,
                  input=args.input_address, output=args.output_address,
                  application_compile_verified=False, simulation_verified=False,
                  scope='Single validated BoolPass definition and instance; original native configuration and symbol tables retained')
    args.output.with_suffix('.validation.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report,indent=2))


if __name__ == '__main__':
    main()
