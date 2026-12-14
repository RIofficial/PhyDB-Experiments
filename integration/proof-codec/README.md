# PhyDB 1.9 证据压缩与认证读取

Format-83 证明的规范表示仍为有符号 LE64。压缩模型写入新的证明对象时，先将整数以 ZigZag 无损映射为无符号值，再用变长整数与 zlib 保存。读取时验证物理长度、完整 zlib 流和变长整数编码，重建原始证明后照常验证内容地址。旧的原始与 zlib 对象可直接读取。外部签名审计导出仍返回规范对象。

历史读在同一次清单查询中验证模型所有者。冷读在原有的精确认证中收集被验证的依赖集合。缓存命中仍重新读取并校验当前快照内所有依赖的字节。旧式多节点成本树继续逐次认证。

## 本地复现

```bash
export GATE5_PYTHON=/path/to/verified/benchmark/python
export PHYDB_EVIDENCE_TEST_VERSION=1.9 PHYDB_EVIDENCE_PREBUILT=1 PHYDB_STUDY_RELEASE=1

bash integration/gate2.sh "$study"
bash integration/gate3.sh "$study"
bash integration/compact-costs/verify-packed.sh "$study"
bash integration/compact-costs/screen.sh "$study" --proof-codec --repeats 3
bash integration/proof-codec/mixed.sh "$study" pglz 5
bash integration/proof-codec/mixed.sh "$study" off 5
```

混合测试沿用真实重复波束、八连接与 30 秒轮换。每个配对使用相同的 WAL 设置。合成比较仍包含六种既有对照与本次安装版，逐版验证 Format-83 根与完整快照对照指标。

## 后续读取路径

1.10 将同一轮完整认证中已经检查的多个查询结果一起缓存。1.11 将模型所有权、版本清单哈希、字段一致性与缓存命中判断放入原生 `result_at`，继续用同一当前快照校验缓存依赖。安装新扩展共享库后，使用新数据库会话执行扩展升级。

```bash
export PHYDB_EVIDENCE_TEST_VERSION=1.11
bash integration/gate2.sh "$study"
bash integration/gate3.sh "$study"
bash integration/compact-costs/verify-packed.sh "$study"
bash integration/compact-costs/screen.sh "$study" --native-reader --repeats 3
bash integration/proof-codec/mixed.sh "$study" pglz 3 phydb111
bash integration/proof-codec/mixed.sh "$study" off 3 phydb111
```

## 尾延迟诊断

设置 `PHYDB_STUDY_TRACE=1` 时，历史连接逐请求记录客户端 SQL 往返、见证复核，并在 PostgreSQL 记录语句执行时间。 `tail-diagnostic.py` 按 PostgreSQL PID 与各连接请求顺序匹配这些记录。诊断数据单独报告。

`PHYDB_HISTORY_CPU_ISOLATION=1` 在私有混合试验中将两个历史客户端及其 PostgreSQL 后端固定到两个预留 vCPU。 `mixed.sh` 可用 `PHYDB_PAIR_LABEL=isolated` 为该条件单独归档，两边必须同样设置。
