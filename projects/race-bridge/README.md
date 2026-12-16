# ROS 2 与 Cppcheck 联合分析

在此目录运行。使用 Python 3.11+、c++filt、Cppcheck 和相邻的 lockset-entry 副本。上游样例使用本机 ROS 2 Jazzy 和 LLVM 18 环境。

```sh
bash guards.sh
bash real.sh
python3 -B regression.py
python3 -B -m unittest test_bridge
```

guards.sh 编译双节点、单节点堆分配、单节点栈分配三个用户 TU，分别生成 build/guards、build/same 和 build/stack。real.sh 使用冻结目录中原有的三个 user.bc，重新运行上游 CLI，输出到本目录的 build。regression.py 调用联调层，按目标行对断言判定理由，检查 case2 的并发读写仍在。

已有 schema 3 报告可直接使用。源码必须和生成用户 BC 的版本一致。请始终指定独立的可写输出目录。

```sh
python3 -B bridge.py build/twist_mux/result.json ../../benchmarks/ros2/real-world/twist_mux build/twist_mux
python3 -B ../lockset-entry/src/lockset_analysis.py fixtures/guards.cpp --entries build/guards/entries.json -o build/guards/locks.json
```

桥接层发现同目录 instrumented.bc 时校验 SHA-256。可选 facts.json 提供全局变量名、函数内调用位置和栈接收者证据。entries.json 使用反修饰名称、限定函数名、源码绝对路径和函数体内的行号。注册点不能替代回调定义位置。每个入口独立启动分析，线程库包装取最短的用户调用路径起点。无唯一源码根时不产生持锁证据。

final_races.json 内的 filtered 和 final_races 以 candidate 索引原始候选，以 sides 的两个下标引用本报告的访问表，以 mhp 下标引用并行关系。访问表保存入口、调用链、原始 IR 锚点、源码匹配状态、变量、锁和接收者证据。summary.alignment 按候选两端累计，重复出现的访问重复计数。exact 只表示唯一源码匹配，不证明实际运行时的别名或并发。

只承认作用域与声明一致的全局或类静态锁、同一直接成员的相对证明，以及回调本体 this 唯一指向 main 中同类型栈槽且直接构造一次的证明。成员相对证明只支持简单直接读写，复杂表达式、指针和别名保守保留。堆分配点、must_node 或单元素 points-to 单独均不足以证明动态唯一。shared 与 shared 不能互斥。缺少可解析源码、上下文未知或无法唯一对应的模板函数不会产生过滤依据。结果仍是静态候选，不能当作运行时竞争的确认。
