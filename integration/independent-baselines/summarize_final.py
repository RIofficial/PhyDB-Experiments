"""Validate and summarize the final database comparison without joining distinct trust models."""
from collections import Counter
import csv
import json
from pathlib import Path
from statistics import median
import sys

SYSTEMS = {"phydb115":"PhyDB 1.15", "immudb":"immudb", "opengauss":"openGauss Ledger",
           "pgsnapshot":"PostgreSQL 压缩快照"}
SIZE = {"synthetic":222, "beam":3602}
ROUND_SIZE = 18


def need(ok, message):
    if not ok:
        raise ValueError(message)


def table(headers, rows):
    return "\n".join(["| " + " | ".join(headers) + " |",
                      "| " + " | ".join("---" for _ in headers) + " |",
                      *["| " + " | ".join(map(str,row)) + " |" for row in rows]]) + "\n"


def fmt(number, digits=3):
    return f"{number:,.{digits}f}"


def bytes_format(number):
    return f"{number:,}"


def combined(arms, name):
    return median(run["requests"][name]["n"] for run in arms)


def quantiles(arms, role):
    return " / ".join(fmt(median(run["requests"][role][q] for run in arms)) for q in ("p50","p95","p99"))


def med(arms, *path):
    values = []
    for run in arms:
        item = run
        for step in path:
            item = item[step]
        values.append(item)
    return median(values)


def audit_ms(arms, cache):
    values = [sum(r["ms"] for r in run["audits"] if r["cache_limit_requested"] == cache) for run in arms]
    return median(values) if all(values) else None


def by_key(result):
    arms, cached_proof = {}, Counter()
    for group in result["rounds"]:
        need(len(set(group["order"])) == 4,"repeated backend in order")
        need(len(group["runs"]) == ROUND_SIZE,"incomplete paired round")
        for run in group["runs"]:
            index = (run["phase"],run["workload"],run["backend"])
            arms.setdefault(index,[]).append(run)
    for (phase,work,backend), group in arms.items():
        need(len(group)==3, f"missing paired runs for {phase}/{work}/{backend}")
        for run in group:
            if work in SIZE:
                need(run["versions"] == SIZE[work], f"incorrect history size for {run['db']}")
                for role in ("read","write") if phase=="A" else ("history","publish"):
                    need(run["requests"][role]["n"]==SIZE[work], f"request lost in {run['db']}")
            else:
                need(run["planned_s"] == 30 and len(run["missed_slots"]) == 8,
                     f"wrong mixed load boundary in {run['db']}")
                need(all(run["requests"][k]["n"] > 0 for k in ("solve","history","publish")),
                     f"mixed role did not run in {run['db']}")
            if phase=="A" and backend=="immudb":
                need(run["native_integrity"]["entries"]==SIZE[work] and run["native_integrity"]["passed"],
                     f"native immudb check incomplete in {run['db']}")
            if phase=="A" and backend=="opengauss":
                need(all(record["passed"] for record in run["native_integrity"].values()),
                     f"native openGauss check incomplete in {run['db']}")
            if phase=="C" and work in SIZE:
                need(sum(r["versions"] for r in run["audits"] if r["cache_limit_requested"]==256)==SIZE[work],
                     f"incomplete physical audit in {run['db']}")
            if phase=="C" and work=="mixed":
                need(sum(r["versions"] for r in run["audits"]) ==
                     2*run["preseed_versions_per_model"]+run["requests"]["publish"]["n"],
                     f"mixed physical audit did not cover all published versions in {run['db']}")
    return arms,cached_proof


def validate_csv(out, arms, cache_hits):
    logical = {}
    for (phase,work,backend), runs in arms.items():
        for run in runs:
            with (out / f"{run['db']}.csv").open() as stream:
                rows = list(csv.DictReader(stream))
            roles = Counter(row["role"] for row in rows if row["phase"]==phase)
            for role, stats in run["requests"].items():
                need(roles[role] == stats["n"],f"CSV and JSON counts differ for {run['db']}/{role}")
            need(all(float(r["latency_ms"])>=0 for r in rows),"non-finite or negative measurement")
            if phase=="C" and work in SIZE:
                refs = [row for row in rows if row["role"]=="history"]
                observed = [(r["model"],r["version"],r["objective"]) for r in refs]
                need(observed==logical.setdefault(work,observed),
                     f"read results diverged in {run['db']}")
                need(len({(r["model"],r["version"]) for r in refs})==SIZE[work],
                     f"duplicate historical result in {run['db']}")
            for r in rows:
                if r["proof_cache_hit"] in ("True","False"):
                    cache_hits[(work,backend,r["role"],r["proof_cache_hit"])] += 1
    return logical


