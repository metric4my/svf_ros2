# 原生 IR 锁集联合分析

在本目录使用 Python 3.12、LLVM 18.1.3 和 SVF 3.2。默认 SVF_ROOT 为 ~/SVF，SVF_BUILD 为其 Release-build 子目录。上游文件只读，输入为 schema 3 的 result.json 与同目录 instrumented.bc。源码、Cppcheck 和上游 facts.json 均不参与原生分析。

## 复现

```bash
cd projects/ir-lockset
bash build.sh
bash fixture.sh
python3 -B regression.py
python3 -B benchmark.py
python3 -B audit.py
```

fixture.sh 只编译 tests/ir.cpp 并调用冻结的上游 CLI。regression.py 同时复用 race-bridge/build 下 guards、same、stack 的既有产物。benchmark.py 在三个真实样例上交替执行三轮两个版本，记录 build/timing.json。计时从读取已有上游结果直到写出最终报告，含子进程启动、摘要校验、原生方案的 SVF 重分析或 AST 方案的 Cppcheck，排除用户 TU 编译、上游共同阶段、独立回查和编译工具的耗时。

单独运行一个样例时，指定独立输出目录。

```bash
python3 -B analyze.py ../ros2-race-stub/build/regression/twist_mux/result.json build/twist_mux
```

freeze.py 遍历五个基线目录，记录路径、模式、修改时间、文件 SHA-256 或符号链接目标。build/before 与 build/after 是本次运行前后的记录。audit.py 从原 BC 独立反汇编元数据，校验完整锚点集合、唯一性、候选计数和摘要。

## 数据和证据

- extract.py 在启动 C++ 进程前验证 BC 摘要，仅把已核验的字节快照传给 SVF。facts.cpp 读持久化元数据，不用 SVF 的指令次序生成身份。lock_facts.json 的 functions 按 IR 名索引。blocks 下标是本次 CFG 的块编号，ops 的 order 是块内位置。invoke 的 normal 和 unwind 分开，landingpad、resume、ret 显式记录。指向集合 ID 仅在本轮 SVF 内有意义。
- solver.py 每个入口单独从空状态启动。过程内按 CFG 工作队列迭代，过程间按函数、入口抽象状态与最近一个调用现场缓存。只把 ret 用于正常返回。对同一入口和锚点的所有上下文再求 Must 交集、May 并集。any 表示所有路径持有同一锁，但不能保证模式固定。递归或调用深度达到 32 时截断，受影响的函数不能提供过滤证明。
- RAII 在调用边界建模，guard 绑定按当前栈帧的槽位与偏移区分。析构按可能拥有的锁清除状态。try_lock 和 pthread 返回值仅在可识别成功边上升级为 Must。未检查的 POSIX 返回值仅产生 May。不能证明成功的间接测试、转移所有权、计时锁、自定义锁和未知外部写操作均保守处理。May 只覆盖已识别的锁，未知调用可能带来的任意新锁不做枚举。
- 不传播异步伪边。未解析间接调用不把当前 Must 传给可能目标。上游若将所有应用函数加入未解析调用的候选范围，本工具不会据此虚构同步调用链。no_synchronous_context 的端点保留 IR 锚点和上游路径，Must 为空。
- analyze.py 仅按入口和持久化指令键定位。复合效果通过 site 中原有角色和效果编号区分。final_races.json 的 filtered 与 final_races 保留原候选下标，sides 为两端访问表下标，mhp 为并发关系下标。每端有上下文、示例路径、原始访问、Must 和 May。锁身份可通过 lock_catalog 回查 lock_events。summary 的分母是候选访问端次数，含重复端点。
- 互斥要求同一全局对象和偏移、直接 this 成员的相对证明或相同的 main 唯一栈实例构造证据，并要求至少一端必定独占。不会把单个堆分配点或单个 must_node 当作实例证明。栈唯一性只认 main 中静态非数组槽、单次非循环直接构造及回调接收者和锁对象基址一致的情况。复杂别名不做滤除。

## 漏报风险回归

