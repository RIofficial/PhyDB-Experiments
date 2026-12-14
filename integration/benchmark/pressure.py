#!/usr/bin/env python3
"""Measure certified batch limits and concurrent workloads on a disposable local cluster."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import platform
from threading import Barrier, Event, Lock
from time import monotonic, sleep
from uuid import UUID

import numpy as np
import psycopg

from compare_native import witness_cost
from evaluate import DEFAULT_DRIFT, make_query, ring_dp
from run import PUBLISH, ZERO, connect, measure, sql_certified, stats, wal_position, write_json


BATCH = '''SELECT query_index, objective, ranks, 8 * cardinality(packet)
           FROM phydb_solve_batch(''' + ','.join(['%s::bigint[]'] * 8) + ')'
HISTORICAL = 'SELECT phydb_evidence.result_at(%s,%s,%s)'
AUDIT = 'SELECT phydb_evidence.audit(%s,%s,0)'
TARGET_RATES_HZ = {'solve': 5, 'history': 2, 'publish': 1}


def ensure_cluster(conn, data):
    assert data.name == 'data' and data.parent.name.startswith('pg-pressure.')
    assert data.stat().st_uid == os.getuid() != 0
    assert Path(os.environ['PGHOST']).resolve() == data.parent
    assert conn.execute('SHOW data_directory').fetchone()[0] == str(data)
    assert conn.execute('SHOW listen_addresses').fetchone()[0] == ''
    for setting in ('synchronous_commit', 'fsync', 'full_page_writes'):
        assert conn.execute(f'SHOW {setting}').fetchone()[0] == 'on', setting


def backend_memory(conn):
    pid = conn.info.backend_pid
    return {key: int(value.split()[0]) for key, value in
            (line.split(':', 1) for line in Path(f'/proc/{pid}/status').read_text().splitlines())
            if key in ('VmRSS', 'VmHWM', 'RssAnon')}


def temp_io(conn):
    conn.execute('SELECT pg_stat_force_next_flush()')
    return conn.execute('SELECT temp_files, temp_bytes FROM pg_stat_database WHERE datname=current_database()').fetchone()


def all_limits_case():
    n, width = 1024, 8
    positions = list(range(width))
    unary = [3 * abs(rank - ((i * 29 + i // 7) % width)) + (i + rank * 5) % 3
             for i in range(n) for rank in positions]
    edges = [value for i in range(1, n) for value in ((i - 1) // 2, i, 3, 2)]
    query = [list(range(0, n * width + 1, width)), positions * n, unary, edges, [0] * n, [7] * n]
    boxes = [([2 if mask & (1 << (i % 6)) else 0 for i in range(n)],
              [7 if mask & (1 << (i % 6)) else 5 for i in range(n)]) for mask in range(64)]
    return query, boxes


def tree_optimum(query):
    offsets, labels, costs, edges, lower, upper = query
    n, width = len(lower), offsets[1]
    ranks = np.arange(width)
    distance = np.abs(ranks[:, None] - ranks[None, :])
    impossible = 10**10
    transition = np.where(distance <= edges[2], distance * edges[3], impossible)
    assert labels == list(range(width)) * n
    allowed = (ranks >= np.asarray(lower)[:, None]) & (ranks <= np.asarray(upper)[:, None])
    messages = np.where(allowed, np.asarray(costs).reshape(n, width), impossible)
    for child in range(n - 1, 0, -1):
        parent = (child - 1) // 2
        assert edges[(child - 1) * 4:child * 4] == [parent, child, 3, 2]
        messages[parent] += (transition + messages[child]).min(axis=1)
    result = int(messages[0].min())
    assert result < impossible
    return result


def batch_limits(out):
    query, boxes = all_limits_case()
    lo = [rank for lower, _ in boxes for rank in lower]
    hi = [rank for _, upper in boxes for rank in upper]
    inputs = [query, *([*query[:4], lower, upper] for lower, upper in boxes)]
    expect = [tree_optimum(q) for q in inputs]
    write_json(out / 'limit-input.json', {'query': query, 'restricted_lower': lo, 'restricted_upper': hi,
                                        'expected_objectives': expect})
    runs = []
    for work_mem in ('64kB', '4MB', '64MB'):
        with connect() as conn:
            conn.execute("SELECT set_config('work_mem', %s, false)", [work_mem])
            before_temp = temp_io(conn)
            before_memory = backend_memory(conn)
            elapsed, rows = measure(lambda: conn.execute(BATCH, [*query, lo, hi]).fetchall())
            after_memory = backend_memory(conn)
            after_temp = temp_io(conn)
        assert len(rows) == len(expect) == 65
        for i, (index, value, witness, packet_bytes) in enumerate(sorted(rows)):
            assert index == i and value == expect[i] == witness_cost(inputs[i], witness) and packet_bytes > 0
        runs.append({'work_mem': work_mem, 'ms': elapsed, 'backend_before_kib': before_memory,
                     'backend_after_kib': after_memory, 'packets_bytes': sum(row[3] for row in rows),
                     'temp_files': after_temp[0] - before_temp[0], 'temp_bytes': after_temp[1] - before_temp[1]})

    model = UUID(int=1701)
    with connect() as conn:
        wal_before = wal_position(conn)
        before_memory = backend_memory(conn)
        elapsed, root = measure(lambda: conn.execute(PUBLISH, [model, ZERO, *query, lo, hi, True]).fetchone()[0])
        publish = {'root': root.hex(), 'ms': elapsed, 'backend_before_kib': before_memory,
                   'backend_after_kib': backend_memory(conn), 'wal_bytes': wal_position(conn) - wal_before}
    with connect() as conn:
        before_memory = backend_memory(conn)
        elapsed, versions = measure(lambda: conn.execute(AUDIT, [model, root]).fetchone()[0])
        read_indexes = (0, 32, 64)
        assert versions == 1
        for i in read_indexes:
            value, *witness = conn.execute(HISTORICAL, [model, root, i]).fetchone()[0]
            assert value == expect[i] == witness_cost(inputs[i], witness)
        publish['audit_ms'] = elapsed
        publish['audit_versions'] = versions
        publish['audit_backend_before_kib'] = before_memory
        publish['audit_and_reads_backend_after_kib'] = backend_memory(conn)
        publish['historical_queries_checked'] = read_indexes
    write_json(out / 'limit-results.json', {'variables': len(query[4]), 'labels': len(query[1]),
                                          'queries': len(expect), 'batch': runs, 'publication': publish})
    print(f'{len(expect)} queries at {len(query[4])} variables passed with all three work_mem settings and evidence audit')


@dataclass(frozen=True)
class Scenario:
    sheet: str
    query: list
    restricted: list
    expected: tuple


def phy_scenarios(data):
    tx = data['tx_degrees']
    scans = sorted((scan for scan in data['maps'] if scan['split'] == 'held_out'),
                   key=lambda scan: scan['receiver_location'])[:8]
    assert len(scans) == len({scan['receiver_location'] for scan in scans}) == 8
    scenarios = []
    for scan in scans:
        query = make_query(tx, scan['power_db'], DEFAULT_DRIFT)
        n = len(query[4])
        restricted = [[tx.index(-30)] * n, [tx.index(30)] * n]
        objectives = ring_dp(query)[0], ring_dp([*query[:4], *restricted])[0]
        scenarios.append(Scenario(scan['source_sheet'], query, restricted, objectives))
    return scenarios


def publish_version(conn, model, previous, scenario):
    return conn.execute(PUBLISH, [model, previous, *scenario.query, *scenario.restricted, True]).fetchone()[0]


def soak_operation(cases, models, histories, lock, role, worker, conn, step):
    if role == 'solve':
        scenario = cases[(worker + step) % len(cases)]
        result, _ = sql_certified(conn, scenario.query)
        assert result['objective'] == scenario.expected[0]
        return {'sheet': scenario.sheet, 'objective': result['objective'], 'packet_bytes': result['packet_bytes']}

    with lock:
        history = histories[worker]
        version = len(history) - 1 if role == 'publish' else (step * 17) % len(history)
        root, scenario = history[version]
    if role == 'publish':
        scenario = cases[(step * 3 + worker * 5 + 1) % len(cases)]
        root = publish_version(conn, models[worker], root, scenario)
        with lock:
            history.append((root, scenario))
        return {'version': version + 1, 'sheet': scenario.sheet, 'root': root.hex()}

    query_index = step % 2
    value, *ranks = conn.execute(HISTORICAL, [models[worker], root, query_index]).fetchone()[0]
    query = scenario.query if query_index == 0 else [*scenario.query[:4], *scenario.restricted]
    assert value == scenario.expected[query_index] == witness_cost(query, ranks)
    return {'version': version, 'sheet': scenario.sheet, 'root': root.hex(), 'query_index': query_index,
            'objective': value}


def soak_worker(role, worker, args, barrier, failure, get_start, action):
    try:
        with connect() as conn, (args.out / f'{role}-{worker}.jsonl').open('w', encoding='utf-8') as archive:
            before = backend_memory(conn)
            barrier.wait()
            start = get_start()
            interval = 1 / TARGET_RATES_HZ[role]
            next_call = start
            next_sample = start
            latency = []
            samples = []
            while not failure.is_set():
                sleep(max(0, next_call - monotonic()))
                now = monotonic()
                if now >= start + args.seconds or failure.is_set():
                    break
                ms, fields = measure(lambda: action(conn, len(latency)))
                latency.append(ms)
                row = {'started_sec': now - start, 'latency_ms': ms, **fields}
                if now >= next_sample:
                    sample = backend_memory(conn)
                    samples.append(sample)
                    row['backend_kib'] = sample
                    next_sample = now + 5
                archive.write(json.dumps(row) + '\n')
                next_call = now + interval
            after = backend_memory(conn)
            return {'role': role, 'worker': worker, 'pid': conn.info.backend_pid, 'latency': latency,
                    'baseline_kib': before, 'end_kib': after,
                    'sampled_anon_max_kib': max((s['RssAnon'] for s in samples), default=after['RssAnon'])}
    except BaseException:
        failure.set()
        barrier.abort()
        raise


def soak(args, control, scenarios, measurements_sha256):
    lock = Lock()
    models = [UUID(int=1702), UUID(int=1703)]
    histories = [[(publish_version(control, model, ZERO, scenarios[i]), scenarios[i])] for i, model in enumerate(models)]
    write_json(args.out / 'soak-genesis.json', [{'model': str(model), 'root': history[0][0].hex(), 'sheet': history[0][1].sheet}
                                              for model, history in zip(models, histories, strict=True)])
    clients = [(role, i) for role, count in (('solve', 4), ('history', 2), ('publish', 2)) for i in range(count)]
    failure = Event()
    start = None

    def mark_start():
        nonlocal start
        start = monotonic()

    barrier = Barrier(len(clients) + 1, action=mark_start, timeout=20)
    before_wal = wal_position(control)
    print(f'Starting {args.seconds}s at configured per-client rates {TARGET_RATES_HZ}, {len(clients)} clients')
    perform = partial(soak_operation, scenarios, models, histories, lock)
    with ThreadPoolExecutor(max_workers=len(clients)) as pool:
        futures = [pool.submit(soak_worker, role, worker, args, barrier, failure, lambda: start,
                               partial(perform, role, worker))
                   for role, worker in clients]
        try:
            barrier.wait()
        except Exception:
            # Report the worker failure first when a startup error broke the barrier.
            for future in futures:
                if future.done() and future.exception() is not None:
                    future.result()
            raise
        workers = [future.result() for future in futures]

    duration = monotonic() - start
    wal_bytes = wal_position(control) - before_wal
    operations = {}
    for role in TARGET_RATES_HZ:
        elapsed = [ms for worker in workers if worker['role'] == role for ms in worker['latency']]
        assert elapsed
        operations[role] = {'latency_ms': stats(elapsed), 'completed_per_second': len(elapsed) / duration}
    for worker in workers:
        worker['latency_ms'] = stats(worker.pop('latency'))
        assert worker['latency_ms'] is not None

    audits = []
    for model, history in zip(models, histories, strict=True):
        head, _ = history[-1]
        ms, versions = measure(lambda: control.execute(AUDIT, [model, head]).fetchone()[0])
        assert versions == len(history) > 1
        genesis, scenario = history[0]
        assert control.execute(HISTORICAL, [model, genesis, 0]).fetchone()[0][0] == scenario.expected[0]
        audits.append({'model': str(model), 'head': head.hex(), 'versions': versions, 'audit_ms': ms})
    assert sum(audit['versions'] for audit in audits) == operations['publish']['latency_ms']['n'] + len(models)
    results = {'seconds_requested': args.seconds, 'seconds_observed': duration, 'wal_bytes': wal_bytes,
               'source_measurements_sha256': measurements_sha256, 'measured_sheets': [s.sheet for s in scenarios],
               'target_hz_per_connection': TARGET_RATES_HZ, 'operations': operations, 'workers': workers,
               'audits': audits, 'postgresql': control.execute('SELECT version()').fetchone()[0],
               'platform': platform.platform(), 'numpy': np.__version__, 'psycopg': psycopg.__version__,
               'logical_cpus': len(os.sched_getaffinity(0))}
    write_json(args.out / 'soak-results.json', results)
    print(f'Completed {sum(op["latency_ms"]["n"] for op in operations.values())} operations; '
          f'audited {sum(audit["versions"] for audit in audits)} persisted versions')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, required=True)
    parser.add_argument('--measurements', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--seconds', type=int, default=300)
    args = parser.parse_args()
    if args.seconds < 5:
        parser.error('--seconds must be at least 5')
    measurement_bytes = args.measurements.read_bytes()
    scenarios = phy_scenarios(json.loads(measurement_bytes))
    with connect() as control:
        ensure_cluster(control, args.data.resolve())
        batch_limits(args.out)
        soak(args, control, scenarios, hashlib.sha256(measurement_bytes).hexdigest())


if __name__ == '__main__':
    main()
