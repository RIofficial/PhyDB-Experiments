#!/usr/bin/env python3
"""Run Gate 5 only against the private PostgreSQL cluster created by gate5.sh."""

import argparse
import ctypes as c
from concurrent.futures import ThreadPoolExecutor
import gzip
import json
import os
from pathlib import Path
import platform
import resource
import signal
import statistics
import subprocess
from threading import Barrier, Event
from time import monotonic, perf_counter_ns, sleep

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
import psycopg
from psycopg import pq

from checkpoint_audit import __file__ as checkpoint_cli, checkpoint_message
from compare_native import Query, Span, exhaustive_minimum, native_functions, witness_cost
from workloads import REGIMES, SEED, history_cases, solver_cases, vectors


ZERO = bytes(32)
METHODS = {'phydb_zlib': 'bench_zlib', 'phydb_raw': 'bench_raw', 'snapshot': 'bench_snapshot'}
PUBLISH = 'SELECT phydb_evidence.publish(%s,%s,' + ','.join(['%s::bigint[]'] * 8) + ',%s)'
SNAPSHOT_PUBLISH = 'SELECT bench_snapshot.publish(%s,%s,' + ','.join(['%s::bigint[]'] * 8) + ')'


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def measure(action):
    start = perf_counter_ns()
    result = action()
    return (perf_counter_ns() - start) / 1e6, result


def stats(values):
    if not values:
        return None
    ordered = sorted(values)
    return {'n': len(values), 'p50': statistics.median(ordered),
            'p95': statistics.quantiles(ordered, n=20, method='inclusive')[-1] if len(ordered) > 1 else ordered[0],
            'min': ordered[0], 'max': ordered[-1]}


def connect(dbname='postgres'):
    return psycopg.connect(dbname=dbname, autocommit=True, prepare_threshold=0,
                           options='-c jit=off -c max_parallel_workers_per_gather=0 -c statement_timeout=60000')


def ensure_cluster(conn, data):
    assert data.name == 'data' and data.parent.name.startswith('pg-gate5.')
    assert data.stat().st_uid == os.getuid() != 0
    assert Path(os.environ['PGHOST']).resolve() == data.parent
    assert conn.execute('SHOW data_directory').fetchone()[0] == str(data)
    assert conn.execute('SHOW listen_addresses').fetchone()[0] == ''
    for setting in ('synchronous_commit', 'fsync', 'full_page_writes'):
        assert conn.execute(f'SHOW {setting}').fetchone()[0] == 'on', setting


def vm_status(conn):
    pid = conn.execute('SELECT pg_backend_pid()').fetchone()[0]
    text = Path(f'/proc/{pid}/status').read_text()
    return {key[:-1]: int(value) for key, value, unit in (line.split() for line in text.splitlines()
            if line.startswith(('VmRSS:', 'VmHWM:'))) if unit == 'kB'}


def wal_position(conn):
    lsn = conn.execute('SELECT pg_current_wal_insert_lsn()::text').fetchone()[0]
    high, low = lsn.split('/')
    return (int(high, 16) << 32) + int(low, 16)


def c_native(lib, args, packet):
    n, k, m = len(args[4]), len(args[1]), len(args[3]) // 4
    inputs = [(c.c_int64 * len(a))(*a) for a in args]
    query = Query(n, k, m, *(Span(a, len(a)) for a in inputs))
    used = c.c_int()
    q = c.byref(query)
    solve_ms, status = measure(lambda: lib.p84_solve(q, 0, packet, len(packet), c.byref(used)))
    assert status == 0, (status, (n, k, m))
    verify_ms, accepted = measure(lambda: lib.p84_check(q, Span(packet, used.value)))
    assert accepted == 1
    header = (c.c_int64 * (n + 1))()
    assert lib.p83_result_header(n, packet, used.value, header) == 0
    return {'objective': header[0], 'packet_bytes': 8 * used.value, 'solve_ms': solve_ms, 'verify_ms': verify_ms}, packet[:used.value]


