#!/usr/bin/env python3
"""Run the pinned measured 60 GHz power maps through certified PostgreSQL queries."""

import argparse
from decimal import Decimal, ROUND_HALF_UP
import gzip
import hashlib
import json
import os
from pathlib import Path
import statistics
import uuid

import numpy as np

from checkpoint_audit import Snapshot, fetch_snapshot
from compare_native import native_functions, witness_cost
from run import PUBLISH, ZERO, connect, measure, sql_certified, wal_position


DRIFT_SETTINGS = (5, 15, 30, 90)
DEFAULT_DRIFT = 15
SWITCH_PENALTY = 2  # centi-dB per degree of TX change
COST_SCALE = 100


def quantized_losses(power):
    result = []
    for row in power:
        precise = [Decimal(str(p)) for p in row]
        best = max(precise)
        result.extend(int(((best - p) * COST_SCALE).to_integral_value(rounding=ROUND_HALF_UP)) for p in precise)
    return result


def make_query(tx, power, drift):
    n, width = len(power), len(tx)
    neighbors = [(i, i + 1) for i in range(n - 1)] + [(0, n - 1)]
    edges = [value for i, j in sorted(neighbors) for value in (i, j, drift, SWITCH_PENALTY)]
    return [list(range(0, (n + 1) * width, width)), tx * n, quantized_losses(power),
            edges, [0] * n, [width - 1] * n]


def ring_dp(query):
    """Independent min-plus recurrence with the first TX rank as a condition."""
    offsets, labels, costs, edges, lo, hi = query
    n = len(lo)
    width = offsets[1]
    assert len(edges) == 4 * n and len(set(edges[2::4])) == len(set(edges[3::4])) == 1
    assert offsets == list(range(0, (n + 1) * width, width)) and labels == labels[:width] * n
    degrees = np.asarray(labels[:width], dtype=np.int64)
    diff = np.abs(degrees[:, None] - degrees[None, :])
    infinite = 10**12
    transition = np.where(diff <= edges[2], diff * edges[3], infinite)
    unary = np.asarray(costs, dtype=np.int64).reshape(n, width)
    rank = np.arange(width)
    allowed = (rank >= np.asarray(lo)[:, None]) & (rank <= np.asarray(hi)[:, None])
    unary = np.where(allowed, unary, infinite)

    states = np.full((width, width), infinite, dtype=np.int64)
    states[rank, rank] = unary[0]
    predecessors = []
    for leaf_cost in unary[1:]:
        candidates = states[:, :, None] + transition[None, :, :]
        predecessors.append(np.argmin(candidates, axis=1))
        states = np.min(candidates, axis=1) + leaf_cost
    terminal = states + transition.T
    start, end = np.unravel_index(np.argmin(terminal), terminal.shape)
    value = int(terminal[start, end])
    if value >= infinite:
        return -1, []
    ranks = [int(end)]
    for prev in reversed(predecessors):
        ranks.append(int(prev[start, ranks[-1]]))
    ranks.reverse()
    assert ranks[0] == start and witness_cost(query, ranks) == value
    return value, ranks


def jumps(angles):
    return [abs(x - y) for x, y in zip(angles, angles[1:] + angles[:1])]


def results_for_map(conn, lib, scan, tx, drift):
    from flow_baseline import run_case

    source = scan['power_db']
    query = make_query(tx, source, drift)
    dp_ms, (dp_value, _) = measure(lambda: ring_dp(query))
    ortools = run_case(lib, query)
    pg, packet = sql_certified(conn, query)
    assert pg['objective'] == dp_value == ortools['objective'] >= 0
    assert packet[0] == 0, 'expected the frozen deterministic proof path'
    ranks = packet[2:2 + len(source)]
    angles = [tx[rank] for rank in ranks]
    greedy = [tx[max(range(len(tx)), key=row.__getitem__)] for row in source]
    assert witness_cost(query, ranks) == dp_value and max(jumps(angles)) <= drift

    losses = [max(row) - row[rank] for row, rank in zip(source, ranks)]
    quantized = [query[2][i * len(tx) + rank] / COST_SCALE for i, rank in enumerate(ranks)]
    assert max(abs(a - b) for a, b in zip(losses, quantized)) <= 0.005000001
    real_objective = sum(losses) + SWITCH_PENALTY / COST_SCALE * sum(jumps(angles))
    assert abs(dp_value / COST_SCALE - real_objective) <= 0.005000001 * len(source)

    proof = {'phydb': packet, 'ortools_hex': ortools.pop('packet')}
    stats = {'sheet': scan['source_sheet'], 'receiver_location': scan['receiver_location'],
             'split': scan['split'], 'drift_deg': drift, 'objective_centidb': dp_value,
             'tx_degrees': angles, 'greedy_tx_degrees': greedy, 'power_loss_db_by_rx': losses,
             'mean_power_loss_db': statistics.mean(losses), 'selected_jump_max_deg': max(jumps(angles)),
             'greedy_violating_edges': sum(distance > drift for distance in jumps(greedy)),
             'phydb_sql_ms': pg['ms'], 'phydb_certificate_bytes': pg['packet_bytes'],
             'dp_ms': dp_ms, 'ortools': ortools}
    return stats, query, proof


