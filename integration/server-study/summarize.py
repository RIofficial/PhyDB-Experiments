#!/usr/bin/env python3
"""Summarize server-study logs after validating completed comparisons."""

import argparse
import json
from pathlib import Path
from statistics import median


def load(path):
    return json.loads(path.read_bytes())


def candidate_rollup(logs):
    results = {}
    for tag in ('r02', 'r03-off', 'r03-pglz', 'r04-off', 'r04-pglz'):
        data = load(logs / tag / 'results.json')
        assert data['environment']['version'].startswith('PostgreSQL 18.7') and len(data['runs']) == 3
        rows = {}
        for arm in data['runs'][0]['arms']:
            matches = [run['arms'][arm] for run in data['runs']]
            assert all(row['serial_summary']['n'] == 222 for row in matches)
            rows[arm] = {'serial_versions_per_s': median(r['serial_summary']['versions_per_s'] for r in matches),
                         'parallel_versions_per_s': median(r['parallel']['versions_per_s'] for r in matches),
                         'serial_p50_ms': median(r['serial_summary']['p50_ms'] for r in matches),
                         'serial_p95_ms': median(r['serial_summary']['p95_ms'] for r in matches),
                         'postgresql_relation_bytes': median(r['serial_total_relation_bytes'] for r in matches),
                         'wal_bytes': median(r['wal_bytes'] for r in matches)}
        results[tag] = rows
    return results


def rollup_ablations(logs):
    sharing = load(logs / 'ablations' / 'cost-sharing.json')['runs']
    assert len(sharing) == 8 and all(r['versions'] == 222 for r in sharing)
    rollup = {}
    for arm in ('shared', 'per_version'):
        rows = [r for r in sharing if r['mode'] == arm]
        assert len(rows) == 4
        keys = ('object_rows', 'encoded_bytes', 'relation_bytes', 'wal_bytes', 'read_and_verify_ms')
        rollup[arm] = {key: median(r[key] for r in rows) for key in keys}
        rollup[arm]['commit_p50_ms'] = median(median(r['latency_ms']) for r in rows)
    checkpoint = load(logs / 'ablations' / 'equal-trust-checkpoint.json')['runs']
    assert len(checkpoint) == 6 and all(r['earliest'] == 0 and r['prefix_versions'] == 37 for r in checkpoint)
    comparison = []
    for row in checkpoint:
        timings = row['audit_ms']
        assert len(timings['stored_checkpoint']) == len(timings['external_pin']) == 8
        comparison.append({'group': row['group'],
                           'external_pin_p50_ms': median(timings['external_pin']),
                           'stored_checkpoint_p50_ms': median(timings['stored_checkpoint']),
                           'install_ms': row['checkpoint_publish_ms'], 'install_wal_bytes': row['checkpoint_wal_bytes']})
    return {'share_cost_objects': rollup, 'equal_retention_checkpoints': comparison}


def soak_rollup(soaks, profile, expected_arms):
    outputs = []
    for i, arm in enumerate(expected_arms):
        path = soaks / f'r08-{profile}-{i}-{arm}' / 'run' / 'soak-results.json'
        row = load(path)
        assert row['arm'] == arm and row['audit_status'] == 'passed' and row['clients'] == 8
        ops = row['operations']
        n = sum(r['latency_ms']['n'] for r in ops.values())
        versions = sum(a['versions'] for a in row['audits'])
        assert n == row['completed_operations'] and versions == ops['publish']['latency_ms']['n'] + 2
        assert row['settings']['fsync'] == row['settings']['synchronous_commit'] == row['settings']['full_page_writes'] == 'on'
        outputs.append({'arm': arm, 'seconds_requested': row['seconds_requested'], 'seconds_observed': row['seconds_observed'],
                        'settings': row['settings'], 'load': row['load'], 'input_sha256': row['measurements_sha256'],
                        'operations': ops, 'completed_operations': n, 'audited_versions': versions,
                        'audit_ms': sum(a['audit_ms'] for a in row['audits']),
                        'wal_bytes': row['wal_bytes'], 'wal_bytes_per_publication': row['wal_bytes'] / (versions - 2),
                        'relation_bytes': row['relation_bytes'], 'memory_kib': max(w['after_kib']['VmHWM'] for w in row['workers'])})
    for row in outputs[1:]:
        assert all(row[key] == outputs[0][key] for key in ('seconds_requested', 'settings', 'load', 'input_sha256'))
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    args = parser.parse_args()
    data = args.archive
    cancellations = (data / 'r05' / 'native-cancellations.log').read_text(encoding='utf-8').splitlines()
    assert all('status=-4' in line and 'reason=1' in line for line in cancellations) and cancellations
    control = load(data / 'r05' / 'control.json')
    assert control['same_connection_recovery'] and control['publication_quota'] == '54000'
    output = {'candidates': candidate_rollup(data), 'r05': {'native_cancel_events': len(cancellations), **control},
              'ablations': rollup_ablations(data),
              'saturated': soak_rollup(data / 'soak-logs', 'saturated', ('phydb12', 'snapshot', 'snapshot', 'phydb12')),
              'endurance': soak_rollup(data / 'soak-logs', 'endurance', ('snapshot', 'phydb12'))}
    print(json.dumps(output, indent=2))


if __name__ == '__main__':
    main()
