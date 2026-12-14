#!/usr/bin/env python3
import argparse, ctypes as c, gzip, json, random, statistics, time, pathlib, sys, concurrent.futures
ROOT=pathlib.Path(__file__).resolve().parents[2];sys.path.insert(0,str(ROOT/'postgresql'))
from compare_native import Query,Span,native_functions,cases,exhaustive_minimum
I=c.c_int64; CB=c.CFUNCTYPE(c.c_int,c.c_void_p)
class Stats(c.Structure):_fields_=[('ticks',c.c_uint64),('polls',c.c_uint64),('reason',c.c_int)]
def load(path):
    lib=native_functions(path)
    if hasattr(lib,'phydb_r05_solve'):
        lib.phydb_r05_solve.argtypes=[c.POINTER(Query),c.c_int,c.POINTER(I),c.c_size_t,c.POINTER(c.c_int),CB,c.c_void_p,c.c_uint64,c.POINTER(Stats)]
        lib.phydb_r05_check.argtypes=[c.POINTER(Query),Span,CB,c.c_void_p,c.c_uint64,c.POINTER(Stats)]
    return lib
NULL=CB()
def model(a):
    b=[(I*len(v))(*v) for v in a];return Query(len(a[4]),len(a[1]),len(a[3])//4,*(Span(v,len(v)) for v in b)),b
class Work:
    def __init__(self,a): self.q,self.keep=model(a);self.out=(I*4194304)();self.u=c.c_int();self.st=Stats()
    def solve(self,lib,flag,controlled=False,cb=NULL,budget=0):
        self.u.value=-99;self.st=Stats()
        if controlled: rc=lib.phydb_r05_solve(c.byref(self.q),flag,self.out,len(self.out),c.byref(self.u),cb,None,budget,c.byref(self.st))
        else:rc=lib.p84_solve(c.byref(self.q),flag,self.out,len(self.out),c.byref(self.u))
        if rc: assert self.u.value==0,(rc,self.u.value)
        return rc
    def check(self,lib,p,cb=NULL,budget=0):
        self.st=Stats();return lib.phydb_r05_check(c.byref(self.q),Span(p,len(p)),cb,None,budget,c.byref(self.st))
    def packet(self):return (I*self.u.value)(*self.out[:self.u.value])
def make(n,k,cycle,seed):
    rng=random.Random(seed);e=[v for i in range(n-1) for v in (i,i+1,k,2)]
    if cycle:e.extend([0,n-1,k,2])
    return [list(range(0,(n+1)*k,k)),list(range(k))*n,[rng.randrange(1000) for _ in range(n*k)],e,[0]*n,[k-1]*n]
def main():
    p=argparse.ArgumentParser();p.add_argument('--base',required=True);p.add_argument('--candidate',required=True);p.add_argument('--out',type=pathlib.Path,required=True);args=p.parse_args()
    base,lib=load(args.base),load(args.candidate)
    fixture=json.load(open(ROOT/'tests/fixtures/format83.json'));tiny=[(a,exhaustive_minimum(a)) for a,_ in cases(fixture)]
    synthetic=[d['vectors'] for d in json.load(open(ROOT/'integration-logs/gate5/solver-inputs.json'))]
    measured=[json.loads(l)['query'] for l in gzip.open(ROOT/'integration-logs/real-phy/queries-and-proofs.jsonl.gz','rt')]
    cnt={};tick_summary={};w=None
    for name,arr in [('exhaustive',[a for a,_ in tiny]),('gate5',synthetic),('phy',measured)]:
        count=0; ticks=[]
        for idx,a in enumerate(arr):
            w=Work(a)
            for flag in ([0,2,6] if len(a[4])<=16 else [0]):
                assert w.solve(base,flag)==0;ref=tuple(w.packet());assert w.solve(lib,flag,True)==0;assert tuple(w.packet())==ref; ticks.append(w.st.ticks); pkt=w.packet();assert w.check(lib,pkt)==1
                if name=='exhaustive':
                    h=(I*(w.q.n+1))();assert lib.p83_result_header(w.q.n,pkt,len(pkt),h)==0 and h[0]==tiny[idx][1]
                count+=1
        cnt[name]=count;tick_summary[name]={'min':min(ticks),'max':max(ticks),'median':statistics.median(ticks)}
    tests=[]
    for name,a,flag in [('tree',make(1024,32,False,11),0),('cycle',make(128,32,True,13),0),('small',make(12,24,True,21),2),('learned',make(12,24,True,22),6)]:
        w=Work(a);assert w.solve(base,flag)==0;ref=w.packet();assert w.solve(lib,flag,True)==0; total=w.st.ticks;assert list(w.packet())==list(ref)
        assert w.check(lib,ref)==1; verify_ticks=w.st.ticks
        for op,limit in [('solve',total),('check',verify_ticks)]:
            def call(cb=NULL,budget=0):return w.solve(lib,flag,True,cb,budget) if op=='solve' else w.check(lib,ref,cb,budget)
            for cap in (1,max(1,limit//3),max(1,limit-1)):
                assert call(budget=cap)==-5 and w.st.reason==2 and w.st.ticks==cap
                tests.append([name,op,'quota',cap,w.st.ticks,w.st.polls])
                assert call()==(0 if op=='solve' else 1)
            for stop in (1,2, min(5,limit//1024+1)):
                n=[0]
                @CB
                def cancel(_):n[0]+=1;return n[0]>=stop
                assert call(cb=cancel)==-4 and w.st.reason==1 and n[0]==stop
                tests.append([name,op,'cancel',stop,w.st.ticks,w.st.polls])
                assert call()==(0 if op=='solve' else 1)
    # Separate thread contexts, one cancelled and one unaffected per pair.
    def thread_job(i):
        w=Work(make(64,16,True,100+i));assert w.solve(lib,0,True,budget=100 if i%2==0 else 0)==(-5 if i%2==0 else 0);assert w.solve(lib,0,True)==0;assert w.check(lib,w.packet())==1;return i
    with concurrent.futures.ThreadPoolExecutor(4) as ex: threads=list(ex.map(thread_job,range(32)))
    # Native callback interval wall-clock observations (Python callback overhead is included).
    deadline=[];w=Work(make(512,32,True,111));assert w.solve(lib,0,True)==0
    for ms in (1,2,5,10):
        for _ in range(5):
            t0=time.perf_counter_ns();seen=[None]
            @CB
            def timed(_):
                if time.perf_counter_ns()-t0>=ms*1e6:seen[0]=time.perf_counter_ns();return 1
                return 0
            assert w.solve(lib,0,True,timed)==-4 and seen[0] is not None
            end=time.perf_counter_ns();deadline.append({'target_ms':ms,'return_ms':(end-t0)/1e6,'after_poll_ms':(end-seen[0])/1e6,'ticks':w.st.ticks})
    # Paired randomized timing: same native solve, no Python callback, allocation outside timer.
    timing=[];rng=random.Random(902)
    for name,a in [('tree',make(512,32,False,55)),('cycle',make(128,32,True,56))]:
        w=Work(a);arms=['base','instrumented_uncontrolled','controlled_no_callback'];times={a:[] for a in arms}
        for rep in range(9):
            rng.shuffle(arms)
            for arm in arms:
                t=time.perf_counter_ns();assert w.solve(base if arm=='base' else lib,0,arm=='controlled_no_callback')==0;times[arm].append((time.perf_counter_ns()-t)/1e6)
        timing.append({'name':name,'samples_ms':times,'medians_ms':{k:statistics.median(v) for k,v in times.items()}})
    # Verify 65 actual archived simultaneous batch queries.
    lim=json.load(open(ROOT/'integration-logs/pressure/limit-input.json'));a=lim['query'];n=len(a[4]);batch=0
    for j,v in enumerate(lim['expected_objectives']):
        vec=a if j==0 else a[:4]+[lim['restricted_lower'][(j-1)*n:j*n],lim['restricted_upper'][(j-1)*n:j*n]]
        w=Work(vec);assert w.solve(base,0)==0;ref=w.packet();assert w.solve(lib,0,True)==0;assert list(w.packet())==list(ref);assert w.check(lib,ref)==1
        h=(I*(n+1))();assert lib.p83_result_header(n,ref,len(ref),h)==0 and h[0]==v;batch+=1
    cnt['archived_max_batch_queries']=batch
    print('counts',cnt,'control',len(tests),'threads',len(threads),'deadline',len(deadline),'timing',timing)
    args.out.write_text(json.dumps({'packet_matches':cnt,'ticks':tick_summary,'control_tests':tests,'thread_tests':len(threads),'deadline':deadline,'timing':timing},indent=2)+'\n')
if __name__=='__main__':main()
