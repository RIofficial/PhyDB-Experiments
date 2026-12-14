# PhyDB 1.8 紧凑证据实验

以 PhyDB 1.7 R16 的分支为基础。成本向量在 Merkle 根对象中以位宽编码或原始字节保存，读取时重建并验证同一个规范树根。版本清单从版本目录、父根和模型摘要重建。旧版本的分散对象和规范清单由兼容路径读取。已有旧历史无需重写即可升级。

认证历史读针对当前请求根重建并校验 V。每个后端最多记忆 64 个验证成功的数学上下文。再次请求同一模型、成本根、证明包和查询时，会在当前语句快照内重新读取并校验所用物理对象的完整指纹。指纹失配时销毁该缓存项并执行正常认证。旧式多节点成本树使用原认证路径。整链审计使用完整数学认证路径。用 `_snapshot_objects(uuid)` 导出规范记录，由独立验证器重建对象闭包。需要独立核验的运营角色可单独授予该内部导出函数权限。

## 复现

构建与升级在独立 PostgreSQL 前缀中进行。已有实例可先保存外部可信 HEAD 和签名截点，安装新共享库及 SQL，再执行 `ALTER EXTENSION phydb_evidence UPDATE TO '1.8';`。

```bash
export GATE5_PYTHON=/path/to/verified/benchmark/python
export PHYDB_EVIDENCE_PREBUILT=1 PHYDB_EVIDENCE_TEST_VERSION=1.8 PHYDB_STUDY_RELEASE=1
bash integration/gate2.sh "$study"
bash integration/gate3.sh "$study"
bash integration/compact-costs/verify-packed.sh "$study"

bash integration/compact-costs/final-study.sh "$study" serial
export PHYDB_WAL_COMPRESSION=pglz
bash integration/compact-costs/final-study.sh "$study" serial
bash integration/compact-costs/final-study.sh "$study" pair
bash integration/compact-costs/final-study.sh "$study" secondary
```

统一持久性采用 `fsync=on`、`synchronous_commit=on` 和 `full_page_writes=on`。配对的每一臂启用相同 WAL 压缩模式。合成串行独立报告 `off` 与 `pglz`，混合测量均以二进制共同求解路径运行。 `pair` 各测三轮 30 秒，`secondary` 记录五个历史对照各三轮。筛选候选的逐版根要和 1.6 逐字节一致。
