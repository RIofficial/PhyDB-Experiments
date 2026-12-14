#!/usr/bin/env python3
"""PostgreSQL-only R04 acceptance, on an isolated disposable cluster."""
import argparse, copy, importlib.util, json, os, random, time, uuid
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import psycopg
from run import connect, publish_one, audit_one, ZERO, PUBLISH
from workloads import vectors
spec=importlib.util.spec_from_file_location('r03_live',Path(__file__).resolve().parents[1]/'r03'/'live.py');r03=importlib.util.module_from_spec(spec);spec.loader.exec_module(r03)
ARMS=('original','candidate','r04','snapshot')

def setup(admin,db,arm,repo):
    r03.setup(admin,db,'candidate' if arm=='r04' else arm,repo)
    if arm=='r04':
        with r03.connect(db) as conn:
            conn.execute("ALTER EXTENSION phydb_evidence UPDATE TO '1.5'")
            assert not conn.execute("SELECT has_function_privilege('r03_probe','phydb_evidence._prepare_publish_r04(uuid,bytea,bytea,bytea,phydb_evidence._model,bigint[],bigint[],bigint[])','EXECUTE')").fetchone()[0]

def contention(db,case):
    case=copy.deepcopy(case);case['id']=str(uuid.uuid4());case['versions']=case['versions'][:2]
    with r03.connect(db) as a,r03.connect(db) as monitor:
        root=publish_one(a,'phydb_zlib',case,0,ZERO);pid=[]
        def loser():
            with r03.connect(db) as b:
                pid.append(b.execute('SELECT pg_backend_pid()').fetchone()[0])
                try:publish_one(b,'phydb_zlib',case,1,root)
                except psycopg.Error as exc:return exc.sqlstate
                return 'unexpected success'
        with ThreadPoolExecutor(max_workers=1) as pool:
            with a.transaction():
                a.execute('SELECT id FROM phydb_evidence._heads WHERE id=%s FOR UPDATE',(case['id'],)).fetchone()
                future=pool.submit(loser);deadline=time.monotonic()+20
                while time.monotonic()<deadline:
                    if pid and monitor.execute('SELECT cardinality(pg_blocking_pids(%s))',(pid[0],)).fetchone()[0]:break
                    if future.done():raise AssertionError(future.result())
                    time.sleep(.02)
                else:raise AssertionError('writer did not reach blocked CAS')
                winner=publish_one(a,'phydb_zlib',case,1,root)
            assert future.result(timeout=60)=='40001'
        assert audit_one(a,'phydb_zlib',case['id'],winner)==2
        assert a.execute('SELECT count(*) FROM phydb_evidence._versions WHERE id=%s',(case['id'],)).fetchone()[0]==2
    return {'blocked_writer':'40001','committed_versions':2}

def prune_race(db,case):
    from checkpoint_audit import checkpoint_message
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
    case=copy.deepcopy(case);case['id']=str(uuid.uuid4());case['versions']=case['versions'][:3]
    with r03.connect(db) as a,r03.connect(db) as monitor:
        root=ZERO
        for i in range(2):root=publish_one(a,'phydb_zlib',case,i,root)
        assert audit_one(a,'phydb_zlib',case['id'],root)==2
        key=Ed25519PrivateKey.generate();signer=key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)
        sig=key.sign(checkpoint_message(1,bytes(root),1));pid=[]
        def writer():
            with r03.connect(db) as b:
                pid.append(b.execute('SELECT pg_backend_pid()').fetchone()[0])
                return publish_one(b,'phydb_zlib',case,2,root)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with a.transaction():
                a.execute('SELECT id FROM phydb_evidence._heads WHERE id=%s FOR UPDATE',(case['id'],)).fetchone()
                future=pool.submit(writer);deadline=time.monotonic()+20
                while time.monotonic()<deadline:
                    if pid and monitor.execute('SELECT cardinality(pg_blocking_pids(%s))',(pid[0],)).fetchone()[0]:break
                    if future.done():raise AssertionError('writer did not block')
                    time.sleep(.02)
                else:raise AssertionError('writer did not reach blocked CAS')
                row=a.execute('SELECT * FROM phydb_evidence.prune(%s,%s,0,1,%s,%s)',(case['id'],root,signer,sig)).fetchone();assert row[0]==1 and row[1]==1
            new=future.result(timeout=60)
        assert audit_one(a,'phydb_zlib',case['id'],new,1,signer)==2
        assert a.execute('SELECT min(version),max(version) FROM phydb_evidence._versions WHERE id=%s',(case['id'],)).fetchone()==(1,2)
    return {'same_head_prune_then_publish':'passed','earliest':1,'latest':2}

