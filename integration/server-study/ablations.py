#!/usr/bin/env python3
"""Matched cost-object persistence and checkpoint audit on a disposable PostgreSQL cluster."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from psycopg import sql

from checkpoint_audit import Snapshot, checkpoint_message, fetch_snapshot
from compare_native import native_functions
from run import ZERO, audit_one, connect, measure, publish_one, wal_position, write_json
from workloads import vectors


COST_SCHEMA = ('''
CREATE TABLE cost_objects (
    model uuid, scope bigint, digest bytea, tag text NOT NULL, codec integer NOT NULL,
    raw_length integer NOT NULL, payload bytea NOT NULL,
    PRIMARY KEY (model, scope, digest)
)''', '''
CREATE TABLE cost_versions (
    model uuid, version bigint, scope bigint NOT NULL, cost_root bytea NOT NULL,
    PRIMARY KEY (model, version),
    FOREIGN KEY (model, scope, cost_root) REFERENCES cost_objects (model, scope, digest)
)''')

INSERT_OBJECTS = '''
INSERT INTO cost_objects (model, scope, digest, tag, codec, raw_length, payload)
SELECT %s, %s, digest, tag, codec, raw_length, payload
FROM unnest(%s::bytea[], %s::text[], %s::integer[], %s::integer[], %s::bytea[])
     AS objects(digest, tag, codec, raw_length, payload)
ON CONFLICT (model, scope, digest) DO NOTHING
'''


def publish_archive(conn, case):
    head = ZERO
    history = []
    for i, _ in enumerate(case['versions']):
        head = publish_one(conn, 'phydb_zlib', case, i, head)
        history.append(head)
    assert audit_one(conn, 'phydb_zlib', case['id'], head) == len(history)
    return history


def cost_closure(snapshot, root):
    pending = [root]
    visited = set()
    entries = []
    while pending:
        digest = pending.pop()
        if digest in visited:
            continue
        visited.add(digest)
        tag, codec, raw_length, payload = snapshot.objects[digest]
        raw = snapshot.get(digest, tag)
        assert tag in ('L', 'N')
        if tag == 'N':
            assert len(raw) == 64
            pending.extend((raw[:32], raw[32:]))
        entries.append((digest, tag, codec, raw_length, bytes.fromhex(payload)))
    return sorted(entries)


def reference_history(args, conn, cases, roots):
    lib = native_functions(args.core)
    output = []
    for case in cases:
        model = case['id']
        history = publish_archive(conn, case)
        assert [root.hex() for root in history] == roots[model]
        exported = Snapshot(fetch_snapshot(str(args.psql), model))
        assert exported.validate(lib, model, history[-1], 0, None) == len(history) - 1
        for version, _ in enumerate(history):
            _, _, root, _ = exported.catalog[version]
            expected = tuple(vectors(case, version)[2])
            assert exported.costs(root, len(expected)) == expected
            output.append((model, version, root, cost_closure(exported, root), expected))
    return output


def replay_write(conn, model, version, scope, root, inputs):
    arrays = [list(values) for values in zip(*inputs, strict=True)]
    with conn.transaction():
        conn.execute(INSERT_OBJECTS, [model, scope, *arrays])
        conn.execute('INSERT INTO cost_versions VALUES (%s,%s,%s,%s)', (model, version, scope, root))


def verify_cost_database(conn, expected):
    expected_rows = {(m, version): (root, costs) for m, version, root, _, costs in expected}
    snap = {}
    for model, scope, digest, tag, codec, length, payload in conn.execute(
            'SELECT model,scope,digest,tag,codec,raw_length,payload FROM cost_objects'):
        key = str(model), scope
        if key not in snap:
            snap[key] = Snapshot([])
        snap[key].objects[digest] = (tag, codec, length, payload.hex())
    rows = list(conn.execute('SELECT model,version,scope,cost_root FROM cost_versions'))
    assert len(rows) == len(expected_rows)
    for model, version, scope, root in rows:
        wanted, costs = expected_rows[str(model), version]
        assert root == wanted and snap[str(model), scope].costs(root, len(costs)) == costs


def share_arm(admin, dbname, shared, expected):
    admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(dbname)))
    with connect(dbname) as conn:
        for statement in COST_SCHEMA:
            conn.execute(statement)
        for setting in ('fsync', 'synchronous_commit', 'full_page_writes'):
            assert conn.execute('SHOW ' + setting).fetchone()[0] == 'on'
        conn.execute('CHECKPOINT')
        start_wal = wal_position(conn)
        latency = []
        for model, version, root, entries, _ in expected:
            scope = 0 if shared else version + 1
            ms, _ = measure(lambda: replay_write(conn, model, version, scope, root, entries))
            latency.append(ms)
        wal = wal_position(conn) - start_wal
        size, = conn.execute("SELECT pg_total_relation_size('cost_objects') + pg_total_relation_size('cost_versions')").fetchone()
        rows, bytes_stored = conn.execute('SELECT count(*), sum(octet_length(payload)) FROM cost_objects').fetchone()
        audit_ms, _ = measure(lambda: verify_cost_database(conn, expected))
    return {'mode': 'shared' if shared else 'per_version', 'versions': len(latency), 'latency_ms': latency,
            'object_rows': rows, 'encoded_bytes': bytes_stored, 'relation_bytes': size, 'wal_bytes': wal,
            'read_and_verify_ms': audit_ms}


def share_comparison(conn, expected):
    rows = []
    for repeat in range(4):
        for shared in ((True, False) if repeat % 2 == 0 else (False, True)):
            arm = share_arm(conn, f'cost_share_{repeat}_{int(shared)}', shared, expected)
            rows.append({'repeat': repeat, **arm})
    assert len([row for row in rows if row['mode'] == 'shared']) == 4
    assert len({row['object_rows'] for row in rows if row['mode'] == 'shared'}) == 1
    assert len({row['object_rows'] for row in rows if row['mode'] == 'per_version'}) == 1
    return rows


def checkpoint_comparison(conn, args, cases, roots):
    key = Ed25519PrivateKey.generate()
    signer = key.public_key()
    public = signer.public_bytes(Encoding.Raw, PublicFormat.Raw)
    lib = native_functions(args.core)
    rows = []
    for case in cases:
        original = case['id']
        copy = str(uuid5(NAMESPACE_URL, f'phydb-study/checkpoint/{original}'))
        n = len(roots[original])
        head = bytes.fromhex(roots[original][-1])
        assert [r.hex() for r in publish_archive(conn, {**case, 'id': copy})] == roots[original]
        signed_prefix = Snapshot(fetch_snapshot(str(args.psql), copy))
        assert signed_prefix.validate(lib, copy, head, 0, None) == n - 1
        message = checkpoint_message(n - 1, head, n)
        signature = key.sign(message)
        before_wal = wal_position(conn)
        store_ms, effect = measure(lambda: conn.execute('SELECT * FROM phydb_evidence.prune(%s,%s,%s,%s,%s,%s)',
                                                        (copy, head, 0, n, public, signature)).fetchone())
        write_wal = wal_position(conn) - before_wal
        assert effect == (0, 0, 0)
        stored = Snapshot(fetch_snapshot(str(args.psql), copy))
        assert stored.catalog == signed_prefix.catalog and stored.objects == signed_prefix.objects
        assert stored.validate(lib, copy, head, 0, public) == n - 1
        assert conn.execute('SELECT * FROM phydb_evidence.checkpoint(%s)', (copy,)).fetchone() == (
            n - 1, head, n, 0, public, signature)
        data = {'external_root': head.hex(), 'earliest': 0, 'prefix_versions': n,
                'signer': public.hex(), 'signature': signature.hex(), 'checkpoint_publish_ms': store_ms,
                'checkpoint_wal_bytes': write_wal, 'audit_ms': {'external_pin': [], 'stored_checkpoint': []}}

        def full_audit(model, trusted_signer):
            signer.verify(signature, message)
            return audit_one(conn, 'phydb_zlib', model, head, 0, trusted_signer)

        arms = [('external_pin', original, None), ('stored_checkpoint', copy, public)]
        for repeat in range(8):
            for arm, model, trusted_signer in (arms if repeat % 2 == 0 else reversed(arms)):
                time_ms, verified = measure(lambda: full_audit(model, trusted_signer))
                assert verified == n
                data['audit_ms'][arm].append(time_ms)
        rows.append({'id': original, 'group': case['group'], **data})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('--data', '--gate5', '--out', '--psql', '--core'):
        parser.add_argument(flag, type=Path, required=True)
    args = parser.parse_args()
    data = args.data.resolve()
    inputs = (args.gate5 / 'history-inputs.json').read_bytes()
    cases = json.loads(inputs)
    original = {r['id']: r['roots'] for r in json.loads((args.gate5 / 'serial-runs.json').read_bytes())
                if r['method'] == 'phydb_zlib'}
    assert len(cases) == len(original) == 6
    with connect() as conn:
        assert data.parent.name.startswith('pg-ablations.') and data.stat().st_uid == os.getuid() != 0
        assert Path(os.environ['PGHOST']).resolve() == data.parent
        assert conn.execute('SHOW data_directory').fetchone()[0] == str(data)
        assert not conn.execute('SHOW listen_addresses').fetchone()[0]
        reference = reference_history(args, conn, cases, original)
        shared = share_comparison(conn, reference)
        write_json(args.out / 'cost-sharing.json', {'input_sha256': sha256(inputs).hexdigest(), 'runs': shared})
        print(f'PASS cost-object persistence: {len(shared)} databases, {len(reference)} authenticated vectors per database')
        checkpoints = checkpoint_comparison(conn, args, cases, original)
        write_json(args.out / 'equal-trust-checkpoint.json', {'input_sha256': sha256(inputs).hexdigest(), 'runs': checkpoints})
        print(f'PASS checkpoint metadata comparison: {len(checkpoints)} matched histories with identical retention')


if __name__ == '__main__':
    main()
