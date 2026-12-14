"""Exercise a warm certificate cache against same-backend changes and export the packed history."""
import argparse
import gzip
import json
import os
from pathlib import Path

import psycopg

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from checkpoint_audit import Snapshot, checkpoint_message, fetch_snapshot
from compare_native import native_functions
from packed_study import publish_revision
from run import ZERO, connect


RESULT = "SELECT phydb_evidence.result_at(%s,%s,0)"


def corrupt_and_reject(conn, update, params, model, root, sqlstate='XX001'):
    try:
        with conn.transaction(force_rollback=True):
            conn.execute(update, params)
            # This is the same server backend that accepted and cached the unmodified certificate.
            conn.execute(RESULT, (model, root)).fetchone()
    except psycopg.Error as error:
        assert error.sqlstate == sqlstate, (error.sqlstate, str(error))
    else:
        raise AssertionError('a cached certificate masked corrupted storage')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('psql', 'library', 'repo', 'out'):
        parser.add_argument('--' + key, type=Path, required=True)
    args = parser.parse_args()
    cases = json.loads((args.repo / 'integration-logs/gate5/history-inputs.json').read_bytes())
    library = native_functions(args.library)
    report = []
    with connect() as conn:
        extension_version = os.environ.get('PHYDB_EVIDENCE_TEST_VERSION', '1.8')
        assert conn.execute("SELECT extversion FROM pg_extension WHERE extname='phydb_evidence'").fetchone() == (extension_version,)
        for case in cases:
            root = ZERO
            model = case['id']
            version_roots = []
            for version in range(len(case['versions'])):
                root = publish_revision(conn, 'candidate', case, version, root)
                version_roots.append(bytes(root))
            header = conn.execute(RESULT, (model, root)).fetchone()
            if extension_version in ('1.10','1.11','1.12','1.13','1.14','1.15'):
                cached = conn.execute(
                    """SELECT phydb_evidence._cached_result(%s,m.model_hash,m.cost_hash,m.bundle_hash,m.k,1)
                       FROM phydb_evidence._read_manifest(%s,%s) AS m""", (model,model,root)
                ).fetchone()[0]
                assert cached is not None
                assert cached == conn.execute(
                    'SELECT phydb_evidence.result_at(%s,%s,1)', (model,root)
                ).fetchone()[0]
            assert conn.execute(RESULT, (model, root)).fetchone() == header
            if extension_version in ('1.13','1.14','1.15'):
                corrupt_and_reject(
                    conn, 'UPDATE phydb_evidence._versions SET labels83=labels83-1 WHERE id=%s AND root=%s',
                    (model, root), model, root,
                )
                corrupt_and_reject(
                    conn, 'UPDATE phydb_evidence._models SET owner_oid=0 WHERE id=%s',
                    (model,), model, root, '42501',
                )
                assert conn.execute(RESULT, (model, root)).fetchone() == header
            cost, = conn.execute(
                'SELECT cost_hash FROM phydb_evidence._versions WHERE id=%s AND root=%s', (model, root)
            ).fetchone()
            assert conn.execute('SELECT packed_costs IS NOT NULL FROM phydb_evidence._objects WHERE id=%s AND hash=%s',
                                (model, cost)).fetchone() == (True,)
            damaged = """UPDATE phydb_evidence._objects
                         SET packed_costs=set_byte(packed_costs,10,get_byte(packed_costs,10)#1)
                         WHERE id=%s AND hash=%s"""
            corrupt_and_reject(conn, damaged, (model, cost), model, root)
            assert conn.execute(RESULT, (model, root)).fetchone() == header
            assert conn.execute(RESULT, (model, root)).fetchone() == header

            proof, = conn.execute("""
                SELECT o.hash FROM phydb_evidence._objects AS o
                JOIN phydb_evidence._versions AS v ON o.id=v.id
                WHERE o.id=%s AND v.root=%s AND o.tag='P' AND o.hash=(
                    SELECT substring(phydb_evidence._get(v.id,v.bundle_hash,'Q'),
                                     41+16*%s,32)
                )
                """, (model, root, len(case['model'][3]))).fetchone()
            damaged = """UPDATE phydb_evidence._objects
                         SET payload=set_byte(payload,0,get_byte(payload,0)#1) WHERE id=%s AND hash=%s"""
            corrupt_and_reject(conn, damaged, (model, proof), model, root)
            assert conn.execute(RESULT, (model, root)).fetchone() == header

            rows = fetch_snapshot(str(args.psql), model)
            snapshot = Snapshot(rows)
            assert snapshot.validate(library, model, root, 0, None) + 1 == len(version_roots)
            assert all(snapshot.catalog[i][0] == address for i, address in enumerate(version_roots))
            np = args.out / f'{model}.format83.jsonl.gz'
            with gzip.open(np, 'wt', encoding='utf-8') as out:
                for row in rows:
                    out.write(json.dumps(row, separators=(',', ':')) + '\n')
            report.append({'model': model, 'head': root.hex(), 'versions': len(version_roots),
                           'cached_reads_rejected_after_cost_and_proof_changes': True, 'file': np.name})
        published = report[0]
        case = cases[0]
        model, head = published['model'], bytes.fromhex(published['head'])
        version = published['versions'] - 1
        window = 5
        signer = Ed25519PrivateKey.generate()
        public = signer.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        signature = signer.sign(checkpoint_message(version,head,window))
        if extension_version in ('1.13','1.14','1.15'):
            removed_root, = conn.execute(
                'SELECT root FROM phydb_evidence._versions WHERE id=%s AND version=0',
                (model,),
            ).fetchone()
            conn.execute(RESULT, (model, removed_root)).fetchone()
        earliest, removed, objects = conn.execute(
            'SELECT * FROM phydb_evidence.prune(%s,%s,0,%s,%s,%s)',
            (model,head,window,public,signature)).fetchone()
        assert earliest == version - window + 1 and removed == earliest and objects > 0
        if extension_version in ('1.13','1.14','1.15'):
            try:
                conn.execute(RESULT, (model, removed_root)).fetchone()
            except psycopg.Error as error:
                assert error.sqlstate == 'XX001', (error.sqlstate, str(error))
            else:
                raise AssertionError('a cached result outlived authenticated pruning')
        sealed = Snapshot(fetch_snapshot(str(args.psql),model))
        assert sealed.validate(library,model,head,earliest,public) == version
        next_root = publish_revision(conn,'candidate',case,version,head)
        after = fetch_snapshot(str(args.psql),model)
        assert Snapshot(after).validate(library,model,next_root,earliest,public) == version + 1
        with gzip.open(args.out/'signed-packed-after-prune.jsonl.gz','wt',encoding='utf-8') as out:
            for row in after:
                out.write(json.dumps(row,separators=(',', ':'))+'\n')
        published.update(signed_prune_earliest=earliest,signed_prune_removed_objects=objects,
                         signed_post_prune_head=next_root.hex(),signed_post_prune_verified_versions=window+1)
    (args.out/'packed-certificates.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(f'Independently verified {sum(row["versions"] for row in report)} versions. '
          'Warm-cache corruption rejected for both packed costs and proofs.')


if __name__ == '__main__':
    main()
