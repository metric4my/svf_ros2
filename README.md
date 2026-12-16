# svf_ros2 — 基于 LLVM IR 与 SVF 的 ROS 2 数据竞争静态检测工具链

本仓库实现了一套面向 **ROS 2（Jazzy）C++ 应用程序**的静态数据竞争（Data Race）检测工具链。系统以带完整调试信息的用户态 **LLVM 18 Bitcode** 为输入，基于 **SVF 3.2（Andersen WaveDiff 指针分析）**，采用**上游并发建模与候选生成（`ros2-race-stub-exp`）+ 下游原生 IR 过程间锁集过滤（`ir-lockset`）**的双阶段解耦架构，两者通过持久化指令锚点（`!ros2.inst_key`）与共享 `instrumented.bc` 的 SHA-256 摘要严格对齐。

---

## 目录结构

```text
.
├── projects/
│   ├── ros2-race-stub-exp/   # [核心上游] Executor 虚表探测、回调打桩、ROS 2 实体/MHP 建模与候选降噪
│   ├── ir-lockset/           # [核心下游] 原生 LLVM IR 过程间锁集求解、NoMayUnlock 证明与最终竞争裁决
│   ├── ros2-race-stub/       # [参考基线] 上游稳定基线版本（供回归与跨工具对齐复验）
│   └── race-bridge/          # [对照基线] 基于 Cppcheck AST 的源码级锁集桥接层（用于精度/耗时对比）
└── .gitignore
```

---

## 环境依赖

- **操作系统与 ABI**：Linux x86-64（Ubuntu 24.04 / WSL2），Itanium C++ ABI，libstdc++ 13
- **ROS 2 发行版**：ROS 2 Jazzy（`/opt/ros/jazzy/include`，用于编译被测用户代码与构建期 `Executor` 虚表探针）
- **编译器与工具链**：Clang / LLVM 18（`clang++-18`、`llvm-link-18`、`llvm-config-18`、`llvm-dis-18`、`opt-18`）及 `c++filt`
- **指针分析框架**：SVF 3.2（默认读取 `SVF_ROOT=~/SVF`、`SVF_BUILD=~/SVF/Release-build`，含 `libSvfLLVM.a`、`libSvfCore.a`、`extapi.bc` 与 Z3）
- **运行环境**：Python 3.12+
- **可选对照依赖**：`cppcheck`（仅在运行 `projects/race-bridge` AST 对照实验时需要，原生 IR 主流水线不依赖）

---

## 整体架构与流水线

```mermaid
flowchart TD
    A["用户 C++ 源码 TUs<br/>clang++-18 -g -O0 -emit-llvm"] --> B["llvm-link-18 合并为 user.bc"]
    P["tools/probe.py<br/>本机 Jazzy Executor 虚表探针"] --> V["executor_vtable_map.json"]
    B --> C["1. stub-pass (LLVM IR 预处理)<br/>回调绑定识别 / 合成桩插入 / 派发剪枝 / 写入 !ros2.inst_key"]
    C --> D["共享 instrumented.bc (SHA-256)<br/>+ stub_metadata.json"]
    D --> E["2. svf-facts (SVF AndersenWaveDiff)<br/>指向集 / 调用边 / 虚表槽位匹配 / 访存点 / 支配与栈封闭事实"]
    V --> E
    E --> F["facts.json"]
    F --> G["3. execution.py + analysis.py<br/>五表实体恢复 / MHP 判定 / 四级顺序降噪"]
    D --> G
    G --> H["result.json (Schema 3)<br/>pre-lockset 竞争候选"]
    D --> I["4. ir-lockset/facts (SVF + CFG 提取)<br/>正常与异常边 CFG / 标准锁与 RAII 事件 / 写范围与栈单例路由"]
    H --> J["5. ir-lockset/solver.py + analyze.py<br/>反向切片 / 入口局部前向 Must-May 求解 / NoMayUnlock 证明 / 实例互斥裁决"]
    I --> J
    J --> K["final_races.json<br/>最终数据竞争候选与过滤证据"]
```

---

## 核心算法逻辑

