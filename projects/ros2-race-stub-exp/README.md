# ROS 2 用户 Bitcode 并发访存分析

分析器读取带完整调试信息的用户 LLVM 18 Bitcode，生成 ROS 2 实体关系、统一执行入口与 pre-lockset 候选。基线环境是 Jazzy、Clang/LLVM 18、SVF 3.2、x86-64 和 libstdc++ 13。用户的多个 TU 可用 llvm-link-18 汇合。构建用户代码时使用 ROS 和消息头文件。

```bash
./build.sh
python3 analyze.py user.bc --sources /absolute/path/to/user/sources \
  --output build/example/result.json --tree
```

每份输入使用单独的输出目录。CLI 发布共享的 instrumented.bc、stub_metadata.json、facts.json 和指定名称的结果。两个工具通过共享 BC 字节的 SHA-256、指令上的 ros2.inst_key 和 effect_id/access_role 对齐。ros2_stub_call 标记仅用于 Andersen 指针传递的伪调用，ros2.synthetic 标记为模拟运行时参数而写入的包装对象字段。pthread_create 在 SVF 中直接派生的 fork 边也在现场上标记。调试位置用于展示。

result.json 的 schema 为 3。ros2_model 保存五张表。实体和入口按静态调用现场编号，同一个现场可以代表多个动态实例。must 引用和 may 集合表达已建模关系，组实例串行证明另作受限判定。--tree 显示实体归属和独立根，保留多父引用。entry_paths 按入口及访存所属函数给出同步调用链。candidates 使用紧凑数组，每一行的四列依次索引 mhp、左 access_sites、右 access_sites、overlap_codes，均从 0 开始。access_sites 保存 ir_inst_key 及源码位置。锁集由共享 BC 的下游工具处理。

## 复现

```bash
python3 tests/gate/check.py
python3 tests/regression/run.py
python3 tests/regression/check.py
```

第一条检查单 TU Timer、线程、共享成员、正常返回拆边与锚点确定性。后两条重新编译用户样例并从生产 CLI 验证归属、MHP、运行时消息对象与候选锚点。twist_mux 和 cbg_executor 各链接三个用户 TU，diagnostic_updater 只使用头文件。结果在 build/gate 和 build/regression 中。SVF 工具构建可指定 SVF_ROOT、SVF_BUILD，CLI 可指定 --facts-tool、--extapi。复制来的旧实验报告对应原目录中的旧版本。

## 候选降噪审计

每个 result.json 的 filter_summary 从原有固定存储、原子和串行排除后的 before 开始，按以下顺序计数，每条候选只记入首个命中项。retained 与 candidate_count 相等。

- disjoint_bases 排除两侧均有有效非空、无 SVF 黑洞对象且互不相交的指向集合。未汇总的赋值副作用没有独立地址，按未知保留。
- before_launch 只处理 main 中的单一已识别启动点。直接访问或同步调用必须支配启动点且在循环外，同时从其他调用路径可达的函数保留。多启动、混合域和 UNKNOWN 对端保留。
- confined_self 只排除同一访存点对已证明局限在栈帧中的对象的自配对。分析追踪地址派生、指针落栈及可检查的直接调用，不确定时保留。
- logging_global 默认忽略 stderr、stdout 和 g_rcutils_logging_*。用 --keep-log-globals 关闭，或重复 --ignore-log-global '名称或前缀*' 替换默认集合。logging_symbols 给出该阶段每个符号实际移除的候选数。直接操作同名全局变量的用户代码也会命中。

执行 `python3 tests/regression/noise.py` 可验证循环与重复调用、指针逃逸、日志开关及重叠判定顺序。