def sql_certified(conn, args, *, binary=False):
    sql = '''WITH model(o,x,f,e,l,h) AS (VALUES (%s::bigint[],%s::bigint[],%s::bigint[],%s::bigint[],%s::bigint[],%s::bigint[]))
             SELECT b.objective,b.packet,phydb_verify(o,x,f,e,l,h,b.packet)
             FROM model CROSS JOIN LATERAL phydb_solve_batch(o,x,f,e,l,h) b'''
    if binary:
        sql = sql.replace('%s', '%b')
    ms, (q, packet, checked) = measure(lambda: conn.execute(sql, args, binary=binary).fetchone())
    assert checked
    return {'ms': ms, 'objective': -1 if q is None else q, 'packet_bytes': 8 * len(packet)}, packet


def exhaustive_sql(conn, args):
    sql = 'SELECT objective,ranks FROM bench_snapshot.enumerate_exact(' + ','.join(['%s::bigint[]'] * 6) + ')'
    solve_ms, result = measure(lambda: conn.execute(sql, args).fetchone())
    verify_ms, verification = measure(lambda: conn.execute(sql, args).fetchone())
    assert result == verification and (result is None or witness_cost(args, result[1]) == result[0])
    return {'solve_ms': solve_ms, 'verify_ms': verify_ms, 'objective': -1 if result is None else result[0]}


def benchmark_solvers(args):
    import ortools
    from flow_baseline import run_case, verify_certificate

    cases = list(solver_cases())
    write_json(args.out / 'solver-inputs.json', cases)
    records = []
    lib = native_functions(args.core)
    scratch = (c.c_int64 * 4194304)()
    with connect() as conn, gzip.open(args.out / 'solver-certificates.jsonl.gz', 'wt', encoding='utf-8') as proofs:
        ensure_cluster(conn, args.data)
        for index, case in enumerate(cases):
            q = case['vectors']
            external = run_case(lib, q)
            native, native_packet = c_native(lib, q, scratch)
            pg, pg_packet = sql_certified(conn, q)
            expected = external['objective']
            assert native['objective'] == pg['objective'] == expected, (case['group'], index, expected, native, pg)
            assert native_packet == pg_packet, (case['group'], index)
            sql = None
            if case['group'].startswith('small_'):
                sql = exhaustive_sql(conn, q)
                assert sql['objective'] == exhaustive_minimum(q) == expected

            packet = external.pop('packet')
            if index % 11 == 0 and expected >= 0:
                bad_packet = bytearray.fromhex(packet)
                bad_packet[8] ^= 1
                try:
                    verify_certificate(q, bad_packet)
                except ValueError:
                    pass
                else:
                    raise AssertionError('mutated external objective was accepted')
            proofs.write(json.dumps({'i': index, 'ortools': packet, 'phydb': pg_packet}) + '\n')
            records.append({'i': index, 'group': case['group'], 'box': case['box'], 'objective': expected,
                            'ortools': external, 'phydb_c': native, 'phydb_postgresql': pg, 'sql_exhaustive': sql})
        context = {'server': conn.execute('SELECT version()').fetchone()[0], 'psycopg': psycopg.__version__,
                   'libpq_numeric_version': pq.version(), 'ortools': ortools.__version__, 'python': platform.python_version(),
                   'python_peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                   'affinity_cpus': len(os.sched_getaffinity(0)), 'platform': platform.platform(), 'seed': SEED,
                   'pg_compute_backend_memory_kib': vm_status(conn)}
    write_json(args.out / 'solver-samples.json', records)
    write_json(args.out / 'environment.json', context)
    print(f'Solvers: {len(records)} OR-Tools/PhyDB certified values matched, {sum(r["sql_exhaustive"] is not None for r in records)} also matched SQL and Python enumeration')


