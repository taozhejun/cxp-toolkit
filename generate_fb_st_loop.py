"""Candidate local UINT variables and bounded FOR loop."""
import json
import re
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_fb_st_numeric import ROOT, build_numeric
from cxp_project_codec import pack, unpack

SOURCE = '''(* 每次调用重新计算，不跨扫描累加 *)
Output := 0;
Output2 := 0;
(* 循环次数最多100，输入值最多600，累加结果不超过60000 *)
Limit := Input2;
IF Limit > 100 THEN
    Limit := 100;
END_IF;
Value := Input;
IF Value > 600 THEN
    Value := 600;
END_IF;
(* 零次循环保持两个输出为零 *)
IF Limit > 0 THEN
    FOR Index := 1 TO Limit DO
        Output := Output + Value;
        Output2 := Output2 + Index;
    END_FOR;
END_IF;
'''


def build_loop(template):
    text = build_numeric(template).decode('gbk')
    a = text.index('  FunctionBlockWrapper[1]:=')
    b = text.index(' Programs:=', a)
    block = text[a:b]
    marker = '     END_LIST_$#[900];'
    rows = ('      0,Index,2,,0,0,0,局部循环索引,0,;\r\n'
            '      0,Limit,2,,0,0,0,局部循环次数 上限100,0,;\r\n'
            '      0,Value,2,,0,0,0,局部累加值 上限600,0,;\r\n')
    if block.count(marker) != 1:
        raise ValueError('Unexpected parameter table')
    block = block.replace(marker, rows+marker).replace('PouVarCount:=4;', 'PouVarCount:=7;')
    pattern = r'(STBodyText:=\r\n\$\?St\$Bk\?_#\[901\]\r\n).*?(\$\?St\$Bk\?_#\[901\])'
    block, count = re.subn(pattern,lambda m:m[1]+SOURCE.replace('\n','\r\n')+m[2],block,flags=re.S)
    if count != 1:
        raise ValueError('Missing ST source')
    block = block.replace('UINT数值测试 加法与CASE四则运算','UINT局部变量与FOR有界循环测试')
    block = block.replace('第一输出为和 第二输出按Input2选择算术分支','第一输出为限幅输入值乘次数 第二输出为一至次数之和')
    text = text[:a]+block+text[b:]
    if text.count('BR3:="H514,4";') != 1:
        raise ValueError('Unexpected numeric allocation')
    text = text.replace('BR3:="H514,4";', 'BR3:="H514,7";')
    text = text.replace('ST数值测试 D210为两输入之和 D211按D201选择四则运算 EN常通',
                        'ST循环测试 D200累加值上限600 D201次数上限100 D210累加结果 D211索引和')
    for address, comment in [('D200','UINT累加值 上限600'),('D201','UINT循环次数 上限100'),('D210','UINT累加结果 每次调用重新计算'),('D211','UINT索引和 一至实际循环次数之和')]:
        text, n = re.subn(r'(?m)^     ,'+address+r',UINT,,,,[^\r\n]*', f'     ,{address},UINT,,,,{comment};',text)
        if n != 1:
            raise ValueError('Missing symbol comment')
    return text.encode('gbk')


if __name__ == '__main__':
    source = build_loop((ROOT/'generated/FB_DEMO.cxp').read_bytes())
    encoded = pack(source)
    assert unpack(encoded) == source
    output = ROOT/'generated/FB_ST_loop.cxp'
    paths = [output,output.with_suffix('.source.txt'),output.with_suffix('.validation.json')]
    if any(p.exists() for p in paths):
        raise FileExistsError('Output or sidecar already exists')
    paths[0].write_bytes(encoded)
    paths[1].write_bytes(source)
    paths[2].write_text(json.dumps(dict(content_roundtrip=True,
        application_compile_verified=False,logic_verified_by_user=False,
        scope='Three local UINT variables, bounded FOR, zero iterations and input clamping',
        limitations=['Local variable allocation and FOR execution pending native validation']),indent=2),encoding='utf-8')
    print(output)