def upgrade(admin,repo,case,expected):
    db='r04_upgrade';setup(admin,db,'candidate',repo)
    with r03.connect(db) as conn:
        root=ZERO
        for i in range(2):root=publish_one(conn,'phydb_zlib',case,i,root)
        before=r03.inventory(conn,case['id']);conn.execute("ALTER EXTENSION phydb_evidence UPDATE TO '1.5'")
        assert before==r03.inventory(conn,case['id'])
        root=publish_one(conn,'phydb_zlib',case,2,root)
        assert bytes(root).hex()==expected[case['id']][2] and audit_one(conn,'phydb_zlib',case['id'],root)==3
    return True

def main():
    p=argparse.ArgumentParser();p.add_argument('--repo',type=Path,required=True);p.add_argument('--data',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--repeats',type=int,default=3);p.add_argument('--wal-compression',choices=('off','pglz'),default='off');a=p.parse_args();assert 1<=a.repeats<=10;r03.WAL_COMPRESSION=a.wal_compression
    gate=a.repo/'integration-logs/gate5';cases=json.loads((gate/'history-inputs.json').read_text());concurrent=json.loads((gate/'concurrent-inputs.json').read_text());expected={r['id']:r['roots'] for r in json.loads((gate/'serial-runs.json').read_text()) if r['method']=='phydb_zlib'};rng=random.Random(2026120904);runs=[]
    with r03.connect() as admin:
        assert a.data.name=='data' and a.data.parent.name.startswith('pg-r04-') and a.data.stat().st_uid==os.getuid()!=0
        assert Path(os.environ['PGHOST']).resolve()==a.data.parent and admin.execute('SHOW data_directory').fetchone()[0]==str(a.data)
        assert admin.execute('SHOW listen_addresses').fetchone()[0]==''
        for setting in ('fsync','synchronous_commit','full_page_writes'):assert admin.execute('SHOW '+setting).fetchone()[0]=='on'
        admin.execute('CREATE ROLE r03_probe NOLOGIN');env={'version':admin.execute('SELECT version()').fetchone()[0],'wal_compression':a.wal_compression,'seed':2026120904,'upgrade':upgrade(admin,a.repo,cases[0],expected)}
        for rep in range(a.repeats):
            dbs={arm:f'r04_{rep}_{arm}' for arm in ARMS};result={arm:{'serial':[]} for arm in ARMS};orders=[]
            for arm,db in dbs.items():setup(admin,db,arm,a.repo)
            for case in cases:
                arms=list(ARMS);rng.shuffle(arms);orders.append(arms)
                for arm in arms:result[arm]['serial'].append(r03.serial(dbs[arm],arm,case,expected))
                ref=result['original']['serial'][-1]['headers']
                for arm in ('candidate','r04'):assert result[arm]['serial'][-1]['headers']==ref
                assert [x[0] for x in ref]==[x[0] for x in result['snapshot']['serial'][-1]['headers']]
                with r03.connect(dbs['original']) as x,r03.connect(dbs['candidate']) as y,r03.connect(dbs['r04']) as z:assert r03.inventory(x,case['id'])==r03.inventory(y,case['id'])==r03.inventory(z,case['id'])
            arms=list(ARMS);rng.shuffle(arms)
            for arm in arms:
                row=result[arm];row['serial_summary']=r03.summary([x for c in row['serial'] for x in c['samples_ms']]);row['wal_bytes']=sum(c['wal_bytes'] for c in row['serial'])
                with r03.connect(dbs[arm]) as conn:row['serial_total_relation_bytes']=r03.rows_and_sizes(conn,arm)
                row['parallel']=r03.parallel(dbs[arm],arm,concurrent)
                if arm!='snapshot':row['safety']=r03.corrupt_test(dbs[arm],arm,cases[0]);row['contention']=contention(dbs[arm],cases[0]);row['prune_race']=prune_race(dbs[arm],cases[0])
            for arm in ('candidate','r04'):assert [w['root'] for w in result[arm]['parallel']['writers']]==[w['root'] for w in result['original']['parallel']['writers']]
            runs.append({'rep':rep,'serial_orders':orders,'parallel_order':arms,'arms':result});a.out.write_text(json.dumps({'environment':env,'runs':runs},indent=2)+'\n');print('completed',rep,{arm:result[arm]['serial_summary'] for arm in ARMS},flush=True)
if __name__=='__main__':main()
