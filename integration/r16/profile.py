"""Instrument serial publication and authenticated reads on isolated PostgreSQL databases."""
import argparse
import gzip
import json
import os
from pathlib import Path
from statistics import median

from packed_study import PACKED_ARMS, create_arm, publish_revision
from run import ZERO, audit_one, connect, measure, read_one, stats, write_json

ARMS = ('original', 'release', 'snapshot', 'packed_fast', 'packed_reuse')


def rows(conn, source, values=()):
    return conn.execute(f"SELECT coalesce(jsonb_agg(to_jsonb(t)), '[]'::jsonb) FROM ({source}) t", values).fetchone()[0]


def lsn(conn):
    return conn.execute('SELECT pg_current_wal_insert_lsn()::text').fetchone()[0]


def profile_stats(conn):
    conn.execute('SELECT pg_stat_force_next_flush()')
    conn.execute('SELECT pg_stat_clear_snapshot()')
    return {
        'functions': rows(conn, 'SELECT * FROM pg_stat_user_functions ORDER BY self_time DESC'),
        'statements': rows(conn, """SELECT query,calls,total_plan_time,total_exec_time,rows,
                    shared_blks_hit,shared_blks_read,shared_blks_dirtied,shared_blks_written,
                    wal_records,wal_fpi,wal_bytes FROM pg_stat_statements
                    WHERE dbid = (SELECT oid FROM pg_database WHERE datname=current_database())
                    ORDER BY total_exec_time DESC"""),
        'tables': rows(conn, 'SELECT * FROM pg_stat_user_tables'),
        'indexes': rows(conn, 'SELECT * FROM pg_stat_user_indexes'),
        'memory': rows(conn, 'SELECT * FROM pg_backend_memory_contexts ORDER BY total_bytes DESC'),
        'io': rows(conn, 'SELECT * FROM pg_stat_io WHERE backend_type IN (\'client backend\',\'checkpointer\')'),
        'wal': rows(conn, 'SELECT * FROM pg_stat_wal'),
    }


def reset_stats(conn):
    conn.execute('SELECT pg_stat_force_next_flush()')
    conn.execute('SELECT pg_stat_reset()')
    conn.execute('SELECT pg_stat_statements_reset()')


def track(conn, enabled):
    value = 'all' if enabled else 'none'
    conn.execute(f"SET track_functions = '{value}'")
    conn.execute(f"SET pg_stat_statements.track = '{value}'")
    conn.execute(f"SET pg_stat_statements.track_planning = {'on' if enabled else 'off'}")
    conn.execute(f"SET track_io_timing = {'on' if enabled else 'off'}")
    conn.execute(f"SET track_wal_io_timing = {'on' if enabled else 'off'}")


def read(conn, arm, model, root, index):
    if arm in PACKED_ARMS:
        return conn.execute('SELECT bench_packed.result_at(%s,%s,%s)', (model, root, index)).fetchone()[0]
    return read_one(conn, 'snapshot' if arm == 'snapshot' else 'phydb_zlib', model, root, index)


def capture(conn, arm, cases, diagnostic):
    histories = []
    wal_ranges = []
    schema = 'bench_packed' if arm in PACKED_ARMS else ('bench_snapshot' if arm=='snapshot' else 'phydb_evidence')
    if diagnostic:
        conn.execute('CREATE EXTENSION pg_stat_statements')
        conn.execute('CREATE EXTENSION pg_walinspect')
        reset_stats(conn)
        track(conn, True)
    for model in cases:
        conn.execute('CHECKPOINT')
        begin = lsn(conn)
        root = ZERO
        versions = []
        for i, item in enumerate(model['versions']):
            split = None
            if diagnostic:
                conn.execute('BEGIN')
            elapsed, root = measure(lambda: publish_revision(conn, arm, model, i, root))
            if diagnostic:
                split, _ = measure(lambda: conn.execute('COMMIT'))
            versions.append({'regime': item['regime'], 'root': root.hex(),
                             'publish_ms': elapsed, 'commit_roundtrip_ms': split})
        end = lsn(conn)
        wal_ranges.append((begin, end))
        histories.append({'model':model['id'], 'versions':versions,
                          'wal_bytes': conn.execute('SELECT pg_wal_lsn_diff(%s,%s)::bigint',(end,begin)).fetchone()[0]})
    publish_stats = profile_stats(conn) if diagnostic else None
    if diagnostic:
        reset_stats(conn)
    read_obs = []
    for h in histories:
        for i,r in enumerate(h['versions']):
            root = bytes.fromhex(r['root'])
            elapsed, answer = measure(lambda: read(conn,arm,h['model'],root,i%3))
            read_obs.append({'id':h['model'],'iteration':i,'value':answer[0],'latency_ms':elapsed})
    read_stats = profile_stats(conn) if diagnostic else None
    if diagnostic:
        track(conn,False)
    for h in histories:
        head = bytes.fromhex(h['versions'][-1]['root'])
        if arm in PACKED_ARMS:
            n = conn.execute('SELECT bench_packed.audit(%s,%s,0)', (h['model'],head)).fetchone()[0]
        else:
            n = audit_one(conn,'snapshot' if arm=='snapshot' else 'phydb_zlib',h['model'],head)
        assert n==len(h['versions'])
    sizes = rows(conn, """SELECT c.relname, c.relkind, pg_relation_filenode(c.oid) AS filenode,
                    pg_relation_filenode(c.reltoastrelid) AS toast_filenode, pg_total_relation_size(c.oid) AS bytes
                FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname=%s OR c.oid IN (SELECT reltoastrelid FROM pg_class x
                    JOIN pg_namespace ns ON ns.oid=x.relnamespace WHERE ns.nspname=%s)
                ORDER BY relkind,relname""", (schema,schema))
    record_rows, blocks = [], []
    if diagnostic:
        for begin,end in wal_ranges:
            record_rows.extend(rows(conn,'SELECT * FROM pg_get_wal_records_info(%s,%s)',(begin,end)))
            if conn.execute("SELECT to_regproc('pg_get_wal_block_info') IS NOT NULL").fetchone()[0]:
                blocks.extend(rows(conn,'SELECT * FROM pg_get_wal_block_info(%s,%s,false)',(begin,end)))
    flat = [r for h in histories for r in h['versions']]
    by_regime = {regime:stats([r['publish_ms']+(r['commit_roundtrip_ms'] or 0)
                              for r in flat if r['regime']==regime])
                 for regime in sorted({r['regime'] for r in flat})}
    total = sum(r['publish_ms']+(r['commit_roundtrip_ms'] or 0) for r in flat)
    return {
        'wal_bytes':sum(h['wal_bytes'] for h in histories),'versions_s':1000*len(flat)/total,
        'history_ms':stats([r['latency_ms'] for r in read_obs]),
        'commit_ms':stats([r['commit_roundtrip_ms'] for r in flat if r['commit_roundtrip_ms'] is not None]),
        'by_regime':by_regime,'versions':histories,'reads':read_obs,'relation_map':sizes,
        'publish_profile':publish_stats,'read_profile':read_stats,'wal_records':record_rows,'wal_blocks':blocks,
        'database_oid':conn.execute('SELECT oid FROM pg_database WHERE datname=current_database()').fetchone()[0],
    }