def publish_one(conn, method, case, index, expected):
    params = [case['id'], expected, *vectors(case, index)]
    if method == 'snapshot':
        return conn.execute(SNAPSHOT_PUBLISH, params).fetchone()[0]
    return conn.execute(PUBLISH, [*params, method == 'phydb_zlib']).fetchone()[0]


def audit_one(conn, method, model, root, earliest=0, signer=None):
    if method == 'snapshot':
        sql = 'SELECT bench_snapshot.audit(%s,%s,%s)'
        params = (model, root, earliest)
    elif signer is None:
        sql = 'SELECT phydb_evidence.audit(%s,%s,%s)'
        params = (model, root, earliest)
    else:
        sql = 'SELECT phydb_evidence.audit(%s,%s,%s,%s)'
        params = (model, root, earliest, signer)
    return conn.execute(sql, params).fetchone()[0]


def read_one(conn, method, model, root, index=0):
    schema = 'bench_snapshot' if method == 'snapshot' else 'phydb_evidence'
    return conn.execute(f'SELECT {schema}.result_at(%s,%s,%s)', (model, root, index)).fetchone()[0]


def serial_case(case, method):
    records = []
    roots = []
    with connect(METHODS[method]) as conn:
        conn.execute('CHECKPOINT')
        baseline = vm_status(conn)
        start_wal = wal_position(conn)
        root = ZERO
        for i, revision in enumerate(case['versions']):
            ms, root = measure(lambda: publish_one(conn, method, case, i, root))
            roots.append(root.hex())
            records.append({'method': method, 'group': case['group'], 'id': case['id'], 'replicate': case['replicate'],
                            'version': i, 'regime': revision['regime'], 'ms': ms, 'root': root.hex()})
        wal_bytes = wal_position(conn) - start_wal
        memory = vm_status(conn)

        audit_ms, audited = measure(lambda: audit_one(conn, method, case['id'], root))
        assert audited == len(case['versions'])
        sequence = [bytes.fromhex(roots[i]) for i in (0, len(roots) // 2, len(roots) - 1)]
        reads = [measure(lambda: read_one(conn, method, case['id'], target))[0] for _ in range(3) for target in sequence]
        headers = [[read_one(conn, method, case['id'], target, i) for i in range(3)] for target in sequence]

    return records, {'id': case['id'], 'group': case['group'], 'replicate': case['replicate'], 'method': method,
                     'rows': len(case['versions']), 'roots': roots, 'wal_bytes': wal_bytes, 'audit_ms': audit_ms,
                     'audit_count': audited, 'read_ms': reads, 'sample_headers': headers,
                     'baseline_memory_kib': baseline, 'peak_backend_memory_kib': memory}


def storage_snapshot(method, dbname=None):
    schema, tables = ('bench_snapshot', ['model', 'version']) if method == 'snapshot' else (
        'phydb_evidence', ['_models', '_heads', '_objects', '_versions', '_floor'])
    with connect(dbname if dbname is not None else METHODS[method]) as conn:
        rows = conn.execute('''SELECT c.relname, pg_table_size(c.oid), pg_indexes_size(c.oid),
                            CASE WHEN c.reltoastrelid = 0 THEN 0 ELSE pg_total_relation_size(c.reltoastrelid) END,
                            pg_total_relation_size(c.oid)
                            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                            WHERE n.nspname=%s AND c.relname=ANY(%s) ORDER BY c.relname''', (schema, tables)).fetchall()
        if method == 'snapshot':
            logical = conn.execute('''SELECT count(*)::bigint, sum(octet_length(p)), NULL::bigint, 0::bigint
                                      FROM bench_snapshot.version v CROSS JOIN LATERAL unnest(v.packets) AS p''').fetchone()
        else:
            logical = conn.execute('''SELECT count(*), sum(raw_length), sum(octet_length(payload)),
                                      count(*) FILTER (WHERE (phydb_evidence._unpack(
                                          phydb_evidence._get(id, hash, 'P')))[1] = 2)
                                      FROM phydb_evidence._objects WHERE tag='P' ''').fetchone()
    sizes = [dict(zip(('relation', 'table_bytes_incl_toast', 'main_index_bytes', 'toast_total_bytes', 'total_bytes'), row)) for row in rows]
    assert all(r['total_bytes'] == r['table_bytes_incl_toast'] + r['main_index_bytes'] for r in sizes)
    return {'relations': sizes, 'total_bytes': sum(r['total_bytes'] for r in sizes),
            'toast_bytes': sum(r['toast_total_bytes'] for r in sizes),
            'main_index_bytes': sum(r['main_index_bytes'] for r in sizes),
            'stored_certificate_records': logical[0], 'raw_stored_certificate_bytes': logical[1],
            'encoded_certificate_payload_bytes': logical[2], 'unique_transfer_certificate_objects': logical[3]}


def transfer_usage(method, case):
    if method == 'snapshot':
        return []
    variables = len(case['model'][3])
    with connect(METHODS[method]) as conn:
        sql = '''WITH bundles AS MATERIALIZED (
                    SELECT v.version, phydb_evidence._get(v.id,v.bundle_hash,'Q') AS raw
                    FROM phydb_evidence._versions AS v WHERE v.id = %s
                 )
                 SELECT b.version, count(*) FILTER (WHERE (phydb_evidence._unpack(
                    substring(phydb_evidence._get(%s::uuid,o.hash,'P'),1,8)))[1] = 2)
                 FROM bundles b CROSS JOIN LATERAL generate_series(0,phydb_evidence._bundle_count(raw,%s)-1) AS j
                 JOIN phydb_evidence._objects o
                   ON o.id = %s AND o.hash = substring(b.raw,41+j*(16*%s+32)+16*%s,32)
                 GROUP BY b.version ORDER BY b.version'''
        return [row[1] for row in conn.execute(sql, (case['id'],case['id'],variables,case['id'],variables,variables))]


def concurrent_runs(args):
    clients = 4
    cases = list(history_cases('concurrent', replicas=clients // 2, version_count=13))
    write_json(args.out / 'concurrent-inputs.json', cases)
    results = []
    for method in METHODS:
        ready = Barrier(clients + 1, timeout=30)
        go = Event()

        def writer(case):
            with connect(METHODS[method]) as conn:
                root = publish_one(conn, method, case, 0, ZERO)
                ready.wait()
                if not go.wait(30):
                    raise TimeoutError('concurrent benchmark did not start')
                samples = []
                for i in range(1, len(case['versions'])):
                    ms, root = measure(lambda: publish_one(conn, method, case, i, root))
                    samples.append(ms)
                return {'id': case['id'], 'root': root.hex(), 'publish_ms': samples,
                        'peak_memory_kib': vm_status(conn)}

        with ThreadPoolExecutor(max_workers=clients) as pool:
            tasks = [pool.submit(writer, case) for case in cases]
            ready.wait()
            start = perf_counter_ns()
            go.set()
            writes = [task.result() for task in tasks]
            duration_ms = (perf_counter_ns() - start) / 1e6
        with connect(METHODS[method]) as conn:
            for result, case in zip(writes, cases):
                assert audit_one(conn, method, case['id'], bytes.fromhex(result['root'])) == len(case['versions'])
        durations = [ms for writer in writes for ms in writer['publish_ms']]
        results.append({'method': method, 'clients': clients, 'commits': len(durations), 'wall_ms': duration_ms,
                        'commit_per_second': 1000 * len(durations) / duration_ms,
                        'publish_ms': stats(durations), 'writers': writes})
    write_json(args.out / 'concurrent-results.json', results)


def benchmark_pruning(args, runs):
    key = Ed25519PrivateKey.generate()
    signer = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    results = []
    for run in runs:
        method = run['method']
        if method == 'snapshot' or run['replicate'] != 0:
            continue
        root_hex = run['roots'][-1]
        root = bytes.fromhex(root_hex)
        keep = 8
        expected_earliest = run['rows'] - keep
        audit_command = [os.sys.executable, checkpoint_cli, '--psql', str(args.psql), '--core', str(args.core),
                         '--model', run['id'], '--head', root_hex, '--earliest', '0', '--window', str(keep)]
        audit_ms, external = measure(lambda: subprocess.run(audit_command, check=True, capture_output=True, text=True,
            env={**os.environ, 'PGDATABASE': METHODS[method]}, timeout=120))
        audited = json.loads(external.stdout)
        expected_message = checkpoint_message(run['rows'] - 1, root, keep)
        assert bytes.fromhex(audited['message_hex']) == expected_message
        assert audited['actual_earliest'] == expected_earliest
        signing_ms, signature = measure(lambda: key.sign(expected_message))
        with connect(METHODS[method]) as conn:
            conn.execute('CHECKPOINT')
            wal_start = wal_position(conn)
            prune_ms, pruned = measure(lambda: conn.execute('SELECT * FROM phydb_evidence.prune(%s,%s,0,%s,%s,%s)',
                                               (run['id'],root,keep,signer,signature)).fetchone())
            assert pruned[0] == expected_earliest and pruned[1] == expected_earliest
            wal_bytes = wal_position(conn) - wal_start
            audit_after_ms, count = measure(lambda: audit_one(conn, method, run['id'], root, pruned[0], signer))
            assert count == keep
        results.append({'method': method, 'group': run['group'], 'id': run['id'], 'head': root_hex, 'window': keep,
                        'retained': keep, 'actual_earliest': pruned[0], 'removed_versions': pruned[1], 'removed_objects': pruned[2],
                        'external_audit_incl_process_ms': audit_ms, 'sign_ms': signing_ms, 'prune_commit_ms': prune_ms,
                        'wal_bytes': wal_bytes, 'retained_math_audit_ms': audit_after_ms})
    write_json(args.out / 'prune-results.json', results)


def benchmark_history(args):
    cases = list(history_cases())
    write_json(args.out / 'history-inputs.json', cases)
    records, runs = [], []
    methods = tuple(METHODS)
    for i, case in enumerate(cases):
        offset = i % len(methods)
        paired = {}
        for method in (*methods[offset:], *methods[:offset]):
            measured, run = serial_case(case, method)
            transfers = transfer_usage(method, case)
            if transfers:
                assert len(transfers) == len(measured)
                for sample, count in zip(measured, transfers):
                    sample['transfers'] = count
            records.extend(measured)
            runs.append(run)
            paired[method] = run
        assert paired['phydb_raw']['roots'] == paired['phydb_zlib']['roots']
        by_objective = [[tuple(header[0] for header in row) for row in results['sample_headers']] for results in paired.values()]
        assert all(value == by_objective[0] for value in by_objective)
        print(f'History {case["group"]} replicate {case["replicate"]}: {len(case["versions"])} committed and audited versions on each of three stores')
    write_json(args.out / 'publication-samples.json', records)
    write_json(args.out / 'serial-runs.json', runs)
    write_json(args.out / 'storage-pre-prune.json', {method: storage_snapshot(method) for method in METHODS})
    benchmark_pruning(args, runs)
    write_json(args.out / 'storage-post-prune.json', {method: storage_snapshot(method) for method in METHODS})
    concurrent_runs(args)


def wait_for_recovery(args, pid, offset, dbname):
    deadline = monotonic() + 30
    while monotonic() < deadline:
        with args.server_log.open() as log:
            log.seek(offset)
            chunk = log.read()
        if f'(PID {pid}) was terminated by signal 9' in chunk and 'redo starts at' in chunk:
            try:
                with connect(dbname) as conn:
                    if conn.execute('SELECT pg_is_in_recovery()').fetchone() == (False,):
                        return
            except psycopg.OperationalError:
                pass
        sleep(0.02)
    raise TimeoutError(f'failed to observe redo and primary readiness after private backend {pid} exited')


def crash_after_commit(args, method, case):
    database = METHODS[method]
    with connect(database) as writer:
        ensure_cluster(writer, args.data)
        root0 = publish_one(writer, method, case, 0, ZERO)
        writer.execute('CHECKPOINT')
        start_wal = wal_position(writer)
        root1 = publish_one(writer, method, case, 1, root0)
        bytes_wal = wal_position(writer) - start_wal
        pid = writer.execute('SELECT pg_backend_pid()').fetchone()[0]
        parent = int((args.data / 'postmaster.pid').read_text().splitlines()[0])
        process = Path(f'/proc/{pid}')
        status = dict(line.split(':', 1) for line in (process / 'status').read_text().splitlines() if ':' in line)
        assert pid > 1 and int(status['PPid']) == parent and int(status['Uid'].split()[0]) == os.getuid()
        assert (process / 'exe').resolve() == args.psql.with_name('postgres').resolve()
        offset = args.server_log.stat().st_size
        start = perf_counter_ns()
        os.kill(pid, signal.SIGKILL)
        wait_for_recovery(args, pid, offset, database)
        recovery_ms = (perf_counter_ns() - start) / 1e6
    with connect(database) as conn:
        audit_ms, count = measure(lambda: audit_one(conn, method, case['id'], root1))
        assert count == 2
        header = read_one(conn, method, case['id'], root1)
    return {'method': method, 'id': case['id'], 'group': case['group'], 'source_case': case['prefix'],
            'committed_root': root1.hex(), 'header': header, 'wal_delta_before_crash': bytes_wal,
            'sigkill_to_ready_ms': recovery_ms, 'recovered_full_audit_ms': audit_ms}


def benchmark_recovery(args):
    cases = list(history_cases('recovery', replicas=1, version_count=2))
    write_json(args.out / 'recovery-inputs.json', cases)
    records = []
    cold = []
    for case in cases:
        for method in METHODS:
            result = crash_after_commit(args, method, case)
            records.append(result)

            clean, _ = measure(lambda: subprocess.run([str(args.pg_ctl), '-D', str(args.data), '-l', str(args.server_log),
                                                       '-m', 'fast', '-w', 'restart'], check=True, capture_output=True,
                                                       timeout=30))
            root = bytes.fromhex(result['committed_root'])
            start = perf_counter_ns()
            with connect(METHODS[method]) as conn:
                assert read_one(conn, method, case['id'], root) == result['header']
                first_read_ms = (perf_counter_ns() - start) / 1e6
                warm_read_ms = [measure(lambda: read_one(conn, method, case['id'], root))[0] for _ in range(10)]
            cold.append({'method': method, 'group': case['group'], 'clean_restart_ms': clean,
                         'fresh_connection_plus_first_verified_read_ms': first_read_ms, 'warm_verified_read_ms': warm_read_ms})
    write_json(args.out / 'recovery-results.json', records)
    write_json(args.out / 'cold-warm-results.json', cold)
    print(f'Recovery: {len(records)} isolated SIGKILL recoveries and {len(cold)} clean restarts verified')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--core', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--data', type=Path, required=True)
    parser.add_argument('--psql', type=Path, required=True)
    parser.add_argument('--pg-ctl', type=Path, required=True)
    parser.add_argument('--server-log', type=Path, required=True)
    parser.add_argument('--phase', choices=('solvers', 'history', 'recovery'), required=True)
    args = parser.parse_args()
    args.data = args.data.resolve()
    with connect() as conn:
        ensure_cluster(conn, args.data)
    {'solvers': benchmark_solvers, 'history': benchmark_history, 'recovery': benchmark_recovery}[args.phase](args)


if __name__ == '__main__':
    main()
