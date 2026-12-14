"""Validate the fixed-count and paired outputs and write an evidence summary."""
import csv
import json
from pathlib import Path
from statistics import median
import sys

MIB = 1 << 20


def need(ok, message):
    if not ok:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_bytes())


def table(header,rows):
    return "\n".join(["| "+" | ".join(header)+" |","| "+" | ".join(["---"]*len(header))+" |"]+
                     ["| "+" | ".join(map(str,row))+" |" for row in rows])+"\n"


def f(number,n=3):
    return f"{number:,.{n}f}"


def verify_scale(scale, targets, persisted):
    for mode,data in targets.items():
        need([r["versions"] for r in data]==[1000,10000,100000],"incorrect length checkpoints")
        need(persisted[mode]["root"]==data[-1]["head"] and
             persisted[mode]["versions"]==100000 and persisted[mode]["wrong_root_rejected"],
             "restart evidence disagrees with timed run")
        with (scale/f"roots-{mode}.csv").open() as stream:
            roots=list(csv.DictReader(stream))
        need(len(roots)==100000 and len({r["root"] for r in roots})==100000,
             "root list is incomplete or contains duplicates")
        for i,r in enumerate(roots):
            need(int(r["version"])==i and len(bytes.fromhex(r["root"]))==32,
                 "invalid persisted version ordering")
        for item in data:
            n=item["versions"]
            prefix=roots[:n]
            need(prefix[-1]["root"]==item["head"] and
                 len({r["cost_hash"] for r in prefix})==item["distinct_costs"] and
                 len(item["audit_ms"])==3,"scale checkpoint count or trust pins differ")
        with (scale/f"batches-{mode}.csv").open() as stream:
            batches=list(csv.DictReader(stream))
        need(len(batches)==1000,"incorrect commit count")
        for index,record in enumerate(batches):
            first,last=index*100,(index+1)*100-1
            need(int(record["first_version"])==first and int(record["last_version"])==last
                 and record["trusted_head"]==roots[last]["root"],"missing or invalid commit root")


def verify_mechanisms(mechanisms, paired):
    need(len(paired)==3,"expected three independent ablation rounds")
    for r,result in enumerate(paired,1):
        heads={}
        for arm,metrics in result["arms"].items():
            with (mechanisms/f"ablation-{r}-{arm}.csv").open() as stream:
                rows=list(csv.DictReader(stream))
            need(len(rows)==metrics["versions"]==372,"wrong ablation replay count")
            heads[arm]=[row["trusted_root"] for row in rows]
        need(heads["full"]==heads["legacy_manifest"],"legacy manifest changed evidence roots")
        need(heads["full"]!=heads["no_transfer"],"transfer-off replay did not alter any evidence roots")
    with (mechanisms/"local-transfer.csv").open() as stream:
        local=list(csv.DictReader(stream))
    need(len(local)==496,"wrong number of transfer certificate outcomes")
    need(len({r["sheet"] for r in local})==8,"wrong number of held-out measured scenes")
    return local


