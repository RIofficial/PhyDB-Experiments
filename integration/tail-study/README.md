# PhyDB 1.12 混合历史读 P95

`phydb_evidence` 1.12 在发布路径中保存冻结求解器已经检查过的确定性证明。每个 PostgreSQL 后端有 64 个槽，按完整输入数组摘要命中，单槽上限 64 KiB。缓存不接收外部证明，发布事务继续验证已有对象、更新版本链并执行正常持久化。相同请求生成相同的规范证明。已安装旧版共享库的连接应在升级后重新建立。

`paired.sh` 使用原线程驱动执行相同 8 连接、相同重复波束数据、相同发布与读取节奏、相同客户端见证复核和同一计时边界。三臂为完整快照、1.11 和 1.12，每臂五轮，每轮 30 秒。使用同一 PostgreSQL 构建，两臂及上一版均采用默认关闭 WAL 压缩、同步提交与完整页保护。

```bash
bash integration/tail-study/paired.sh "$study"
bash integration/compact-costs/screen.sh "$study" --publish-memo --repeats 3
python integration/tail-study/export.py "$study" integration-logs/tail
```

## 独立客户端进程复测

`PHYDB_CLIENT_PROCESSES=1` 为每个原有客户端启动独立进程，各进程使用相同 SQL、调度循环、速率、计时边界与见证检查。客户端共享历史根的方式改为带锁的共享内存，依然按原有规则选择历史版本。完整快照与候选采用同样的方式。分别保留原线程驱动与独立进程的结果。

```bash
PHYDB_CLIENT_PROCESSES=1 bash integration/tail-study/paired.sh "$study"
python integration/tail-study/export.py --process "$study" integration-logs/tail/processes
python integration/tail-study/export.py "$study" integration-logs/tail/threaded
```

## 1.13 原 Python 线程驱动配对复验

候选在 PostgreSQL 后端按模型和外部版本根记录已经认证的上下文。命中后用一次 SPI 查询读取当前清单和对象。每次检查当前快照可见的所有依赖、清单承诺和所有权。缓存未命中时执行原完整证据检查。

两臂使用原来的 Python 线程池和槽位调度，四个求解线程每秒各发 5 个请求，两个历史读线程每秒各发 2 个请求，两个发布线程每秒各发 1 个请求。计时从进入原请求处理到客户端见证检查完成。每轮 30 秒，五轮交替顺序。发布使用同步提交及完整页写入，WAL 压缩保持关闭。

```bash
bash integration/tail-study/threaded-pairs.sh "$study" thread-113
python integration/tail-study/export.py "$study" integration-logs/threaded-p95/thread-113 --threaded-tag thread-113
```

验收要求至少赢四轮，并且候选的逐轮 P95 中位数和合并 600 个历史读样本后的 P95 均低于完整快照。

## 1.14 对象解码复用与客户端编码对照

1.14 读取当前快照中的物理对象，并按地址、对象类型、编码、长度和存储字节复用已验证的解码结果。单后端最多保留 64 个对象，每条最多 64 KiB。需要重新验证时仍然使用原对象地址和数学验证流程。

整数数组编码对照沿用原线程池、槽位、连接、SQL 调用和客户端见证检查。该条件为两个实验臂启用相同的 psycopg 整数数组编码器，序列化时间计入端到端延迟。编码器保留 psycopg 原本选择的参数类型和字节，对其他参数委托原适配器。默认 psycopg 编码路径另有完整配对记录。

```bash
export PHYDB_STUDY_PYTHON="$venv/bin/python"
export GATE5_PYTHON="$PWD/integration/tail-study/python-array-adapter"
bash integration/tail-study/threaded-pairs.sh "$study" thread-114-array phydb114
"$PHYDB_STUDY_PYTHON" integration/tail-study/export.py "$study" integration-logs/threaded-p95/thread-114-array --threaded-tag thread-114-array --candidate phydb114
```

## 自由线程 CPython 对照

同一份线程驱动可以在自由线程构建上执行。启动器在运行前后检查 GIL 状态，双方使用相同的 Python 和 psycopg 客户端实现。外部求解器基线仅在对应测试中导入，不参与混合负载。

```bash
export PHYDB_STUDY_PYTHON="$venv/bin/python"
export PHYDB_STUDY_LIBPQ_DIR="$study/install-pg/lib"
export GATE5_PYTHON="$PWD/integration/tail-study/python-freethreaded"
bash integration/tail-study/threaded-pairs.sh "$study" thread-114-free phydb114
"$PHYDB_STUDY_PYTHON" integration/tail-study/export.py "$study" integration-logs/threaded-p95/thread-114-free --threaded-tag thread-114-free --candidate phydb114
```

## 1.15 原生历史证据验证

1.15 在缓存未命中时使用 C 解码当前快照的 Format-83 模型、证明包和锚点。紧凑成本对象按原 Merkle 根验证。锚点的自包含证明由冻结求解器的验证接口检查，转移证明继续复算并逐项比对完整数据包。每个证明包的全部条目通过认证后才返回所请求的结果。旧式成本树仍通过原验证路径。

```bash
bash integration/tail-study/threaded-pairs.sh "$study" thread-115-finalbuild phydb115
python integration/tail-study/export.py "$study" integration-logs/native-history/thread-115-finalbuild --threaded-tag thread-115-finalbuild --candidate phydb115
```

## 发布提交分段诊断

设置 `PHYDB_STUDY_TRACE=1` 时，发布记录额外保留进入和返回数据库调用的单调时钟及系统时钟。发布后端的 PostgreSQL 日志包含语句执行耗时，便于与 WAL 同步等待分开分析。原计时边界和请求节奏在这两种模式下相同。

诊断环境可用 `PHYDB_TRACE_WAL_SYNC_METHOD` 比较 `fdatasync` 和 `fsync`。只有临时诊断数据库接受此设置。两种方法均继续启用 `fsync`、同步提交和完整页写入。带观察器、系统调用追踪或注入延迟的结果单独记录。
