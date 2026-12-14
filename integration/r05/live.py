#!/usr/bin/env python3
"""Run ONLY on the disposable R05 cluster; does not claim to reproduce original spikes."""
import argparse, json, os, pathlib, random, time, uuid
import psycopg
from run import connect, publish_one, audit_one, ZERO
from workloads import vectors

def err(conn,sql,args,state):
    try:conn.execute(sql,args).fetchone()
    except psycopg.Error as e:
        assert e.sqlstate==state,(e.sqlstate,str(e));return e.sqlstate
    raise AssertionError('expected '+state)

def main():
    p=argparse.ArgumentParser();p.add_argument('--repo',type=pathlib.Path,required=True);p.add_argument('--data',type=pathlib.Path,required=True);p.add_argument('--out',type=pathlib.Path,required=True);a=p.parse_args();out={}
    with connect() as conn:
        assert a.data.parent.name.startswith('pg-r05.') and a.data.stat().st_uid==os.getuid()!=0
        assert pathlib.Path(os.environ['PGHOST']).resolve()==a.data.parent.resolve()
        assert conn.execute('SHOW data_directory').fetchone()[0]==str(a.data)
        assert conn.execute('SHOW listen_addresses').fetchone()[0]==''
        conn.execute("CREATE EXTENSION phydb VERSION '1.1'");conn.execute("CREATE EXTENSION phydb_evidence VERSION '1.2'")
        conn.execute('SET phydb.trace_native=on')
        assert conn.execute('SHOW phydb.max_work_ticks').fetchone()[0]=='0'
        n,k=512,48;rng=random.Random(71);e=[v for i in range(n-1) for v in (i,i+1,k,2)]+[0,n-1,k,2]
        q=[list(range(0,(n+1)*k,k)),list(range(k))*n,[rng.randrange(1000) for _ in range(n*k)],e,[0]*n,[k-1]*n]
        solve='SELECT phydb_solve('+','.join(['%s::bigint[]']*6)+')';verify='SELECT phydb_verify('+','.join(['%s::bigint[]']*7)+')'
        reference=conn.execute(solve,q).fetchone()[0];assert conn.execute(verify,q+[reference]).fetchone()[0]
        conn.execute('SET phydb.max_work_ticks=100');out['solve_quota']=err(conn,solve,q,'54000');out['verify_quota']=err(conn,verify,q+[reference],'54000')
        conn.execute('RESET phydb.max_work_ticks');assert conn.execute(solve,q).fetchone()[0]==reference
        case=json.load(open(a.repo/'integration-logs/gate5/history-inputs.json'))[0];case['id']=str(uuid.uuid4())
        root=publish_one(conn,'phydb_zlib',case,0,ZERO)
        def inventory():
            return tuple(conn.execute(f'SELECT count(*) FROM phydb_evidence.{table} WHERE id=%s',(case['id'],)).fetchone()[0] for table in ('_objects','_versions','_heads'))
        before=inventory();conn.execute('SET phydb.max_work_ticks=1')
        try:publish_one(conn,'phydb_zlib',case,1,root)
        except psycopg.Error as exc:assert exc.sqlstate=='54000';out['publication_quota']=exc.sqlstate
        else:raise AssertionError('publication unexpectedly completed under quota')
        conn.execute('RESET phydb.max_work_ticks');assert inventory()==before and audit_one(conn,'phydb_zlib',case['id'],root)==1
        newroot=publish_one(conn,'phydb_zlib',case,1,root);assert audit_one(conn,'phydb_zlib',case['id'],newroot)==2
        # Timeout may occur before native execution; server trace reason=1 is required to attribute it to native.
        out['timeout_trials']=[]
        for ms in (100,50,20,10,5):
            conn.execute("SELECT set_config('statement_timeout',%s,false)",(str(ms)+'ms',));t=time.perf_counter()
            try:conn.execute(solve,q).fetchone();state='00000'
            except psycopg.Error as exc:assert exc.sqlstate=='57014';state=exc.sqlstate
            out['timeout_trials'].append({'requested_ms':ms,'state':state,'client_ms':(time.perf_counter()-t)*1000})
        conn.execute('RESET statement_timeout');assert conn.execute(solve,q).fetchone()[0]==reference
        out['same_connection_recovery']=True
    # Per-call trace distinguishes native cancellation from pre-native SQL timeout.
    a.out.write_text(json.dumps(out,indent=2)+'\n');print(json.dumps(out,indent=2))
if __name__=='__main__':main()