整个检测算法分为四个紧密衔接的阶段：先把 ROS 2 隐式异步回调与虚派发转化为静态指针分析可见的 IR 事实，再恢复并发执行关系（MHP）生成 pre-lockset 候选，最后在共享 IR 上完成过程间锁集证明。

### 阶段一：IR 回调注册识别、合成桩插入与受限派发剪枝（`ros2-race-stub-exp/src/stub_pass.cpp`）

ROS 2 的 Timer、Subscription、Service 以及 `std::thread` 通过多层模板封装与类型擦除异步触发用户回调。若直接对原始 Bitcode 做全程序指针分析，要么因缺失运行时调度入口而漏掉回调，要么陷入 `rclcpp` 内部复杂的类型擦除派发链导致指向集退化。`stub-pass` 在用户模块上执行三项核心变换：

1. **基于调试类型的收敛点绑定识别**
   - 仅扫描路径位于 `--sources` 下的应用函数调用点，识别 `create_wall_timer` / `create_timer`、`create_subscription`、`create_service`、`std::thread::_M_start_thread`、`pthread_create` 以及携带可调用对象的外部扩展 API。
   - 为避免一层用户注册在 `rclcpp` 内部多层转发模板中重复产出事件，`convergence()` 沿模板调用链追踪外层 `callback` 形参的 DWARF `DIType`，仅在到达 `rclcpp::GenericTimer` 构造函数或 `AnySubscriptionCallback::set` / `AnyServiceCallback::set` 且回调类型一致时确认为唯一注册事件。
   - 支持恢复三类常见 C++ 回调目标：
     - **直接函数指针**：剥离指针转换与别名后直接定位目标 `Function`；
     - **零偏移成员函数指针 `std::bind`**：利用函数内 `DominatorTree` 回溯局部聚合槽的唯一支配写入，解析 Itanium ABI 成员指针常量结构 `{ptrtoint(@Method), 0}` 与绑定的 `this` 接收者指针（其余占位符须为 `std::placeholders`）；
     - **Lambda / 函数对象闭包**：通过回调参数的调试复合类型唯一定位模块内的 `operator()` 定义，并绑定局部闭包栈槽；对 `std::thread`，沿 `_M_start_thread(unique_ptr_slot) <- unique_ptr(_State*) <- _State_impl 构造` 的支配链唯一定位 `_M_run`。
   - 若外部 API 签名暴露了可调用参数但无法在当前编译单元静态解析具体目标，仍生成 `external` 事件（归入 `UNKNOWN` 调度域并记录告警），避免静默漏报。

2. **合成异步伪调用与智能指针参数建模**
   - 对已解析目标的注册点，在其紧后位置插入合成调用指令并打上 `!ros2_stub_call` 元数据；若注册点本身是可能抛异常的 `invoke`，则在必要时执行 `SplitEdge` 后插入到**正常返回边（normal destination）**首部，保证异常控制流不被破坏。
   - 伪调用第 0 个参数传入恢复出的接收者指针（如节点 `this` 或闭包栈槽），使 SVF 能将捕获变量与成员字段精确传播进回调体；其余由 ROS 2 运行时注入的消息参数，按每个注册现场生成独立的 `malloc` 调用以获得互不混淆的 Andersen 抽象分配点。
   - 针对 libstdc++ `std::shared_ptr<T>` / `std::unique_ptr<T>` 回调形参（如消息智能指针），分别分配外层智能指针包装对象与内层托管消息对象，通过结构字段 `GEP (0, 0)` 将托管对象指针写入包装对象首字段，并标记 `!ros2.synthetic`（供 SVF 跨 `operator->` / `get()` 追踪消息字段，同时在访存采集中跳过该合成写指令）。

3. **受限派发剪枝与持久化锚点编号**
   - 仅对**已成功建立伪调用绑定**、无 `GlobalAlias` 引用且未被应用代码显式调用的 `rclcpp` / `rclcpp_action` 内部派发方法（`execute_callback*`、`dispatch*`、`is_steady`）裁剪函数体（改为外部声明），完整保留对象构造、所有权传递与闭包捕获相关函数体。
   - 在全部 IR 改写完成后，按 `<函数IR名>:bb<基本块序号>:i<指令序号>` 为模块内所有非调试 `CallBase`、`Load`、`Store`、`AtomicRMW`、`AtomicCmpXchg` 写入不可变元数据 `!ros2.inst_key`，通过 `llvm::verifyModule` 校验后写出 `instrumented.bc` 及其 SHA-256 摘要。

