#!/usr/bin/env python3
"""Real PostgreSQL A/B; only run in a dedicated r02 cluster."""
import argparse, json, os, random, statistics, time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from run import connect, publish_one, audit_one, read_one, wal_position, measure, ZERO
import run
from workloads import vectors

ARMS=('original','candidate','snapshot')
def ensure(conn,data):
    assert data.name=='data' and data.parent.name.startswith('pg-r02.')
    assert data.stat().st_uid==os.getuid()!=0
    assert Path(os.environ['PGHOST']).resolve()==data.parent
    assert conn.execute('SHOW data_directory').fetchone()[0]==str(data)
    assert conn.execute('SHOW listen_addresses').fetchone()[0]==''
    for s in ('fsync','synchronous_commit','full_page_writes'):assert conn.execute('SHOW '+s).fetchone()[0]=='on'
def method(arm):return 'snapshot' if arm=='snapshot' else 'phydb_zlib'
def summary(samples):
    return {'n':len(samples),'total_ms':sum(samples),'p50_ms':statistics.median(samples),'p95_ms':statistics.quantiles(samples,n=20,method='inclusive')[-1],'max_ms':max(samples),'versions_per_s':1000*len(samples)/sum(samples)}
def inventory(conn,model):
    return conn.execute('SELECT hash,tag,codec,raw_length,payload FROM phydb_evidence._objects WHERE id=%s ORDER BY hash',(model,)).fetchall()
def setup(admin,db,arm,repo):
    import psycopg.sql as sql
    admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(db)))
    with connect(db) as conn:
        conn.execute('CREATE EXTENSION phydb VERSION \'1.1\'');conn.execute("CREATE EXTENSION phydb_evidence VERSION '1.2'")
        if arm=='candidate':
            conn.execute('ALTER DEFAULT PRIVILEGES GRANT EXECUTE ON FUNCTIONS TO r02_probe')
            conn.execute("ALTER EXTENSION phydb_evidence UPDATE TO '1.3'")
            assert not conn.execute("SELECT has_function_privilege('r02_probe','phydb_evidence._write_tree_verified(uuid,bigint[],bigint[],integer,integer,boolean)','EXECUTE')").fetchone()[0]
        if arm=='snapshot':
            # snapshot.sql uses transaction-independent SQL (no psql meta commands).
            conn.execute((repo/'integration/benchmark/snapshot.sql').read_text(),prepare=False)
        assert conn.execute('SELECT extversion FROM pg_extension WHERE extname=\'phydb_evidence\'').fetchone()[0]==('1.3' if arm=='candidate' else '1.2')
def rows_and_sizes(conn,arm):
    schema='bench_snapshot' if arm=='snapshot' else 'phydb_evidence'
    return conn.execute('SELECT coalesce(sum(pg_total_relation_size(c.oid)),0)::bigint FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relkind=\'r\'',(schema,)).fetchone()[0]