def version_pair(conn, args, scans, tx):
    pilot = {scan['source_sheet']: scan for scan in scans if scan['receiver_location'] == 4}
    assert set(pilot) == {'RX04', 'RX04_BLOCKED'}
    model = str(uuid.uuid5(uuid.NAMESPACE_URL, 'phydb/real-60ghz/rx04/v1'))
    restricted_lower = [tx.index(-30)] * len(pilot['RX04']['power_db'])
    restricted_upper = [tx.index(30)] * len(restricted_lower)
    root = ZERO
    revisions = []
    for sheet in ('RX04', 'RX04_BLOCKED'):
        query = make_query(tx, pilot[sheet]['power_db'], DEFAULT_DRIFT)
        vectors = [*query, restricted_lower, restricted_upper]
        last_wal = wal_position(conn)
        commit_ms, root = measure(lambda: conn.execute(PUBLISH, [model, root, *vectors, True]).fetchone()[0])
        wal_bytes = wal_position(conn) - last_wal
        expected = [ring_dp(query)[0], ring_dp([*query[:4], restricted_lower, restricted_upper])[0]]
        headers = [conn.execute('SELECT phydb_evidence.result_at(%s,%s,%s)', (model, root, i)).fetchone()[0]
                   for i in range(2)]
        assert [h[0] for h in headers] == expected
        revisions.append({'source_sheet': sheet, 'root': root.hex(), 'commit_ms': commit_ms, 'wal_bytes': wal_bytes,
                          'objective_centidb': expected, 'headers': headers})

    old = bytes.fromhex(revisions[0]['root'])
    observed = conn.execute('SELECT phydb_evidence.result_at(%s,%s,0)', (model, old)).fetchone()[0]
    assert observed == revisions[0]['headers'][0]
    audit_ms, audited = measure(lambda: conn.execute('SELECT phydb_evidence.audit(%s,%s,0)', (model, root)).fetchone()[0])
    assert audited == 2
    snapshot = fetch_snapshot(str(args.psql), model)
    witness = Snapshot(snapshot)
    assert witness.validate(native_functions(args.core), model, root, 0, None) == 1
    (args.out / 'version-snapshot.json').write_text(json.dumps(snapshot) + '\n', encoding='utf-8')
    return {'model_id': model, 'math_audit_ms': audit_ms, 'audited_versions': audited,
            'external_audit': 'both versions revalidated outside PostgreSQL', 'revisions': revisions}


def main():
    import ortools

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', required=True, type=Path)
    parser.add_argument('--measurements', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--core', required=True, type=Path)
    parser.add_argument('--psql', required=True, type=Path)
    args = parser.parse_args()
    source_bytes = args.measurements.read_bytes()
    data = json.loads(source_bytes)
    tx = data['tx_degrees']
    native = native_functions(args.core)
    rows = []
    args.out.mkdir(parents=True, exist_ok=True)

    with connect() as conn, gzip.open(args.out / 'queries-and-proofs.jsonl.gz', 'wt', encoding='utf-8') as packets:
        cluster = args.data.resolve()
        assert cluster.parent.name.startswith('pg-real-phy.') and cluster.stat().st_uid == os.getuid() != 0
        assert conn.execute('SHOW data_directory').fetchone()[0] == str(cluster)
        assert conn.execute('SHOW listen_addresses').fetchone()[0] == ''
        version = conn.execute('SELECT version()').fetchone()[0]
        for index, scan in enumerate(data['maps']):
            # Rotate policy order across locations; each setting sees all 56 maps.
            offset = index % len(DRIFT_SETTINGS)
            for drift in (*DRIFT_SETTINGS[offset:], *DRIFT_SETTINGS[:offset]):
                stats, query, proof = results_for_map(conn, native, scan, tx, drift)
                rows.append(stats)
                packets.write(json.dumps({'sheet': scan['source_sheet'], 'drift_deg': drift, 'query': query, **proof}) + '\n')
        print(f'{len(rows)} exact objectives matched PhyDB, certified OR-Tools and independent cyclic DP')
        paired = version_pair(conn, args, data['maps'], tx)
        print('RX04 and RX04_BLOCKED published as two audited versions; prior root still returns its original result')

    result = {'workbook_sha256': data['workbook_sha256'], 'measurements_sha256': hashlib.sha256(source_bytes).hexdigest(),
              'server': version, 'ortools': ortools.__version__, 'candidate_tx_deg': tx,
              'adjacent_rx_step_deg': 10, 'drift_settings_deg': DRIFT_SETTINGS,
              'default_drift_deg': DEFAULT_DRIFT, 'lambda_centidb_per_tx_degree': SWITCH_PENALTY,
              'measurements': rows, 'version_pair': paired}
    (args.out / 'results.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