---

### 阶段二：SVF 指针分析、Executor 虚表槽位还原与事实提取（`src/facts.cpp` + `src/executor.h` + `tools/probe.py`）

1. **构建期 `Executor` 虚表探针（`tools/probe.py`）**
   - 在 `rclcpp` 中，`exec.add_node(...)`、`exec.add_callback_group(...)`、`exec.spin*()` 常通过 `rclcpp::Executor` 虚表间接调用，静态直接目标为空。
   - 构建工具时，`probe.py` 使用本机 `/opt/ros/jazzy/include` 编译 `tools/executor_probe.cpp`，从生成的 LLVM IR 中自动提取 `Executor` 主虚表中 10 个目标虚方法（含 `Node` 与 `NodeBaseInterface` 重载及派生执行器 `spin` 槽位一致性校验）的虚表索引 `slot` 与参数个数区间，生成 `executor_vtable_map.json`。
   - 分析期 `executor.h` 对无直接目标的虚调用匹配 `load vtable <- GEP slot <- load fn` 指令模式，结合有限步入口栈拷贝穿透（`ssaCopy`）与接收者类型验证（局部 `alloca` 结构名、DWARF 指针/引用形参、智能指针 `get()`/`operator->()`），精确标注 `virtual_kind`（`add_node`、`add_callback_group`、`spin` 等）。

2. **Andersen 指向集、调用边分类与复合访存提取（`src/facts.cpp`）**
   - 运行 SVF `AndersenWaveDiff`，导出每个指针值的抽象对象集合 `objects` 与基对象集合 `bases`（区分基对象与 `GepObjVar` 字段对象，并显式记录是否包含 `BlkObj` 黑洞对象 `has_black_hole`）。对传入 `spin` / `add_node` / `add_callback_group` 的智能指针实参，额外穿透其 0 号字段导出受管节点基对象集 `pointee_contents_bases`。
   - 导出调用图边时区分三类边：普通同步调用边、`!ros2_stub_call` 异步伪调用边（`is_stub_edge`）、以及 SVF 对 `pthread_create` 原生派生的线程派生边（`is_fork_edge`）。
   - 提取应用代码内的全部读写指令（`Load`、`Store`、`AtomicRMW`、`AtomicCmpXchg`、`AnyMemIntrinsic`），计算基于 `DataLayout` 的基指针与常量字节偏移；对非应用定义的 `operator=` 调用，扫描其函数体汇总相对于形参的直接字段读写副作用（`effects`），并额外附带一条 `.unknown` 无界读写效果以保守覆盖潜在的深层堆或全局副作用。
   - 同时计算两项降噪辅助事实：
     - **`main_order` 初始化支配序**：利用 `scc_iterator` 排除 `main` 中的循环基本块，基于 `DominatorTree` 收集所有位于非循环块且严格支配并发启动点（`spin` / `std::thread` 构造 / `pthread_create`）的指令键；
     - **`stack_confined` 栈封闭性证明**：从局部 `alloca` 出发递归检查所有 use（深度 ≤ 8），允许 `Load`、`GEP`/`BitCast`、未逃逸的局部指针槽转存、内存 intrinsic 以及已知非可变参内部直接被调函数的形参传递（仅在返回值被丢弃时允许返回别名），任何逃逸可能均判为非封闭。

---

### 阶段三：ROS 2 五表实体建模、MHP 判定与四级候选降噪（`src/execution.py` + `src/analysis.py`）

