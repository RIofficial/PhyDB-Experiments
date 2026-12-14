"""Test PG path/ring solver plus an independently implemented dense optimality check."""

import argparse
import gzip
import json
import os
from pathlib import Path
import random
from uuid import UUID

import psycopg

from compare import dense_path
from evaluate import ring_dp
from compare_native import exhaustive_minimum, witness_cost
from run import PUBLISH, ZERO, connect, measure, sql_certified, stats, write_json


DP = '''WITH input(o,x,f,e,l,h) AS (VALUES (%s::bigint[],%s::bigint[],%s::bigint[],%s::bigint[],%s::bigint[],%s::bigint[])),
         solved AS MATERIALIZED (SELECT *, phydb_dpopt.solve(o,x,f,e,l,h) AS result FROM input)
         SELECT result, phydb_dpopt.verify(o,x,f,e,l,h,result) FROM solved'''
TOPOLOGY = 'phydb_evidence.solve_topology' if os.environ.get('PHYDB_STUDY_RELEASE') == '1' else 'phydb_dpopt.certified'
FUSED = f'SELECT {TOPOLOGY}(' + ','.join(['%s::bigint[]'] * 6) + ')'
FUSED_BINARY = FUSED.replace('%s','%b')
FROZEN_BINARY = '''WITH input(o,x,f,e,l,h) AS (VALUES (%b::bigint[],%b::bigint[],%b::bigint[],%b::bigint[],%b::bigint[],%b::bigint[]))
    SELECT b.objective, b.packet, phydb_verify(o,x,f,e,l,h,b.packet)
    FROM input CROSS JOIN LATERAL phydb_solve_batch(o,x,f,e,l,h) b'''
RESIDENT_FROZEN = '''SELECT b.objective, b.packet FROM r12_input,
    LATERAL phydb_solve_batch(o,x,f,e,l,h) b WHERE id=%s AND phydb_verify(o,x,f,e,l,h,b.packet)'''
RESIDENT_R12 = f'SELECT {TOPOLOGY}(o,x,f,e,l,h) FROM r12_input WHERE id=%s'
CHECK = 'SELECT phydb_dpopt.verify(' + ','.join(['%s::bigint[]'] * 7) + ')'


def small_cases():
    rng = random.Random(2026121212)
    for j in range(160):
        n = rng.randint(1, 5)
        width = [rng.randint(1, 4) for _ in range(n)]
        offsets, labels, costs, lower, upper = [0], [], [], [], []
        for k in width:
            labels.extend(sorted(rng.sample(range(-13, 14), k)))
            costs.extend(rng.randrange(24) for _ in range(k))
            lo, hi = sorted((rng.randrange(k), rng.randrange(k)))
            lower.append(lo)
            upper.append(hi)
            offsets.append(offsets[-1] + k)
        adjacent = [(i, i + 1) for i in range(n - 1)]
        if j % 2 and n >= 3:
            adjacent.append((0, n - 1))
        rng.shuffle(adjacent)
        edges = [value for i, k in adjacent for value in (i, k, rng.randrange(27), rng.randrange(4))]
        yield [offsets, labels, costs, edges, lower, upper]


def dp(conn, q):
    answer, checked = conn.execute(DP, q).fetchone()
    assert checked and (answer == [-1] or witness_cost(q, answer[1:]) == answer[0])
    return answer


def acceptance(conn):
    checked = 0
    for q in small_cases():
        answer = dp(conn, q)
        assert conn.execute(FUSED, q).fetchone()[0] == answer
        reference, _ = sql_certified(conn, q)
        assert answer[0] == exhaustive_minimum(q) == reference['objective']
        modified = [answer[0] + 1, *answer[1:]]
        assert conn.execute(CHECK, [*q, modified]).fetchone()[0] is False
        checked += 1
    unsupported = [[0, 1, 2, 3], [0, 1, 2], [1, 1, 1], [0, 2, 5, 1], [0, 0, 0], [0, 0, 0]]
    try:
        conn.execute(DP, unsupported).fetchone()
    except psycopg.Error as error:
        assert error.sqlstate == '22023'
    else:
        raise AssertionError('non-path graph accepted by a specialized solver')
    return {'exhaustive_cases': checked, 'modified_objectives_rejected': checked, 'unsupported_graph_rejected': True}


