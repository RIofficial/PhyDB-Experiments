# PhyDB PostgreSQL 1.6 统一候选版

PostgreSQL 18.7，现有 `phydb` 1.1 计算 ABI。证据扩展的候选版编号为 `phydb_evidence` 1.6。使用标准扩展安装和升版入口。

## 安装与升级

- 新实例执行 `CREATE EXTENSION phydb VERSION '1.1'`，再执行 `CREATE EXTENSION phydb_evidence VERSION '1.6'`。
- 已安装 PhyDB 1.2 的证据数据库先备份数据库和客户保存的可信根、最早保留版本。装入同一套新共享库和 SQL 文件后，执行 `ALTER EXTENSION phydb_evidence UPDATE TO '1.6'`。1.3–1.5 候选数据库可沿扩展升级链到达 1.6。
- 升级原地替换函数。根地址、压缩解码、对象、签名格式、角色权限和旧版调用接口兼容。回退使用升版前的备份。
- `publish` 继续生成 canonical Format-83 对象。获得求解器已验证的包时，在同一次原生调用取出见证；既有证明和代价对象依内容地址复用。新压缩策略按证明对象尺寸选择兼容的 zlib 编码。
- `audit` 保留外部根、最早版本、签名者及逐版清单检查。同一语句内对相同模型、代价和证明包复用已验证结果。
- `result_at` 逐次读取并确认当前版本根及关联对象。后端可对相同完整数学输入复用已校验的结果，缓存上限 64。
- `solve_topology` 提供已独立复验的路径和环形求解。`query_topology_at` 读取调用者指定的可信历史根，经模型所有者、Merkle 成本及边界检查，求解同类型的受限查询。返回数组为 `[最优值, 秩…]`，无解时为 `[-1]`。管理员按角色授予所需函数权限。普通 `publish` 仍生成现有物理证书和外部可复核的 Format-83 对象。

## 本地验证

在非 root 的 Linux 用户下运行。已验证的 PostgreSQL 18.7 安装和原内核前缀作为输入，先用 `integration/release/build.sh BASELINE_PREFIX` 创建独立前缀。构建会生成三个共享库的 SHA-256 清单。以下脚本使用同一个前缀。

```bash
export GATE5_PYTHON=/path/to/benchmark-venv/bin/python
export PHYDB_EVIDENCE_PREBUILT=1 PHYDB_EVIDENCE_TEST_VERSION=1.6 PHYDB_STUDY_RELEASE=1
bash integration/gate2.sh "$study"
bash integration/gate3.sh "$study"
bash integration/performance/packed-study.sh "$study" release
bash integration/performance/read-study.sh "$study" "$old_phydb_data" "$old_snapshot_data"
bash integration/performance/r12-study.sh "$study"
bash integration/release/validate.sh "$study"
```

`validate.sh` 的三臂混合负载各运行三轮，每轮 30 秒。最终压力为 8 客户端、300 秒，结束后按客户端根审计全部版本。原 2 小时试验单独保留原始版本口径。实验输入位于既有 `integration-logs` 归档。独立流与 CP-SAT 复核通过 `integration/external-comparison.sh` 的 `r07` 和 `spectrum` 阶段调用，使用相同前缀。室外回放用 `PHYDB_MMWAVE_CLUSTERS` 提供横滨聚类输入。