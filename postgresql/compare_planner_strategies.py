#!/usr/bin/env python3
"""Compare frozen optimizer strategies on fixed topology groups, with exact enumeration."""

import hashlib
import itertools
import json
import random
from statistics import median, quantiles

from compare_native import exhaustive_minimum, sql_array


STRATEGIES = ('deterministic', 'small', 'learned')
SEED = 20261209
MODELS_PER_GROUP = 8
REPETITIONS = 9


def topologies():
    yield 'path', 8, [(i, i + 1) for i in range(7)]
    yield 'chorded_cycle', 7, [(i, i + 1) for i in range(6)] + [(0, 6), (1, 4), (2, 5)]
    yield 'ladder', 6, [(0, 1), (1, 2), (3, 4), (4, 5), (0, 3), (1, 4), (2, 5)]
    yield 'disconnected_triangles', 6, [(0, 1), (0, 2), (1, 2), (3, 4), (3, 5), (4, 5)]


def inputs_for(group, variables, links):
    rng = random.Random(f'{SEED}/{group}')
    for model in range(MODELS_PER_GROUP):
        offsets = tuple(range(0, 3 * (variables + 1), 3))
        labels = tuple(label for _ in range(variables) for label in sorted(rng.sample(range(-3, 7), 3)))
        costs = tuple(rng.randrange(16) for _ in labels)
        edges = tuple(itertools.chain.from_iterable((i, j, rng.randint(1, 9), rng.randint(0, 4))
                                                    for i, j in sorted(links)))
        lower, upper = (0,) * variables, (2,) * variables
        restrictions = [(lower, (1,) * variables), ((1,) * variables, upper),
                        (tuple((i + model) % 3 for i in range(variables)),) * 2]
        lower_restrictions, upper_restrictions = (tuple(itertools.chain.from_iterable(side))
                                                  for side in zip(*restrictions))
        yield (offsets, labels, costs, edges, lower, upper, lower_restrictions, upper_restrictions), restrictions


def result_statement(models, strategy, include_fingerprint=False):
    vector_values = ',\n'.join(f'({i},{",".join(map(sql_array, model))})' for i, model in enumerate(models))
    digest = ", encode(sha256(array_send(packet)), 'hex')" if include_fingerprint else ''
    return f'''WITH input(id,o,x,f,e,l,h,rl,rh) AS (VALUES {vector_values}),
                solved AS MATERIALIZED (
                    SELECT u.*, b.* FROM input u CROSS JOIN LATERAL
                    public.phydb_solve_batch(u.o,u.x,u.f,u.e,u.l,u.h,u.rl,u.rh,'{strategy}') b
                ), boxes AS (
                    SELECT solved.*,
                           CASE WHEN query_index = 0 THEN l ELSE rl[(query_index-1)*cardinality(l)+1:query_index*cardinality(l)] END AS lo,
                           CASE WHEN query_index = 0 THEN h ELSE rh[(query_index-1)*cardinality(h)+1:query_index*cardinality(h)] END AS hi
                    FROM solved
                )
                SELECT id, query_index, feasible, objective, packet[1], 8 * cardinality(packet),
                       public.phydb_verify(o,x,f,e,lo,hi,packet) AS checked{digest}
                FROM boxes ORDER BY id, query_index'''


def compare_strategies(run, logs):
    output = {
        'domain': 'new synthetic groups, no fitting, frozen Stage 80 weights',
        'seed': SEED, 'models_per_group': MODELS_PER_GROUP, 'warmups_per_strategy_group': 1,
        'repetitions': REPETITIONS, 'postgresql_settings': {'jit': 'off', 'max_parallel_workers_per_gather': 0},
        'timer': 'PostgreSQL EXPLAIN ANALYZE Execution Time, solve and certificate verification',
        'groups': {},
    }
    guard = 'SET jit = off; SET max_parallel_workers_per_gather = 0; '
    for group, variables, links in topologies():
        samples = list(inputs_for(group, variables, links))
        models = [model for model, _ in samples]
        exact = []
        for model, restrictions in samples:
            for lo, hi in [(model[4], model[5]), *restrictions]:
                exact.append(exhaustive_minimum((*model[:4], lo, hi)))

        vectors_sha = hashlib.sha256(json.dumps(models, separators=(',', ':')).encode()).hexdigest()
        records = {}
        queries = {strategy: result_statement(models, strategy) for strategy in STRATEGIES}
        for strategy in queries:
            rows = run(guard + result_statement(models, strategy, include_fingerprint=True) + ';').splitlines()
            assert len(rows) == len(exact)
            small_packets = 0
            packet_bytes = 0
            packet_sha = hashlib.sha256()
            for index, (row, optimum) in enumerate(zip(rows, exact)):
                model, box, feasible, objective, packet_kind, packet_size, checked, fingerprint = row.split('|')
                assert (int(model), int(box)) == divmod(index, 4) and checked == 't', (group, strategy, row)
                assert feasible == ('t' if optimum >= 0 else 'f') and objective == (str(optimum) if optimum >= 0 else ''), row
                small_packets += int(packet_kind) == 1
                packet_bytes += int(packet_size)
                packet_sha.update(bytes.fromhex(fingerprint))
            records[strategy] = {'checked_queries': len(rows), 'kind_1_packets': small_packets,
                                 'raw_packet_bytes': packet_bytes, 'packet_sequence_sha256': packet_sha.hexdigest(),
                                 'execution_ms': []}

        # Rotate order so each strategy runs first equally often within each group.
        for repetition in range(REPETITIONS):
            offset = repetition % len(STRATEGIES)
            for strategy in (*STRATEGIES[offset:], *STRATEGIES[:offset]):
                plan = json.loads(run(guard + f'EXPLAIN (ANALYZE, FORMAT JSON) {queries[strategy]};'))[0]
                records[strategy]['execution_ms'].append(plan['Execution Time'])

        for record in records.values():
            values = record['execution_ms']
            record['p50_ms'] = median(values)
            record['p95_ms'] = quantiles(values, n=20, method='inclusive')[-1]
        output['groups'][group] = {'variables': variables, 'edge_pairs': links, 'inputs_sha256': vectors_sha,
                                  'infeasible_cases': exact.count(-1), 'strategies': records}
        print(f"Strategy group {group}: {len(exact)} optima checked per strategy; "
              + ', '.join(f"{name} P50 {record['p50_ms']:.3f} ms, kind 1 {record['kind_1_packets']}"
                          for name, record in records.items()))
    (logs / 'optimizer-comparison.json').write_text(json.dumps(output, indent=2) + '\n', encoding='utf-8')
