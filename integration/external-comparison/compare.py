#!/usr/bin/env python3
"""Compare certified SQL, path DP, flow, and a direct CP-SAT model."""

import argparse
from collections import Counter
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
from uuid import UUID

import numpy as np
import ortools
from ortools.sat.python import cp_model
from psycopg import sql

from compare_native import native_functions, witness_cost
from flow_baseline import run_case, verify_certificate
from run import PUBLISH, ZERO, connect, measure, sql_certified, storage_snapshot, wal_position, write_json


R07_SHA256 = 'eeada11c26d53b9fbf5b9fab6ac7363d28bf392ac39961a257d0a9910f87776c'
CP_SECONDS = 2.0
RELEASE_QUERY = 'SELECT phydb_evidence.solve_topology(' + ','.join(['%b::bigint[]'] * 6) + ')'


def dense_path(query):
    offsets, labels, costs, edges, lower, upper = query
    n, width = len(lower), offsets[1]
    x = labels[:width]
    assert offsets == list(range(0, (n + 1) * width, width)) and labels == x * n
    drift, weight = edges[2:4]
    assert edges == [value for i in range(n - 1) for value in (i, i + 1, drift, weight)]
    index = np.arange(width)
    allowed = (index >= np.asarray(lower)[:, None]) & (index <= np.asarray(upper)[:, None])
    distance = np.abs(np.asarray(x)[:, None] - x)
    inf = 10**12
    transition = np.where(distance <= drift, distance * weight, inf)
    unary = np.where(allowed, np.asarray(costs).reshape(n, width), inf)
    value = unary[0]
    predecessors = []
    for row in unary[1:]:
        previous = value[:, None] + transition
        predecessors.append(np.argmin(previous, axis=0))
        value = np.min(previous, axis=0) + row
    final = int(np.argmin(value))
    if value[final] >= inf:
        return -1, []
    ranks = [final]
    for parent in reversed(predecessors):
        ranks.append(int(parent[ranks[-1]]))
    ranks.reverse()
    assert witness_cost(query, ranks) == value[final]
    return int(value[final]), ranks


def solve_cp_sat(query):
    offsets, labels, costs, edges, lower, upper = query
    model = cp_model.CpModel()
    ranks, positions, objective = [], [], []
    for i, (a, b) in enumerate(zip(offsets, offsets[1:])):
        grid, unary = labels[a:b], costs[a:b]
        rank = model.new_int_var(lower[i], upper[i], f'rank_{i}')
        cost = model.new_int_var(min(unary), max(unary), f'cost_{i}')
        model.add_element(rank, unary, cost)
        step = grid[1] - grid[0]
        assert grid == list(range(grid[0], grid[-1] + 1, step))
        ranks.append(rank)
        positions.append(grid[0] + step * rank)
        objective.append(cost)

    for i, j, drift, weight in zip(edges[::4], edges[1::4], edges[2::4], edges[3::4], strict=True):
        jump = model.new_int_var(0, drift, f'jump_{i}_{j}')
        model.add_abs_equality(jump, positions[i] - positions[j])
        objective.append(weight * jump)
    model.minimize(sum(objective))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_time_in_seconds = CP_SECONDS
    solver.parameters.random_seed = 19
    status = solver.solve(model)
    assert status != cp_model.MODEL_INVALID
    row = {'status': solver.status_name(status), 'solver_s': solver.wall_time}
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        solution = [solver.value(rank) for rank in ranks]
        row['objective'] = witness_cost(query, solution)
        row['bound'] = solver.best_objective_bound
        assert row['objective'] is not None and math.isclose(row['objective'], solver.objective_value, rel_tol=0,
                                                            abs_tol=1e-6), (row, solver.objective_value)
    return row


def match_cp(query, exact):
    ms, result = measure(lambda: solve_cp_sat(query))
    result['end_to_end_ms'] = ms
    if result['status'] == 'OPTIMAL':
        assert result['objective'] == exact and math.isclose(result['bound'], exact, rel_tol=0, abs_tol=1e-6), result
    elif result['status'] == 'FEASIBLE':
        assert result['bound'] <= exact + 1e-6 and exact <= result['objective'], result
    else:
        assert result['status'] == 'UNKNOWN', result
    return result


def sql_and_dp(conn, query):
    pg, packet = sql_certified(conn, query)
    dp_ms, (expected, _) = measure(lambda: dense_path(query))
    assert pg['objective'] == expected >= 0
    n = len(query[4])
    ranks = packet[2:2 + n]
    assert packet[0] == 0 and len(ranks) == n and witness_cost(query, ranks) == expected
    if os.environ.get('PHYDB_STUDY_RELEASE') == '1':
        elapsed, (value, *witness) = measure(lambda: conn.execute(RELEASE_QUERY, query, binary=True).fetchone()[0])
        assert value == expected == witness_cost(query, witness)
        pg['release_topology_binary_ms'] = elapsed
    return pg, dp_ms, packet, ranks


