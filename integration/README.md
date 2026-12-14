> Historical procedure. Start with the repository README for the split source layout, environment variables and input requirements.

# PhyDB 1.0 PostgreSQL 18.7 总装

## 复现构建与回归

以下命令在 Ubuntu 22.04 x86-64 WSL2 上执行。将原始解包、构建、安装和测试集群放在 Linux 文件系统，使用非 root 用户运行三个 Gate 脚本。系统包只用于本机编译和测试。

```bash
sudo apt-get install --no-install-recommends build-essential cmake clang bison flex \
  pkg-config libreadline-dev zlib1g-dev libicu-dev libsqlite3-dev libssl-dev \
  python3-numpy python3-cryptography perl libipc-run-perl locales

repo=/path/to/PhyDB-1.0
workspace=$HOME/stage85
downloads=$HOME/Downloads
mkdir -p "$workspace/src"
tar -xzf "$downloads/postgresql-18.7.tar.gz" -C "$workspace/src"
python3 -m zipfile -e "$downloads/PhyDB_1.0_Stage85_Codex_Release.zip" "$workspace/src"
bash "$repo/integration/gate0-postgresql.sh" "$workspace"
bash "$repo/integration/gate0-phydb.sh" "$workspace"
bash "$repo/integration/gate1.sh" "$workspace"
bash "$repo/integration/gate2.sh" "$workspace"
bash "$repo/integration/gate3.sh" "$workspace"
bash "$repo/integration/gate4.sh" "$workspace"
bash "$repo/integration/setup-gate5.sh" "$workspace"
bash "$repo/integration/gate5.sh" "$workspace"
```

PostgreSQL 源码包 SHA-256 为 `19c2dc7d8520e10532d082b43c36c4d2dcc6cd9e40506c6f598e7338f84bbde7`。PhyDB ZIP 的 SHA-256 为 `0daadea659546264c24d992ad23ca6051772683b065727b173c396db55581815`。冻结包内的 `SHA256SUMS` 单独校验解出的 68 份文件。固定 `format83.json` 的 SHA-256 为 `37b3f01f475ed0636333a1ac498adb37f847172a96ba0a959158bbeff6c77e22`。

Gate 0 使用 GCC 11.4.0 构建 PostgreSQL 和 PhyDB Release，使用 Clang 14.0.0 构建 ASan/UBSan 版 PhyDB。Ubuntu 的 Clang 14 需要为链接 C ABI smoke 程序加入 C++ sanitizer runtime 和 `libstdc++`。脚本通过链接参数补齐这两个依赖，发布包源码保持原样。构建命令和依赖版本见日志。

Gate 1 用 PGXS 将扩展安装到 Gate 0 的本地 PostgreSQL 前缀。测试启动独立临时集群，连接走私有 Unix socket，脚本退出时停止进程。`$workspace/logs` 保存编译、安装、链接依赖、服务端、SQL 回归和 ABI 对照的输出。本次日志的 Windows 副本位于本仓库的 `integration-logs/`。

## 本次实测

| 阶段 | 结果 | 日志 |
| --- | --- | --- |
| Gate 0 · 原版 PostgreSQL 18.7 | `world-bin`、`install-world-bin` 和 `check-world` 均以状态 0 退出。核心 SQL 回归 235/235 | `pg-build.log`、`pg-install.log`、`pg-check-world.log` |
| Gate 0 · PhyDB | 完整 CTest 7/7，纯核心 CTest 1/1，ASan/UBSan 2/2。安装后的独立 C 调用、冻结证据格式回归通过 | `phydb-full-ctest.log`、`phydb-core-ctest.log`、`phydb-san-ctest.log`、`phydb-core-installed-test.log` |
| Gate 1 · 真实服务端 | PostgreSQL 18.7 成功执行 `CREATE EXTENSION phydb`，`pg_regress` 1/1。扩展动态依赖解析到了本地 `libphydb_core.so.1` | `pg-phydb-runtime.log`、`pg-phydb-regress.log`、`pg-phydb-ldd.log` |
| Gate 1 · 独立对照 | 1,065 个 SQL 包及结果头与原生 C ABI 逐项相同，独立穷举的最优值全部相符，其中 355 个无解。固定样例 9 个结果头完全相符 | `pg-phydb-native-comparison.log` |
| Gate 1 · 语句超时 | 超时返回 `57014`，同一连接随后的 SQL 求解成功 | `pg-phydb-timeout.log` |

