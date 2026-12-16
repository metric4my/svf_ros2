# Executor 实验复验

在本目录运行下列命令。复用原始用户 BC 和源码根，所有输出留在副本。构建探针只生成 IR 和本机槽位表，换 ROS 发行版或编译器后须重建。验收脚本依赖工作区中已有的基线测试输入。

```bash
export PYTHONDONTWRITEBYTECODE=1 TMPDIR="$PWD/exp"
(cd ../ir-lockset && python3 -B freeze.py) >before
flags=()
for d in /opt/ros/jazzy/include/*/; do flags+=("-I$d"); done
clang++-18 -g -std=c++20 -O0 -emit-llvm -c "${flags[@]}" "$PWD/exp/probe/guards.cpp" -o exp/probe/user.bc
bash exp/verify.sh
python3 -B exp/check_negative.py
bash exp/regress.sh
(cd ../ir-lockset && python3 -B freeze.py) >after
cmp before after
```

虚调用记录保留原始 direct、targets、args 与 ir_inst_key，另附 virtual_receiver、virtual_slot、virtual_kind、virtual_callee。add_node_base 和 remove_node_base 表示 NodeBaseInterface 重载。派生类探针只确认 spin 的槽位，其他方法采用基类主虚表。作用范围限于当前 Jazzy 头文件和 LLVM 18 默认 ABI。自定义派生类重写虚方法时，静态基类类型不能单独证明动态目标没有用户副作用。

构造锚点位于模板内部，一个锚点可代表多个工厂调用。may_executors 单元素不提升为 must_executor。节点实际仅使用接收 Executor 的 NodeThread 构造路径，模块还含另一条静态线程入口。保留无法验证的间接调用的全应用函数兜底。
