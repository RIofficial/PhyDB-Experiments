#!/usr/bin/env python3
"""Closed-loop local PostgreSQL stress. All timed operations have identical certification duties.
Separate disposable clusters per arm; one writer per model. Does not claim same-model contention.
"""
import argparse, hashlib, json, math, os, platform, sys, time, threading
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict
from contextlib import nullcontext
from pathlib import Path
from uuid import UUID
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'integration/benchmark'),str(ROOT/'integration/real-phy'),str(ROOT/'postgresql')]
from pressure import phy_scenarios, backend_memory
from run import PUBLISH,SNAPSHOT_PUBLISH,ZERO,connect,measure,sql_certified,read_one,audit_one,wal_position
from compare_native import witness_cost
from r01_trace import Sampler,clocks
RATES={'solve':5,'history':2,'publish':1}
PACKED_ARMS = ('snapcodec','snapreuse')
PACKED_PUBLISH = 'SELECT bench_packed.publish(%s,%s,' + ','.join(['%s::bigint[]'] * 8) + ',%s,%s,%s,%s)'


def atomic_json(path,obj):
    tmp=path.with_suffix(path.suffix+'.tmp');tmp.write_text(json.dumps(obj,indent=2,allow_nan=False)+'\n');tmp.replace(path)

def distribution(xs):
    if not xs:return None
    v=sorted(xs)
    def q(p):
        t=p*(len(v)-1);i=int(t);return v[i]+(t-i)*(v[min(i+1,len(v)-1)]-v[i])
    return {'n':len(v),'p50':q(.5),'p95':q(.95),'p99':q(.99),'p999':q(.999),'max':v[-1],'mean':sum(v)/len(v),'over_1s':sum(x>1000 for x in v)}

