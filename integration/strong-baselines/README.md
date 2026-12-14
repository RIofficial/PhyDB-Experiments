# 同轮强基线验收

使用已经编译并校验过的 PostgreSQL 18.7 / PhyDB 1.15 安装前缀和私有测试实例。三项实验采用同步提交、启用 fsync 和完整页保护，WAL 压缩关闭。服务器二进制和正式 1.15 结果由先前证据包留存。

- `serial.sh` 对原 222 版固定合成输入做五轮交替运行。压缩快照使用已有快速编码和经核验的证明生成路径。更强的一臂在输入相同时复用且重新认证前版证明。另保留现有自适应快照的实测作为辅助对照。
- `audit.sh` 克隆两份既有的停止状态历史库，复用外部可信根和原版本保留范围。普通和压缩快照共享同一套单遍审计实现。该实现检查每个版本的根与父链，在单次审计内以固定 64 个槽复用完全一致的已验证成本、限制和证明。压缩对照逐版物理保存完整快照。
- `replay.sh` 在新库里连续写入既有真实输入序列。每臂 3,602 版均按相应版本的外部可信根校验。该单次串行重放记录 WAL、表及索引和 TOAST 的占用。

```bash
mkdir -p integration-logs/strong-baselines/audit
out="$PWD/integration-logs/strong-baselines"
bash integration/strong-baselines/serial.sh "$study" "$out"
bash integration/strong-baselines/audit.sh "$study" "$out/audit" "$phydb_old_data" "$snapshot_old_data"
bash integration/strong-baselines/replay.sh "$study" "$out"
```
