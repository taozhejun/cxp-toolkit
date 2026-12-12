"""Generate CXP from a UTF-8 ST body using one of three validated interfaces."""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_fb_st import ROOT, build_st
from generate_fb_st_numeric import build_numeric
from generate_fb_st_loop import build_loop
from cxp_project_codec import pack, unpack
from generate_cxp import validate_address


def build(template, st_source, interface, comment, inputs=None, outputs=None):
    builders = {'bool': build_st, 'uint': build_numeric, 'uint_locals': build_loop}
    st_source = st_source.replace('\r\n','\n').replace('\r','\n').rstrip()+'\n'
    if not st_source.strip() or '$?St$Bk?_#' in st_source or any(ord(c)<32 and c not in '\n\t' for c in st_source):
        raise ValueError('Empty source, reserved block delimiter or control character')
    if not comment.strip() or any(c in comment for c in '";\r\n') or any(ord(c)<32 for c in comment):
        raise ValueError('Use a nonempty single-line comment without quotes or semicolons')
    text = builders[interface](template).decode('gbk')
    pattern = r'(STBodyText:=\r\n\$\?St\$Bk\?_#\[901\]\r\n).*?(\$\?St\$Bk\?_#\[901\])'
    text, n = re.subn(pattern, lambda m:m[1]+st_source.replace('\n','\r\n')+m[2], text, flags=re.S)
    if n != 1:
        raise ValueError('Expected one ST definition')
    # Replace inherited example-specific prose without changing identifiers.
    a=text.index('  FunctionBlockWrapper[1]:=');b=text.index(' Programs:=',a)
    block=re.sub(r'(?:Comment|FBSpecification):="[^"\r\n]*";',lambda m:m[0].split(':=',1)[0]+':="'+comment+'";',text[a:b])
    text=text[:a]+block+text[b:]
    rung=re.compile(r'^      R\[\d+\]:=\r\n.*?(?=^      R\[|^     END;)',re.M|re.S)
    text=rung.sub(lambda m:re.sub(r'Com:="[^"\r\n]*";',lambda _: 'Com:="'+comment+'";',m[0],count=1) if '\x11FBCALL\x11boolpair\x11' in m[0] else m[0],text)
    addresses=['2.00','2.01','202.00','202.01'] if interface=='bool' else ['D200','D201','D210','D211']
    target_inputs = list(inputs) if inputs is not None else addresses[:2]
    target_outputs = list(outputs) if outputs is not None else addresses[2:]
    if len(target_inputs) != 2 or len(target_outputs) != 2:
        raise ValueError('Exactly two input and two output addresses are required')
    targets = target_inputs + target_outputs
    for address in targets:
        if interface == 'bool':
            validate_address(address)
        elif not re.fullmatch(r'D(?:0|[1-9]\d*)', address) or int(address[1:]) > 32767:
            raise ValueError('UINT parameters require D0 through D32767')
    if len(set(targets)) != 4:
        raise ValueError('This independent-channel interface requires four distinct addresses')
    occupied = set(re.findall(r'(?m)^     [^,\r\n]*,([^,\r\n]+),', text)) - set(addresses)
    if occupied.intersection(targets):
        raise ValueError('Binding overlaps retained symbol addresses: '+str(sorted(occupied.intersection(targets))))
    for address, name in zip(addresses,['Input','Input2','Output','Output2']):
        text=re.sub(r'(?m)^(     ,'+re.escape(address)+r',(?:BOOL|UINT),,,,)[^\r\n]*',lambda m:m[1]+'ST参数 '+name+' '+comment+';',text)
    mapping = dict(zip(addresses, targets))
    # Change only call operands and declaration addresses, never ST source or
    # user comments. Simultaneous replacement also supports address swaps.
    def rebind_call(m):
        if '\x11FBCALL\x11boolpair\x11' not in m[0]:
            return m[0]
        return re.sub(r'(\x11FB_(?:INPUT|OUTPUT)\x11)([^\x11]+)(\x11)',
                      lambda p:p[1]+mapping.get(p[2],p[2])+p[3],m[0])
    text=rung.sub(rebind_call,text)
    text=re.sub(r'(?m)^(     ,)([^,\r\n]+)(,(?:BOOL|UINT),,,,)',
                lambda m:m[1]+mapping.get(m[2],m[2])+m[3],text)
    return text.encode('gbk')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source',type=Path,required=True)
    p.add_argument('--interface',choices=['bool','uint','uint_locals'],required=True)
    p.add_argument('--comment',required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--inputs', nargs=2, metavar=('INPUT','INPUT2'))
    p.add_argument('--outputs', nargs=2, metavar=('OUTPUT','OUTPUT2'))
    args=p.parse_args()
    source=build((ROOT/'generated/FB_DEMO.cxp').read_bytes(),args.source.read_text(encoding='utf-8-sig'),args.interface,args.comment,args.inputs,args.outputs)
    encoded=pack(source)
    if unpack(encoded)!=source:
        raise ValueError('Encoding round-trip failed')
    paths=[args.output,args.output.with_suffix('.source.txt'),args.output.with_suffix('.validation.json')]
    if any(p.exists() for p in paths):
        raise FileExistsError('Output or sidecar already exists')
    args.output.parent.mkdir(parents=True,exist_ok=True)
    paths[0].write_bytes(encoded);paths[1].write_bytes(source)
    paths[2].write_text(json.dumps(dict(content_roundtrip=True,interface=args.interface,
        source_file=str(args.source.resolve()),sha256=hashlib.sha256(encoded).hexdigest(),
        application_compile_verified=False,logic_verified_by_user=False,
        inputs=args.inputs,outputs=args.outputs,
        limitations=['Fixed parameter names, types and allocation; custom ST needs native compilation and runtime validation']),indent=2),encoding='utf-8')
    print(args.output)


if __name__=='__main__':
    main()