PostgreSQL 的可选 TAP 项按上游条件跳过，包括 Windows 专属项、注入点和需启用 `PG_TEST_EXTRA` 的项。基线使用用户提供的原始 tarball 和默认适用的测试范围。

## SQL 接口

```sql
CREATE EXTENSION phydb;

WITH model(o, x, f, e, l, h) AS (
    VALUES (ARRAY[0,3,6], ARRAY[0,1,2,0,1,2], ARRAY[4,0,8,4,0,8],
            ARRAY[0,1,1,1], ARRAY[0,0], ARRAY[2,2])
), solved AS MATERIALIZED (
    SELECT *, phydb_solve(o,x,f,e,l,h) AS packet FROM model
)
SELECT phydb_verify(o,x,f,e,l,h,packet) AS verified,
       phydb_result(o,x,f,e,l,h,packet) AS result
FROM solved;
```

示例返回 `t` 和 `{0,1,1}`。六个输入依次为偏移量、物理标签、代价、平铺的 `(i,j,D,lambda)`、下界秩和上界秩。SQL 数组必须是一维、下标从 1 开始、无 NULL。模型内的偏移量、变量编号和秩保持从 0 开始。零条边使用 `ARRAY[]::bigint[]`。

- `phydb_solve(...)` 使用 flags `0` 生成冻结 ABI 的整数证书包。可行模型返回求解证书。无解模型返回 `{0,-1}`。无效模型报 `22023`，NULL 报 `22004`，数组容量或原生求解资源上限报 `54000`。
- `phydb_verify(..., packet)` 验证同一模型对应的自包含证书，返回布尔值。数组形状和模型错误仍按 SQLSTATE 报错。冻结 ABI 的校验失败返回 `false`，其中包括原生校验内部的资源失败。带外部锚点的 kind 2 证书由后续持久化层处理。
- `phydb_result(..., packet)` 重新验证后提取 `{最优值,秩...}`，无解返回 `{-1}`，证书拒绝报 `22023`。

SQL 边界验证数组形状、数值域、图边和分配上限。C++ 桥接层在返回 PostgreSQL 之前收束异常。语句中断在 native 调用边界检查，求解循环内的协作取消和细粒度资源计量仍待实现。

## Gate 2 · PostgreSQL 原生证据事务

`CREATE EXTENSION phydb_evidence` 安装在专用 `phydb_evidence` schema。它复用 Gate 1 的求解和校验证书接口，并用 PostgreSQL 普通持久关系保存每个模型的对象、目录和 HEAD。内容地址以 `(模型 UUID, SHA-256)` 为键，在同一模型的版本间复用。每个版本沿用 format-83 Merkle 布局，压缩后的载荷仅用于存储，根哈希使用规范化原始字节。

| 接口 | 用途 |
| --- | --- |
| `publish(model_id, expected_head, offsets, labels, costs, edges, base_lower, base_upper, restricted_lower, restricted_upper, compressed)` | 使用原生行锁和预期 HEAD 提交一个全局查询及最多 64 个限制查询。首版本使用 32 字节零根。限制向量按查询逐项平铺，`compressed` 默认 `true`，模型建立后固定 |
| `head(model_id)` | 读取当前快照的版本号和根 |
| `result_at(model_id, trusted_root, query_index)` | 验证历史版本的整个查询包和锚点，再返回指定结果。全局索引为 0 |
| `query_at(model_id, trusted_root, lower_ranks, upper_ranks)` | 对已认证的历史代价重新求解嵌套约束，返回自包含证书 |
| `audit(model_id, trusted_head, trusted_earliest)` | 在同一快照检查外部可信 HEAD 和最早版本，并沿版本链验证所有证书。当前完整历史的最早版本为 0 |
| `export_model_cost(model_id, trusted_root)` | 导出 `[LE64 模型字节数, LE64 代价字节数, 模型字节, 代价字节]` |
| `cost_proof(model_id, trusted_root, trusted_model, flat_index)` | 生成 format-83 代价包含性证明，代价索引从 0 开始 |

