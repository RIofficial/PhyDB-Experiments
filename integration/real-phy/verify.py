#!/usr/bin/env python3
"""Recheck archived measurement queries and proofs without a running database."""

import argparse
import gzip
import hashlib
import json
import math
from pathlib import Path
from statistics import mean, median, quantiles

from checkpoint_audit import Snapshot, ints, native_check
from compare_native import native_functions
from evaluate import DEFAULT_DRIFT, DRIFT_SETTINGS, jumps, make_query, ring_dp
from flow_baseline import verify_certificate


def index(records, key):
    indexed = {}
    for record in records:
        identifier = key(record)
        if identifier in indexed:
            raise ValueError(f'duplicate record {identifier}')
        indexed[identifier] = record
    return indexed


def case_key(record):
    return record['sheet'], record['drift_deg']


def summary(rows):
    def distribution(values):
        values = list(values)
        return {'p50': median(values), 'p95': quantiles(values, n=20, method='inclusive')[18]}

    return {
        'locations': len(rows),
        'loss_db_per_location': distribution(row['mean_power_loss_db'] for row in rows),
        'greedy_locations_with_violation': sum(row['greedy_violating_edges'] > 0 for row in rows),
        'greedy_edges_with_violation': sum(row['greedy_violating_edges'] for row in rows),
        'edges': sum(len(row['tx_degrees']) for row in rows),
        'selected_max_jump_deg': max(row['selected_jump_max_deg'] for row in rows),
        'phydb_ms': distribution(row['phydb_sql_ms'] for row in rows),
        'standalone_certified_ortools_ms': distribution(row['ortools']['total_ms'] for row in rows),
        'cyclic_dp_ms': distribution(row['dp_ms'] for row in rows),
        'phydb_certificate_bytes': distribution(row['phydb_certificate_bytes'] for row in rows),
    }


def verify_case(lib, scan, tx, drift, exported, row):
    query = make_query(tx, scan['power_db'], drift)
    n, k, m = len(query[4]), len(query[1]), len(query[3]) // 4
    proof = exported['phydb']
    assert query == exported['query'], case_key(row)
    objective, *ranks = native_check(lib, n, k, m, query, proof)
    assert objective == row['objective_centidb'] == row['ortools']['objective']
    assert objective == verify_certificate(query, bytes.fromhex(exported['ortools_hex']))
    assert objective == ring_dp(query)[0]

    angles = [tx[rank] for rank in ranks]
    power = scan['power_db']
    raw_losses = [max(p) - p[i] for p, i in zip(power, ranks, strict=True)]
    greedy = [tx[max(range(len(tx)), key=p.__getitem__)] for p in power]
    assert row['split'] == scan['split'] and row['receiver_location'] == scan['receiver_location']
    assert row['tx_degrees'] == angles and row['greedy_tx_degrees'] == greedy
    assert row['power_loss_db_by_rx'] == raw_losses and math.isclose(row['mean_power_loss_db'], mean(raw_losses))
    assert row['selected_jump_max_deg'] == max(jumps(angles)) <= drift
    assert row['greedy_violating_edges'] == sum(d > drift for d in jumps(greedy))
    assert row['phydb_certificate_bytes'] == 8 * len(proof)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('measurements', type=Path)
    parser.add_argument('results_dir', type=Path)
    parser.add_argument('--core', required=True, type=Path)
    args = parser.parse_args()

    measurement_bytes = args.measurements.read_bytes()
    data = json.loads(measurement_bytes)
    results = json.loads((args.results_dir / 'results.json').read_bytes())
    assert results['measurements_sha256'] == hashlib.sha256(measurement_bytes).hexdigest()
    assert results['workbook_sha256'] == data['workbook_sha256']
    tx = data['tx_degrees']
    scans = index(data['maps'], key=lambda scan: scan['source_sheet'])
    cases = {(sheet, drift) for sheet in scans for drift in DRIFT_SETTINGS}
    rows = index(results['measurements'], case_key)
    with gzip.open(args.results_dir / 'queries-and-proofs.jsonl.gz', 'rt', encoding='utf-8') as packets:
        proofs = index(map(json.loads, packets), case_key)
    assert set(rows) == set(proofs) == cases and len(cases) == 224

    lib = native_functions(args.core)
    for sheet, drift in sorted(cases):
        key = sheet, drift
        verify_case(lib, scans[sheet], tx, drift, proofs[key], rows[key])

    pair = results['version_pair']
    snapshot = Snapshot(json.loads((args.results_dir / 'version-snapshot.json').read_bytes()))
    first, second = pair['revisions']
    assert tuple(r['source_sheet'] for r in (first, second)) == ('RX04', 'RX04_BLOCKED')
    assert snapshot.validate(lib, pair['model_id'], bytes.fromhex(second['root']), 0, None) == 1
    for version, revision in enumerate((first, second)):
        root, model_hash, cost_hash, bundle_hash = snapshot.catalog[version]
        assert root.hex() == revision['root']
        query = make_query(tx, scans[revision['source_sheet']]['power_db'], DEFAULT_DRIFT)
        offsets, labels, costs, edges, lower, upper = query
        n, k, m = len(lower), len(labels), len(edges) // 4
        expected_model = (n, k, m, *offsets, *labels, *edges, *lower, *upper)
        assert ints(snapshot.get(model_hash, 'M')) == expected_model
        assert snapshot.costs(cost_hash, k) == tuple(costs)
        bundle = snapshot.get(bundle_hash, 'Q')
        assert ints(bundle[32:40]) == (2,)
        restricted_lower = [tx.index(-30)] * n
        restricted_upper = [tx.index(30)] * n
        queries = [query, [*query[:4], restricted_lower, restricted_upper]]
        stride = 16 * n + 32
        for i, expected in enumerate(queries):
            start = 40 + i * stride
            proof_at = start + 16 * n
            assert ints(bundle[start:proof_at]) == tuple(expected[4] + expected[5])
            packet = ints(snapshot.get(bundle[proof_at:start + stride], 'P'))
            assert packet[1] == revision['objective_centidb'][i] == ring_dp(expected)[0]
            assert packet[1:2 + n] == tuple(revision['headers'][i])

    metrics = {}
    for drift in DRIFT_SETTINGS:
        held_out = [row for row in rows.values() if row['split'] == 'held_out' and row['drift_deg'] == drift]
        assert len(held_out) == len({row['receiver_location'] for row in held_out}) == 51
        metrics[drift] = summary(held_out)
    output = {'verified_query_pairs': len(proofs), 'verified_versions': len(snapshot.catalog), 'held_out_metrics': metrics}
    print(json.dumps(output, indent=2))


if __name__ == '__main__':
    main()
