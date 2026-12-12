(* 至少两个输入接通时，第一输出接通 *)
Output := (Input AND Input2) OR (Input AND Input3) OR (Input2 AND Input3);
(* 接通的输入数量为奇数时，第二输出接通 *)
Output2 := Input XOR Input2 XOR Input3;
