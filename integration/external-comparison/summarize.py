#!/usr/bin/env python3
"""Recheck the archived spectrum certificates and summarize the three paired experiments."""

import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from checkpoint_audit import native_check
from compare import R07_SHA256, spectrum_query
from compare_native import native_functions
from flow_baseline import verify_certificate
from run import stats


def solver_summary(rows):
    sampled = [row for row in rows if 'cp_sat' in row]
    return {'queries': len(rows), 'sql_ms': stats([r['postgresql']['ms'] for r in rows]),
            'dp_ms': stats([r['dense_dp_ms'] for r in rows]), 'sampled_queries': len(sampled),
            'sampled_sql_ms': stats([r['postgresql']['ms'] for r in sampled]),
            'sampled_dp_ms': stats([r['dense_dp_ms'] for r in sampled]),
            'sampled_flow_ms': stats([r['certified_ortools_flow']['total_ms'] for r in sampled]),
            'cp_sat_status': dict(Counter(r['cp_sat']['status'] for r in sampled)),
            'cp_sat_optimal_ms': stats([r['cp_sat']['end_to_end_ms'] for r in sampled if r['cp_sat']['status'] == 'OPTIMAL'])}


def policy_summary(metrics):
    return {'p50_excess_db': median(r['mean_excess_db'] for r in metrics),
            'p50_movement_khz': median(r['movement_khz'] for r in metrics),
            'total_switches': sum(r['switches'] for r in metrics),
            'violations_of_24_khz': sum(r['edges_beyond_default_drift'] for r in metrics)}


def reference_summary(full, name):
    references = [row['simple_references'][name] for row in full]
    gaps = [r['objective'] - case['postgresql']['objective'] for r, case in zip(references, full, strict=True)
            if r['objective'] is not None]
    return {**policy_summary(references), 'feasible_blocks': len(gaps), 'gap_centidb': stats(gaps),
            'strictly_worse': sum(gap > 0 for gap in gaps)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('measurement_json', type=Path)
    parser.add_argument('--core', required=True, type=Path)
    args = parser.parse_args()
    runs = {phase: json.loads((args.archive / phase / 'results.json').read_bytes())
            for phase in ('r07', 'spectrum', 'storage')}
    assert runs['r07']['input_sha256'] == R07_SHA256
    measurement_bytes = args.measurement_json.read_bytes()
    data = json.loads(measurement_bytes)
    assert runs['spectrum']['input_sha256'] == runs['storage']['input_sha256'] == sha256(measurement_bytes).hexdigest()

    rows = {(row['block'], row['arm']): row for row in runs['spectrum']['rows']}
    lib = native_functions(args.core)
    with gzip.open(args.archive / 'spectrum' / 'spectrum-queries-and-proofs.jsonl.gz', 'rt', encoding='utf-8') as archive:
        proofs = list(map(json.loads, archive))
    assert set(rows) == {(p['block'], p['arm']) for p in proofs} and len(proofs) == len(rows) == 192
    for proof in proofs:
        row = rows[proof['block'], proof['arm']]
        q = proof['query']
        expected = spectrum_query(data['blocks'][proof['block']]['median_power_dbm'], data['center_offsets_khz'],
                                  row['drift_khz'], row['weight_centidb_per_khz'])
        assert q == expected
        n, k, m = len(q[4]), len(q[1]), len(q[3]) // 4
        objective, *ranks = native_check(lib, n, k, m, q, proof['phydb'])
        assert objective == row['postgresql']['objective'] == verify_certificate(q, bytes.fromhex(proof['ortools_hex']))
        assert ranks == row['scenario_metrics']['selected_ranks']

    full = [row for (_, arm), row in rows.items() if arm == 'full']
    storage = runs['storage']['rows']
    assert len(storage) == 8
    assert len({tuple(v['root'] for v in row['versions']) for row in storage}) == 1
    assert all(row['audited_versions'] == 48 for row in storage)
    publication = {}
    for encoding in ('raw', 'zlib'):
        group = [row for row in storage if row['encoding'] == encoding]
        publication[encoding] = {
            'replicates': len(group), 'p50_of_commit_p50_ms': median(median(v['commit_ms'] for v in row['versions']) for row in group),
            'median_wal_bytes': median(row['wal_bytes'] for row in group),
            'median_relation_bytes': median(row['storage']['total_bytes'] for row in group),
            'median_certificate_payload_bytes': median(row['storage']['encoded_certificate_payload_bytes'] for row in group),
        }
    payload = {'r07': {task: solver_summary([row for row in runs['r07']['rows'] if row['task'] == task])
                      for task in ('UWB', 'WLAN')},
               'spectrum_exact': solver_summary(list(rows.values())), 'spectrum_full': solver_summary(full),
               'spectrum_ablations': {arm: policy_summary([row['scenario_metrics'] for (_, a), row in rows.items() if a == arm])
                                      for arm in sorted({a for _, a in rows})},
               'spectrum_references': {name: reference_summary(full, name)
                                       for name in ('static', 'pointwise', 'constrained_greedy')},
               'compression_ablation': publication}
    print(json.dumps(payload, indent=2))


if __name__ == '__main__':
    main()
