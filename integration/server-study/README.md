# PhyDB PostgreSQL 性能筛选与证据组件消融

本分支使用冻结的 PhyDB 内核与 PostgreSQL 18.7。在专用、无 TCP 监听的测试集群验收 R02–R05 并执行配对试验。新加的 1.3–1.5 SQL 升级路径留在实验分支，扩展默认版本为 1.2。R05 的 PostgreSQL 适配由 `PHYDB_R05=1` 显式选择，构建在独立安装前缀。

## 准备

`setup.sh` 从已验收的 Gate 0–5 安装复制本地前缀并确认 PGXS、扩展安装目录和核心库都在专用工作区。执行两次，分别记录普通实验工作区与 R05 工作区。测试依赖沿用 Gate 5 虚拟环境。

```bash
bash integration/server-study/setup.sh $HOME/stage85
bash integration/server-study/setup.sh $HOME/stage85
export GATE5_PYTHON=$HOME/stage85/bench-venv-verified/bin/python
```

从原本地归档复制 `integration-logs/gate5/history-inputs.json`、`concurrent-inputs.json`、`serial-runs.json` 和 `integration-logs/real-phy/measurements.json` 到本分支同名目录。R02–R04 以 `serial-runs.json` 中已核验的版本根为对照。候选代码来自用户提供的 R08 ZIP，精确 SHA-256 为 `6d546a63a17c6a8bf70d97d02214b144d2e15a20615f3c8ea768fdef37db6790`。本次修正了 R05 预检的目录前缀匹配，压力预检同时核对版本和持久性配置。

## 实验

将 `study` 和 `diagnostic` 设为准备步骤输出的两个路径，从仓库根运行。

```bash
bash integration/r02.sh "$study" 3
bash integration/server-study/candidates.sh "$study" 3
PHYDB_R05_ALLOW_INSTALL=1 bash integration/r05.sh "$diagnostic"
bash integration/server-study/ablations.sh "$study"
bash integration/server-study/soak-pair.sh "$study" smoke 5
bash integration/server-study/soak-pair.sh "$study" saturated 30
bash integration/server-study/soak-pair.sh "$study" endurance 1800
```

- **候选筛选。** R02 的成本树复用、R03 的证据对象批写、R04 的锁前准备均用同一 222 版发布和相同四连接写入负载进行。保留每轮的串行、并发、WAL、关系尺寸和验收状态。R03/R04 分别在 `wal_compression=off` 与 `pglz` 下对照。R05 记录真实 native 取消、SQLSTATE、配额出错后的回滚和同连接恢复，再核对 1,065 个证书。
- **成本树共享。** 从真实 PhyDB 1.2 的六条已认证历史提取 222 个树版本。两臂在 PostgreSQL 内运行相同关系定义、编码、事务、索引和输入序列，版本索引与规范化哈希一致。共享臂按模型去重，复制臂按版本去重。每个数据库重新读出 222 个代价向量并验证哈希及树几何。该实验测量实际成本对象关系与 WAL，完整 PhyDB 路径的发布代价另见候选筛选。
- **等信任检查点。** 两臂共享已独立审核并签名的根、签名者与从 0 开始的完整 37 版历史。两个数据库模型保留同一对象集合。存储检查点臂通过正式接口写入签名元数据，保留窗口覆盖全部历史。每个计时调用都先检查同一外部签名，再执行完整数学审计。记录签名元数据存在时的边际审计开销，以及登记检查点的耗时和 WAL。
- **完整快照对照。** 八条客户端连接分为四条认证求解、两条历史读与两条发布，每写者持有独立模型。两臂使用相同输入轮换、全局及限制查询和核验义务、同步提交及 PostgreSQL WAL。饱和试验采用 A/B/B/A 顺序，每臂两轮。长时限速试验各发起 30 分钟，记录完成数相对名义速率的比例。最终审计执行在计时区间之后，并逐个核对客户端保存的根。实际 WAL 为 LSN 增量，归一化数值按成功发布版本计算。

候选和消融原始结果位于 `$study/logs`，R05 位于 `$diagnostic/logs/r05`，压力原始结果位于 `$study/soak-logs`。归档到同一个结果根后运行 `python3 integration/server-study/summarize.py 结果根`。`soak-results.json` 已完成标记与两条版本链的数学审计是压力试验的验收条件。
