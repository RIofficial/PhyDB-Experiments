#!/usr/bin/env python3
"""Run only in isolated R06 cluster; modes 0/1 solver-only, mode 2 full storage comparisons."""
import argparse, json, os, random, time, statistics
from pathlib import Path
from native import inputs, witness
from run import connect, sql_certified, publish_one, audit_one, read_one, wal_position, measure, ZERO, storage_snapshot
import run
from psycopg import sql

def write(out,value):out.write_text(json.dumps(value,indent=2)+'\n')
def safe(conn,data):
    assert data.name=='data' and data.parent.name.startswith('pg-r06-') and data.stat().st_uid==os.getuid()!=0
    assert Path(os.environ['PGHOST']).resolve()==data.parent
    assert conn.execute('SHOW data_directory').fetchone()[0]==str(data)
    assert conn.execute('SHOW listen_addresses').fetchone()[0]==''
    for name in ('fsync','synchronous_commit','full_page_writes'):assert conn.execute('SHOW '+name).fetchone()[0]=='on'
def main():
    p=argparse.ArgumentParser();p.add_argument('--repo',type=Path,required=True);p.add_argument('--data',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--mode',type=int,choices=(0,1,2),required=True);p.add_argument('--no-transfer',type=Path,required=True);p.add_argument('--repeats',type=int,default=3);a=p.parse_args();assert 1<=a.repeats<=10
    cases=list(inputs(a.repo));rng=random.Random(2026120906);ar=a.repo/'integration-logs/gate5';history=json.loads((ar/'history-inputs.json').read_text());expected={r['id']:r['roots'] for r in json.loads((ar/'serial-runs.json').read_text()) if r['method']=='phydb_zlib'};offline=json.loads((a.repo/'integration/r06/results/history.json').read_text());no_transfer_roots={r['id']:r['arms']['no_transfer']['roots'] for r in offline['cases']};results={'mode':a.mode,'solver':[],'history':[],'seed':2026120906}
    with connect() as admin:
        safe(admin,a.data);results['version']=admin.execute('SELECT version()').fetchone()[0];admin.execute("CREATE EXTENSION phydb VERSION '1.1'")
        for rep in range(a.repeats):
            order=list(range(len(cases)));rng.shuffle(order)
            for j in order:
                group,key,q,obj=cases[j];r,packet=sql_certified(admin,q);assert r['objective']==obj
                if obj!=-1:assert witness(q,packet[2:2+len(q[4])])==obj
                results['solver'].append({'rep':rep,'group':group,'key':key,**r})
            write(a.out,results)
        if a.mode!=2:return
        arms=['full','no_transfer','raw','snapshot'];method={'full':'phydb_zlib','no_transfer':'phydb_zlib','raw':'phydb_raw','snapshot':'snapshot'}
        for rep in range(a.repeats):
            dbs={arm:f'r06_{rep}_{arm}' for arm in arms}
            for arm,db in dbs.items():
                admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(db)))
                with connect(db) as conn:
                    conn.execute("CREATE EXTENSION phydb VERSION '1.1'");conn.execute("CREATE EXTENSION phydb_evidence VERSION '1.2'")
                    if arm=='no_transfer':conn.execute(a.no_transfer.read_text(),prepare=False)
                    if arm=='snapshot':conn.execute((a.repo/'integration/benchmark/snapshot.sql').read_text(),prepare=False)
            rr={arm:[] for arm in arms}
            for case in history:
                order=arms.copy();rng.shuffle(order);objectives={}
                for arm in order:
                    with connect(dbs[arm]) as conn:
                        conn.execute('CHECKPOINT');start=wal_position(conn);root=ZERO;roots=[];samples=[]
                        for j in range(len(case['versions'])):
                            ms,root=measure(lambda:publish_one(conn,method[arm],case,j,root));samples.append(ms);roots.append(bytes(root).hex())
                        wal=wal_position(conn)-start;ms,ct=measure(lambda:audit_one(conn,method[arm],case['id'],root));assert ct==len(roots)
                        if arm in ('full','raw'):assert roots==expected[case['id']]
                        if arm=='no_transfer':assert roots==no_transfer_roots[case['id']]
                        # audit full history; compare objective of each query at every version, tie witnesses may differ
                        obj=[[read_one(conn,method[arm],case['id'],bytes.fromhex(rt),j)[0] for j in range(1+len(case['restricted_lower'])//len(case['model'][3]))] for rt in roots];objectives[arm]=obj
                        rr[arm].append({'id':case['id'],'roots':roots,'samples_ms':samples,'wal_bytes':wal,'audit_ms':ms,'order':order,'objectives':obj})
                assert all(v==objectives['full'] for v in objectives.values())
            sizes={}
            for arm in arms:
                run.METHODS[method[arm]]=dbs[arm];sizes[arm]=storage_snapshot(method[arm])
                if arm=='no_transfer':assert sizes[arm]['unique_transfer_certificate_objects']==0
            results['history'].append({'rep':rep,'arms':rr,'storage':sizes});write(a.out,results)
if __name__=='__main__':main()
