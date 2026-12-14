"""Compare optimized reads over copies of the same completed 30-minute histories."""

import argparse
import json
from pathlib import Path
import random
from uuid import UUID

import psycopg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from checkpoint_audit import Snapshot, checkpoint_message, fetch_snapshot
from compare_native import native_functions, witness_cost
from pressure import phy_scenarios
from run import measure, stats, write_json


AUDIT = {
    'original': 'SELECT phydb_evidence.audit(%s,%s,%s)',
    'optimized': 'SELECT phydb_readopt.audit(%s,%s,%s)',
    'snapshot': 'SELECT bench_snapshot.audit(%s,%s,%s)',
}
READ = {
    'original': 'SELECT phydb_evidence.result_at(%s,%s,%s)',
    'optimized': 'SELECT phydb_readopt.result_at(%s,%s,%s)',
    'snapshot': 'SELECT bench_snapshot.result_at(%s,%s,%s)',
}


def load(path):
    return json.loads(path.read_bytes())


def connect_case(run, arm, release):
    if arm == 'snapshot':
        socket, port, data = 'right', 55502, 'snapshot'
    elif arm == 'optimized' and release:
        socket, port, data = 'candidate', 55505, 'release'
    else:
        socket, port, data = 'left', 55501, 'phydb'
    conn = psycopg.connect(host=str(run / socket), port=port, dbname='postgres',
                           autocommit=True, prepare_threshold=0,
                           options='-c jit=off -c statement_timeout=120000')
    assert conn.execute('SHOW data_directory').fetchone()[0] == str(run / data)
    assert conn.execute('SHOW listen_addresses').fetchone()[0] == ''
    return conn


def load_chains(source, index, arm):
    run = source / f'r08-endurance-{index}-{arm}' / 'run'
    state = load(run / 'soak-results.json')
    initial = load(run / 'genesis.json')
    assert state['audit_status'] == 'passed' and state['completed_operations'] == 46800
    chains = {}
    for i, item in enumerate(initial):
        with (run / f'publish-{i}.jsonl').open(encoding='utf-8') as stream:
            records = [item, *map(json.loads, stream)]
        assert len(records) == state['audits'][i]['versions'] == 1801
        assert records[-1]['root'] == state['audits'][i]['head']
        assert all(a['root'] == b['parent'] for a, b in zip(records, records[1:]))
        chains[UUID(item['model'])] = [(bytes.fromhex(r['root']), r['sheet']) for r in records]
    return chains


def assert_rejected(conn, stmt, params, state):
    try:
        with conn.transaction():
            conn.execute(stmt, params).fetchone()
    except psycopg.Error as error:
        assert error.sqlstate == state, (error.sqlstate, str(error))
    else:
        raise AssertionError(f'expected SQLSTATE {state}')


class RestoreProbe(Exception):
    pass


