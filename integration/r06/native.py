#!/usr/bin/env python3
"""Paired native component ablation. Timings exclude ctypes preparation; same solver and matching checker, two verifications as in SQL path."""
import argparse, ctypes as C, gzip, json, random, statistics, time, csv
from pathlib import Path
I=C.c_int64; P=C.POINTER(I); N=C.c_int

def inputs(repo):
    ar=repo/'integration-logs'; cases=json.loads((ar/'gate5/solver-inputs.json').read_text()); refs=json.loads((ar/'gate5/solver-samples.json').read_text())
    for j,(q,r) in enumerate(zip(cases,refs,strict=True)):
        assert r['i']==j and r['group']==q['group'];yield 'synthetic/'+q['group'],str(j),q['vectors'], -1 if r['objective'] is None else r['objective']
    with gzip.open(ar/'real-phy/queries-and-proofs.jsonl.gz','rt') as f:
        for line in f:
            r=json.loads(line);yield 'phy/ring',r['sheet']+'/'+str(r['drift_deg']),r['query'],r['phydb'][1]
    r=json.loads((ar/'pressure/limit-input.json').read_text());q=r['query'];n=len(q[4]); boxes=[q]+[q[:4]+[r['restricted_lower'][j:j+n],r['restricted_upper'][j:j+n]] for j in range(0,len(r['restricted_lower']),n)]
    for j,(box,v) in enumerate(zip(boxes,r['expected_objectives'],strict=True)):yield 'capacity/tree',str(j),box,v

def witness(q,z):
    o,x,f,e,l,h=q;assert len(z)==len(l) and all(a<=i<=b for a,i,b in zip(l,z,h));cost=sum(f[o[i]+r] for i,r in enumerate(z))
    for i,j,d,w in zip(e[::4],e[1::4],e[2::4],e[3::4]):
        delta=abs(x[o[i]+z[i]]-x[o[j]+z[j]]);assert delta<=d;cost+=delta*w
    return cost

def main():
    p=argparse.ArgumentParser();p.add_argument('--core',type=Path,required=True);p.add_argument('--repo',type=Path,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--repeats',type=int,default=3);a=p.parse_args();assert 1<=a.repeats<=10
    lib=C.CDLL(str(a.core.resolve()));lib.p81_solve.argtypes=[N,N,N]+[P]*6+[N,P,N,C.POINTER(N),P];lib.p81_check.argtypes=[N,N,N]+[P]*6+[N,P,N];lib.p81_solve.restype=lib.p81_check.restype=N
    buf=(I*4194303)();rng=random.Random(2026120906);rows=[]
    for group,key,q,expected in inputs(a.repo):
        ar=[len(q[4]),len(q[1]),len(q[3])//4,*[(I*len(v))(*v) for v in q]]; samples={i:[] for i in range(3)};counts={};sizes={}
        for rep in range(a.repeats):
            order=list(range(3));rng.shuffle(order)
            for mode in order:
                u=N();s=(I*8)();t=time.perf_counter_ns();rc=lib.p81_solve(*ar,mode,buf,len(buf),C.byref(u),s);assert rc==0,(group,key,mode,rc);assert lib.p81_check(*ar,mode,buf,u.value)==1;mid=time.perf_counter_ns();assert lib.p81_check(*ar,mode,buf,u.value)==1;end=time.perf_counter_ns()
                # same proof envelope byte count as p83 (outer kind 0)
                assert buf[0]==expected,(group,key,mode,buf[0],expected)
                if expected!=-1:assert witness(q,list(buf[1:1+ar[0]]))==expected
                samples[mode].append({'solve_selfcheck_ms':(mid-t)/1e6,'verify_ms':(end-mid)/1e6,'total_ms':(end-t)/1e6,'rep':rep,'order':order})
                counts[mode]=list(s);sizes[mode]=8*(u.value+1)
        rows.append({'group':group,'key':key,'objective':expected,'arms':{str(m):{'samples':samples[m],'stats':counts[m],'bytes':sizes[m],'median_ms':statistics.median(x['total_ms'] for x in samples[m])} for m in range(3)}})
    out={'scope':'native direct p81 calls, solve + self-equivalent check + explicit check; not PostgreSQL; archived objective reference and independently recomputed witness','repeats':a.repeats,'seed':2026120906,'rows':rows};a.out.mkdir(parents=True,exist_ok=True);(a.out/'native.json').write_text(json.dumps(out,indent=2)+'\n')
    groups=sorted(set(r['group'] for r in rows)); summary=[]
    for g in groups+['ALL']:
        rs=[r for r in rows if g=='ALL' or r['group']==g]
        for m in ('0','1','2'):
            summary.append({'group':g,'mode':m,'queries':len(rs),'sum_median_ms':sum(r['arms'][m]['median_ms'] for r in rs),'bytes':sum(r['arms'][m]['bytes'] for r in rs)})
    with (a.out/'native.csv').open('w') as f:w=csv.DictWriter(f,fieldnames=summary[0]);w.writeheader();w.writerows(summary)
    print(json.dumps(summary,indent=2))
if __name__=='__main__':main()
