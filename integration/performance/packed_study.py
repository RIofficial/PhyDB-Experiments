"""Paired full and adaptive snapshot encodings under the original Gate 5 synthetic histories."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
from statistics import median

import psycopg
from psycopg import sql

from run import ZERO, audit_one, connect, measure, publish_one, read_one, stats, wal_position, write_json
from workloads import vectors


ARMS = ('original', 'snapshot', 'packed_full', 'adaptive', 'packed_verified', 'packed_fast', 'packed_reuse')
PACKED_ARMS = frozenset(('packed_full', 'adaptive', 'packed_verified', 'packed_fast', 'packed_reuse'))
PACKED_PUBLISH = 'SELECT bench_packed.publish(%s,%s,' + ','.join(['%s::bigint[]'] * 8) + ',%s,%s,%s,%s)'


def create_arm(admin, name, arm, repo):
    admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
    with connect(name) as conn:
        conn.execute('CREATE EXTENSION phydb')
        conn.execute('CREATE EXTENSION phydb_evidence')
        if arm == 'snapshot' or arm in PACKED_ARMS:
            conn.execute((repo / 'integration/benchmark/snapshot.sql').read_text(encoding='utf-8'), prepare=False)
        if arm in PACKED_ARMS:
            conn.execute((repo / 'postgresql/performance/packed.sql').read_text(encoding='utf-8'), prepare=False)
        if arm == 'release':
            conn.execute("ALTER EXTENSION phydb_evidence UPDATE TO '1.6'")
        for flag in ('fsync', 'synchronous_commit', 'full_page_writes'):
            assert conn.execute('SHOW ' + flag).fetchone()[0] == 'on'
        assert conn.execute('SHOW wal_compression').fetchone()[0] == 'off'


def publish_revision(conn, arm, case, i, parent):
    if arm in PACKED_ARMS:
        use_native_verification = arm in ('packed_verified', 'packed_fast', 'packed_reuse')
        fast_codec = arm in ('packed_fast', 'packed_reuse')
        options = [arm == 'adaptive', use_native_verification, fast_codec, arm == 'packed_reuse']
        return conn.execute(PACKED_PUBLISH, [case['id'], parent, *vectors(case, i), *options]).fetchone()[0]
    return publish_one(conn, 'snapshot' if arm == 'snapshot' else 'phydb_zlib', case, i, parent)


def run_case(conn, arm, case):
    conn.execute('CHECKPOINT')
    wal_start = wal_position(conn)
    root = ZERO
    versions = []
    for i, version in enumerate(case['versions']):
        ms, root = measure(lambda: publish_revision(conn, arm, case, i, root))
        versions.append({'regime': version['regime'], 'root': root.hex(), 'ms': ms})
    wal_bytes = wal_position(conn) - wal_start
    packed = arm in PACKED_ARMS
    method = 'snapshot' if arm == 'snapshot' else 'phydb_zlib'
    if packed:
        audit = lambda: conn.execute('SELECT bench_packed.audit(%s,%s,0)', (case['id'], root)).fetchone()[0]
        read = lambda target, i: conn.execute('SELECT bench_packed.result_at(%s,%s,%s)', (case['id'], target, i)).fetchone()[0]
    else:
        audit = lambda: audit_one(conn, method, case['id'], root)
        read = lambda target, i: read_one(conn, method, case['id'], target, i)
    audit_ms, count = measure(audit)
    assert count == len(versions)
    selected_versions = (0, len(versions) // 2, len(versions) - 1)
    read_ms, headers = measure(lambda: [[read(bytes.fromhex(versions[j]['root']), i)[0] for i in range(3)]
                                       for j in selected_versions])
    modes = {}
    reused_proofs = 0
    if packed:
        modes = dict(conn.execute('SELECT mode,count(*) FROM bench_packed.version WHERE id=%s GROUP BY mode',
                                  (case['id'],)))
        reused_proofs = conn.execute('SELECT count(*) FROM bench_packed.version WHERE id=%s AND reused_proof',
                                      (case['id'],)).fetchone()[0]
    return {'id': case['id'], 'wal_bytes': wal_bytes, 'audit_ms': audit_ms, 'sample_read_ms': read_ms,
            'sample_objectives': headers, 'versions': versions, 'modes': modes, 'reused_proof_versions': reused_proofs}


def properties(admin, name, arm, cases):
    namespace = {'original': 'phydb_evidence', 'release': 'phydb_evidence', 'snapshot': 'bench_snapshot'}.get(arm, 'bench_packed')
    outputs = []
    with connect(name) as conn:
        for case in cases:
            outputs.append(run_case(conn, arm, case))
        size, = conn.execute('''SELECT sum(pg_total_relation_size(c.oid)) FROM pg_class c
                                 JOIN pg_namespace n ON n.oid=c.relnamespace
                                 WHERE n.nspname=%s AND c.relkind='r' ''', [namespace]).fetchone()
    samples = [v for result in outputs for v in result['versions']]
    return {'histories': outputs, 'serial_p50_ms': stats([v['ms'] for v in samples])['p50'],
            'versions_s': 1000 * len(samples) / sum(v['ms'] for v in samples), 'wal_bytes': sum(r['wal_bytes'] for r in outputs),
            'relation_bytes': int(size), 'by_regime': {regime: stats([v['ms'] for v in samples if v['regime'] == regime])
                                                      for regime in sorted({v['regime'] for v in samples})}}


def negative_cases(dbname, fixture):
    case = {**fixture, 'id': '9a899c6e-dd71-51c6-9694-c8719fee2f72'}
    with connect(dbname) as conn:
        root = publish_revision(conn, 'adaptive', case, 0, ZERO)
        try:
            with conn.transaction():
                publish_revision(conn, 'adaptive', case, 1, ZERO)
        except psycopg.Error as error:
            assert error.sqlstate == '40001'
        else:
            raise AssertionError('stale head accepted')
        with conn.transaction(force_rollback=True):
            new_root = publish_revision(conn, 'adaptive', case, 1, root)
            assert conn.execute('SELECT bench_packed.audit(%s,%s,0)', (case['id'], new_root)).fetchone()[0] == 2
        assert conn.execute('SELECT bench_packed.audit(%s,%s,0)', (case['id'], root)).fetchone()[0] == 1
        with conn.transaction(force_rollback=True):
            conn.execute('UPDATE bench_packed.version SET packet_count=1 WHERE id=%s', [case['id']])
            try:
                with conn.transaction():
                    conn.execute('SELECT bench_packed.audit(%s,%s,0)', (case['id'], root)).fetchone()
            except psycopg.Error as error:
                assert error.sqlstate == 'XX001'
            else:
                raise AssertionError('modified packet framing accepted')
    with connect(dbname) as conn, conn.transaction(force_rollback=True):
        ref_model, index, trusted = conn.execute(
            'SELECT id,version,root FROM bench_packed.version WHERE packet_size=0 ORDER BY version LIMIT 1'
        ).fetchone()
        reference, = conn.execute('SELECT bench_packed.result_at(%s,%s,0)', (ref_model,trusted)).fetchone()
        assert reference is not None
        conn.execute('UPDATE bench_packed.version SET packet_count=1 WHERE id=%s AND version=%s',
                     (ref_model,index-1))
        try:
            with conn.transaction():
                conn.execute('SELECT bench_packed.result_at(%s,%s,0)', (ref_model,trusted)).fetchone()
        except psycopg.Error as error:
            assert error.sqlstate == 'XX001'
        else:
            raise AssertionError('damaged materialized parent led to an accepted reference')
    return {'stale_head': True, 'atomic_rollback': True, 'tampered_packet_framing': True,
            'tampered_packet_parent_rejected': True}


def audit_synthetic(repo, cases, known):
    # Keep audit timing outside every publisher/snapshot comparison window.
    with connect('packed_0_original') as conn:
        conn.execute((repo / 'postgresql/performance/reads.sql').read_text(encoding='utf-8'), prepare=False)
        contexts, versions = conn.execute(
            'SELECT count(DISTINCT (id, model_hash, cost_hash, bundle_hash)), count(*) '
            'FROM phydb_evidence._versions'
        ).fetchone()
        runs = []
        arms = ('original', 'optimized')
        for repeat in range(8):
            for arm in arms[repeat % 2:] + arms[:repeat % 2]:
                ms_total = 0.0
                count_total = 0
                for case in cases:
                    roots = known[case['id']]
                    root = bytes.fromhex(roots[-1])
                    if arm == 'original':
                        ms, count = measure(lambda: audit_one(conn, 'phydb_zlib', case['id'], root))
                    else:
                        ms, count = measure(lambda: conn.execute(
                            'SELECT phydb_readopt.audit(%s,%s,0)', (case['id'], root)
                        ).fetchone()[0])
                    assert count == len(roots)
                    ms_total += ms
                    count_total += count
                assert count_total == versions
                runs.append({'round': repeat, 'arm': arm, 'audit_ms': ms_total})
    return {
        'contexts': contexts, 'versions': versions, 'runs': runs,
        'summary': {arm: stats([r['audit_ms'] for r in runs if r['arm'] == arm]) for arm in arms}
    }


def release_audits(runs):
    arms = ('original', 'snapshot', 'release')
    return {
        'contexts': 222, 'versions': 222,
        'summary': {arm: stats([sum(h['audit_ms'] for h in r[arm]['histories']) for r in runs])
                    for arm in arms},
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ('--repo', '--data', '--out'):
        p.add_argument(flag, type=Path, required=True)
    p.add_argument('--comparison', choices=('all','reuse','release'), default='all')
    args = p.parse_args()
    arms = {'all': ARMS, 'reuse': ('original', 'snapshot', 'packed_fast', 'packed_reuse'),
            'release': ('original', 'snapshot', 'release')}[args.comparison]
    log = args.repo / 'integration-logs/gate5'
    cases = json.loads((log / 'history-inputs.json').read_bytes())
    known = {row['id']: row['roots'] for row in json.loads((log / 'serial-runs.json').read_bytes())
             if row['method'] == 'phydb_zlib'}
    assert len(cases) == len(known) == 6
    runs = []
    with connect() as admin:
        assert args.data.parent.name.startswith('pg-r09.') and os.getuid() != 0
        assert Path(os.environ['PGHOST']).resolve() == args.data.parent
        assert admin.execute('SHOW data_directory').fetchone()[0] == str(args.data)
        assert not admin.execute('SHOW listen_addresses').fetchone()[0]
        for rep in range(len(arms)):
            trial = {}
            for arm in arms[rep:] + arms[:rep]:
                name = f'packed_{rep}_{arm}'
                create_arm(admin, name, arm, args.repo)
                trial[arm] = properties(admin, name, arm, cases)
            for original, snapshot, *candidates in zip(*(trial[arm]['histories'] for arm in arms), strict=True):
                assert [v['root'] for v in original['versions']] == known[original['id']]
                for arm, row in zip(arms[2:], candidates, strict=True):
                    reference = original if arm == 'release' else snapshot
                    assert [v['root'] for v in row['versions']] == [v['root'] for v in reference['versions']]
                    assert original['sample_objectives'] == snapshot['sample_objectives'] == row['sample_objectives']
            runs.append(trial)
            write_json(args.out / 'runs.json', runs)
            print('Paired round', rep, {arm: round(trial[arm]['versions_s'], 2) for arm in arms})
        negative = negative_cases(f'packed_{len(arms)-1}_packed_reuse', cases[0]) if 'packed_reuse' in arms else {}
    summary = {}
    for arm in arms:
        keys = ('versions_s', 'serial_p50_ms', 'wal_bytes', 'relation_bytes')
        summary[arm] = {key: median(r[arm][key] for r in runs) for key in keys}
    usages = Counter()
    for h in runs[0].get('adaptive', {'histories': []})['histories']:
        usages.update(h['modes'])
    reuse_counts = [sum(h['reused_proof_versions'] for h in run['packed_reuse']['histories']) for run in runs if 'packed_reuse' in run]
    write_json(args.out / 'summary.json', {
        'summary': summary, 'adaptive_modes_first_pair': usages,
        'reused_proofs_per_pair': reuse_counts, 'acceptance': negative,
    })
    print(summary, usages, negative)
    audits = audit_synthetic(args.repo, cases, known) if args.comparison != 'release' else release_audits(runs)
    write_json(args.out / 'audit-synthetic.json', audits)
    print('Synthetic history audit:', audits['contexts'], '/', audits['versions'], audits['summary'])


if __name__ == '__main__':
    main()