1. **ROS 2 实体关系恢复（`must` / `may` 双精度模型）**
   - 从调用现场与指向集恢复五张核心关系表（可通过 `--tree` 渲染层次归属树）：
     - `nodes`：过滤委托构造后的节点实例构造现场；
     - `callback_groups`：显式 `create_callback_group` 现场（区分 `exclusive` / `reentrant` 与 `auto_add`）及每个节点的隐式默认互斥组 `default@<node>`；
     - `callbacks`：Timer / Subscription / Service 注册事件，结合 `SubscriptionOptions` 字段拷贝图与 `shared_ptr<CallbackGroup>` 拷贝图推导所属节点与回调组；
     - `executors`：`SingleThreadedExecutor`、`StaticSingleThreadedExecutor`（`workers=1`）、`MultiThreadedExecutor`（解析常量线程数或硬件并发线程）以及自由函数 `rclcpp::spin(node)` 产生的隐式单线程执行器 `implicit@<spin>`；
     - `spins`：自由或成员 `spin*` 启动点与执行器的绑定关系。
   - **受限实例级回调组证明（`immutable_group`）**：静态调用点默认可能对应多个动态实例；仅当回调组在 `main` 非循环块中单次创建、原始 `shared_ptr` 槽从未被重新赋值、且仅经一次私有传值临时拷贝传入注册 API 时，才升级为实例级互斥证明。

2. **同步可达图与 MHP（May-Happen-in-Parallel）判定**
   - 从调用边中剔除 `is_stub_edge` 和 `is_fork_edge` 得到纯同步调用图（保留对同一目标函数的真实同步调用）。若应用代码中存在既无直接目标、SVF 目标集又为空且不属于已验证 `Executor` 虚槽位的未解析间接调用，保守将该函数连向全部应用函数并记录 `UNRESOLVED_INDIRECT_CALL`。
   - 对所有执行入口（各回调、线程入口及 `main`）两两配对（含自配对，因为同一静态回调或线程入口在运行时可并发重入或存在多实例）。**仅在以下三种可严格证明串行的情形下判为 `proven_serial`**，其余一律保守保留为 `unknown`：
     1. `SAME_MAIN`：`main` 入口与自身配对；
     2. `SAME_EXCLUSIVE_GROUP_INSTANCE`：两端均为 ROS 2 回调，且持有相同的实例级 `exclusive` 回调组证明（`immutable_group`）；
     3. `SAME_SINGLE_WORKER_EXECUTOR`：模块内仅存在唯一 `spin`（且位于 `main` 非循环块）与唯一 `workers == 1` 的执行器、不存在 `remove_node` / `remove_callback_group` 或未解析 `spin` 派发，且两端回调均通过 `must_group`（或 `auto_add=true` 的 `must_node`）确定隶属于该单工作线程执行器。

3. **冲突配对与四级顺序降噪审计（`filter_summary`）**
   - 对每对非 `proven_serial` 入口的可达访存点 `(a, b)`，先排除**双读**（`read-read`）、**双原子**（`atomic-atomic`）以及固定存储基线明显无关项（私有未外泄槽、0 字节访问、两个不同的已识别全局变量或不同 `alloca`、同一已识别基址但常量字节区间 `[offset, offset+size)` 不重叠），计入 `filter_summary.before`。
   - 随后按固定优先级执行四步过滤，每条被滤除的候选只计入**首个命中项**，`retained` 即最终 `candidate_count`：
     1. **`disjoint_bases`**：两端指针在 SVF 中均已解析为非空指向集、均不含黑洞对象（`has_black_hole == false`），且基对象集合完全不相交（`left.isdisjoint(right)`）；
     2. **`before_launch`**：仅当 `main` 中无未解析间接调用且全局仅存在**唯一并发启动点**（唯一确定执行器的 `spin`，或无 `spin` 且唯一线程启动点）时生效。将 `main` 的同步调用根划分为启动前支配集 `early` 与其余集 `other`：凡从 `other` 可达的函数（含既在启动前又在启动后调用的公共辅助函数，或存在回到 `main` 的环）一律排除出初始化独占集；仅滤除 `main` 启动前支配访存点及仅由 `early` 独占可达的函数访存与对应并发对端之间的配对；
     3. **`confined_self`**：仅针对**同一静态访存指令**（`aid == bid`）的自配对，当其基对象已被证明为 `stack_confined`（每次激活各自访问独立栈帧）时滤除；
     4. **`logging_global`**：滤除基对象为日志全局符号（默认 `stderr`、`stdout`、`g_rcutils_logging_*`，支持 `--keep-log-globals` 关闭或 `--ignore-log-global` 自定义）的候选，并按符号统计移除数量。

---

### 阶段四：原生 IR 过程间锁集求解与互斥实例裁决（`projects/ir-lockset/`）

