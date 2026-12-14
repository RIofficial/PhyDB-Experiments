#!/usr/bin/env python3
"""Validate archived raw samples and render the local Gate 5 benchmark report."""

from collections import Counter
import gzip
import json
import math
from pathlib import Path
from statistics import median
import sys

from compare_native import exhaustive_minimum
from flow_baseline import verify_certificate
from workloads import REGIMES


METHODS = ('phydb_zlib', 'phydb_raw', 'snapshot')
LABELS = {'phydb_zlib': 'PhyDB zlib', 'phydb_raw': 'PhyDB raw', 'snapshot': 'PG 全快照'}


def percentile(values, p):
    ordered = sorted(values)
    position = (len(ordered) - 1) * p
    index = int(position)
    return ordered[index] + (position - index) * (ordered[min(index + 1, len(ordered) - 1)] - ordered[index])


def p50_p95(values):
    if not values:
        return '—'
    if median(values) != percentile(values, 0.5):
        # The two arithmetic paths can differ at floating-point precision.
        assert abs(median(values) - percentile(values, 0.5)) < 1e-8
    return f'{median(values):.3f} / {percentile(values, 0.95):.3f}'


def mib(value):
    return f'{value / 1048576:.3f}'


def table(lines, headings, rows):
    lines.append('| ' + ' | '.join(headings) + ' |')
    lines.append('| ' + ' | '.join(['---'] * len(headings)) + ' |')
    lines.extend('| ' + ' | '.join(map(str, row)) + ' |' for row in rows)
    lines.append('')


def read_results(base):
    def load(name):
        return json.loads((base / f'{name}.json').read_text(encoding='utf-8'))

    queries = load('solver-inputs')
    solver = load('solver-samples')
    with gzip.open(base / 'solver-certificates.jsonl.gz', 'rt', encoding='utf-8') as certs:
        certificates = [json.loads(line) for line in certs]
    assert len(solver) == len(certificates) == len(queries)
    for i, (spec, row, cert) in enumerate(zip(queries, solver, certificates)):
        assert i == row['i'] == cert['i'] and spec['group'] == row['group'] and spec['box'] == row['box']
        packet = bytes.fromhex(cert['ortools'])
        expected = row['objective']
        assert len(packet) == row['ortools']['packet_bytes'] and verify_certificate(spec['vectors'], packet) == expected
        assert row['phydb_postgresql']['packet_bytes'] == row['phydb_c']['packet_bytes'] == len(cert['phydb']) * 8
        assert row['phydb_postgresql']['objective'] == row['phydb_c']['objective'] == expected
        if row['sql_exhaustive'] is not None:
            assert row['sql_exhaustive']['objective'] == exhaustive_minimum(spec['vectors']) == expected

    series = load('serial-runs')
    publishes = load('publication-samples')
    input_histories = {case['id']: case for case in load('history-inputs')}
    counts = Counter((row['method'], row['id']) for row in publishes)
    for run in series:
        case = input_histories[run['id']]
        assert run['rows'] == run['audit_count'] == counts[run['method'],run['id']] == len(case['versions'])
        selected = [row for row in publishes if (row['method'],row['id']) == (run['method'],run['id'])]
        assert [row['root'] for row in selected] == run['roots']
        assert [row['regime'] for row in selected] == [entry['regime'] for entry in case['versions']]
    assert sum(counts.values()) == sum(run['rows'] for run in series)

    by_method = {method: {entry['id']: entry for entry in series if entry['method'] == method} for method in METHODS}
    for model_id in input_histories:
        assert by_method['phydb_raw'][model_id]['roots'] == by_method['phydb_zlib'][model_id]['roots']
        values = [[[header[0] for header in sample] for sample in by_method[method][model_id]['sample_headers']]
                  for method in METHODS]
        assert all(value == values[0] for value in values)

    result = {name: load(name) for name in ('environment','storage-pre-prune','storage-post-prune',
                                            'prune-results','recovery-results','cold-warm-results','concurrent-results')}
    for row in result['concurrent-results']:
        times = [t for writer in row['writers'] for t in writer['publish_ms']]
        assert len(times) == row['commits'] and row['clients'] == len(row['writers'])
        assert math.isclose(1000 * len(times) / row['wall_ms'], row['commit_per_second'])
    for row in result['prune-results']:
        source = by_method[row['method']][row['id']]
        assert row['head'] == source['roots'][-1]
        assert row['removed_versions'] + row['retained'] == source['rows']
        assert row['actual_earliest'] == source['rows'] - row['window']
    recovered = {(row['group'], row['method']): row for row in result['recovery-results']}
    for group in {row['group'] for row in recovered.values()}:
        assert recovered[group, 'phydb_zlib']['committed_root'] == recovered[group, 'phydb_raw']['committed_root']
        assert len({recovered[group, method]['header'][0] for method in METHODS}) == 1

    return result | {'solver': solver, 'series': series, 'publishes': publishes}


