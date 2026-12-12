(* BOOL复位优先，UINT累计值和次数清零 *)
IF Input3 THEN
    Total := 0;
    Counter := 0;
(* BOOL触发上升沿，累加UINT步长 *)
ELSIF Input AND NOT Previous THEN
    Total := Total + Input2;
    Counter := Counter + 1;
END_IF;
Previous := Input;
Output := Total;
Output2 := Total > 0;
Output3 := Counter;