上游产出的 `result.json` 刻意不做任何锁过滤。下游 `ir-lockset` 直接读取同一份 `instrumented.bc`（先由 `extract.py` 强制校验字节级 SHA-256 与 `result.json["instrumented_sha256"]` 一致），在 LLVM IR 与 SVF 层面完成路径敏感、异常感知的过程间锁集分析：

1. **显式异常 CFG 与标准锁/写入事实提取（`ir-lockset/facts.cpp`）**
   - 不依赖指令遍历序号，全部跨工具关联均使用持久化的 `!ros2.inst_key`。为每个函数构建基本块级 CFG，显式拆分 `invoke` 的 `normal` 与 `unwind` 后继，标记 `landingpad`、`resume` 与 `ret`。
   - **严格受限的锁原语识别**：仅识别 `pthread_mutex_{lock,trylock,unlock}`、`std::mutex`、`std::shared_mutex` 以及标准库 RAII 包装类 `std::{lock_guard,unique_lock,scoped_lock,shared_lock}`（区分 `exclusive` 与 `shared` 模式，支持 `defer_lock`、`try_to_lock`、`adopt_lock`、`owns_lock`/`operator bool`、`release`、`swap`/移动赋值与析构 `~`）。若模板参数包含用户自定义 `BasicLockable`、移动构造或 `chrono` 计时锁，统一标为 `unknown` 事件并在求解时主动废弃当前持锁证明。
   - **锁与访存地址的四类溯源**：穿透最多一层 `-O0` 入口块唯一的非逃逸参数落栈槽（`unspill`，严禁穿透循环写槽或成员指针解引用），将地址归类为：
     - `global`：非 TLS、非可插桩覆盖（non-interposable）的全局变量 + 常量偏移；
     - `this`：成员函数第 0 号对象指针形参上的直接结构字段 `GEP`（记录类名、字段偏移与字节宽度 `extent`）；
     - `singleton`：`main` 非循环块中单次直接构造的静态非数组栈对象，且存在从该栈槽经注册点（或唯一单次调用的启动成员函数）直达 `!ros2_stub_call` 回调第 0 形参的支配链（`routes`）及单元素栈指向集双重验证；
     - `stack` / `other`：当前栈帧槽位或其他动态地址。
   - **全量写操作建模**：即使没有 `!ros2.inst_key` 的普通 `Store`、内存 intrinsic 或内联汇编也会导出写目标范围（局部栈槽、形参偏移区间、标量全局或未知/指针外泄写 `publish`/`barrier`），用于防范栈上 RAII guard 被意外覆写。

2. **反向切片与前向过程间 Must/May 数据流求解（`ir-lockset/solver.py`）**
   - **反向相关子图切片**：从所有含候选锚点或含锁事件的函数出发，沿同步调用图反向求闭包得到 `relevant` 集合，跳过完全无关的纯只读调用子树（若被略过函数非 `onlyReadsMemory()`，仍保守触发状态失效以防其通过引用篡改上层延迟锁绑定）。
   - **抽象域与交汇算子（`join`）**：每个执行入口独立从空状态启动，状态定义为：
     $$\text{State} = (\text{must}, \text{may}, \text{bindings}, \text{pending}, \text{uncertain}, \text{scratch})$$
     其中锁令牌为 `(lock_id, mode)`，`bindings` 记录当前帧各 RAII guard 栈槽对应的 `(tokens, owned, verified)`。控制流汇合时：
     - $\text{must} = \text{must}_1 \cap \text{must}_2$（若同一 `lock_id` 两分支均必持有但模式一独占一共享，则降级保留为 `(lock_id, "any")`）；
     - $\text{may} = \text{may}_1 \cup \text{may}_2$；
     - `bindings` 仅保留绑定到同一锁集的槽位，所有权取或（析构时按可能拥有清除状态），可验证标志取与。
   - **条件加锁、异常边与别名失效**：
     - `try_lock` / `pthread_mutex_*` 先写入 `may` 与 `pending`，仅在紧邻条件分支的**可证成功边**上并入 `must`，失败边从 `must`/`may` 抹除；`adopt_lock` 仅登记析构清理责任而不产生新的加锁证据，且禁止其后续 `owns_lock()` 被当作 `try_lock` 成功证明；`release()`（放弃所有权但未物理释放）与 `swap`/移动赋值直接令当前 `must` 证明失效。
     - `invoke` 锁构造在 `unwind` 异常边上不获得 `must` 锁；可能抛异常且无本地 `resume` 出口的函数仅保留析构清理所需的不可验证绑定；任何可能覆盖活动 guard 槽位、写入未知内存或解锁不精确别名锁的操作，均按保守规则清空受影响的 `must` 集。
   - **过程间缓存与递归/深度截断**：摘要按 `(fn, initial_state, last_callsite, depth)` 缓存（不穿过 `!ros2_stub_call` 异步边，未解析间接调用以失效状态探测可能目标）。最大调用深度 `MAX_DEPTH = 32`；一旦检测到递归环或达到深度上限，立即将当前全部活动栈帧及下游可达子图标记为 `context_truncated`，禁止截断函数产出锁过滤证明。