def layout(clients):
    if clients<4 or clients>128 or clients%4:raise ValueError('clients must be a multiple of 4 between 4 and 128')
    return [(role,i) for role,count in [('solve',clients//2),('history',clients//4),('publish',clients//4)] for i in range(count)]

def method(arm):return 'snapshot' if arm=='snapshot' else 'phydb_zlib'

def read_verified(conn, arm, model, root, index):
    if arm in PACKED_ARMS:
        return conn.execute('SELECT bench_packed.result_at(%s,%s,%s)', (model, root, index)).fetchone()[0]
    if arm == 'phydbopt':
        return conn.execute('SELECT phydb_readopt.result_at(%s,%s,%s)', (model, root, index)).fetchone()[0]
    return read_one(conn, method(arm), model, root, index)


def audit_verified(conn, arm, model, root):
    if arm in PACKED_ARMS:
        return conn.execute('SELECT bench_packed.audit(%s,%s,0)', (model, root)).fetchone()[0]
    if arm == 'phydbopt':
        return conn.execute('SELECT phydb_readopt.audit(%s,%s,0)', (model, root)).fetchone()[0]
    return audit_one(conn, method(arm), model, root)


def publish(conn,arm,model,previous,s):
    params=[model,previous,*s.query,*s.restricted]
    if arm in PACKED_ARMS:
        return bytes(conn.execute(PACKED_PUBLISH, [*params, False, True, True, arm == 'snapreuse']).fetchone()[0])
    if arm=='snapshot':return bytes(conn.execute(SNAPSHOT_PUBLISH,params).fetchone()[0])
    return bytes(conn.execute(PUBLISH,[*params,True]).fetchone()[0])

TOPOLOGY_QUERY = 'SELECT phydb_evidence.solve_topology(' + ','.join(['%b::bigint[]'] * 6) + ')'


def action(cases,models,histories,lock,arm,role,worker,conn,step,trace=False):
    if role=='solve':
        s = cases[(worker + step) % len(cases)]
        if arm in ('phydb16','phydb17','phydb18','phydb19','phydb110','phydb111','phydb112','phydb113','phydb114','phydb115') and os.environ.get('PHYDB_R16_COMMON_SOLVE') != '1':
            value, *ranks = conn.execute(TOPOLOGY_QUERY, s.query, binary=True).fetchone()[0]
            assert value == s.expected[0] == witness_cost(s.query, ranks)
            return {'sheet': s.sheet, 'objective': value, 'packet_bytes': 8 * (len(ranks) + 1)}
        result, packet = sql_certified(conn, s.query, binary=os.environ.get('PHYDB_STUDY_RELEASE') == '1')
        assert result['objective'] == s.expected[0] == witness_cost(s.query, packet[2:2+len(s.query[4])])
        return {'sheet': s.sheet, 'objective': result['objective'], 'packet_bytes': result['packet_bytes']}
    with lock:
        hist=histories[worker];version=len(hist)-1 if role=='publish' else (step*17)%len(hist);root,s=hist[version]
    if role=='publish':
        s=cases[(step*3+worker*5+1)%len(cases)];prev=root
        dispatched = clocks() if trace else None
        root = publish(conn,arm,models[worker],prev,s)
        returned = clocks() if trace else None
        with lock:
            assert len(hist)==version+1;hist.append((root,s))
        row = {'version':version+1,'sheet':s.sheet,'parent':prev.hex(),'root':root.hex()}
        if trace:
            row['publish_sql'] = {'start':dispatched,'end':returned}
        return row
    qi=step%2
    started = time.perf_counter_ns() if trace else None
    value,*ranks=read_verified(conn,arm,models[worker],root,qi)
    received = time.perf_counter_ns() if trace else None
    q=s.query if qi==0 else [*s.query[:4],*s.restricted]
    assert value==s.expected[qi]==witness_cost(q,ranks)
    row = {'version':version,'sheet':s.sheet,'root':root.hex(),'query_index':qi,'objective':value}
    if trace:
        row['postgres_roundtrip_ms'] = (received-started)/1e6
        row['client_witness_ms'] = (time.perf_counter_ns()-received)/1e6
    return row

def worker(role,w,args,barrier,failed,start_box,act,connect_fn=connect,memory_fn=backend_memory):
    # Synchronous capped mode intentionally drops opportunity slots while busy; not open-loop.
    lat=[];samples=[];step=0;missed=0;started=None;pid=None
    try:
        with connect_fn() as conn,(args.out/f'{role}-{w}.jsonl').open('x',buffering=1) as log:
            pid=conn.info.backend_pid;before=memory_fn(conn)
            conn.execute("SELECT set_config('application_name',%s,false)",[f'phydb-r01-{role}-{w}'])
            if args.trace and role in ('history', 'publish'):
                conn.execute('SET log_min_duration_statement = 0')
            if getattr(args,'client_cpu_affinity',None):
                role_cpus = args.client_cpu_affinity['history' if role=='history' else 'other']
                os.sched_setaffinity(pid,role_cpus)
                os.sched_setaffinity(0,role_cpus)
            barrier.wait();start=start_box[0];end=start+args.seconds;slot=0;interval=1/RATES[role];next_sample=start
            while not failed.is_set():
                planned=start+slot*interval if args.load=='capped' else time.monotonic()
                if planned>=end:break
                if args.load=='capped' and failed.wait(max(0,planned-time.monotonic())):break
                now=time.monotonic()
                if now>=end:break
                if args.load=='capped':
                    actual_slot=max(slot,int((now-start)/interval));missed+=actual_slot-slot;slot=actual_slot
                    planned=start+slot*interval
                started=clocks();cpu=time.thread_time_ns();ms,fields=measure(lambda:act(conn,step));finished=clocks();lat.append(ms)
                row={'step':step,'started_sec':now-start,'latency_ms':ms,'scheduled_late_ms':max(0,(now-planned)*1000),**fields}
                if args.trace:row['trace']={'request_id':f'{role}-{w}-{step}','pid':pid,'scheduled_monotonic_ns':int(planned*1e9),'start':started,'end':finished,'client_thread_cpu_ns':time.thread_time_ns()-cpu}
                if now>=next_sample:
                    mem=memory_fn(conn);samples.append(mem);row['backend_kib']=mem;next_sample=now+5
                log.write(json.dumps(row,allow_nan=False)+'\n');step+=1;slot+=1
            after=memory_fn(conn)
        return {'role':role,'worker':w,'pid':pid,'latency_ms':distribution(lat),'values_ms':lat,'missed_before_last_start':missed,'before_kib':before,'after_kib':after,'sampled_anon_max_kib':max([s['RssAnon'] for s in samples]+[after['RssAnon']])}
    except BaseException as exc:
        failed.set()
        if not start_box:
            barrier.abort()
        atomic_json(args.out/f'failure-{role}-{w}.json',
                    {'role':role,'worker':w,'pid':pid,'completed':step,'started':started,
                     'error':repr(exc),'sqlstate':getattr(exc,'sqlstate',None)})
        raise

def verify_logs(out,cases,genesis,clients):
    # Reconstruct every historical reference from client-observed roots. SQL audit is separate.
    lookup={s.sheet:s for s in cases};chains=[];counts=defaultdict(int)
    for w,first in enumerate(genesis):
        roots=[(first['root'],first['sheet'])]
        for line in (out/f'publish-{w}.jsonl').open():
            r=json.loads(line);assert r['step']==len(roots)-1 and math.isfinite(r['latency_ms']) and r['latency_ms']>=0 and r['version']==len(roots) and r['parent']==roots[-1][0] and r['sheet'] in lookup and len(bytes.fromhex(r['root']))==32
            roots.append((r['root'],r['sheet']));counts['publish']+=1
        chains.append(roots)
    for role,w in clients:
        if role=='publish':continue
        for i,line in enumerate((out/f'{role}-{w}.jsonl').open()):
            r=json.loads(line);assert r['step']==i and math.isfinite(r['latency_ms']) and r['latency_ms']>=0
            if role=='solve':assert r['objective']==lookup[r['sheet']].expected[0]
            else:
                assert (r['root'],r['sheet'])==chains[w][r['version']]
                assert r['objective']==lookup[r['sheet']].expected[r['query_index']]
            counts[role]+=1
    return dict(counts),chains

def safety(conn,data):
    assert data.name=='data' and data.parent.name.startswith('pg-r08-') and data.stat().st_uid==os.getuid()!=0
    assert Path(os.environ['PGHOST']).resolve()==data.parent and Path(conn.execute('SHOW data_directory').fetchone()[0]).resolve()==data
    assert conn.execute('SHOW listen_addresses').fetchone()[0]==''
    for x in ('fsync','synchronous_commit','full_page_writes'):assert conn.execute('SHOW '+x).fetchone()[0]=='on'

def main():
    if not __debug__:raise RuntimeError('assertions required')
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--data',required=True,type=Path);p.add_argument('--measurements',required=True,type=Path);p.add_argument('--out',required=True,type=Path);p.add_argument('--seconds',type=int,default=300);p.add_argument('--clients',type=int,default=8);p.add_argument('--load',choices=('capped','saturated'),default='capped');p.add_argument('--arm',choices=('phydb12','phydb13','phydb14','phydb15','phydb16','phydb17','phydb18','phydb19','phydb110','phydb111','phydb112','phydb113','phydb114','phydb115','phydbopt','snapshot',*PACKED_ARMS),default='phydb12');p.add_argument('--trace',action='store_true');p.add_argument('--audit-timeout-ms',type=int,default=1800000);a=p.parse_args();assert 5<=a.seconds<=86400 and a.audit_timeout_ms>0
    a.client_processes = os.environ.get('PHYDB_CLIENT_PROCESSES') == '1'
    a.client_cpu_affinity = None
    if os.environ.get('PHYDB_HISTORY_CPU_ISOLATION') == '1':
        cpus = sorted(os.sched_getaffinity(0))
        assert len(cpus) >= 6
        a.client_cpu_affinity = {'history':cpus[-2:],'other':cpus[:-2]}
    clients=layout(a.clients);assert not a.trace or (a.clients==8 and a.seconds<=300), 'diagnostic sampling limited to original 8 clients / 300 s'
    a.out.mkdir(parents=True,exist_ok=False);raw=a.measurements.read_bytes();cases=phy_scenarios(json.loads(raw));models=[UUID(int=18000+i) for i in range(a.clients//4)];lock=threading.Lock();failed=threading.Event();start_box=[]
    with connect() as control:
        safety(control,a.data.resolve());ext=dict(control.execute("SELECT extname,extversion FROM pg_extension WHERE extname IN ('phydb','phydb_evidence')"));assert ext=={'phydb':'1.1','phydb_evidence':f'1.{a.arm[6:]}' if a.arm in ('phydb13','phydb14','phydb15','phydb16','phydb17','phydb18','phydb19','phydb110','phydb111','phydb112','phydb113','phydb114','phydb115') else '1.2'}
        settings={s:control.execute('SHOW '+s).fetchone()[0] for s in ('max_connections','fsync','synchronous_commit','full_page_writes','wal_compression','shared_buffers','work_mem','checkpoint_timeout','max_wal_size','autovacuum')}
        assert int(settings['max_connections'])>=a.clients+5
        if a.trace:
            settings['wal_sync_method'] = control.execute('SHOW wal_sync_method').fetchone()[0]
        histories=[[(publish(control,a.arm,m,ZERO,cases[i%len(cases)]),cases[i%len(cases)])] for i,m in enumerate(models)]
        genesis=[{'model':str(m),'root':h[0][0].hex(),'sheet':h[0][1].sheet} for m,h in zip(models,histories)];atomic_json(a.out/'genesis.json',genesis)
        before=wal_position(control);print('Starting',a.arm,a.seconds,a.clients,a.load,flush=True)
        with (Sampler(connect,a.out) if a.trace else nullcontext()):
            if a.client_processes:
                from process_clients import run_processes
                workers,histories,started=run_processes(clients,a,histories,cases,models)
            else:
                barrier=threading.Barrier(len(clients)+1,action=lambda:start_box.append(time.monotonic()),timeout=120)
                with ThreadPoolExecutor(max_workers=len(clients)) as pool:
                    futures=[pool.submit(worker,r,w,a,barrier,failed,start_box,lambda conn,step,r=r,w=w:action(cases,models,histories,lock,a.arm,r,w,conn,step,a.trace)) for r,w in clients]
                    try:barrier.wait()
                    except BaseException:
                        failed.set();raise
                    workers=[f.result() for f in futures]
                started=start_box[0]
        duration=time.monotonic()-started;wal=wal_position(control)-before
        counts,chains=verify_logs(a.out,cases,genesis,clients);summary={}
        for role in RATES:
            xs=[x for w in workers if w['role']==role for x in w['values_ms']];assert len(xs)==counts[role]
            offered=sum(1 for r,_ in clients if r==role)*RATES[role]*a.seconds if a.load=='capped' else None
            summary[role]={'latency_ms':distribution(xs),'completed_per_s':len(xs)/duration,'nominal_opportunities':offered,'completion_fraction_of_nominal':len(xs)/offered if offered else None}
        for w in workers:w.pop('values_ms')
        partial={'arm':a.arm,'seconds_requested':a.seconds,'seconds_observed':duration,'load':a.load,'clients':a.clients,'settings':settings,'versions':ext,'wal_bytes':wal,'operations':summary,'workers':workers,'measurements_sha256':hashlib.sha256(raw).hexdigest(),'diagnostic_only':a.trace,'client_cpu_affinity':a.client_cpu_affinity,'client_processes':a.client_processes,'postgresql':control.execute('SELECT version()').fetchone()[0],'platform':platform.platform(),'audit_status':'pending','scope':'one-writer-per-model, closed-loop capped/saturated, no production or cross-environment claim'}
        partial['client_runtime'] = {'python':platform.python_version(),'switch_interval_s':sys.getswitchinterval()}
        if a.arm == 'phydbopt':
            partial['experimental_reads'] = {
                'batched_cost_tree': os.environ.get('PHYDB_STUDY_BATCH_COSTS') == '1',
                'memoized_proof_verification': os.environ.get('PHYDB_STUDY_MEMO') == '1',
            }
        atomic_json(a.out/'pre-audit.json',partial)
        control.execute("SELECT set_config('statement_timeout',%s,false)",[str(a.audit_timeout_ms)])
        audits=[]
        for m,h,chain in zip(models,histories,chains):
            assert [(r.hex(),s.sheet) for r,s in h]==chain
            head=h[-1][0];ms,n=measure(lambda:audit_verified(control,a.arm,m,head));assert n==len(h)
            assert read_verified(control,a.arm,m,h[0][0],0)[0]==h[0][1].expected[0]
            audits.append({'model':str(m),'head':head.hex(),'versions':n,'audit_ms':ms})
            atomic_json(a.out/'audit-progress.json',audits)
        assert sum(x['versions'] for x in audits)==counts['publish']+len(models)
        schema = 'bench_packed' if a.arm in PACKED_ARMS else ('bench_snapshot' if a.arm=='snapshot' else 'phydb_evidence')
        sizes=control.execute("SELECT c.relname,pg_total_relation_size(c.oid) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relkind='r' ORDER BY c.relname",[schema]).fetchall()
        partial.update(audit_status='passed',audits=audits,relation_bytes=sum(x[1] for x in sizes),relations=sizes,completed_operations=sum(counts.values()));atomic_json(a.out/'soak-results.json',partial);print('PASS',partial['completed_operations'],len(audits),'chains',flush=True)
if __name__=='__main__':main()