def render(base, data):
    solvers = data['solver']
    series = data['series']
    publishes = data['publishes']
    concurrent = {r['method']: r for r in data['concurrent-results']}
    storage = data['storage-pre-prune']
    saved = {method: [r for r in publishes if r['method'] == method] for method in METHODS}
    by_method = {method: [r for r in series if r['method'] == method] for method in METHODS}
    env = data['environment']
    serial_p50 = {method: median(row['ms'] for row in samples) for method, samples in saved.items()}
    serial_rate = {method: 1000 * len(samples) / sum(row['ms'] for row in samples) for method, samples in saved.items()}
    lines = ['# PhyDB Gate 5 本地实测', '',
             f'在 PostgreSQL 18.7 的 WSL2 私有集群上完成 {len(solvers)} 例求解对照、'
             f'{len(publishes)} 次串行持久化发布和 {sum(r["commits"] for r in concurrent.values())} 次四客户端并发提交。'
             f'{len(data["recovery-results"])} 次隔离后端崩溃均恢复了已提交根并完成数学审计。', '',
             f'PhyDB zlib 串行提交 P50 为 {serial_p50["phydb_zlib"]:.3f} ms，PG 全快照为 {serial_p50["snapshot"]:.3f} ms。'
             f'两者串行吞吐分别为 {serial_rate["phydb_zlib"]:.1f} 和 {serial_rate["snapshot"]:.1f} 版本/s，'
             f'表、索引及 TOAST 占用为 {mib(storage["phydb_zlib"]["total_bytes"])} 和 {mib(storage["snapshot"]["total_bytes"])} MiB。'
             'P50 体现单次提交的中位延迟，吞吐使用所有提交的总耗时。', '',
             '输入是冻结后生成的合成有限域模型，分组、随机种子与逐条输入一并归档。'
             '发布与恢复测试启用 `fsync`、`synchronous_commit` 和 `full_page_writes`，使用 PostgreSQL Read Committed。'
             '三种存储路线逐版本接收相同数据，保持全查询证书、版本根绑定和预期 HEAD 的事务发布。', '',
             '## 独立求解和证明', '',
             f'OR-Tools {env["ortools"]} 运行独立阈值图编译器和 `SimpleMaxFlow`。'
             '可行解通过流容量、流守恒、切割等式和物理见证复核。无解由硬约束路径证明。'
             '本地 SQL 基线枚举小模型的全部秩组合并复算。P50/P95 单位为 ms。', '']
    groups = sorted({row['group'] for row in solvers})
    for_baseline = []
    for g in groups:
        rows = [r for r in solvers if r['group'] == g]
        for_baseline.append((g, len(rows), sum(r['objective'] == -1 for r in rows),
            p50_p95([r['ortools']['total_ms'] for r in rows]),
            p50_p95([r['phydb_c']['solve_ms'] + r['phydb_c']['verify_ms'] for r in rows]),
            p50_p95([r['phydb_postgresql']['ms'] for r in rows]),
            p50_p95([r['sql_exhaustive']['solve_ms'] + r['sql_exhaustive']['verify_ms'] for r in rows
                      if r['sql_exhaustive'] is not None])))
    table(lines, ('拓扑组','查询数','无解','OR-Tools 全链路','PhyDB C ABI 求解+复验','PhyDB SQL 往返+复验','PG 枚举+复算'), for_baseline)

    lines.extend(['OR-Tools 全链路计入 Python 图编译、加载、求解、证明序列化和独立核验。'
                  'PhyDB C ABI 计入内核求解和显式验证，Python 参数和缓冲区已准备好。'
                  'PhyDB SQL 额外计入客户端往返。下表复用同一份已编译的弧数组，'
                  '列出确有非空流图且可行的用例的分阶段 P50。', ''])
    rows = []
    for g in groups:
        flow = [r['ortools'] for r in solvers if r['group'] == g and r['ortools']['cut81_same_graph_ms'] is not None]
        rows.append((g, len(flow), f'{median([v["compile_ms"] for v in flow]):.3f}',
                     f'{median([v["ortools_load_ms"] for v in flow]):.3f}', f'{median([v["ortools_solve_ms"] for v in flow]):.3f}',
                     f'{median([v["cut81_same_graph_ms"] for v in flow]):.3f}'))
    table(lines, ('拓扑组','有效流图','Python 编图','OR-Tools 加载弧','OR-Tools 求解','cut81 建残量图+求解'), rows)

    lines.extend(['## 发布吞吐与存储', '',
                  'PG 全快照用普通持久关系、每版本完整代价及自包含证明、SHA-256 连续版本根、行锁和同步提交。'
                  'PhyDB 在认证锚点允许时传递证书，其余查询生成自包含证明。两种路线均在发布时校验证书，'
                  '可基于调用方保管的根审计全部版本。把版本目录和根定义绑定到各自实现，'
                  '用目标值和验签结果对照正确性。', '',
                  '串行发布计时从同一常驻客户端提交 SQL 到收齐根。WAL 取每条序列前后 LSN 差值，'
                  '计入全页写入及数据库日志开销。存储取本轮串行发布后的主表、索引与 TOAST 总大小。', ''])
    rows = []
    for method in METHODS:
        elapsed = [row['ms'] for row in saved[method]]
        run = by_method[method]
        s = storage[method]
        rows.append((LABELS[method], len(elapsed), p50_p95(elapsed), f'{1000 * len(elapsed) / sum(elapsed):.1f}',
                     mib(sum(r['wal_bytes'] for r in run)), mib(s['total_bytes']), mib(s['main_index_bytes']), mib(s['toast_bytes']),
                     f'{max(r["peak_backend_memory_kib"]["VmHWM"] for r in run) / 1024:.1f}'))
    table(lines, ('实现','提交数','P50/P95 ms','串行版本/s','WAL MiB','总占用 MiB','主索引 MiB','TOAST MiB','每后端峰值 MiB'), rows)

    rows = []
    for regime in REGIMES:
        metrics = []
        ratios = []
        for method in METHODS:
            subset = [row for row in saved[method] if row['regime'] == regime]
            metrics.append(p50_p95([r['ms'] for r in subset]))
            if method != 'snapshot':
                ratios.append(f'{sum(r["transfers"] for r in subset)}/{3 * len(subset)}')
        rows.append((regime, *metrics, *ratios))
    table(lines, ('更新模式','PhyDB zlib ms','PhyDB raw ms','PG 全快照 ms','zlib 传递/总查询','raw 传递/总查询'), rows)

    rows = []
    for method in METHODS:
        concurrent_result = concurrent[method]
        run = by_method[method]
        rows.append((LABELS[method], concurrent_result['commits'], f'{concurrent_result["commit_per_second"]:.1f}',
                     p50_p95([ms for w in concurrent_result['writers'] for ms in w['publish_ms']]),
                     p50_p95([ms for r in run for ms in r['read_ms']]), p50_p95([r['audit_ms'] for r in run]),
                     storage[method]['raw_stored_certificate_bytes']))
    table(lines, ('实现','并发提交数','四客户端版本/s','并发发布 P50/P95 ms','读历史并复验整包 P50/P95 ms',
                  '37 版全数学审计 P50/P95 ms','已存证书原始字节'), rows)
    lines.extend(['并发阶段四个客户端各写一个模型，吞吐分母是放行至最后提交确认的实际墙钟时间。'
                  '每后端峰值来自 Linux `VmHWM`，可包含共享缓冲映射。已存证书字节按物理证书条目计数，'
                  'PhyDB 对相同证书去重，全快照保存每版本证书。另有实际编码长度和逐表空间记录。', '',
                  '## 检查点、裁剪及恢复', '',
                  '外部检查点审计包含只读导出、独立证书验证及进程启动。裁剪计时包含服务器签名校验、数学复验、'
                  '追踪活对象和提交。裁剪后读取的是剩余链。堆空间与 TOAST 按实际文件尺寸记录。', ''])
    table(lines, ('实现','拓扑','剩余版本','删除对象','外部审计 ms','签名 ms','裁剪提交 ms','保留链审计 ms','裁剪 WAL KiB'),
          [(LABELS[r['method']],r['group'],r['retained'],r['removed_objects'],f'{r["external_audit_incl_process_ms"]:.3f}',
            f'{r["sign_ms"]:.3f}',f'{r["prune_commit_ms"]:.3f}',f'{r["retained_math_audit_ms"]:.3f}',f'{r["wal_bytes"]/1024:.1f}')
           for r in data['prune-results']])
    cold = {(q['method'], q['group']): q for q in data['cold-warm-results']}
    table(lines, ('实现','拓扑','SIGKILL 到可用 ms','恢复后两版审计 ms','正常重启 ms','新连接首次已验读 ms','热连接已验读 P50 ms'),
          [(LABELS[r['method']],r['group'],f'{r["sigkill_to_ready_ms"]:.1f}',f'{r["recovered_full_audit_ms"]:.3f}',
            f'{cold[r["method"],r["group"]]["clean_restart_ms"]:.1f}',
            f'{cold[r["method"],r["group"]]["fresh_connection_plus_first_verified_read_ms"]:.3f}',
            f'{median(cold[r["method"],r["group"]]["warm_verified_read_ms"]):.3f}') for r in data['recovery-results']])
    lines.extend(['恢复从向隔离 PostgreSQL 客户端后端发送 `SIGKILL` 开始，结束于观察到 WAL 重放且主库可连接。'
                  '每实现每拓扑各测一次。正常重启保留 WSL 的操作系统页缓存。'
                  '已测的是合成工作负载、本机文件系统和短事务，真实 PHY 捕获、多机故障、断电以及长期压力仍待实测。', '',
                  '## 复现记录', '',
                  '- `solver-inputs.json`、`solver-samples.json`、`solver-certificates.jsonl.gz` 保存完整输入、检验结果和证书。',
                  '- `history-inputs.json`、`publication-samples.json`、`serial-runs.json` 和 `concurrent-results.json` 保存版本级耗时和完整根。',
                  '- `storage-pre-prune.json`、`storage-post-prune.json`、`prune-results.json`、`cold-warm-results.json` 及 `recovery-results.json` 保存观察值。',
                  '- `integration/setup-gate5.sh` 和 `integration/gate5.sh` 复现二进制依赖、数据库与实验。',
                  '- [OR-Tools SimpleMaxFlow API](https://developers.google.com/optimization/flow/maxflow) · [Psycopg 连接事务说明](https://www.psycopg.org/psycopg3/docs/basic/transactions.html)', ''])
    (base / 'RESULTS.md').write_text('\n'.join(lines), encoding='utf-8')


if __name__ == '__main__':
    logdir = Path(sys.argv[1])
    result = read_results(logdir)
    render(logdir, result)
    print(f"Validated {len(result['solver'])} external proof records and {len(result['publishes'])} committed samples")