扩展以登录角色 `session_user` 的 OID 识别模型所有者。给调用角色授予 schema `USAGE` 和所需公开函数的 `EXECUTE`。内部函数和表权限由扩展拥有者保留。源码中的 `postgresql/evidence/regress.py` 有完整授权示例。应用应在外层 `COMMIT` 成功后保存可信根。发布失败及外层 `ROLLBACK` 会回滚本次全部对象、目录和 HEAD 写入。移除扩展会移除这些持久关系，迁移前应备份实例与应用保管的可信根。

本次在真实 PostgreSQL 18.7 中核对了 raw/zlib 两套发布结果。6 个版本根、18 个查询头、冻结样例保留闭包的 15 个对象及锚点哈希逐项一致。独立 SHA-256 检查验证了三叶树的 4 个代价证明。回归还覆盖了外层回滚、末项错误、写者锁等待和 stale HEAD、Repeatable Read、权限隔离、目录损坏及正常重启后的全量审计。输出保存在 `integration-logs/gate2/`。

## Gate 3 · 签名检查点和认证裁剪

签名检查点从 `phydb_evidence` 1.1 开始提供，更新到 1.2 后仍沿用相同接口。升级保留 1.0 的证据表、现有版本根和函数授权。新接口的 `EXECUTE` 由数据库管理员单独授予。升级测试在已有两版历史的集群中执行。

| 接口 | 用途 |
| --- | --- |
| `prune(model_id, trusted_head, trusted_earliest, requested_window, trusted_signer, signature)` | 锁定 HEAD，验证外部检查点和当前证据链，在一个事务中写入保留边界、删除旧版本和不可达对象，返回实际最早版本、删除版本数和对象数 |
| `audit(model_id, trusted_head, trusted_earliest, trusted_signer)` | 对照外部保管的根、实际最早版本和 Ed25519 公钥，验证签名并重新验证每个保留版本的数学证书。未裁剪的历史仍可使用三参数调用 |
| `checkpoint(model_id)` | 返回检查点版本、根、请求窗口、实际最早版本、公钥和签名。调用方使用外部保管的值核验这些字段 |

裁剪从保留的版本根追踪模型、成本树、查询证书和独立锚点。历史父哈希只参与版本链承诺。旧版本的独立锚点仍可由新版本引用。保留窗口以 `greatest(原实际最早版本, HEAD 版本 - 请求窗口 + 1)` 计算。裁剪前已建立的 Repeatable Read 快照仍可访问旧行。物理空间回收由 PostgreSQL 的 VACUUM 和快照生命周期控制，WAL、归档与备份各自保留历史。

### 外部签名与可信状态交接

签名端使用只读连接取得同一快照，并在数据库进程外重新计算对象哈希、验证成本树和版本链、调用冻结的 `libphydb_core` 检验证书，再独立重算锚点传递条件。以下命令由获授权读取证据关系的审计角色执行。已存在检查点时，追加 `--signer` 并传入外部固定的 32 字节公钥的十六进制编码。

```bash
python3 "$repo/postgresql/checkpoint_audit.py" \
  --psql "$workspace/install-pg/bin/psql" \
  --core "$workspace/install-core/lib/libphydb_core.so.1" \
  --model "$model_uuid" --head "$pinned_head_hex" \
  --earliest "$pinned_earliest" --window "$requested_window"
```

程序输出 `message_hex` 和预期实际最早版本。签名端把 `message_hex` 解码为字节后交给 Ed25519 签名器。数据库接收 32 字节公钥和 64 字节签名，私钥由签名端保管。首个检查点为该模型建立签名公钥约束，后续裁剪继续使用对应的外部可信钥匙。

应用和外部可信存储之间的交接协议如下。

1. 外部可信存储按模型保存递增序号、HEAD 根、实际最早版本和签名公钥。开始发布或裁剪时，以该记录为旧状态，并为模型建立唯一待提交意图。
2. 在 PostgreSQL 外层事务内执行发布或裁剪。应用将返回的候选根和实际最早版本持久化到待提交记录，然后提交 PostgreSQL。裁剪签名绑定请求窗口，外部记录单独绑定实际最早版本。
3. 收到可验证的提交确认后，以外部序号做比较交换，把候选状态提升为可信状态。若提交结果不明，保留旧状态和候选状态，暂停该模型的新变更。以可信事务结果或运维恢复记录判定提交状态，再用相应的外部根、边界和公钥运行审计。数据库自行报告的 HEAD 仅用于对照。跨系统协调器和签名密钥轮换留待部署实现。

### Gate 3 验收

