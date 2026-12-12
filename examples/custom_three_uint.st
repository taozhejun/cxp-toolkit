(* 第一输出为三个输入之和，使用小整数避免溢出 *)
Output := Input + Input2 + Input3;
(* 第二输出为三个输入中的最大值 *)
Maximum := Input;
IF Input2 > Maximum THEN
    Maximum := Input2;
END_IF;
IF Input3 > Maximum THEN
    Maximum := Input3;
END_IF;
Output2 := Maximum;
