# PostgreSQL 18.7 研发实验

使用独立 PostgreSQL 安装前缀和本地套接字。原版基线为 phydb 1.1 与 phydb_evidence 1.2。实验以已归档输入和客户端保存的可信根为准。

## R09 证据存储

`packed-study.sh STUDY_PREFIX all` 比较原格式、完整快照、压缩完整成本、带深度限制的差分与分块、消除发布入口的重复原生验算、低压缩等级及前版证明复用。`reuse` 运行四臂复验。每轮均新建数据库，每个历史开始前执行 CHECKPOINT，然后在 222 个同步提交完成后汇总 LSN 差值。各臂保留相同持久性参数。每轮比较全部版本根和抽样历史结果。重复证书引用只接受同模型、代价、限制且经过验证的锁定直接前版，引用深度上限为一层。

`bench_packed` 维持完整快照基线的根格式。Format-83 证据依旧由原扩展发布。此原型尚无生产迁移接口、签名裁剪或历史锚点。

## R10 整链认证与 R11 历史查询

`read-study.sh STUDY_PREFIX STOPPED_PHYDB_DATA STOPPED_SNAPSHOT_DATA` 克隆已停止的成对 30 分钟集群。在同一个 PostgreSQL `STABLE` 调用中验证目录、每版清单和整条根链。模型固定时，只有成本根与查询包根都相同才复用已成功验证的数学证明检查结果。每次调用最多保留 256 个验证上下文，之后逐次验证。已签名保留范围仍使用客户提供的签名者和最早版本。低复用合成历史由 R09 驱动复用原版数据库测量。

`integration/server-study/soak.sh STUDY_PREFIX phydbopt SECONDS CLIENTS capped|saturated TAG` 使用原版发布和读取优化入口，逐条核对客户端历史和独立最优值，最后根据外部根和最早版本审核全部历史。使用 `phydb12` 和 `snapshot` 切换同工作量基线。限速负载是闭环，每个写入连接有独立模型。配对性能测试应独占主机资源。单独的两小时和八小时试验需要分别创建安装前缀，分析时注明是否共用主机。

可使用 `PHYDB_STUDY_BATCH_COSTS=1` 比较递归 CTE 批量代价树读取。`PHYDB_STUDY_MEMO=1` 实验需重新编译本分支的 PGXS 模块。它在单个 PostgreSQL 后端保留最多 64 个已验证的数学结果，以七个完整输入数组的 SHA-256 定位。每次仍执行存储对象校验、外部根与版本关系检查。超大输入和带 R05 诊断的构建继续调用完整数学验证。两项设置可以分别配对。

## R12 专用执行

`r12-study.sh DEDICATED_STUDY_PREFIX` 在实验前缀中以 `PHYDB_R12=1` 重建 PGXS 模块，并载入 `postgresql/performance/r12.sql`。接受按节点编号连续排列的路径及环。求解器以单调队列更新状态，校验器通过稠密递推或区间最小值树独立计算最优值，并检查见证。与冻结内核逐题核对最优值，同时报告传整个参数数组及数据库已驻留输入两种 SQL 计时。该 API 的见证格式用于条件受限的重新计算，也保留冻结证书路径供对照。

设置 `PHYDB_MMWAVE_CLUSTERS` 指向外部数据导入的 JSON 时，额外复验横滨 60 GHz 城区场景。输入是数据发布者经处理的多径簇参数，功率图使用固定方位角方向图计算。报告功率损失指模型内相对逐方向最强候选的损失。需求、约束及切换系数沿用室内实验，场景包含两处城市宏小区与一处城市微小区。[数据版本与采集手册](https://doi.org/10.5281/zenodo.21109349)

## 复验要求

从项目根目录运行各脚本，使用非 root WSL 用户和含 NumPy、psycopg、cryptography、OR-Tools 的 Python 环境，通过 `GATE5_PYTHON` 指定解释器。`integration/server-study/setup.sh BASELINE_PREFIX` 创建独立安装前缀。冻结校验用 `sha256sum -c SHA256SUMS` 与原有 CTest 套件。研发结果和原始逐次记录在本地 `integration-logs/performance/`。