在本目录执行以下命令，所有输出均写入本目录的 build。五处基线只读。

```bash
mkdir -p build/sound
python3 -B freeze.py > build/sound/before
bash build.sh
bash verify.sh > build/sound/verify.log 2>&1
python3 -B freeze.py > build/sound/after
cmp build/sound/before build/sound/after
```

verify.sh 覆盖原合成回归、新增对抗样例、三个真实样例、九份模块的完整锚点回查。adversarial.sh 在原回归已生成 stack 锁事实后可独立运行。tests/adversarial.cpp 中的 probe 注释仅用于测试定位。每个目标行对断言五条候选、两个入口，防止因上游没有产生候选而误判通过。

support/forward.hpp 表示用户源码范围外的包装层。support/external.cpp 提供可链接的外部实现，覆盖替换延迟锁、引用解锁和间接解锁。分析只加载用户 TU，外部实现只参与链接检查。样例包含故意违反 adopt_lock 前置条件的静态防御测试，不执行生成的程序。release() 放弃所有权但锁仍被持有，分析在该点主动撤销证明。

- 直接成员证明要求对象形参调试标志、SSA 参数 0 和直接字段 GEP。仅允许穿过入口块中唯一、先于读取且未逃逸的 spill。同一接收者上的直接成员调用可在新帧重新绑定证明。唯一栈接收者另需能回溯到 main 的注册事件与构造支配证据，缺失或多值均保留。
- 无锁状态也可能存在可变的延迟绑定。被略过的可能写内存的函数会向外层传播绑定失效。所有权转移或释放时清除当前证明。adopt 不建立新的加锁证据，异常清理专用绑定不参与后续加锁推断。
- 递归和深度边界先于缓存判断，摘要键包含当前深度。截断标记沿活动调用链传播，调用返回不复用可能过期的 Must 集。这会保守保留一些确有保护的候选。

build/sound/baseline 和 build/sound/hardened 是本次审计同一 BC 的前后报告。基线复现需要本次运行保存在 build/sound/base 中的旧前端与脚本。测试只能约束已覆盖的输入，不能证明上游候选生成或任意 C++ 程序均无漏报。

## 调用方成员锁的正常返回证明

运行 `bash build.sh` 后执行 `bash verify.sh` 和 `bash ros2_cases.sh`。前者包含 tests/member_return.cpp 和独立锚点回查，后者按用户单 TU 编译四个 ROS 2 案例，生成 build/ros2_cases/summary.json。也可以单独运行 `bash member_return.sh`。

- facts.cpp 导出直接调用的接收者、写入范围、返回缓冲区和 intrinsic 效果。无锚点的内存操作也参与状态转移。接收者允许零偏移转换及经验证的入口栈槽复制，拒绝成员指针解引用。
- solver.py 的 NoMayUnlock 证明按目标函数、剩余深度、锁范围和临时返回槽大小缓存。对正常返回，只有调用前已持有、返回后仍在 May 中且未发生不确定效果的成员锁才可能恢复。证明覆盖直接调用子树，拒绝锁事件、间接调用、内联汇编和未知写入。局部栈写、范围不相交的字段写和有界 sret 临时对象初始化可以通过。接收者相同的直接调用可在被调函数内重新绑定成员锁。异常出口不恢复。
- 外部声明需要只读属性，或能够逐用途证明成员锁、接收者和 guard 封闭在本地栈帧中。后者要求内部链接的方法和已知直接调用点。仅有 nosync 不能排除直接内存覆写。外部可达的订阅闭包不满足栈帧隔离条件。
- tests/member_return.cpp 包含同接收者业务写入、解锁、栈槽覆写、不同对象以及外部声明的正反对照。check_member_return.py 另以无锚点内存操作复验 guard 失效，独立检查不可逃逸接收者。
- check_ros2.py 分别核对同一字段的全部静态候选与两处标注间的配对。sensor_cache_node 的 update_count_ 在同一持锁自增位置产生两条自配对，恢复锁证明后这些配对可滤除。涉及无锁读的跨入口候选必须保留。