def cases(repo):
    r07 = repo / 'integration-logs/external-comparison/inputs/r07-queries-and-proofs.jsonl.gz'
    with gzip.open(r07, 'rt', encoding='utf-8') as stream:
        for line in stream:
            row = json.loads(line)
            yield row['meta']['task'], row['query'], row['meta']['objective']
    beam = repo / 'integration-logs/real-phy/queries-and-proofs.jsonl.gz'
    with gzip.open(beam,'rt',encoding='utf-8') as stream:
        for line in stream:
            row = json.loads(line)
            assert row['phydb'][0] == 0
            yield 'beam-ring', row['query'], row['phydb'][1]
    if os.environ.get('PHYDB_STUDY_RELEASE') == '1':
        spectrum = repo / 'integration-logs/external-comparison/inputs/spectrum-queries-and-proofs.jsonl.gz'
        with gzip.open(spectrum, 'rt', encoding='utf-8') as stream:
            for line in stream:
                row = json.loads(line)
                assert row['phydb'][0] == 0
                yield '868MHz', row['query'], row['phydb'][1]


def authenticated_execution(conn, qcases):
    """Exercise the shipping R12 SQL entry through stored Format-83 commitments."""
    groups = {}
    for task, q, expected in qcases:
        groups.setdefault(task, []).append((q, expected))
    rows = []
    for group, (task, cases_for_task) in enumerate(groups.items()):
        for sequence, index in enumerate((0, len(cases_for_task)//2, len(cases_for_task)-1)):
            q, opt = cases_for_task[index]
            model = UUID(int=160000 + group * 3 + sequence)
            root, = conn.execute(PUBLISH, [model, ZERO, *q, [], [], True]).fetchone()
            shifted = [*q[:2], [value + 1 for value in q[2]], *q[3:]]
            latest, = conn.execute(PUBLISH, [model, root, *shifted, [], [], True]).fetchone()
            assert conn.execute('SELECT phydb_evidence.audit(%s,%s,0)', (model,latest)).fetchone()[0] == 2
            for pin, query, expected in ((root,q,opt), (latest,shifted,opt+len(q[4]))):
                samples = []
                for _ in range(5):
                    elapsed, result = measure(lambda: conn.execute(
                        'SELECT phydb_evidence.query_topology_at(%s,%s,%s::bigint[],%s::bigint[])',
                        (model,pin,*query[4:]), binary=True,
                    ).fetchone()[0])
                    assert result[0] == expected == witness_cost(query,result[1:])
                    samples.append(elapsed)
                canonical, = conn.execute('SELECT phydb_evidence.result_at(%s,%s,0)', (model,pin)).fetchone()
                assert canonical[0] == expected == witness_cost(query,canonical[1:])
                rows.append({'task':task,'input_index':index,'trusted_root':pin.hex(),
                             'objective':expected, 'sql_latency_ms':stats(samples)})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('--repo', '--data', '--out'):
        parser.add_argument(flag, type=Path, required=True)
    parser.add_argument('--resident-only', action='store_true')
    args = parser.parse_args()
    qcases = list(cases(args.repo))
    expected_cases = 884 if os.environ.get('PHYDB_STUDY_RELEASE') == '1' else 692
    assert len(qcases) == expected_cases
    results = []
    certificates = []
    with connect() as conn:
        assert args.data.parent.name.startswith('pg-r12.') and args.data.stat().st_uid == os.getuid()!=0
        assert Path(os.environ['PGHOST']).resolve() == args.data.parent
        assert conn.execute('SHOW data_directory').fetchone()[0] == str(args.data)
        if args.resident_only:
            assert conn.execute("SELECT extversion FROM pg_extension WHERE extname='phydb_evidence'").fetchone()[0] == os.environ.get('PHYDB_EVIDENCE_TEST_VERSION','1.6')
            rows = authenticated_execution(conn,qcases)
            write_json(args.out/'authenticated-topology.json', {'rows':rows, 'sql_calls':5*len(rows)})
            print('PASS',len(rows),'trusted historical roots through the official topology API')
            return
        checks = acceptance(conn)
        conn.execute('CREATE TEMP TABLE r12_input (id integer PRIMARY KEY,o bigint[],x bigint[],f bigint[],e bigint[],l bigint[],h bigint[])')
        with conn.cursor() as cursor:
            cursor.executemany('INSERT INTO r12_input VALUES (%s,%s,%s,%s,%s,%s,%s)',
                               ((i, *q) for i, (_, q, _) in enumerate(qcases)))
        for i, (task, q, expected) in enumerate(qcases):
            if i % 2:
                elapsed, answer = measure(lambda: dp(conn,q))
                reference, _ = sql_certified(conn,q)
            else:
                reference, _ = sql_certified(conn,q)
                elapsed, answer = measure(lambda: dp(conn,q))
            baseline = ring_dp if task == 'beam-ring' else dense_path
            baseline_ms, (baseline_value, baseline_ranks) = measure(lambda: baseline(q))
            assert baseline_value == expected and witness_cost(q, baseline_ranks) == expected
            fused_ms, fused = measure(lambda: conn.execute(FUSED, q).fetchone()[0])
            if i % 2:
                binary_ms, binary = measure(lambda: conn.execute(FUSED_BINARY, q, binary=True).fetchone()[0])
                base_binary_ms, base_binary = measure(lambda: conn.execute(FROZEN_BINARY, q, binary=True).fetchone())
            else:
                base_binary_ms, base_binary = measure(lambda: conn.execute(FROZEN_BINARY, q, binary=True).fetchone())
                binary_ms, binary = measure(lambda: conn.execute(FUSED_BINARY, q, binary=True).fetchone()[0])
            assert base_binary[2] and binary == fused and base_binary[0] == expected
            resident_ms, resident = measure(lambda: conn.execute(RESIDENT_R12, (i,)).fetchone()[0])
            base_resident_ms, checked = measure(lambda: conn.execute(RESIDENT_FROZEN, (i,)).fetchone())
            assert answer == fused == resident and answer[0] == reference['objective'] == expected == checked[0]
            if os.environ.get('PHYDB_EVIDENCE_TEST_VERSION') in ('1.7','1.8','1.9','1.10','1.11','1.12','1.13','1.14','1.15'):
                certificates.append({'task':task,'input_index':i,'objective':expected,
                                     'frozen_packet':base_binary[1], 'topology_witness':binary})
            results.append({'task': task, 'r12_ms': elapsed, 'frozen_ms': reference['ms'], 'objective': expected,
                            'fused_ms': fused_ms, 'resident_ms': resident_ms, 'frozen_resident_ms': base_resident_ms,
                            'fused_binary_ms': binary_ms, 'frozen_binary_ms': base_binary_ms,
                            'standalone_dp_ms': baseline_ms, 'r12_bytes': 8 * len(answer), 'frozen_bytes': reference['packet_bytes']})
    groups = {}
    for task in dict.fromkeys(task for task, _, _ in qcases):
        rows = [row for row in results if row['task'] == task]
        groups[task] = {key: stats([row[key] for row in rows]) for key in ('r12_ms','frozen_ms','fused_ms','resident_ms','frozen_resident_ms','standalone_dp_ms','fused_binary_ms','frozen_binary_ms','r12_bytes','frozen_bytes')}
    write_json(args.out / 'results.json', {'groups': groups, 'acceptance': checks, 'rows': results})
    if certificates:
        with gzip.open(args.out/'topology-certificates.jsonl.gz','wt',encoding='utf-8') as stream:
            for row in certificates:
                stream.write(json.dumps(row,separators=(',',':'))+'\n')
    print('PASS', len(results), 'archived exact objectives', checks)
    print(json.dumps(groups,indent=2))


if __name__ == '__main__':
    main()