def replay_r07(conn, args, digest):
    assert digest == R07_SHA256
    counts = Counter()
    rows = []
    lib = native_functions(args.core)
    with gzip.open(args.input, 'rt', encoding='utf-8') as archive:
        for line in archive:
            record = json.loads(line)
            q, meta = record['query'], record['meta']
            pg, dp_ms, packet, _ = sql_and_dp(conn, q)
            expected = pg['objective']
            assert packet == record['packet'] and expected == meta['objective']
            counts[meta['task']] += 1
            row = {key: meta[key] for key in ('task', 'scene', 'source', 'channel', 'start', 'drift', 'unit')}
            row.update({'postgresql': pg, 'dense_dp_ms': dp_ms, 'exact_archive_packet_match': True})
            if record['scipy_certificate_hex'] is not None:
                assert verify_certificate(q, bytes.fromhex(record['scipy_certificate_hex'])) == expected
                reference = run_case(lib, q)
                assert reference['objective'] == expected
                reference.pop('packet')
                row['certified_ortools_flow'] = reference
                row['cp_sat'] = match_cp(q, expected)
                counts['flow'] += 1
            rows.append(row)
    assert counts == {'UWB': 420, 'WLAN': 48, 'flow': 27}
    print(f'R07 PostgreSQL replay passed: {len(rows)} objectives and complete packets, {counts["flow"]} flow proofs')
    return rows


def spectrum_query(trace, labels, drift, weight):
    n, width = len(trace), len(labels)
    edges = [value for i in range(n - 1) for value in (i, i + 1, drift, weight)]
    costs = [int(round(100 * (power - min(row)))) for row in trace for power in row]
    return [list(range(0, (n + 1) * width, width)), labels * n, costs, edges, [0] * n, [width - 1] * n]


def spectrum_metrics(query, ranks, cost_trace, labels, default_drift):
    selected = [labels[rank] for rank in ranks]
    jumps = [abs(a - b) for a, b in zip(selected, selected[1:])]
    excess = [row[rank] - min(row) for row, rank in zip(cost_trace, ranks, strict=True)]
    return {'objective': witness_cost(query, ranks), 'mean_excess_db': float(np.mean(excess)),
            'movement_khz': sum(jumps), 'switches': sum(j > 0 for j in jumps),
            'edges_beyond_default_drift': sum(j > default_drift for j in jumps), 'selected_ranks': ranks}


def spectrum_references(query, power, labels, drift, weight):
    offsets, _, unary, _, _, _ = query
    n = len(power)
    costs = [unary[a:b] for a, b in zip(offsets, offsets[1:])]
    static = min(range(len(labels)), key=lambda j: sum(row[j] for row in costs))
    pointwise = [min(range(len(labels)), key=row.__getitem__) for row in costs]
    greedy = [pointwise[0]]
    for row in costs[1:]:
        previous = labels[greedy[-1]]
        candidates = [(cost + weight * abs(label - previous), i) for i, (label, cost) in enumerate(zip(labels, row))
                      if abs(label - previous) <= drift]
        greedy.append(min(candidates)[1])
    return {name: spectrum_metrics(query, ranks, power, labels, drift)
            for name, ranks in (('static', [static] * n), ('pointwise', pointwise), ('constrained_greedy', greedy))}


def evaluate_spectrum(conn, args):
    data = json.loads(args.input.read_bytes())
    labels = data['center_offsets_khz']
    drift, weight = 24, 2
    total_band = labels[-1] - labels[0]
    arms = [('full', drift, weight), ('no_switch_cost', drift, 0),
            ('no_hard_limit', total_band, weight), ('pointwise_objective', total_band, 0)]
    rows = []
    lib = native_functions(args.core)
    with gzip.open(args.out / 'spectrum-queries-and-proofs.jsonl.gz', 'wt', encoding='utf-8') as archive:
        for index, block in enumerate(data['blocks']):
            power = block['median_power_dbm']
            rotated = arms[index % len(arms):] + arms[:index % len(arms)]
            for name, cap, penalty in rotated:
                query = spectrum_query(power, labels, cap, penalty)
                pg, dp_ms, packet, ranks = sql_and_dp(conn, query)
                reference = run_case(lib, query)
                expected = pg['objective']
                assert reference['objective'] == expected
                flow = reference.pop('packet')
                row = {'block': index, 'arm': name, 'drift_khz': cap, 'weight_centidb_per_khz': penalty,
                       'postgresql': pg, 'dense_dp_ms': dp_ms, 'certified_ortools_flow': reference,
                       'scenario_metrics': spectrum_metrics(query, ranks, power, labels, drift)}
                if index % 4 == 0:
                    row['cp_sat'] = match_cp(query, expected)
                if name == 'full':
                    ref = spectrum_references(query, power, labels, drift, weight)
                    assert expected <= ref['static']['objective'] and expected <= ref['constrained_greedy']['objective']
                    row['simple_references'] = ref
                rows.append(row)
                archive.write(json.dumps({'block': index, 'arm': name, 'query': query, 'phydb': packet,
                                          'ortools_hex': flow}) + '\n')
    assert len(rows) == len(data['blocks']) * len(arms)
    print(f'Public spectrum dataset passed: {len(rows)} paired exact SQL, DP and certified flow objectives')
    return rows