def serial(db,arm,case,expected):
    run.METHODS[method(arm)]=db
    with connect(db) as conn:
        conn.execute('CHECKPOINT');start=wal_position(conn);root=ZERO;samples=[];roots=[]
        for i in range(len(case['versions'])):
            ms,root=measure(lambda:publish_one(conn,method(arm),case,i,root));samples.append(ms);roots.append(bytes(root).hex())
        wal=wal_position(conn)-start
        if arm!='snapshot':assert roots==expected[case['id']]
        assert audit_one(conn,method(arm),case['id'],root)==len(roots)
        headers=[read_one(conn,method(arm),case['id'],root,i) for i in range(1+len(case['restricted_lower'])//len(case['model'][3]))]
        return {'id':case['id'],'group':case['group'],'roots':roots,'samples_ms':samples,'wal_bytes':wal,'headers':headers}
def parallel(db,arm,cases):
    ready=Barrier(len(cases)+1,timeout=60);go=Event()
    def writer(case):
        with connect(db) as conn:
            root=publish_one(conn,method(arm),case,0,ZERO);ready.wait();assert go.wait(60);samples=[]
            for i in range(1,len(case['versions'])):
                ms,root=measure(lambda:publish_one(conn,method(arm),case,i,root));samples.append(ms)
            return {'id':case['id'],'root':bytes(root).hex(),'samples_ms':samples}
    with ThreadPoolExecutor(max_workers=len(cases)) as pool:
        tasks=[pool.submit(writer,c) for c in cases];ready.wait();t=time.perf_counter_ns();go.set();writes=[x.result() for x in tasks];wall=(time.perf_counter_ns()-t)/1e6
    with connect(db) as conn:
        for c,w in zip(cases,writes):assert audit_one(conn,method(arm),c['id'],bytes.fromhex(w['root']))==len(c['versions'])
    return {'wall_ms':wall,'versions_per_s':1000*sum(len(w['samples_ms']) for w in writes)/wall,'writers':writes}
def corrupt_test(db,arm,case):
    import copy, uuid, psycopg
    case=copy.deepcopy(case);case['id']=str(uuid.uuid5(uuid.NAMESPACE_URL,'phydb-r02-corrupt'));case['versions']=[case['versions'][0],case['versions'][0]]
    # Use raw storage so mutations preserve SQL length checks.
    sql=run.PUBLISH
    with connect(db) as conn:
        root=conn.execute(sql,[case['id'],ZERO,*vectors(case,0),False]).fetchone()[0]
        leaf,payload=conn.execute("SELECT hash,payload FROM phydb_evidence._objects WHERE id=%s AND tag='L' LIMIT 1",(case['id'],)).fetchone()
        for target in ('put','publish'):
            try:
                with conn.transaction():
                    conn.execute('UPDATE phydb_evidence._objects SET payload=set_byte(payload,0,get_byte(payload,0)#1) WHERE id=%s AND hash=%s',(case['id'],leaf))
                    if target=='put':conn.execute("SELECT phydb_evidence._put(%s,'L',%s,false)",(case['id'],payload)).fetchone()
                    else:conn.execute(sql,[case['id'],root,*vectors(case,1),False]).fetchone()
            except psycopg.Error as exc:assert exc.sqlstate=='XX001',(target,exc.sqlstate,str(exc))
            else:raise AssertionError('corruption accepted: '+target)
            assert audit_one(conn,method(arm),case['id'],root)==1
        # Outer rollback after a valid candidate publication must leave old HEAD.
        class Rollback(Exception):pass
        try:
            with conn.transaction():
                conn.execute(sql,[case['id'],root,*vectors(case,1),False]).fetchone();raise Rollback()
        except Rollback:pass
        assert audit_one(conn,method(arm),case['id'],root)==1
    return {'corrupt_put':'rejected','corrupt_anchor_tree':'rejected','outer_rollback':'passed'}
def upgrade_existing(admin,repo,case,expected):
    db='r02_upgrade_existing';setup(admin,db,'original',repo)
    with connect(db) as conn:
        root=ZERO
        for i in range(2):root=publish_one(conn,'phydb_zlib',case,i,root)
        before=inventory(conn,case['id']);assert bytes(root).hex()==expected[case['id']][1]
        conn.execute("ALTER EXTENSION phydb_evidence UPDATE TO '1.3'")
        assert inventory(conn,case['id'])==before and audit_one(conn,'phydb_zlib',case['id'],root)==2
        root=publish_one(conn,'phydb_zlib',case,2,root)
        assert bytes(root).hex()==expected[case['id']][2] and audit_one(conn,'phydb_zlib',case['id'],root)==3
    return {'existing_versions':2,'post_upgrade_versions':3,'old_objects_unchanged':True}
def main():
    p=argparse.ArgumentParser();p.add_argument('--repo',type=Path,required=True);p.add_argument('--data',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--repeats',type=int,default=3);a=p.parse_args();assert 1<=a.repeats<=10
    gate=a.repo/'integration-logs/gate5';cases=json.loads((gate/'history-inputs.json').read_text());concurrent=json.loads((gate/'concurrent-inputs.json').read_text());expected={r['id']:r['roots'] for r in json.loads((gate/'serial-runs.json').read_text()) if r['method']=='phydb_zlib'};rng=random.Random(2026120902);output=[]
    with connect() as admin:
        ensure(admin,a.data);admin.execute('CREATE ROLE r02_probe NOLOGIN');env={'version':admin.execute('SELECT version()').fetchone()[0],'seed':2026120902,'repeats':a.repeats};env['upgrade_existing']=upgrade_existing(admin,a.repo,cases[0],expected)
        for rep in range(a.repeats):
            dbs={arm:f'r02_{rep}_{arm}' for arm in ARMS}
            for arm,db in dbs.items():setup(admin,db,arm,a.repo)
            result={arm:{'serial':[]} for arm in ARMS};order=[]
            for case in cases:
                arms=list(ARMS);rng.shuffle(arms);order.append({'id':case['id'],'order':arms})
                for arm in arms:result[arm]['serial'].append(serial(dbs[arm],arm,case,expected))
                assert result['original']['serial'][-1]['headers']==result['candidate']['serial'][-1]['headers']
                assert [h[0] for h in result['original']['serial'][-1]['headers']]==[h[0] for h in result['snapshot']['serial'][-1]['headers']]
                with connect(dbs['original']) as x,connect(dbs['candidate']) as y:assert inventory(x,case['id'])==inventory(y,case['id'])
            arms=list(ARMS);rng.shuffle(arms)
            for arm in arms:
                row=result[arm];row['serial_summary']=summary([x for c in row['serial'] for x in c['samples_ms']]);row['wal_bytes']=sum(c['wal_bytes'] for c in row['serial'])
                with connect(dbs[arm]) as conn:row['serial_total_relation_bytes']=rows_and_sizes(conn,arm)
                row['parallel']=parallel(dbs[arm],arm,concurrent)
                if arm!='snapshot':row['safety']=corrupt_test(dbs[arm],arm,cases[0])
            assert [w['root'] for w in result['original']['parallel']['writers']]==[w['root'] for w in result['candidate']['parallel']['writers']]
            output.append({'rep':rep,'serial_order':order,'parallel_order':arms,'arms':result});a.out.write_text(json.dumps({'environment':env,'runs':output},indent=2)+'\n');print('completed repeat',rep,{arm:result[arm]['serial_summary'] for arm in ARMS},flush=True)
if __name__=='__main__':main()
