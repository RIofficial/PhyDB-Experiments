"""Run the same certified ring task on outdoor measurement-derived beam powers."""

import argparse
import gzip
import os
import hashlib
import json
import math
from pathlib import Path
from statistics import mean, median

from compare_native import witness_cost
from evaluate import DRIFT_SETTINGS, jumps, make_query, ring_dp
from r12_study import FUSED
from run import connect, measure, sql_certified, stats, write_json


TX_AZIMUTH = list(range(-45, 46, 5))
RX_AZIMUTH = list(range(-180, 180, 10))
BEAM_HPBW = 15
MAX_ATTENUATION_DB = 30
AREA_COUNTS = {'NTTCom': 52, 'WP': 25, 'Yuraku': 46}
STRATEGIES = ('deterministic', 'small', 'learned')
STRATEGY_SQL = '''
    WITH q(o,x,f,e,l,h) AS (VALUES (%s::bigint[],%s::bigint[],%s::bigint[],%s::bigint[],%s::bigint[],%s::bigint[]))
    SELECT b.objective, b.packet, phydb_verify(o,x,f,e,l,h,b.packet)
    FROM q CROSS JOIN LATERAL phydb_solve_batch(o,x,f,e,l,h,strategy=>%s) b
'''


def beam_loss(steering, measured_angle):
    angle = abs((steering - measured_angle + 180) % 360 - 180)
    return min(MAX_ATTENUATION_DB, 12 * (angle / BEAM_HPBW) ** 2)


def powers(clusters):
    # Incoherent cluster-power sum through a fixed azimuth-only pattern.
    strongest = max(c[4] for c in clusters)
    return [[
        10 * math.log10(sum(10 ** ((p - strongest - beam_loss(tx, ao_d) -
                                  beam_loss(rx, ao_a)) / 10)
                            for _, _, ao_d, ao_a, p, _, _, _ in clusters))
        for tx in TX_AZIMUTH] for rx in RX_AZIMUTH]


def compare_strategies(conn, q, expected, offset):
    sample = {name: [] for name in STRATEGIES}
    for i in range(len(STRATEGIES)):
        start = (i + offset) % len(STRATEGIES)
        for name in STRATEGIES[start:] + STRATEGIES[:start]:
            ms, (objective, packet, verified) = measure(
                lambda: conn.execute(STRATEGY_SQL, [*q, name]).fetchone()
            )
            assert verified and objective == expected and witness_cost(q, packet[2:2+len(q[4])]) == expected
            sample[name].append(ms)
    return sample


def evaluate(conn, locations, certificates):
    results = []
    for index, place in enumerate(locations):
        assert all(len(c) == 8 and all(math.isfinite(value) for value in c)
                   for c in place['clusters'])
        power = powers(place['clusters'])
        greedy = [row.index(max(row)) for row in power]
        greedy_jumps = jumps([TX_AZIMUTH[i] for i in greedy])
        for drift in DRIFT_SETTINGS:
            q = make_query(TX_AZIMUTH, power, drift)
            dp_ms, (exact, dp_ranks) = measure(lambda: ring_dp(q))
            original, packet = sql_certified(conn, q)
            opt_ms, proposal = measure(lambda: conn.execute(FUSED, q).fetchone()[0])
            n = len(RX_AZIMUTH)
            ranks = proposal[1:]
            assert original['objective'] == proposal[0] == exact >= 0
            assert witness_cost(q, packet[2:2+n]) == witness_cost(q, ranks) == witness_cost(q, dp_ranks) == exact
            if certificates is not None:
                certificates.append({'entry':place['entry'],'drift_deg':drift,
                                     'frozen_packet':packet,'topology_witness':proposal})
            solution_jumps = jumps([TX_AZIMUTH[i] for i in ranks])
            assert all(j <= drift for j in solution_jumps)
            results.append({
                'area': place['area'], 'entry': place['entry'], 'entry_sha256': place['sha256'],
                'drift_deg': drift, 'objective_centidb': exact, 'ranks': ranks,
                'greedy_violations': sum(j > drift for j in greedy_jumps),
                'solution_violations': sum(j > drift for j in solution_jumps),
                'modeled_beam_loss_db': mean(max(row)-row[i] for row,i in zip(power,ranks,strict=True)),
                'planner_trials_ms': compare_strategies(conn, q, exact, index) if drift == 15 else {},
                'ms_dp_client': dp_ms, 'ms_certified_frozen': original['ms'], 'ms_certified_r12': opt_ms,
            })
    return results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--clusters', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--data', type=Path, required=True)
    args = p.parse_args()
    raw = args.clusters.read_bytes()
    locations = json.loads(raw)
    assert len({x['entry'] for x in locations}) == len(locations) == sum(AREA_COUNTS.values())
    for area, count in AREA_COUNTS.items():
        assert sum(x['area'] == area for x in locations) == count
    with connect() as conn:
        assert conn.execute('SHOW data_directory').fetchone()[0] == str(args.data)
        assert args.data.parent.name.startswith('pg-r12.')
        assert conn.execute('SHOW listen_addresses').fetchone()[0] == ''
        certificates = [] if os.environ.get('PHYDB_EVIDENCE_TEST_VERSION') in ('1.7','1.8','1.9','1.10','1.11','1.12','1.13','1.14','1.15') else None
        rows = evaluate(conn, locations, certificates)
    if certificates is not None:
        with gzip.open(args.out/'outdoor-certificates.jsonl.gz','wt',encoding='utf-8') as stream:
            for row in certificates:
                stream.write(json.dumps(row,separators=(',',':'))+'\n')
    summary = {}
    for drift in DRIFT_SETTINGS:
        batch = [r for r in rows if r['drift_deg'] == drift]
        summary[drift] = {
            'queries': len(batch), 'adjacent_edges': len(batch) * len(RX_AZIMUTH),
            'modeled_loss_p50_db': median(r['modeled_beam_loss_db'] for r in batch),
            'independent_greedy_violations': sum(r['greedy_violations'] for r in batch),
            'certified_violations': sum(r['solution_violations'] for r in batch),
            **{metric:stats([row[metric] for row in batch]) for metric in
               ('ms_dp_client','ms_certified_frozen','ms_certified_r12')},
        }
    planner = {
        area: {name: stats([median(row['planner_trials_ms'][name]) for row in rows
                           if row['drift_deg'] == 15 and (area == 'all' or row['area'] == area)])
               for name in STRATEGIES}
        for area in ('all', *AREA_COUNTS)
    }
    write_json(args.out/'mmwave-results.json', {
        'dataset': 'https://doi.org/10.5281/zenodo.21109349',
        'input_sha256': hashlib.sha256(raw).hexdigest(),
        'areas': AREA_COUNTS, 'published_cluster_tables': len(locations),
        'clusters': sum(len(x['clusters']) for x in locations),
        'pattern_hpbw_deg': BEAM_HPBW, 'pattern_max_attenuation_db': MAX_ATTENUATION_DB,
        'scope': 'modeled beam responses from measured cluster powers and azimuths, offline',
        'queries': len(rows), 'summary': summary, 'planner_at_15deg': planner, 'rows': rows,
    })
    print('PASS', len(rows), 'outdoor measurement-derived ring queries', json.dumps(summary,indent=2))


if __name__ == '__main__':
    main()