PostgreSQL 18.7 上验证了独立审计和外部签名、保留闭包、签名与证据损坏拒绝、裁剪前后读快照、版本 1.0 原位升级和 1.1 全新安装。四个独立场景在发布和裁剪各自提交前后向测试集群的客户端后端发送 `SIGKILL`，观察 WAL 重放后检查 HEAD、目录、实际最早版本和证书。资源测试覆盖了批次超限、锁等待超时和实际内存分配失败。实测输出位于 `integration-logs/gate3/`。

## Gate 4 · 查询规划与执行

安装新版共享库后，已有实例依次执行 `ALTER EXTENSION phydb UPDATE TO '1.1'` 和 `ALTER EXTENSION phydb_evidence UPDATE TO '1.2'`。新实例默认安装这两个版本。原位升级使用已有两版证据的集群验证。历史批量接口的 `EXECUTE` 由管理员授予所需角色。

`phydb_solve_batch` 接收六个模型向量，再接收平铺限制下界、平铺限制上界和策略。省略限制时使用空数组。数据表可以将每一行模型通过 `LATERAL` 映射为查询结果集。若模型由子表组装，标签及代价按模型的变量编号和局部秩显式排序，边向量保留模型的既定顺序。

```sql
WITH physical_model(id, offsets, labels, costs, edges, lower_ranks, upper_ranks) AS (
    VALUES (1, ARRAY[0,3,6], ARRAY[0,1,2,0,1,2], ARRAY[4,0,8,4,0,8],
            ARRAY[0,1,1,1], ARRAY[0,0], ARRAY[2,2])
)
SELECT m.id, q.query_index, q.feasible, q.objective, q.ranks, q.packet
FROM physical_model AS m
CROSS JOIN LATERAL phydb_solve_batch(
    m.offsets, m.labels, m.costs, m.edges, m.lower_ranks, m.upper_ranks,
    ARRAY[1,1,0,2], ARRAY[1,1,0,2]
) AS q
ORDER BY m.id, q.query_index;
```

第 0 行对应全局查询，后续按输入顺序返回限制查询，最多 64 个限制。每行包含可行性、最优值、见证秩和经过冻结内核校验的自包含证书。无解行的 `feasible` 为 `false`，`objective` 和 `ranks` 为 SQL `NULL`，`packet` 为 `{0,-1}`。历史入口 `phydb_evidence.query_batch_at(model_id, trusted_root, restricted_lower, restricted_upper, strategy)` 在调用者的快照里读取受可信根绑定的模型和代价，沿用模型所有者检查。

### 计划、执行和代价

- PostgreSQL 通过 `SupportRequestRows` 获取表函数行数。已知模型维度和限制向量长度时使用 `1 + 限制数`，空限制估算 1 行。缺少形状信息的通用计划使用 9 行。
- `SupportRequestCost` 读取规划期常量数组的头部来估算维度。启动代价按模型大小、边数、每变量平均标签数和批次规模计算，再按 `cpu_operator_cost` 缩放。历史入口包含额外代价读取项。该公式是规划估算，参数动态时用固定的参考维度。`EXPLAIN` 中可查看 `Function Scan` 的估算行数和启动代价。
- `Function Scan` 使用 PG 的元组描述符和受 `work_mem` 约束的 tuplestore。适配器按批次解码模型并复用包缓冲区，冻结内核为每个框提供已核验的证书。已测 65 行在 64 KiB `work_mem` 下发生临时文件溢写。参数化 `LATERAL` 通过 PG 重扫获得新参数，SQL `WHERE` 按完成的结果行匹配，物理限制由显式查询框表达。
- 求解入口保持 `PARALLEL UNSAFE`。PG 中断检查发生在每次原生调用前后。历史入口以语句快照读取证据，Repeatable Read 在并发发布后仍可读取原历史。

### 策略对照

`deterministic`、`small`、`learned` 对应冻结 ABI flags `0`、`2`、`6`。默认使用确定性组件算法。显式选择学习型策略后，候选结果仍须通过原生数学证书校验。SQL 调用提供模型、代价和约束，最优值仅由独立穷举程序用于验收。

本地对照用冻结后新生成的路径、有弦环、梯形图和断开三角形四组拓扑。每组 8 个模型、每模型 4 个查询，三种策略共核对 384 个最优值及证书。四组的 `small` 与 `learned` 证书序列指纹均相同。输入种子、逐组指纹、证书大小以及 9 次轮换顺序的 `EXPLAIN ANALYZE` 测时均记录在 `integration-logs/gate4/optimizer-comparison.json`。此轮始终使用发布包的冻结权重与策略，原 Stage 80 训练样本只随历史档案提供。测时范围为本机服务端批量求解和校验。

