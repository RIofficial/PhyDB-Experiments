#!/usr/bin/env python3
"""Test scheduling and archive checks without PostgreSQL. These are not database results."""
import json,tempfile,threading,time
from types import SimpleNamespace as NS
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from soak_matrix import distribution,layout,worker,verify_logs
class Conn:
    info=NS(backend_pid=123)
    def __enter__(self):return self
    def __exit__(self,*a):pass
    def execute(self,*a):return self

def mem(c):return {'VmRSS':20,'VmHWM':25,'RssAnon':10}
def write(p,rows):p.write_text(''.join(json.dumps(r)+'\n' for r in rows))
assert distribution([0,10,20,30,40])['p99']==39.6
assert distribution([1000,1001])['over_1s']==1
for n in (4,8,16,32,64,128):
    x=layout(n);assert len(x)==n and len(set(x))==n
for n in (0,3,1000):
    try:layout(n);raise AssertionError('accepted bad layout')
    except ValueError:pass
for mode in ('capped','saturated'):
    with tempfile.TemporaryDirectory() as d:
        args=NS(out=Path(d),seconds=.47,load=mode,trace=True);failed=threading.Event();start=[];b=threading.Barrier(3,action=lambda:start.append(time.monotonic()))
        def act(c,i):time.sleep(.025);return {'sheet':'s','objective':0,'packet_bytes':8}
        with ThreadPoolExecutor(max_workers=2) as pool:
            fs=[pool.submit(worker,'solve',i,args,b,failed,start,act,Conn,mem) for i in range(2)];b.wait();rows=[f.result() for f in fs]
        for r in rows:
            logs=[json.loads(x) for x in (args.out/f"solve-{r['worker']}.jsonl").read_text().splitlines()];assert len(logs)==r['latency_ms']['n'] and all(x['started_sec']<args.seconds for x in logs)
            assert [x['step'] for x in logs]==list(range(len(logs))) and len(logs)>=2
            if mode=='capped':assert len(logs)<=3
            else:assert len(logs)>3
        print('PASS mock two-client',mode,'scheduling; completed',sum(r['latency_ms']['n'] for r in rows))
with tempfile.TemporaryDirectory() as d:
    a=NS(out=Path(d),seconds=.2,load='saturated',trace=False);ev=threading.Event();t=[];b=threading.Barrier(2,action=lambda:t.append(time.monotonic()))
    def fail(*x):raise ValueError('injected failure')
    with ThreadPoolExecutor(max_workers=1) as ex:
        f=ex.submit(worker,'solve',0,a,b,ev,t,fail,Conn,mem);b.wait()
        try:f.result();raise AssertionError('expected failure')
        except ValueError:pass
    assert ev.is_set() and json.loads((a.out/'failure-solve-0.json').read_text())['completed']==0
    print('PASS fail-closed worker and failure archive')
with tempfile.TemporaryDirectory() as d:
    p=Path(d);a='00'*32;b='11'*32;c=[NS(sheet='s',expected=(5,6)),NS(sheet='t',expected=(7,8))];g=[{'root':a,'sheet':'s'}]
    r={'step':0,'version':1,'parent':a,'root':b,'sheet':'t','latency_ms':1};write(p/'publish-0.jsonl',[r]);write(p/'solve-0.jsonl',[{'step':0,'sheet':'s','objective':5,'latency_ms':1}]);write(p/'history-0.jsonl',[{'step':0,'version':1,'root':b,'sheet':'t','query_index':1,'objective':8,'latency_ms':1}]);cl=[('publish',0),('solve',0),('history',0)]
    n,chains=verify_logs(p,c,g,cl);assert n=={'publish':1,'history':1,'solve':1} and len(chains[0])==2
    for bad in ('parent','objective','root'):
        if bad=='parent':write(p/'publish-0.jsonl',[{**r,'parent':b}])
        else:
            write(p/'publish-0.jsonl',[r]);write(p/'history-0.jsonl',[{'step':0,'version':1,'root':a if bad=='root' else b,'sheet':'t','query_index':1,'objective':9 if bad=='objective' else 8,'latency_ms':1}])
        try:verify_logs(p,c,g,cl);raise ValueError('tamper accepted')
        except AssertionError:pass
    print('PASS three log corruption rejections')
print('PASS R08 offline harness unit tests; no PostgreSQL')
