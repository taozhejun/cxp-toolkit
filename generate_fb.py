"""Generate a candidate BOOL pass-through ladder function-block library (.cxf).

Definition only: project embedding and instance calls are not yet supported.
Format evidence: installed _CPU004_TON_BIN10.cxf and _UNIT001_Restart10.cxf.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / '.deps'))
from cxp_project_codec import pack, unpack


def build():
    lines = ['    [0]:="0,0,1,1,1,1,Input, 0";',
             '    [1]:="7,0,1,1,1,2,Output, 0";']
    lines += [f'    [{x+1}]:="{x},0,1,1,0,3";' for x in range(1, 7)]
    text = '''CXProgVer:="1.8";
FBLibraryFile:=true;
FBType:="FBLadder";
FunctionBlock:=
BEGIN
 Name:="BoolPass";
 Comment:="布尔直通功能块 输出跟随输入";
 FileType:=3;
 Author:="cxp_toolkit";
 Protection:=
 BEGIN
  Enabled:=0;
 END;
 LocalVariables:=
 BEGIN
  VariableList:=
  BEGIN_LIST_$#[1]
  END_LIST_$#[1];
  VariableCount:=0;
  POUInstances:=
  BEGIN
   NumInstances:=0;
  END;
 END;
 POUHeader:=
 BEGIN
  PouVarList:=
  BEGIN_LIST_$#[2]
   1,Input,0,,0,FALSE,0,布尔输入;
   2,Output,0,,0,FALSE,0,布尔输出 跟随输入;
  END_LIST_$#[2];
  InstanceID:="2026/11/12 00:00:00";
  PouVarCount:=2;
 END;
 POUBody:=
 BEGIN
  FBProgramData:=
  BEGIN
   FBRC:=1;
   FBR[0]:=
   BEGIN
    Com:="输入Input驱动输出Output";
    Flags:="1,0";
    TotEl:=8;
''' + '\n'.join(lines) + '''
   END;
  END;
 END;
 TaskID:=1024;
 CanDisplayFBContents:=1;
 FBName:="BoolPass";
 FBSpecification:="布尔直通 验证功能块参数和梯形图序列化";
 Version:="1.00";
END;
'''
    return text.replace('\n', '\r\n').encode('gbk')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    source = build()
    encoded = pack(source, envelope=False)
    assert unpack(encoded) == source
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('xb') as stream:
        stream.write(encoded)
    args.output.with_suffix('.source.txt').write_bytes(source)
    args.output.with_suffix('.validation.json').write_text(json.dumps({
        'content_roundtrip': True, 'library_import_verified': False,
        'application_compile_verified': False,
        'limitations': ['Definition-only candidate; compiled cache omitted pending native compilation',
                        'Project embedding and instance call serialization not implemented']}, indent=2))
    print(f'Generated candidate FB library: {args.output} ({len(encoded)} bytes)')


if __name__ == '__main__':
    main()
