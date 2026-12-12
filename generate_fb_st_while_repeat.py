"""Generate bounded WHILE / REPEAT / EXIT validation using the verified interface."""
import json
import re
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from generate_fb_st_loop import ROOT, build_loop
from cxp_project_codec import pack, unpack

SOURCE = '''(* 每次调用初始化结果与局部变量 *)
Output := 0;
Output2 := 0;
Limit := Input2;
IF Limit > 100 THEN
    Limit := 100;
END_IF;
Value := Input;
IF Value > 600 THEN
    Value := 600;
END_IF;
(* WHILE：重复累加限幅后的输入值 *)
Index := 0;
WHILE Index < Limit DO
    Output := Output + Value;
    Index := Index + 1;
END_WHILE;
(* REPEAT：累加索引；零次请求用 EXIT 在累加前退出 *)
Index := 0;
REPEAT
    IF Limit = 0 THEN
        EXIT;
    END_IF;
    Index := Index + 1;
    Output2 := Output2 + Index;
UNTIL Index >= Limit
END_REPEAT;
'''


def build_while_repeat(template):
    text = build_loop(template).decode('gbk')
    pattern = r'(STBodyText:=\r\n\$\?St\$Bk\?_#\[901\]\r\n).*?(\$\?St\$Bk\?_#\[901\])'
    text, count = re.subn(pattern, lambda m: m[1]+SOURCE.replace('\n','\r\n')+m[2],text,flags=re.S)
    if count != 1:
        raise ValueError('Expected one ST body')
    text = text.replace('UINT局部变量与FOR有界循环测试','UINT有界WHILE与REPEAT及EXIT测试')
    text = text.replace('ST循环测试 D200累加值上限600 D201次数上限100 D210累加结果 D211索引和',
                        'ST循环测试 D210为WHILE累加 D211为REPEAT索引和 零次用EXIT退出')
    text = text.replace('UINT累加结果 每次调用重新计算','UINT WHILE累加结果 每次调用重新计算')
    text = text.replace('UINT索引和 一至实际循环次数之和','UINT REPEAT索引和 零次经EXIT退出')
    return text.encode('gbk')


if __name__ == '__main__':
    source = build_while_repeat((ROOT/'generated/FB_DEMO.cxp').read_bytes())
    encoded = pack(source)
    assert unpack(encoded) == source
    output = ROOT/'generated/FB_ST_while_repeat.cxp'
    paths = [output,output.with_suffix('.source.txt'),output.with_suffix('.validation.json')]
    if any(p.exists() for p in paths):
        raise FileExistsError('Output or sidecar already exists')
    paths[0].write_bytes(encoded)
    paths[1].write_bytes(source)
    paths[2].write_text(json.dumps(dict(content_roundtrip=True,
        application_compile_verified=False,logic_verified_by_user=False,
        scope='Bounded WHILE and REPEAT UNTIL; EXIT for zero-count request',
        limitations=['New loop syntax and runtime behavior pending user validation']),indent=2),encoding='utf-8')
    print(output)
