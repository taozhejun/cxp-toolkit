(* 复位优先，清除累计值和触发次数 *)
IF Input3 = 1 THEN
    Total := 0;
    Counter := 0;
(* 触发输入从0变为1时，只累加一次 *)
ELSIF (Input2 = 1) AND (Previous = 0) THEN
    Total := Total + Input;
    Counter := Counter + 1;
END_IF;
(* 保存本扫描的触发状态，用于下次调用 *)
Previous := Input2;
Output := Total;
Output2 := Counter;
