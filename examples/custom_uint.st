(* 两输入相加，测试时使用小整数 *)
Output := Input + Input2;
(* 输出两输入差的绝对值，避免无符号减法下溢 *)
IF Input >= Input2 THEN
    Output2 := Input - Input2;
ELSE
    Output2 := Input2 - Input;
END_IF;
