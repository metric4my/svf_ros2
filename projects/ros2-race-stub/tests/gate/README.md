# 第一阶段指针流验证

从副本根目录运行以下命令。需要 Clang/LLVM 18、带完整调试信息的 Jazzy 头文件与本机 SVF 3.2 构建。SVF 的安装位置可由 SVF_ROOT、SVF_BUILD 指定。

```bash
./build.sh
python3 tests/gate/check.py
```

三个 C++ 源文件分别独立编译。timer.cpp 额外编译一次启用真实同步调用。
每份输入与产物位于 build/gate/样例名。user.bc 只包含用户 TU。stub-pass 读取其调试类型与指令，先匹配注册、启动和绑定现场，再插桩、剪枝、写入指令键并验证模块。stub_metadata.json 记录事件、文件摘要与处理过的 ROS 定义。instrumented.ll 可直接核对闭包和 state 实参。

svf-facts 读取 instrumented.bc 及 SVF 内部使用的 extapi.bc。facts.json 保存调用现场和访问证据。result.json 是本阶段的验收记录，含 SHA-256、同步路径、实际接收对象、目标字段和字节偏移。SVF 对象号仅在当前输入的本次分析中有效。

本阶段实现针对 Clang 18 的单指针捕获无参 WallTimer lambda 和 libstdc++ 13 的 state 构造形状。本闸门独立于生产 CLI。完整模型与候选可用副本根目录的 analyze.py 生成。以下命令可单独检查前端与事实提取。

```bash
build/stub-pass user.bc /absolute/path/to/app instrumented.bc stub_metadata.json
RACE_APP_ROOT=/absolute/path/to/app RACE_FACTS=facts.json \
  build/svf-facts -stat=false -extapi="$HOME/SVF/Release-build/lib/extapi.bc" instrumented.bc
```
