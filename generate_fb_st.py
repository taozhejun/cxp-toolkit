"""Generate a candidate ST BoolPair alongside the verified ladder BoolPass."""
import argparse
import json
import re
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_fb_multiport import ROOT, build_multiport, replace_once
from cxp_project_codec import pack, unpack

ST_SOURCE = '''(* 第一通道：输出跟随输入 *)
Output := Input;
(* 第二通道：使用条件语句验证 ST 执行 *)
IF Input2 THEN
    Output2 := TRUE;
ELSE
    Output2 := FALSE;
END_IF;
'''


DIRECT_SOURCE = '''(* 对照测试：两路均直接赋值，排查第二路参数传递 *)
Output := Input;
Output2 := Input2;
'''

BRANCH_SOURCE = '''(* 第一输出跟随第一输入 *)
Output := Input;
(* 第二输入选择分支：接通时取反，断开时直通；不使用布尔常量 *)
IF Input2 THEN
    Output2 := NOT Input;
ELSE
    Output2 := Input;
END_IF;
'''


PROBE_SOURCE = '''(* 诊断第二输入：第一输出显示输入值，第二输出显示反值 *)
Output := Input2;
Output2 := NOT Input2;
'''

IF_ONLY_SOURCE = '''(* 第一输出跟随第一输入 *)
Output := Input;
(* 先设置默认值，再测试不带 ELSE 的 IF 分支 *)
Output2 := Input;
IF Input2 THEN
    Output2 := NOT Input;
END_IF;
'''


BATCH_SOURCE = '''(* 异或：两个输入不同则第一输出接通 *)
Output := Input XOR Input2;
(* 多分支与布尔运算：两个输入相同则第二输出接通 *)
IF Input AND Input2 THEN
    Output2 := TRUE;
ELSIF Input OR Input2 THEN
    Output2 := FALSE;
ELSE
    Output2 := NOT Input;
END_IF;
'''


def build_st(template, mode='conditional'):
    sources = {'conditional': ST_SOURCE, 'direct': DIRECT_SOURCE, 'branch': BRANCH_SOURCE, 'probe': PROBE_SOURCE, 'if_only': IF_ONLY_SOURCE, 'batch': BATCH_SOURCE}
    st_source = sources[mode]
    text = build_multiport(template).decode('gbk')
    start = text.index('  FunctionBlockWrapper[1]:=')
    end = text.index(' Programs:=', start)
    block = text[start:end]
    block = replace_once(block, 'FBType:="FBLadder";', 'FBType:="FBST";')
    # The runtime document class is 20; its serialized IEC1131Type is 4.
    # Confirmed by the user's native-saved FB_ST_native.cxp.
    block = replace_once(block, 'IEC1131Type:=3;', 'IEC1131Type:=4;')
    # Native manually-created ST definitions use FileType 4 as well.
    # Retaining ladder FileType 3 produced correct straight-line assignments
    # but failed conditional behavior in user tests.
    block = replace_once(block, 'FileType:=3;', 'FileType:=4;')
    # ST serializer writes STBodyText directly under FunctionBlock, not POUBody.
    a = block.index('    POUBody:=')
    b = block.index('    TaskID:=', a)
    body = '    STBodyText:=\r\n$?St$Bk?_#[901]\r\n' + st_source.replace('\n','\r\n') + '$?St$Bk?_#[901]\r\n'
    block = block[:a] + body + block[b:]
    text = text[:start] + block + text[end:]
    if mode in ('branch', 'if_only'):
        text = text.replace('双通道功能块 2.00对应202.00 2.01对应202.01 EN常通',
                            'ST分支测试 202.00跟随2.00 2.01接通时202.01取反2.00 否则直通')
        text = text.replace('双通道第二输入', 'ST分支选择 接通取反 断开直通')
        text = text.replace('双通道第二输出', 'ST分支结果 两输入不同时接通')
    if mode == 'probe':
        text = text.replace('双通道功能块 2.00对应202.00 2.01对应202.01 EN常通',
                            'ST第二输入诊断 202.00等于2.01 202.01等于2.01取反 2.00不参与逻辑')
        text = text.replace('双通道第一输出', 'ST读取的第二输入值')
        text = text.replace('双通道第二输出', 'ST第二输入取反值')
    if mode == 'batch':
        text = text.replace('双通道功能块 2.00对应202.00 2.01对应202.01 EN常通',
                            'ST批量验证 XOR与多分支 202.00表示输入不同 202.01表示输入相同')
        text = text.replace('双通道第一输出', '异或结果 两输入不同时接通')
        text = text.replace('双通道第二输出', '多分支结果 两输入相同时接通')
    assert text.count('FBType:="FBST";') == 1
    assert text.count('STBodyText:=') == 1
    assert st_source.replace('\n','\r\n') in text
    return text.encode('gbk')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--mode', choices=['conditional','direct','branch','probe','if_only','batch'], default='conditional')
    args = parser.parse_args()
    source = build_st((ROOT/'generated/FB_DEMO.cxp').read_bytes(), args.mode)
    encoded = pack(source)
    assert unpack(encoded) == source
    paths = [args.output, args.output.with_suffix('.source.txt'), args.output.with_suffix('.validation.json')]
    if any(p.exists() for p in paths):
        raise FileExistsError('Output or sidecar already exists')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    paths[0].write_bytes(encoded)
    paths[1].write_bytes(source)
    paths[2].write_text(json.dumps(dict(content_roundtrip=True,
        application_compile_verified=False, logic_verified_by_user=False,
        scope='Two BOOL channels; mixed ST/ladder definitions', mode=args.mode,
        format_evidence=['FB_ST_native.cxp: FBST with serialized IEC1131Type 4; runtime class 20 is not this field',
                         'FB_ST_manualv1.cxp.cxp: native ST definition FileType 4; ladder definition FileType 3',
                         'CX-P sub_12821D70: STBodyText directly under FunctionBlock'],
        limitations=['ST text loading, native compilation and execution pending user validation']),indent=2),encoding='utf-8')
    print(args.output)


if __name__ == '__main__':
    main()