def report(out, arms, sweep, flushed):
    lines = ["""# PhyDB 1.15 独立外部数据库三轮配对实验

## 实验设计

对照包含冻结的 PhyDB 1.15、immudb v1.9.7、openGauss Ledger 6.0.1，以及 PostgreSQL 18.7 压缩快照＋证明复用。全部运行于同一台 Windows 主机的 E 盘 WSL Linux 文件系统。每组在新数据库中执行三轮。第一轮顺序固定随机，第二轮倒序，第三轮轮转。各表使用逐轮统计量的中位数。P50、P95、P99 均先在每轮内计算，再跨轮取中位数。发布吞吐用完成版数除以逐次请求耗时之和。

C 层使用原 222 版合成输入、原始两条各 1,801 版波束历史，以及八客户端混合负载。混合负载每轮 30 秒，4 个求解、2 个历史读和 2 个发布客户端分别按每秒 5、2 和 1 次请求限速。每个模型预热写入 32 版，历史读在固定前缀上取相同版本序列，发布端继续追加。这样各后端不会因发布速度不同而读到不同历史。所有轮次各只使用一个写者更新同一个模型。

请求计时包含客户端调用、数据库交互、该请求所需的验证和返回值获取。外部组在可信客户端用冻结 C ABI 求解和验证，SQL 组由服务器内的冻结扩展执行。两种位置构成实际执行路径的一部分。混合阶段的纯求解在外部组是客户端本地计算，SQL 组包含一次数据库往返。写入和历史读均实际访问后端。固定重放的客户端见证核对在计时之后执行，混合负载的历史读和求解把同一见证核对计入请求耗时。

两个 PostgreSQL 18.7 组及 openGauss 打开 fsync、同步提交和 full-page writes，SQL WAL 同步方式为 fdatasync，shared_buffers 为 128 MiB。immudb 启用 synced。采用写入后的热读和相同的阶段顺序。数据库切换时不人工刷空操作系统缓存。按引擎记录日志、索引、内存和数据库空间。抽样 PSS 约每秒采样。服务端数值覆盖当时的整个实例，与其他已存在数据库共享进程和缓冲区的内存也会计入。

## A. 预生成证据的原生存储操作

相同 zlib 二进制证据逐版保存、逐版回读并比较完整字节。PostgreSQL 这一层使用普通 bytea 快照表，openGauss 使用实际账本表，immudb 使用原生 KV。PhyDB 1.15 的公开发布入口需要执行物理认证，纯存储阶段没有对应入口。

"""]
    data = []
    for work in SIZE:
        for backend in ("immudb","opengauss","pgsnapshot"):
            group = arms["A",work,backend]
            data.append([work,SYSTEMS[backend],fmt(med(group,"write_versions_s"),2),
                         quantiles(group,"write"),quantiles(group,"read"),
                         bytes_format(median(flushed[r["db"]]["after"]["database_files_bytes"] for r in group)
                                      if backend=="immudb" else med(group,"after","database_files_bytes"))])
    lines.append(table(["负载","后端","版/s","写 P50/P95/P99 ms","读 P50/P95/P99 ms",
                        "数据库文件 B"],data))
    lines.append("""
## B. 数据库原生完整性

immudb 用已固定事务 ID 与哈希的独立 SDK 状态逐键验证包含与一致性证明，每份返回值均与封存输入比较。openGauss 调用两个原生账本一致性函数。普通 PostgreSQL 快照没有原生外部可信根账本证明。PhyDB 的公开审计接口将历史完整性与数学认证一起执行，其结果记入 C 层。""")
    rows = []
    for work in SIZE:
        im = arms["A",work,"immudb"]
        og = arms["A",work,"opengauss"]
        rows.append([work,SIZE[work],fmt(med(im,"native_integrity","ms")),
                     fmt(med(og,"native_integrity","ledger_hist_check","ms")),
                     fmt(med(og,"native_integrity","ledger_gchain_check","ms"))])
    lines.append(table(["负载","范围（版）","immudb 客户端全遍历 ms",
                        "openGauss 表历史检查 ms","openGauss 全局链检查 ms"], rows))
    lines.append("""两者的信任模型、读取覆盖和服务器端工作不同，因此这里保留各自原生耗时。 [immudb SDK 状态](https://immudb.io/docs/management/state/) · [openGauss 原生账本检查](https://docs.opengauss.org/en/docs/6.0.0/docs/SQLReference/ledger-database-functions.html)

## C. 完整物理认证

外部路径按引擎使用压缩快照二进制格式和原始父承诺，由冻结 p84 ABI 求解、检查和解码结果。发布允许复用完整输入相同且已由求解器验证的证明帧。历史读每次重新取回、解压并重算承诺，只有完整上下文相同时才复用数学检查的结果。每条历史的审计从外部给定的头开始，每批最多读取 32 版，直到固定创世边界。逐版核验根、父链和范围，单次审计数学缓存容量为 256 个上下文。普通点读与数学认证查看分别计时。

PostgreSQL 压缩快照使用原有快速编码与证明引用，单遍审计解析压缩对象及证明引用，按完整上下文复用。PhyDB 使用正式 Format-83 布局与原始公开接口。两类承诺编码各自匹配可信根。两个外部库与 PostgreSQL 快照采用相同的 flat-snapshot 逻辑承诺。此范围验证归档完整历史，未把签名裁剪和多写者竞争纳入外部对照。

""")
    rows = []
    for work in SIZE:
        for backend in SYSTEMS:
            group = arms["C",work,backend]
            rows.append([work,SYSTEMS[backend],fmt(med(group,"publish_versions_s"),2),
                         quantiles(group,"publish"),quantiles(group,"history"),
                         fmt(audit_ms(group,256))])
    lines.append(table(["负载","后端","发布版/s","发布 P50/P95/P99 ms",
                        "认证历史读 P50/P95/P99 ms","全链认证 ms"],rows))
    lines.append("### 八客户端混合负载\n")
    rows = []
    for backend in SYSTEMS:
        group = arms["C","mixed",backend]
        rows.append([SYSTEMS[backend],fmt(combined(group,"publish")/30,2),
                     quantiles(group,"publish"),quantiles(group,"history"),quantiles(group,"solve"),
                     "/".join(str(int(combined(group,role))) for role in ("publish","history","solve")),
                     fmt(median(sum(a["ms"] for a in run["audits"]) for run in group))])
    lines.append(table(["后端","完成发布版/s","发布 P50/P95/P99 ms",
                        "历史读 P50/P95/P99 ms","求解 P50/P95/P99 ms","每轮请求数 发布/读/求解",
                        "混合结束整链认证 ms"],rows))
    memory = [[SYSTEMS[b],fmt(med(arms["C","mixed",b],"memory","peak_server_pss_kib")/1024,1),
               fmt(med(arms["C","mixed",b],"memory","peak_client_pss_kib")/1024,1)] for b in SYSTEMS]
    lines.append(table(["后端","混合峰值服务端 PSS MiB","混合峰值客户端 PSS MiB"],memory))
    lines.append("### 数学证明复用与消融\n")
    rows = []
    for backend in ("immudb","opengauss","pgsnapshot"):
        for work in SIZE:
            group=arms["C",work,backend]
            before=audit_ms(group,0)
            checks=median(sum(r["contexts_checked"] for r in run["audits"]
                              if r["cache_limit_requested"]==256) for run in group)
            reused=median(sum(r["cache_hits"] for r in run["audits"]
                              if r["cache_limit_requested"]==256) for run in group)
            rows.append([SYSTEMS[backend],work,int(checks),int(reused),fmt(audit_ms(group,256)),
                         fmt(before) if before is not None else "—"])
    lines.append(table(["后端","负载","实做上下文检查","上下文命中","有缓存 ms","无缓存 ms"],rows))
    lines.append("""无缓存消融在有缓存之后执行，仍重读数据并重复数学检查。PhyDB 1.15 只执行正式接口，保留原有缓存。两条归档波束历史的已知根均核对通过。合成和波束负载的逐版本读取目标值已与其他所有后端和轮次交叉对齐。改写证书并重新承诺、错误可信根和追加非法压缩字节都被共同验证器拒绝。

### 存储、日志与采样峰值内存

数据库文件大小采用引擎报告的数据库范围。SQL 表相关空间含索引及 TOAST，openGauss 还含历史表和全局链。immudb 文件大小含值日志、事务头及提交索引、原生认证树与索引。测量结束后对 15 个正式 immudb 数据库同步刷新索引，复核事务头未变。表内 immudb 数据库文件大小和索引大小使用刷新后的文件口径，计时及写入成本保留原测量。SQL WAL 列为本阶段 LSN 增量，immudb 事务与提交文件增长单列。轮内预分配日志、分关系空间、逻辑载荷与客户端 PSS 明细保存在原始 JSON 和逐请求 CSV。

""")
    sizes = []
    for work in SIZE:
        for backend in SYSTEMS:
            group=arms["C",work,backend]
            if backend=="immudb":
                layout_bytes=bytes_format(median(flushed[r["db"]]["after"]["index_file_bytes"] for r in group))
                file_sizes=[flushed[r["db"]]["after"]["database_files_bytes"] for r in group]
                relation="—"
                wal="—"
                persist=[bytes_format(med(group,"write_cost",k)) for k in
                         ("tx_commit_file_bytes","value_file_bytes","merkle_file_bytes")]
            else:
                file_sizes=[r["after"]["database_files_bytes"] for r in group]
                relation=bytes_format(med(group,"after","total_bytes"))
                layout_bytes=bytes_format(med(group,"after","index_main_bytes"))
                wal=bytes_format(med(group,"write_cost","wal_lsn_bytes"))
                persist=["—"]*3
            sizes.append([work,SYSTEMS[backend],bytes_format(median(file_sizes)),
                          bytes_format(median(n-r["before"]["database_files_bytes"]
                                              for n,r in zip(file_sizes,group))),relation,layout_bytes,wal," / ".join(persist),
                          fmt(med(group,"memory","peak_server_pss_kib")/1024,1),
                          fmt(med(group,"memory","peak_client_pss_kib")/1024,1)])
    lines.append(table(["负载","后端","数据库文件 B","写后文件增量 B","SQL 关系 B","索引 B","SQL WAL B",
                        "immudb 事务提交 / 值 / 认证树 B","服务端峰值 PSS MiB","客户端峰值 PSS MiB"],sizes))
    logical = []
    for work in SIZE:
        p=out/f"{arms['A',work,'pgsnapshot'][0]['db']}.csv"
        with p.open() as stream:
            rows=[r for r in csv.DictReader(stream) if r["role"]=="write"]
        logical.append([work,sum(int(r["logical_bytes"]) for r in rows),
                        sum(int(r["compressed_bytes"]) for r in rows)])
    lines.append(table(["同输入载荷","平面逻辑证据 B","压缩证据 B"],logical))
    lines.append("### 固定模型与链长的复用率实验\n")
    lines.append("另取同一组 6 个合成模型，每条 37 版。只改变每条历史的成本上下文数，固定模型、约束、链长和调用方式。三种配置独立重放，三轮轮换。")
    rows = []
    for rate in (1,9,37):
        for backend in SYSTEMS:
            arm = [r for g in sweep for r in g["runs"]
                   if r["backend"]==backend and r["distinct_contexts_per_model"]==rate]
            need(len(arm)==3 and all(sum(a["versions"] for a in r["audits"])==222 for r in arm),
                 "incomplete controlled reuse audit")
            rows.append([rate,f"{100*(37-rate)/37:.2f}%",SYSTEMS[backend],
                         fmt(median(sum(a["ms"] for a in r["audits"]) for r in arm))])
    lines.append(table(["每模型不同上下文数","可复用历史比例","后端","222 版认证 ms"],rows))
    lines.append("### 逐轮对照的结论\n")
    for work in SIZE:
        ph=arms["C",work,"phydb115"]
        speed=med(ph,"publish_versions_s")
        audit_phy=audit_ms(ph,256)
        order=sorted(SYSTEMS,key=lambda b:med(arms["C",work,b],"publish_versions_s"),reverse=True)
        fastest=order[0]
        wname={"synthetic":"222 版合成","beam":"3,602 版波束"}[work]
        other=min((b for b in SYSTEMS if b!="phydb115"),key=lambda b:audit_ms(arms["C",work,b],256))
        other_audit=audit_ms(arms["C",work,other],256)
        direction = (f"相对最快的其他对照 {SYSTEMS[other]}，审计节省 {100*(1-audit_phy/other_audit):.2f}%。"
                     if audit_phy <= other_audit else
                     f"相对最快的其他对照 {SYSTEMS[other]}，审计耗时高 {100*(audit_phy/other_audit-1):.2f}%。")
        lines.append(f"- {wname}负载的最快发布路径为 **{SYSTEMS[fastest]}**，"
                     f"中位吞吐 {fmt(med(arms['C',work,fastest],'publish_versions_s'),2)} 版/s。"
                     f"PhyDB 为 {fmt(speed,2)} 版/s，整链认证 {fmt(audit_phy)} ms。{direction}\n")
    leader=min(SYSTEMS,key=lambda b:med(arms["C","mixed",b],"requests","history","p95"))
    mix_phy=med(arms["C","mixed","phydb115"],"requests","history","p95")
    lines.append(f"- 混合历史读 P95 最低的是 **{SYSTEMS[leader]}**，"
                 f"耗时 {fmt(med(arms['C','mixed',leader],'requests','history','p95'))} ms。"
                 f"PhyDB 为 {fmt(mix_phy)} ms。这是限速八客户端结果。\n")
    comparisons=[]
    for work in (*SIZE,"mixed"):
        ours=arms["C",work,"phydb115"]
        for b in SYSTEMS:
            if b=="phydb115":
                continue
            other=arms["C",work,b]
            hist=sum(a["requests"]["history"]["p95"] < c["requests"]["history"]["p95"]
                     for a,c in zip(ours,other))
            if work=="mixed":
                publish=sum(a["requests"]["publish"]["p95"] < c["requests"]["publish"]["p95"]
                            for a,c in zip(ours,other))
                mode="发布 P95"
            else:
                publish=sum(a["publish_versions_s"] > c["publish_versions_s"] for a,c in zip(ours,other))
                mode="发布吞吐"
            comparisons.append([work,SYSTEMS[b],mode,f"{publish}/3",f"{hist}/3"])
    lines.append(table(["负载","对手","发布比较口径","PhyDB 发布领先轮次","PhyDB 历史读 P95 领先轮次"],
                       comparisons))
    lines.append("""
## 可复核材料

- [runs.json](runs.json) 提供逐轮原始结果和资源样本。[数据库配置](CONFIGURATIONS.json) 与 [immudb 同步刷新后的文件清单](immudb-storage-after-index-flush.json) 单独留存。
- 各数据库实例的同名 CSV 保存逐请求端到端测量、历史根、数学目标值和可用的证明缓存命中标记。
- [fixture-heads.json](fixture-heads.json)、二进制证据和 [binary-rejection.json](binary-rejection.json) 支持复核、原始输入校验及拒绝结果。受控复用率原始结果见 [sweep-runs.json](../final-fbsweep/sweep-runs.json)。
- 冻结构建在运行前后均执行哈希核对，日志见 [运行前](external-final/binaries.log) 和 [运行后](frozen-binaries-after.log)。旧两小时结果维持原始适用版本。
""")
    return "\n".join(lines)


