(* 第一输出在两个输入不同时接通 *)
Output := Input XOR Input2;
(* 第二输出在两个输入相同时接通 *)
Output2 := NOT Output;