## Gate 5 · 独立基线和性能评估

`gate5.sh` 使用隔离 PostgreSQL 集群测量。依赖固定在 `integration/benchmark/requirements.txt`，实测的完整依赖版本、二进制包摘要和 PostgreSQL 配置随运行日志保存。基线实现和数据生成代码位于 `integration/benchmark/`。结果入口为 `integration-logs/gate5/RESULTS.md`，同目录保留原始输入、逐次耗时、证书、完整版本根和服务端日志。

对照包含自建阈值图加 OR-Tools `SimpleMaxFlow`、可穷举的小域 PostgreSQL SQL 基线，以及使用相同证书验证义务、普通持久关系和同步提交的完整快照基线。独立流证书检查器从查询重建容量网络，复核流守恒、切割等式与物理目标。实验分别记录图构建、同一预编译图上的两种 C++ 流求解器、SQL 往返、认证发布和历史审计。

使用 Release 配置的冻结内核和已测的扩展 1.1/1.2。运行 `gate5.sh` 前完成 Gate 4 的安装。如已准备好与 PyPI 摘要一致的本地 wheel，可将 `GATE5_WHEELHOUSE` 指向该目录执行依赖安装。`GATE5_VENV` 和 `GATE5_PYTHON` 分别选择依赖安装目录和实测解释器。

## 实测 PHY 任务 · 60 GHz 波束配置

