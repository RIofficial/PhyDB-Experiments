"""Screen cost vectors stored with their canonical root object."""
import argparse
import json
import random
from pathlib import Path
from statistics import median

from packed_study import create_arm
from manifest import setup_manifest
from profile import ARMS, capture, compare
from run import connect, write_json


PUBLISH_SIGNATURE = 'phydb_evidence.publish(uuid,bytea,bigint[],bigint[],bigint[],bigint[],bigint[],bigint[],bigint[],bigint[],boolean)'


def setup(conn, repo, variant):
    conn.execute("ALTER EXTENSION phydb_evidence UPDATE TO '1.7'")
    source = repo / 'postgresql/evidence'
    initial = (source / 'phydb_evidence--1.0.sql').read_text(encoding='utf-8')
    legacy = initial[initial.index('CREATE FUNCTION phydb_evidence._read_tree('):
                     initial.index('CREATE FUNCTION phydb_evidence._nested(')]
    conn.execute(legacy.replace('phydb_evidence._read_tree(', 'phydb_evidence._legacy_read_tree('), prepare=False)
    layout = (Path(__file__).parent / 'packed-costs.sql').read_text(encoding='utf-8')
    if variant in ('compact_bits', 'compact_keys', 'compact_final'):
        first = layout.index('CREATE FUNCTION phydb_evidence._tree_bytes(')
        end = layout.index('CREATE OR REPLACE FUNCTION phydb_evidence._read_tree(', first)
        native = """CREATE FUNCTION phydb_evidence._tree_bytes(bytea, integer, integer)
        RETURNS bytea AS '$libdir/phydb_evidence','phydb_compact_tree_bytes' LANGUAGE C IMMUTABLE STRICT;
        CREATE FUNCTION phydb_evidence._cost_frame(bytea)
        RETURNS bytea AS '$libdir/phydb_evidence','phydb_compact_cost_pack' LANGUAGE C IMMUTABLE STRICT;
        CREATE FUNCTION phydb_evidence._unframe_cost(bytea,integer)
        RETURNS bytea AS '$libdir/phydb_evidence','phydb_compact_cost_unpack' LANGUAGE C IMMUTABLE STRICT;
        REVOKE ALL ON FUNCTION phydb_evidence._cost_frame(bytea), phydb_evidence._unframe_cost(bytea,integer) FROM PUBLIC;

"""
        layout = layout[:first] + native + layout[end:]
        layout = layout.replace('ELSE phydb_evidence._inflate(stored.packed_costs,8*k) END;',
                                'ELSE phydb_evidence._unframe_cost(stored.packed_costs,k) END;')
        layout = layout.replace('coalesce(phydb_evidence._deflate_packet(raw),raw)', 'phydb_evidence._cost_frame(raw)')
    conn.execute(layout, prepare=False)
    publish = conn.execute("SELECT pg_get_functiondef('phydb_evidence.publish(uuid,bytea,bigint[],bigint[],bigint[],bigint[],bigint[],bigint[],bigint[],bigint[],boolean)'::regprocedure)").fetchone()[0]
    start = publish.index('    IF anchor.cost_hash IS NOT NULL AND anchor.cost_hash = previous.cost_hash THEN')
    end = publish.index('    FOR i IN 0..nr LOOP', start)
    replacement = """    IF anchor.cost_hash IS NOT NULL AND anchor.cost_hash = previous.cost_hash AND costs = anchor.costs THEN
        cost_hash := previous.cost_hash;
    ELSE
        cost_hash := phydb_evidence._store_costs(model_id,costs,compressed);
    END IF;
"""
    conn.execute(publish[:start] + replacement + publish[end:], prepare=False)
    if variant in ("compact_manifest", "compact_bits", "compact_keys", "compact_final"):
        setup_manifest(conn, PUBLISH_SIGNATURE)
    if variant in ("compact_keys", "compact_final"):
        conn.execute((Path(__file__).parent / "compact-keys.sql").read_text(encoding="utf-8"), prepare=False)
    if variant == "compact_final":
        conn.execute((Path(__file__).parent / "manifest-model.sql").read_text(encoding="utf-8"), prepare=False)
        publish = conn.execute("SELECT pg_get_functiondef(%s::regprocedure)", (PUBLISH_SIGNATURE,)).fetchone()[0]
        signature = 'VALUES (model_id,version83,new_root,model_hash,cost_hash,bundle_hash,expected_head,model.k);'
        assert publish.count(signature) == 1
        conn.execute(publish.replace(signature, signature.replace('new_root,model_hash','new_root,NULL')),
                     prepare=False)
    if variant == "compact_native":
        conn.execute("""CREATE OR REPLACE FUNCTION phydb_evidence._get(model_id uuid, object_hash bytea, expected_tag text)
                        RETURNS bytea AS '$libdir/phydb_evidence','phydb_r16_get'
                        LANGUAGE C STABLE PARALLEL UNSAFE SET search_path=pg_catalog,pg_temp""")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('data', 'repo', 'out'):
        parser.add_argument(f'--{field}', type=Path, required=True)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--manifest', action='store_true')
    parser.add_argument('--bits', action='store_true')
    parser.add_argument('--keys', action='store_true')
    parser.add_argument('--wal-compression', choices=('off','pglz'), default='off')
    parser.add_argument('--final', action='store_true')
    parser.add_argument('--installed', action='store_true')
    parser.add_argument('--proof-codec', action='store_true')
    parser.add_argument('--bundle-cache', action='store_true')
    parser.add_argument('--native-reader', action='store_true')
    parser.add_argument('--publish-memo', action='store_true')
    args = parser.parse_args()
    candidates = ('compact_native', 'compact_manifest') if args.manifest else ('compact', 'compact_native')
    if args.bits:
        candidates = ('compact_manifest', 'compact_bits')
    if args.keys:
        candidates = ('compact_bits', 'compact_keys')
    if args.final:
        candidates = ('compact_keys', 'compact_final')
    if args.installed:
        candidates = ('compact_installed',)
    if args.proof_codec:
        candidates = ('compact_installed','proof_codec')
    if args.bundle_cache:
        candidates = ('proof_codec', 'bundle_cache')
    if args.native_reader:
        candidates = ('bundle_cache', 'native_reader')
    if args.publish_memo:
        candidates = ('native_reader', 'publish_memo')
    arms = [*ARMS, 'r16', *candidates]
    order = arms.copy()
    random.Random(1723).shuffle(order)
    cases = json.loads((args.repo / 'integration-logs/gate5/history-inputs.json').read_bytes())
    trials = []
    with connect() as admin:
        assert args.data.parent.name.startswith('pg-r16-candidates.')
        assert admin.execute('SHOW data_directory').fetchone()[0] == str(args.data)
        assert admin.execute('SHOW listen_addresses').fetchone()[0] == ''
        for repeat in range(args.repeats):
            trial = {}
            shift = repeat % len(order)
            for arm in order[shift:] + order[:shift]:
                db = f'compact_{repeat}_{arms.index(arm)}'
                create_arm(admin, db, arm if arm in ARMS else 'release', args.repo)
                with connect(db) as conn:
                    if arm == 'publish_memo':
                        conn.execute("ALTER EXTENSION phydb_evidence UPDATE TO '1.12'")
                    elif arm == 'native_reader':
                        conn.execute("ALTER EXTENSION phydb_evidence UPDATE TO '1.11'")
                    elif arm == 'bundle_cache':
                        conn.execute("ALTER EXTENSION phydb_evidence UPDATE TO '1.10'")
                    elif arm == 'proof_codec':
                        conn.execute("ALTER EXTENSION phydb_evidence UPDATE TO '1.9'")
                    elif arm == 'compact_installed':
                        conn.execute("ALTER EXTENSION phydb_evidence UPDATE TO '1.8'")
                    elif arm in candidates:
                        setup(conn, args.repo, arm)
                    elif arm == 'r16':
                        conn.execute("ALTER EXTENSION phydb_evidence UPDATE TO '1.7'")
                    conn.execute('SET wal_compression = ' + args.wal_compression)
                    trial[arm] = capture(conn, arm, cases, False)
                    trial[arm]['settings'] = {key: conn.execute('SHOW ' + key).fetchone()[0]
                                              for key in ('fsync', 'synchronous_commit', 'full_page_writes', 'wal_compression')}
                row = trial[arm]
                print(repeat, arm, round(row['versions_s'], 2), row['wal_bytes'],
                      round(row['history_ms']['p50'], 3), flush=True)
            compare(trial)
            for arm in ('r16', *candidates):
                assert [[row['root'] for row in h['versions']] for h in trial[arm]['versions']] == [
                    [row['root'] for row in h['versions']] for h in trial['release']['versions']]
                assert [row['value'] for row in trial[arm]['reads']] == [row['value'] for row in trial['release']['reads']]
            trials.append(trial)
            write_json(args.out / 'runs.json', trials)
    summary = {arm: {
        'versions_s': median(t[arm]['versions_s'] for t in trials),
        'wal_bytes': median(t[arm]['wal_bytes'] for t in trials),
        'history_p50_ms': median(t[arm]['history_ms']['p50'] for t in trials),
    } for arm in arms}
    write_json(args.out / 'summary.json', summary)


if __name__ == '__main__':
    main()
