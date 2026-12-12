"""Two-instance BoolPass candidate using the verified single-instance template."""
import json
import re
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_fb_project import ROOT, build
from cxp_project_codec import pack, unpack


def build_dual(template):
    first = build(template, '1.00', '201.00').decode('gbk')
    second = build(template, '1.01', '201.01').decode('gbk')
    pattern = re.compile(r'^      R\[\d+\]:=\r\n.*?(?=^      R\[|^     END;)', re.M | re.S)
    blocks = list(pattern.finditer(first))
    other = pattern.search(second).group()
    other = other.replace('R[0]:=', 'R[1]:=', 1).replace('\x11boolpass\x11', '\x11boolpass_2\x11')
    end = blocks[1].group().replace('R[1]:=', 'R[2]:=', 1)
    text = first[:blocks[0].start()] + blocks[0].group() + other + end + first[blocks[-1].end():]
    text = text.replace('      RC:=2;', '      RC:=3;')
    instance_pattern = re.compile(r'   Instance\[0\]:=\r\n   BEGIN\r\n.*?   END;\r\n', re.S)
    instance = instance_pattern.search(text)
    if not instance or 'BR3:="H512,1";' not in instance.group() or 'BR[3]:="H512,896";' not in text:
        raise ValueError('Unsupported instance allocation layout')
    if 'boolpass_2' in first or 'BR3:="H513,' in first:
        raise ValueError('Second instance name or storage already occupied')
    copy = instance.group().replace('Instance[0]', 'Instance[1]').replace('Name:="boolpass"', 'Name:="boolpass_2"').replace('InstanceNum:=0;', 'InstanceNum:=1;').replace('BR3:="H512,1";', 'BR3:="H513,1";')
    text = text[:instance.end()] + copy + text[instance.end():]
    text = text.replace('   NumInstances:=1;', '   NumInstances:=2;', 1)
    text = text.replace('   boolpass,,FUNCTION BLOCK,BoolPass,A,,;', '   boolpass,,FUNCTION BLOCK,BoolPass,A,,;\r\n   boolpass_2,,FUNCTION BLOCK,BoolPass,A,,;')
    text = text.replace('  VariableCount:=1;', '  VariableCount:=2;', 1)
    local = re.compile(r'(    BEGIN_LIST_\$#\[(\d+)\]\r\n)(.*?)(    END_LIST_\$#\[\2\];\r\n    VariableCount:=)(\d+)(;)', re.S)
    def symbols(m):
        rows = m[3] + '     ,1.01,BOOL,,,,第二实例布尔输入;\r\n     ,201.01,BOOL,,,,第二实例布尔输出;\r\n'
        return m[1]+rows+m[4]+str(int(m[5])+2)+m[6]
    text, count = local.subn(symbols, text)
    if count != 1:
        raise ValueError('Expected one local symbol table')
    return text.encode('gbk')


if __name__ == '__main__':
    source = build_dual((ROOT/'generated/FB_DEMO.cxp').read_bytes())
    encoded = pack(source)
    assert unpack(encoded) == source
    assert source.count(b'\x11FBCALL\x11') == 2
    output = ROOT/'generated/FB_dual.cxp'
    with output.open('xb') as stream:
        stream.write(encoded)
    output.with_suffix('.source.txt').write_bytes(source)
    output.with_suffix('.validation.json').write_text(json.dumps({
        'content_roundtrip':True, 'instances':['boolpass','boolpass_2'],
        'allocations':['H512,1','H513,1'], 'application_compile_verified':False,
        'simulation_verified':False,
        'scope':'Two BoolPass instances; second allocation derived from single-instance native layout, pending user validation'},indent=2))
    print(output)