3. **跨调用成员锁重绑定与 `NoMayUnlock` 正常返回恢复**
   - 当成员函数 `f` 直接调用另一成员函数 `g` 且第 0 实参经 `unspill` 验证与 `f` 的 `this` 完全相同时（`same_receiver`），`f` 已持有的 `('this', Class, offset, f)` 锁会在进入 `g` 时重绑定为 `g` 帧上的 `('this', Class, offset, g)`，使被调成员函数内部的访存也能获得持锁证明。
   - 被调函数内部新获取的相对 `this` 锁绝不逃逸回调用方；而调用方在调用前已持有的 `this` 锁，仅在**正常返回边（`normal_edge`）**、返回状态未置 `uncertain`、该锁仍留在返回 `may` 集中，且目标函数子树通过 `safe_return`（**`NoMayUnlock` 证明**）时才予以恢复：
     - 目标函数非可插桩替换、非 `available_externally`、非可变参；
     - 递归检查整个直接调用子树（深度界内）：无任何锁事件、无间接调用或内联汇编屏障、无指针/聚合外泄写（`publish`），且所有内存写入要么落在被调函数自身的新建栈帧槽位、要么落在调用方隔离无重叠的 `sret` 临时返回缓冲区（`scratch`）、要么是与该成员锁 `[offset, offset + extent)` 字节区间严格不相交的同类字段或标量全局变量；外部声明仅在具备 `onlyReadsMemory()`（或调用方接收者与 guard 经 `closedReceiver` 完整证明为内部链接且全生命周期封闭在本地栈帧）时放行。

4. **全上下文汇合与三类动态锁实例互斥证明（`ir-lockset/analyze.py`）**
   - 对每条 pre-lockset 候选的两个端点 `(entry_id, access_site)`，将该入口下到达该指令锚点的**所有调用上下文采样状态再求一次 `join`**（要求所有同步可达路径均必持有该锁；若端点处于 `no_synchronous_context`、`context_truncated` 或 `missing_anchor`，均不产生 `must_locks`）。
   - 当左右端点的 `must_locks` 存在相同锁前缀且**至少一端模式为 `exclusive`**（双 `shared` 读锁标记为 `both_shared` 保留）时，还必须证明两端锁住的是**运行时同一个动态锁实例**（绝不将“单一堆分配点”或“单一 `must_node`”当作动态单例证明）：
     1. **`global_or_static`**：两端均为同一全局/静态互斥量符号与相同字节偏移；
     2. **`unique_main_stack_receiver`**：两端均收敛为 `main` 非循环块同一唯一静态栈槽构造并支配回调接收者的 `singleton` 锁实例；
     3. **`same_direct_this_field`**：两端锁均为同一类同一偏移的直接 `this` 成员锁，且**两端被保护的访存地址本身也都是各自函数第 0 形参（`this`）上的同一类同一直接成员字段**——此时无论运行时存在多少个节点/对象实例，只有当两个并发入口作用在**同一个对象实例**上时它们的成员字段访问才会发生内存冲突，而此时它们必然竞争同一个对象实例内的同一把成员锁，从而形成严格的相对实例互斥证明。
   - 不满足上述任一证明的候选按具体原因（`no_common_must_lock`、`both_shared`、`instance_unproven`、`incomplete_context`）保留在 `final_races.json` 的 `final_races` 列表中，并附带完整锁目录、调用链与上下文证据。