def storage_arm(control, dbname, encoding, batches):
    control.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(dbname)))
    model = UUID(int=868001)
    root = ZERO
    versions = []
    with connect(dbname) as conn:
        for setting in ('synchronous_commit', 'fsync', 'full_page_writes'):
            assert conn.execute(f'SHOW {setting}').fetchone()[0] == 'on'
        conn.execute('CREATE EXTENSION phydb')
        if os.environ.get('PHYDB_STUDY_RELEASE') == '1':
            conn.execute("CREATE EXTENSION phydb_evidence VERSION '1.6'")
        else:
            conn.execute('CREATE EXTENSION phydb_evidence')
        evidence_version = conn.execute("SELECT extversion FROM pg_extension WHERE extname='phydb_evidence'").fetchone()[0]
        start = wal_position(conn)
        for q, lo, hi, _ in batches:
            ms, root = measure(lambda: conn.execute(PUBLISH, [model, root, *q, lo, hi, encoding == 'zlib']).fetchone()[0])
            versions.append({'root': root.hex(), 'commit_ms': ms})
        wal = wal_position(conn) - start
        sizes = storage_snapshot(f'phydb_{encoding}', dbname)
        audit_ms, audited = measure(lambda: conn.execute('SELECT phydb_evidence.audit(%s,%s,0)', (model, root)).fetchone()[0])
        assert audited == len(batches) == len(versions)
        for version, (q, lo, hi, objectives) in zip(versions, batches, strict=True):
            queries = [q, [*q[:4], lo, hi]]
            for i, subquery in enumerate(queries):
                value, *ranks = conn.execute('SELECT phydb_evidence.result_at(%s,%s,%s)',
                                            (model, bytes.fromhex(version['root']), i)).fetchone()[0]
                assert value == objectives[i] == witness_cost(subquery, ranks)
    return {'encoding': encoding, 'evidence_version': evidence_version, 'versions': versions, 'audited_versions': audited,
            'audit_ms': audit_ms, 'wal_bytes': wal, 'storage': sizes}


def ablate_compression(control, args):
    data = json.loads(args.input.read_bytes())
    labels = data['center_offsets_khz']
    batches = []
    for row in data['blocks']:
        query = spectrum_query(row['median_power_dbm'], labels, 24, 2)
        n = len(query[4])
        lo, hi = [1] * n, [len(labels) - 2] * n
        queries = [query, [*query[:4], lo, hi]]
        batches.append((query, lo, hi, [dense_path(q)[0] for q in queries]))
    rows = []
    for pair in range(4):
        encodings = ('raw', 'zlib') if pair % 2 == 0 else ('zlib', 'raw')
        arms = [storage_arm(control, f'ablation_{encoding}_{pair}', encoding, batches) for encoding in encodings]
        assert [v['root'] for v in arms[0]['versions']] == [v['root'] for v in arms[1]['versions']]
        assert arms[0]['storage']['stored_certificate_records'] == arms[1]['storage']['stored_certificate_records']
        rows.extend({'pair': pair, **arm} for arm in arms)
    print(f'Compression ablation passed: {len(rows)} fresh databases, {len(batches)} matching roots per database')
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    phases = {'r07': None, 'spectrum': evaluate_spectrum, 'storage': ablate_compression}
    parser.add_argument('phase', choices=phases)
    parser.add_argument('input', type=Path)
    for flag in ('--data', '--out', '--core'):
        parser.add_argument(flag, type=Path, required=True)
    args = parser.parse_args()
    digest = hashlib.sha256(args.input.read_bytes()).hexdigest()
    data = args.data.resolve()
    with connect() as conn:
        assert data.parent.name.startswith(f'pg-external-{args.phase}.')
        assert data.stat().st_uid == os.getuid() != 0 and Path(os.environ['PGHOST']).resolve() == data.parent
        assert conn.execute('SHOW data_directory').fetchone()[0] == str(data)
        assert conn.execute('SHOW listen_addresses').fetchone()[0] == ''
        server = conn.execute('SELECT version()').fetchone()[0]
        assert server.startswith('PostgreSQL 18.7 ')
        rows = replay_r07(conn, args, digest) if args.phase == 'r07' else phases[args.phase](conn, args)
    write_json(args.out / 'results.json', {'server': server, 'ortools_version': ortools.__version__, 'input_sha256': digest,
                                         'cp_sat_limit_s': CP_SECONDS, 'phase': args.phase, 'rows': rows})


if __name__ == '__main__':
    main()