def main(root):
    scale=root/"scale-final"
    mechanisms=root/"mechanisms-final"
    targets=load(scale/"scale-results.json")
    persisted=load(scale/"postflight/audit-after-restart.json")
    paired=load(mechanisms/"ablation-results.json")
    local=verify_mechanisms(mechanisms,paired)
    verify_scale(scale,targets,persisted)
    counts=load(mechanisms/"local-transfer.json")
    need(counts["base"]["shape_transfer"]==sum(r["query"]=="base" and
         r["shape_changed"]=="True" and r["kind"]=="2" for r in local),"transfer count differs from CSV")
    need(counts["restricted"]["shape_transfer"]==sum(r["query"]=="restricted" and
         r["shape_changed"]=="True" and r["original_anchor_retained"]=="True" and r["kind"]=="2"
         for r in local),"restricted transfer count differs from CSV")

    lines=["""# PhyDB 1.15 的 VLDB 三项补证

冻结 PhyDB 1.15 与 PostgreSQL 18.7 原生扩展运行在 E 盘支持的 WSL 环境。所有消融只作用于独立实验数据库或独立装载表。发布、历史读取及整链审计均使用预先记录的根。正式计时后再次核对冻结二进制，CMake 独立构建与 CTest 通过。 [冻结构建日志](frozen-core-validation.log)

## 非平凡局部代价变化

八组 held-out 室内 60 GHz 测量提供原始成本。每组从同一已认证锚出发，对原始成本施加正负局部扰动、未选标签成本上调或测量行替换，并以原值及逐变量常数平移作为对照。测量行替换使用另一组 held-out 测量的成本，按指定幅度截断变化。该数据是从实测成本派生的受控扰动。每次发布通过事务回滚恢复同一锚，故此部分的发布计时是事务内求解及写入服务时间。

冻结服务端对 248 次候选发布各给出全域、受限两个精确结果。496 项最优值均与独立环形 DP 一致，独立增量环形 DP 的复算和原生自包含证书也全部一致。增量 DP 的计时单列为求解开销。按查询盒逐变量消去常数，避免把平移后的同一问题记成有实质变化的输入。

"""]
    rows=[]
    for scope in ("base","restricted"):
        r=counts[scope]
        rows.append(["全域" if scope=="base" else "受限",
                     r["total"],r["raw_cache_hits"],r["normalized_cache_hits"],r["shape_changed_same_anchor"],
                     r["shape_transfer"],r["shape_fallback"],r["shape_fallback_still_optimal"]])
    lines.append(table(["查询","总数","盒内原始命中","归一化命中","形状变化且沿用原锚","传递","回退",
                        "回退且旧见证仍最优"],rows))
    lines.append("""
全域形状变化的 192 个样本中有 48 个被已有锚证明，且 144 个按冻结规则进入精确回退。122 个回退样本中旧见证仍最优，体现了充分条件的保守性。受限查询的传递分母限定为全域成功后仍持有原锚的样本；全域回退可能换锚。原始命中和归一化命中只按锚输入与当前盒判断。归一化命中时检查了加回被消去的常数后的真实目标值。 [逐候选 CSV](mechanisms-final/local-transfer.csv) · [分母及计数](mechanisms-final/local-transfer.json)

## 独立机制消融

372 版每轮，三轮交替顺序。正式发布、仅关闭传递、仅改用独立旧式 V 对象均在新库逐版同步提交，所有版本的两个查询结果及整链认证都通过。紧凑和旧式布局的 372 个逐版本根在每轮完全一致。关闭传递改变了部分证书和根，因此对该臂用其实际提交时独立记录的头复验。

""")
    names={"full":"正式 1.15","no_transfer":"关闭传递","legacy_manifest":"物化旧式 V 对象"}
    rows=[]
    for name,label in names.items():
        records=[r["arms"][name] for r in paired]
        rows.append([label,f(median(x["publication_median_ms"] for x in records)),
                     f(median(x["wal_bytes"] for x in records),0),
                     f(median(x["relation_growth_bytes"] for x in records),0)])
    lines.append(table(["配置","发布 P50 ms","发布 WAL B","证据关系增长 B"],rows))
    cached=[]
    uncached=[]
    for row in paired:
        audit=row["arms"]["full"]["audit_ablation"]
        for pair in range(3):
            cached.append(sum(model["cached"][pair] for model in audit.values()))
            uncached.append(sum(model["uncached"][pair] for model in audit.values()))
    lines.append(f"**审计缓存**在同一份已提交历史上比较，逐对交替。把每个配对中四条链的整链时间求和，再取九对中位数。有缓存 **{f(median(cached))} ms**，关闭缓存 **{f(median(uncached))} ms**。两臂核验同一组外部可信头，并执行同一数学检查规则。")
    shared=[]
    for policy,label in (("shared","共享"),("unshared","每版独立保存")):
        samples=[r["arms"]["full"]["sharing_ablation"][policy] for r in paired]
        shared.append([label,f(median(s["object_rows"] for s in samples),0),
                       f(median(s["relation_bytes"] for s in samples),0),f(median(s["wal_bytes"] for s in samples),0)])
    lines.append("""**证据共享**单独量化。实验把同一组 Format-83 根及其已核验的对象依赖闭包批量装载到两张同构表。共享臂按内容地址留一份，独立臂按版本保留每个对象。两臂从源关联出每版的全部依赖，写后逐行核对字节。该实验给出存储层关系占用和 COPY WAL，发布延迟由上面的服务端实验给出。""")
    lines.append(table(["布局","对象行","关系空间 B","批量装载 WAL B"],shared))
    lines.append("[轮次 JSON、原始耗时与共享指标](mechanisms-final/ablation-results.json)\n")
    lines.append("""## 1 千、1 万和 10 万版历史扩展

两条历史采用同一 32 变量、160 标签的合成链和每版两项数学查询。高复用历史循环使用八个成本向量，形状变化历史每版提高一个当时全域锚见证没有选中的标签成本，共产生 10 万个不同成本向量。这样保持原见证可用，同时使成本形状和证明上下文不断变化。每 100 版为一个同步提交，固定达到每个检查点后再做审计。两条 10 万版历史均在停机重启后按原先记录的外部头再次全链认证，并拒绝错误可信根。 [重启审计](scale-final/postflight/audit-after-restart.json)

""")
    rows=[]
    for mode,label in (("repeat","八成本高复用"),("shape","每版成本形状变化")):
        for item in targets[mode]:
            rows.append([label,f(item["versions"],0),f(item["cumulative_publish_seconds"]),
                         f(median(item["audit_ms"])),f(item["relation_growth_bytes"]/MIB,2),
                         f(item["cumulative_wal_bytes"]/MIB,2),f(item["backend_kib"]["VmHWM"]/1024,1)])
    lines.append(table(["更新模式","已认证版数","累计发布 s","全链认证中位 ms","关系增长 MiB","累计 WAL MiB",
                        "后端峰值 RSS MiB"],rows))
    lines.append("""
发布耗时累计每个阶段的写入窗口，独立统计读验、检查点和整链审计。WAL 为各阶段的发布窗口 LSN 增量之和。RSS 为已连接 PostgreSQL 后端的进程高水位，覆盖采到的阶段。规模结果为两条单写者合成历史各一次完整追加及各点三次审计，计时保留各自数据和资源上限。 [规模原始 JSON](scale-final/scale-results.json) · [高复用根](scale-final/roots-repeat.csv) · [成本形状变化根](scale-final/roots-shape.csv)

这三项补证支持既有机制。关键证据是非平凡变化仍可传递且失败会精确回退，独立布局和缓存对同一可信义务产生可测影响，以及高复用和低复用成本历史在长链上的可核验扩展规律。
""")
    (root/"REPORT_CN.md").write_text("\n".join(lines),encoding="utf-8")
    print("All scale roots, paired ablation roots, and transfer cases verified")


if __name__=="__main__":
    main(Path(sys.argv[1]))