---

## 快速开始

### 1. 构建分析工具

先构建上游 `ros2-race-stub-exp`（会自动运行 `Executor` 虚表探针并编译 `svf-facts` 与 `stub-pass`），再构建下游 `ir-lockset`：

```bash
# 如 SVF 不在默认 ~/SVF，可先导出环境变量：
# export SVF_ROOT=/path/to/SVF
# export SVF_BUILD=/path/to/SVF/Release-build

# 1) 构建上游分析器
cd projects/ros2-race-stub-exp
./build.sh

# 2) 构建下游原生 IR 锁集分析器
cd ../ir-lockset
bash build.sh
```

### 2. 编译被测 ROS 2 用户代码并执行两阶段检测

将用户各编译单元以 `-g -O0 -emit-llvm` 编译为 Bitcode（多 TU 用 `llvm-link-18` 合并），随后依次执行上游与下游分析（每次分析请使用独立的输出目录）：

```bash
# 示例：编译单 TU（多 TU 可分别 -c 生成 .bc 后用 llvm-link-18 a.bc b.bc -o user.bc）
flags=()
for d in /opt/ros/jazzy/include/*/; do flags+=("-I$d"); done
clang++-18 -g -O0 -std=c++20 -emit-llvm -c "${flags[@]}" /abs/path/to/src/my_node.cpp -o /tmp/out/user.bc

# Stage 1：生成共享 instrumented.bc、ROS 2 实体树与 pre-lockset 候选
python3 projects/ros2-race-stub-exp/analyze.py /tmp/out/user.bc \
  --sources /abs/path/to/src \
  --output /tmp/out/upstream/result.json \
  --tree

# Stage 2：在共享 instrumented.bc 上执行原生 IR 锁集过滤，输出最终竞争报告
python3 -B projects/ir-lockset/analyze.py \
  /tmp/out/upstream/result.json \
  /tmp/out/lockset
```

主要输出文件说明：
- `/tmp/out/upstream/instrumented.bc`：打桩并写入 `!ros2.inst_key` 锚点后的共享 Bitcode
- `/tmp/out/upstream/result.json`：Schema 3 上游报告（含 `ros2_model` 五张表、`entrypoints`、`mhp`、`filter_summary` 与 `candidates`）
- `/tmp/out/lockset/lock_facts.json`：下游提取的函数 CFG、锁事件、写范围与栈单例路由事实
- `/tmp/out/lockset/final_races.json`：最终报告（`summary` 汇总计数、`filtered` 含每条被滤除候选的互斥证明类型与锁证据、`final_races` 为最终保留的数据竞争候选）

---

## 回归测试与独立审计

```bash
# 上游门禁、多 TU 回归与四级降噪专项验证
cd projects/ros2-race-stub-exp
python3 tests/gate/check.py
python3 tests/regression/run.py
python3 tests/regression/check.py
python3 tests/regression/noise.py

# 下游锁集完备性/对抗回归、跨调用成员锁恢复验证与 LLVM 反汇编锚点独立回查
cd ../ir-lockset
bash fixture.sh
python3 -B regression.py
bash adversarial.sh
bash member_return.sh
bash ros2_cases.sh
```

---

## 适用边界与说明

1. **静态可见性与 ABI 假设**：回调收敛点匹配、虚表槽位探测与智能指针/成员指针解析针对当前 **ROS 2 Jazzy + Clang/LLVM 18 + Linux x86-64（Itanium ABI / libstdc++）** 环境设计，被测代码需使用 `-g` 保留调试元数据；更换 ROS 发行版或编译器版本后需重新执行 `./build.sh` 生成本机虚表映射。
2. **保守保留原则**：当遇到自定义 `Executor` 子类覆写虚方法、未解析函数指针表、动态回调组拆卸、递归/超深调用链（深度 ≥ 32）、复杂指针别名下的间接加锁或无法证明同一动态实例的锁保护时，工具链不会伪造串行或互斥证明，而是将候选连同具体诊断原因保守保留在最终报告中，作为人工或动态验证的高价值目标。