def compare(results):
    reference = {k:[(r['id'],r['iteration'],r['value']) for r in v['reads']] for k,v in results.items()}
    assert all(x == reference['original'] for x in reference.values())
    def roots(arm):
        return [[r['root'] for r in h['versions']] for h in results[arm]['versions']]
    assert roots('original')==roots('release')
    assert roots('snapshot')==roots('packed_reuse')==roots('packed_fast')


def explain_example(conn, case, history):
    conn.execute("SET application_name='phydb-r16-nested-probe'")
    conn.execute("SET log_min_duration_statement=0")
    conn.execute("SET auto_explain.log_analyze=on")
    conn.execute("SET auto_explain.log_buffers=on")
    conn.execute("SET auto_explain.log_wal=on")
    conn.execute("SET auto_explain.log_triggers=on")
    conn.execute("SET auto_explain.log_nested_statements=on")
    conn.execute("SET auto_explain.log_min_duration=0")
    old = bytes.fromhex(history['versions'][-1]['root'])
    # Same data and real execution. The diagnostic write is rolled back.
    with conn.transaction(force_rollback=True):
        publish_revision(conn, 'release', case, len(case['versions'])-1, old)
    read(conn, 'release', case['id'], old, 0)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for field in ('data','repo','out'):
        p.add_argument(f'--{field}',type=Path,required=True)
    p.add_argument('--diagnostic-only',action='store_true')
    p.add_argument('--detail',action='store_true')
    a=p.parse_args()
    if a.detail and not a.diagnostic_only:
        p.error('--detail requires --diagnostic-only')
    cases=json.loads((a.repo/'integration-logs/gate5/history-inputs.json').read_bytes())
    with connect() as admin:
        assert a.data.parent.name.startswith('pg-r16-profile.')
        assert os.getuid()!=0 and Path(os.environ['PGHOST']).resolve()==a.data.parent
        assert admin.execute('SHOW data_directory').fetchone()[0]==str(a.data)
        assert admin.execute('SHOW listen_addresses').fetchone()[0]==''
        series=[]
        for i in (range(3,4) if a.diagnostic_only else range(4)):
            current={}
            for arm in (('release',) if a.detail else ARMS[i:]+ARMS[:i]):
                name=f'profile_{i}_{arm}'
                create_arm(admin,name,arm,a.repo)
                with connect(name) as conn:
                    if a.detail:
                        # Prevent SQL inlining so the content-hash calls appear explicitly.
                        # This profile is deliberately excluded from latency comparisons.
                        conn.execute('ALTER FUNCTION phydb_evidence._hash(text,bytea) SET search_path=pg_catalog,pg_temp')
                    current[arm]=capture(conn,arm,cases,i==3)
                    if a.detail:
                        explain_example(conn, cases[-1], current[arm]['versions'][-1])
                print(i,arm,round(current[arm]['versions_s'],2),current[arm]['wal_bytes'],flush=True)
            if not a.detail:
                compare(current)
            series.append(current)
            if i==3:
                with gzip.open(a.out/'profile.json.gz','wt',encoding='utf-8') as f:
                    json.dump(current,f)
                for v in current.values():
                    v.pop('wal_records')
                    v.pop('wal_blocks')
            write_json(a.out/'paired-runs.json',series)
    if a.diagnostic_only:
        return
    write_json(a.out/'summary.json',{arm:{key:median(r[arm][key] for r in series[:3])
                                         for key in ('versions_s','wal_bytes')} for arm in ARMS})


if __name__=='__main__':
    main()