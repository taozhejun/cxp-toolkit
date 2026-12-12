"""Candidate UINT ST interface and CASE arithmetic test; native validation pending."""
import json
import re
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_fb_st import ROOT, build_st
from cxp_project_codec import pack, unpack

SOURCE = '''(* 第一输出：两输入之和。测试值使用小整数避免溢出 *)
Output := Input + Input2;
(* 第二输入选择运算：零直通，一减一，二乘二，其他值作除数 *)
CASE Input2 OF
    0: Output2 := Input;
    1:
        IF Input > 0 THEN
            Output2 := Input - 1;
        ELSE
            Output2 := 0;
        END_IF;
    2: Output2 := Input * 2;
ELSE
    Output2 := Input / Input2;
END_CASE;
'''


def build_numeric(template):
    text = build_st(template, 'direct').decode('gbk')
    a = text.index('  FunctionBlockWrapper[1]:=')
    b = text.index(' Programs:=', a)
    block = text[a:b]
    for direction, name in [(1,'Input'),(1,'Input2'),(2,'Output'),(2,'Output2')]:
        old = f'{direction},{name},0,,0,FALSE,0,'
        if block.count(old) != 1:
            raise ValueError('Unexpected parameter table')
        block = block.replace(old, f'{direction},{name},2,,0,0,0,')
    pattern = r'(STBodyText:=\r\n\$\?St\$Bk\?_#\[901\]\r\n).*?(\$\?St\$Bk\?_#\[901\])'
    block, n = re.subn(pattern, lambda m: m[1]+SOURCE.replace('\n','\r\n')+m[2], block, flags=re.S)
    if n != 1:
        raise ValueError('Missing ST source')
    block = block.replace('双通道布尔映射 两路输入输出互不影响', 'UINT数值测试 加法与CASE四则运算')
    block = block.replace('输入Input对应Output 输入Input2对应Output2', '第一输出为和 第二输出按Input2选择算术分支')
    text = text[:a]+block+text[b:]
    # Four UINT parameters require four words, unlike packed BOOL parameters.
    if text.count('BR3:="H514,1";') != 1:
        raise ValueError('Unexpected instance storage')
    text = text.replace('BR3:="H514,1";', 'BR3:="H514,4";')
    mapping = {'2.00':'D200','2.01':'D201','202.00':'D210','202.01':'D211'}
    text = re.sub(r'(?<![\w.])(?:202\.00|202\.01|2\.00|2\.01)(?![\d.])',lambda m:mapping[m[0]],text)
    for address, comment in [('D200','UINT操作数 建议先写12'),('D201','UINT运算选择 0直通 1减一 2乘二 其他作除数'),('D210','UINT加法结果 D200加D201'),('D211','UINT运算结果 CASE分支输出')]:
        text, n = re.subn(r'(?m)^     ,'+address+r',BOOL,,,,[^\r\n]*',f'     ,{address},UINT,,,,{comment};',text)
        if n != 1:
            raise ValueError('Missing numeric address comment')
    text = text.replace('双通道功能块 D200对应D210 D201对应D211 EN常通',
                        'ST数值测试 D210为两输入之和 D211按D201选择四则运算 EN常通')
    return text.encode('gbk')


if __name__ == '__main__':
    source = build_numeric((ROOT/'generated/FB_DEMO.cxp').read_bytes())
    encoded = pack(source)
    assert unpack(encoded) == source
    output = ROOT/'generated/FB_ST_numeric.cxp'
    paths = [output,output.with_suffix('.source.txt'),output.with_suffix('.validation.json')]
    if any(p.exists() for p in paths):
        raise FileExistsError('Output or sidecar already exists')
    paths[0].write_bytes(encoded)
    paths[1].write_bytes(source)
    paths[2].write_text(json.dumps(dict(content_roundtrip=True,
        application_compile_verified=False,logic_verified_by_user=False,
        scope='UINT interface, addition/subtraction/multiplication/division, CASE and nested IF',
        limitations=['UINT parameter layout and H514 four-word allocation pending native validation; arithmetic overflow not tested']),indent=2),encoding='utf-8')
    print(output)