def test_boundaries(args, conn, model_id, head):
    assert_rejected(conn, AUDIT['optimized'], (model_id, bytes(32), 0), '22023')
    assert_rejected(conn, AUDIT['optimized'], (model_id, head, 1), 'XX001')
    assert_rejected(conn, READ['optimized'], (model_id, head, None), '22023')
    assert_rejected(conn, READ['optimized'], (model_id, head, 2), '22023')
    try:
        with conn.transaction():
            conn.execute("""UPDATE phydb_evidence._objects
                            SET payload=set_byte(payload, 1, get_byte(payload,1) # 1)
                            WHERE id=%s AND hash=%s""", (model_id, head))
            assert_rejected(conn, AUDIT['optimized'], (model_id, head, 0), 'XX001')
            assert_rejected(conn, READ['optimized'], (model_id, head, 0), 'XX001')
            raise RestoreProbe
    except RestoreProbe:
        pass
    assert conn.execute(READ['optimized'], (model_id,head,0)).fetchone()[0]
    with conn.transaction(force_rollback=True):
        conn.execute("""UPDATE phydb_evidence._objects AS o
                        SET payload=set_byte(o.payload,1,get_byte(o.payload,1) # 1)
                        FROM phydb_evidence._versions AS v
                        WHERE v.id=%s AND v.root=%s AND o.id=v.id AND o.hash=v.cost_hash""", (model_id, head))
        assert_rejected(conn, AUDIT['optimized'], (model_id, head, 0), 'XX001')
        assert_rejected(conn, READ['optimized'], (model_id, head, 0), 'XX001')
    schema = 'phydb_evidence' if args.release else 'phydb_readopt'
    conn.execute('CREATE ROLE readopt_probe NOLOGIN')
    try:
        with conn.transaction():
            conn.execute(f'GRANT USAGE ON SCHEMA {schema} TO readopt_probe')
            conn.execute(f'GRANT EXECUTE ON FUNCTION {schema}.result_at(uuid,bytea,integer) TO readopt_probe')
            conn.execute('SET LOCAL SESSION AUTHORIZATION readopt_probe')
            assert_rejected(conn, READ['optimized'], (model_id, head, 0), '42501')
            raise RestoreProbe
    except RestoreProbe:
        pass

    restore = Snapshot(fetch_snapshot(str(args.psql), model_id))
    lib = native_functions(args.core)
    version = restore.validate(lib, model_id, head, 0, None)
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    signature = key.sign(checkpoint_message(version, head, 8))
    earliest, removed, _ = conn.execute('SELECT * FROM phydb_evidence.prune(%s,%s,0,8,%s,%s)',
                                        (model_id, head, public, signature)).fetchone()
    assert earliest == version - 7 and removed == earliest
    signed_audit = f'SELECT {schema}.audit(%s,%s,%s,%s)'
    assert conn.execute(signed_audit, (model_id, head, earliest, public)).fetchone()[0] == 8
    assert_rejected(conn, AUDIT['optimized'], (model_id, head, earliest), '22023')
    assert_rejected(conn, signed_audit, (model_id, head, earliest, bytes(32)), '22023')
    assert_rejected(conn, signed_audit, (model_id, head, earliest + 1, public), 'XX001')
    assert Snapshot(fetch_snapshot(str(args.psql), model_id)).validate(lib, model_id, head, earliest, public) == version
    return {'trusted_head_pin': True, 'wrong_earliest': True, 'invalid_query_index': True, 'manifest_damage_rejected': True,
            'cost_tree_damage_rejected': True, 'other_login_rejected': True, 'signed_pruned_versions': 8, 'retained_anchor_and_signature': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('--run', '--source', '--measurements', '--psql', '--core'):
        parser.add_argument(flag, type=Path, required=True)
    parser.add_argument('--release', action='store_true')
    args = parser.parse_args()
    if args.release:
        AUDIT['optimized'] = AUDIT['original']
        READ['optimized'] = READ['original']
    spectra = {case.sheet: case for case in phy_scenarios(load(args.measurements))}
    phy = load_chains(args.source, 1, 'phydb12')
    snap = load_chains(args.source, 0, 'snapshot')
    assert phy.keys() == snap.keys()
    ids = list(phy)
    a = connect_case(args.run, 'original', args.release)
    b = connect_case(args.run, 'snapshot', args.release)
    c = connect_case(args.run, 'optimized', args.release)
    chains = {'original': phy, 'optimized': phy, 'snapshot': snap}
    connections = {'original': a, 'optimized': c, 'snapshot': b}
    audit_runs = []
    read_runs = []
    order = list(chains)
    with a, b, c:
        for repeat in range(6):
            rotation = order[repeat % 3:] + order[:repeat % 3]
            for arm in rotation:
                observations = []
                for model in ids:
                    head = chains[arm][model][-1][0]
                    ms, count = measure(lambda: connections[arm].execute(AUDIT[arm], (model, head, 0)).fetchone()[0])
                    assert count == 1801
                    observations.append(ms)
                audit_runs.append({'repeat': repeat, 'arm': arm, 'audit_ms': sum(observations), 'audited_versions': 3602})
        print('Full chain audit matched all three paths')

        rng = random.Random(20261209)
        for index in range(480):
            model = ids[index % len(ids)]
            version = rng.randrange(1801)
            query_index = index % 2
            outputs = {}
            sheet = phy[model][version][1]
            assert sheet == snap[model][version][1]
            scenario = spectra[sheet]
            q = scenario.query if query_index == 0 else [*scenario.query[:4], *scenario.restricted]
            for arm in order[index % 3:] + order[:index % 3]:
                root = chains[arm][model][version][0]
                ms, result = measure(lambda: connections[arm].execute(READ[arm], (model, root, query_index)).fetchone()[0])
                assert result[0] == scenario.expected[query_index] == witness_cost(q, result[1:])
                outputs[arm] = result
                read_runs.append({'arm': arm, 'model': str(model), 'version': version, 'query_index': query_index, 'ms': ms})
            assert outputs['original'] == outputs['optimized']
        last = ids[-1]
        acceptance = test_boundaries(args, connections["optimized"], last, phy[last][-1][0])
    print('Historical reads and fail-closed boundary checks matched')
    summary = {arm: {'audit_ms': stats([row['audit_ms'] for row in audit_runs if row['arm'] == arm]),
                     'read_ms': stats([row['ms'] for row in read_runs if row['arm'] == arm])} for arm in order}
    write_json(args.run / 'results.json', {'baseline_records': 'paired stopped 30-minute clusters, warm sequential clients',
                                           'audit': audit_runs, 'reads': read_runs, 'acceptance': acceptance, 'summary': summary})
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
