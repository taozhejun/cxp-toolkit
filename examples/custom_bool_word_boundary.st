(* 三个输入经局部变量传递，声明共17个BOOL变量 *)
Stage01 := Input;
Stage02 := Input2;
Stage03 := Input3;
(* 多数表决：至少两个输入接通 *)
Stage04 := Stage01 AND Stage02;
Stage05 := Stage02 AND Stage03;
Stage06 := Stage01 AND Stage03;
Stage07 := Stage04 OR Stage05;
Stage08 := Stage07 OR Stage06;
(* 偶数个输入接通时为真，结果经过最后一个局部变量 *)
Stage09 := Stage01 XOR Stage02;
Stage10 := Stage09 XOR Stage03;
Stage11 := NOT Stage10;
Stage12 := Stage11;
Output := Stage08;
Output2 := Stage12;