使用 Shiroya 等人公开的室内 60 GHz 扫角工作簿。56 张扫角图覆盖 55 个接收位置和 38,304 个实测功率值。每张图对应一个查询模型。36 个接收方向连接成环，19 个实测发射角作为各方向的候选标签。每个方向的代价是相对该方向最强波束的功率损失，四舍五入到 0.01 dB。每条邻边限制发射角差，并按每度 0.02 dB 加入目标。测试的角差上限为 5°、15°、30° 和 90°，15° 为本实验默认值。[采集方法](https://arxiv.org/html/2512.00036v2#S4) · [原始数据版本](https://github.com/72784/MMWAVE-Dataset/tree/cdca9c734dff4173117f6ec54ef11f4ee36167e3)

从仓库根目录运行下列命令。使用 Gate 5 的依赖环境和本地安装前缀。解析工作簿的 Python 环境需要 `openpyxl` 3.1.5，绘图环境需要 Matplotlib 和 NumPy。

```bash
source_dir=integration-logs/real-phy
mkdir -p "$source_dir"
curl -fL -o "$source_dir/Dataset.xlsx" \
  https://raw.githubusercontent.com/72784/MMWAVE-Dataset/cdca9c734dff4173117f6ec54ef11f4ee36167e3/Dataset.xlsx
python3 integration/real-phy/prepare.py "$source_dir/Dataset.xlsx" "$source_dir/measurements.json"

bench_python=${GATE5_PYTHON:-$workspace/bench-venv/bin/python}
GATE5_PYTHON="$bench_python" bash integration/real-phy.sh "$workspace" "$source_dir/measurements.json"
run_dir="$workspace/logs/real-phy"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=postgresql:integration/benchmark \
  "$bench_python" integration/real-phy/verify.py "$source_dir/measurements.json" "$run_dir" \
  --core "$workspace/install-core/lib/libphydb_core.so.1" > "$run_dir/verified-summary.json"
python3 integration/real-phy/plot.py "$source_dir/measurements.json" \
  "$run_dir/results.json" "$run_dir/rx04-beam-sweeps.png"
```

`prepare.py` 核验工作簿 SHA-256 并保留原始工作表及行号。`real-phy.sh` 启动临时 PostgreSQL 集群，对照循环动态规划和带流证书的 OR-Tools。发布 `RX04` 与 `RX04_BLOCKED` 为同一模型的两个版本，各包含全局查询和发射角限制在 `[-30°,30°]` 的查询。`verify.py` 无需启动数据库即可验证全部归档证书、重建映射，并核对两个版本的模型、代价与查询包。运行报告和原始输出位于本地 `integration-logs/real-phy/`，工作簿和实验输出保存在 Git 跟踪范围之外。

按位置把 RX01–RX04 的 5 张图用于试验配置和版本演示。其余 51 张图用于汇总，共 204 个保留集查询。统计范围为单场室内完整扫角后的离线配置。

## 批次容量与并发压力

完成 Gate 5 依赖安装和实测工作簿解析后，可运行批次容量和并发压力测试。脚本启动临时集群，在同一批次求解 1024 个变量、8192 个标签与 65 个查询，用独立树动态规划核对最优值并逐条重算 SQL 返回的见证。分别测量 `work_mem` 为 64 kB、4 MB、64 MB 的客户端耗时、后端峰值 RSS 和临时文件字节数。随后同步发布同一批次并用新连接进行证据审计及历史读取。

```bash
bash integration/pressure.sh "$workspace" integration-logs/real-phy/measurements.json 300
```

并发段循环使用前 8 个保留测点的实测功率图，共 8 条独立连接。4 条求解连接执行 SQL 求解与证书校验，2 条写连接各自同步发布一个模型的版本，2 条历史读取连接使用客户端保留的根读取全局或限制查询。每条求解、历史读取和发布连接的目标频率分别为 5、2 和 1 次/秒。结束后遍历审计两个模型的完整版本链。`$workspace/logs/pressure/` 保存模型输入、原始耗时、后端内存样本、历史根和汇总。Windows 本地结果入口为 `integration-logs/pressure/RESULTS.md`。

## 外部数据、基线与消融

`external-comparison.sh` 在隔离的 PostgreSQL 18.7 集群运行三个实验。`r07` 读取 R08 交接包中 R07 的原始查询，验证 SQL 证书与原归档逐字节一致，并加上稠密路径 DP、独立流证明和直接整数 CP-SAT 基线。`spectrum` 使用 SensorLab 的 868 MHz 公开实测记录，做相邻频率跳变上限和切换代价的四组配对消融。`storage` 用同一份谱数据比较 raw 与 zlib，四对新数据库运行相同发布历史并核对根、证据及独立最优值。[SensorLab 采集数据](https://log-a-tec.eu/datasets.html)

从仓库根目录用 Gate 5 解释器运行。将 `r08_zip` 设为 R08 交接 ZIP 的路径。

```bash
study=integration-logs/external-comparison
mkdir -p "$study/inputs"
python3 - "$r08_zip" "$study/inputs/r07-queries-and-proofs.jsonl.gz" <<'PY'
import pathlib, sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as archive:
    pathlib.Path(sys.argv[2]).write_bytes(archive.read('PhyDB-1.0/integration/r07/results/queries-and-proofs.jsonl.gz'))
PY
curl -fL -r 0-1048575 -o "$study/inputs/sensorlab-range.part" \
  https://log-a-tec.eu/dataset-files/ws_traffic_20170606.zip
python3 integration/external-comparison/prepare_spectrum.py \
  "$study/inputs/sensorlab-range.part" "$study/inputs/sensorlab-measurements.json"
bash integration/external-comparison.sh "$workspace" r07 "$study/inputs/r07-queries-and-proofs.jsonl.gz"
for phase in spectrum storage; do
  bash integration/external-comparison.sh "$workspace" "$phase" "$study/inputs/sensorlab-measurements.json"
done
for phase in r07 spectrum storage; do
  mkdir -p "$study/$phase"
  cp -a "$workspace/logs/external-$phase/." "$study/$phase/"
done
bench_python=${GATE5_PYTHON:-$workspace/bench-venv/bin/python}
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=postgresql:integration/benchmark \
  "$bench_python" integration/external-comparison/summarize.py "$study" \
  "$study/inputs/sensorlab-measurements.json" --core "$workspace/install-core/lib/libphydb_core.so.1" \
  > "$study/verified-summary.json"
```

脚本核验交接包查询文件与公开数据前 1 MiB 的精确 SHA-256，并保存逐查询输入、证明、计时与数据库报告。研究汇总位于本地 `integration-logs/external-comparison/RESULTS.md`。公开采集文件及实验输出均保存在 Git 跟踪范围之外。

## 待验证范围

求解循环内的协作取消、细粒度资源计量、外部可信状态协调器与密钥轮换仍待实现。进程崩溃验收覆盖客户端后端退出及 PostgreSQL 的 WAL 恢复，真实断电、多机部署和长期压力留待目标设备测试。