def main(out, sweep_path):
    result = json.loads((out / "runs.json").read_bytes())
    need(not result["smoke"] and len(result["rounds"])==3, "not a completed three-round formal run")
    need((out/"frozen-binaries-after.log").exists(),"missing frozen-build integrity result")
    arms,hits = by_key(result)
    validate_csv(out,arms,hits)
    sweep = json.loads((sweep_path/"sweep-runs.json").read_bytes())
    need(len(sweep)==3 and all(len(group["runs"])==12 for group in sweep), "incomplete audit sweep")
    need((sweep_path/"frozen-binaries-after.log").exists(), "missing audit sweep integrity log")
    flushed = json.loads((out/"immudb-storage-after-index-flush.json").read_bytes())
    need(len(flushed)==15 and all(r["after"]["index_file_bytes"] >= r["before"]["index_file_bytes"]
                                 for r in flushed.values()), "missing synchronized immudb index accounting")
    (out/"REPORT_CN.md").write_text(report(out,arms,sweep,flushed),encoding="utf-8")
    configs = [{k:r[k] for k in ("db","phase","workload","backend","settings","version","extensions","revision")
                if k in r} for g in result["rounds"] for r in g["runs"]]
    (out/"CONFIGURATIONS.json").write_text(json.dumps(configs,indent=2)+"\n",encoding="utf-8")
    (out/"validated-summary.json").write_text(json.dumps({
        "rounds":len(result["rounds"]),"rows":sum(len(g["runs"]) for g in result["rounds"]),
        "controlled_reuse_sweep_rows":36,
        "verified_paired_histories":{"synthetic":222,"beam":3602},
        "external_proof_cache_request_counts":[{"workload":w,"backend":b,"role":r,"hit":h=="True","count":v}
                                               for (w,b,r,h),v in sorted(hits.items())]
    },indent=2)+"\n",encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]),Path(sys.argv[2]))
