#!/usr/bin/env python3
"""Evaluate beam_adapter output with frozen C ABI and independent path/ring DP.
Optional source data must be genuinely measured; no synthetic replacement of missing sweeps.
"""
import argparse,ctypes as C,csv,gzip,hashlib,io,json,pathlib,sys,time
import numpy as np
from evaluate import dense_path,Query,Span,native_functions,witness_cost
from beam_adapter import adapt,FIELDS

def ring(q):
    o,x,f,e,l,h=q;n=len(l);k=o[1];assert n>=3 and o==list(range(0,(n+1)*k,k)) and x==x[:k]*n
    assert list(zip(e[::4],e[1::4]))==sorted([(i,i+1) for i in range(n-1)]+[(0,n-1)])
    assert len(set(e[2::4]))==len(set(e[3::4]))==1
    lab=np.array(x[:k],dtype=np.int64);delta=np.abs(lab[:,None]-lab[None,:]);inf=10**14;trans=np.where(delta<=e[2],delta*e[3],inf);f=np.array(f,dtype=np.int64).reshape(n,k);f=np.where((np.arange(k)>=np.array(l)[:,None])&(np.arange(k)<=np.array(h)[:,None]),f,inf)
    # Condition on start label; avoid an O(k^3) temporary by processing one start at a time.
    best=inf;best_z=None
    for first in range(k):
        dp=np.full(k,inf,dtype=np.int64);dp[first]=f[0,first];pred=[]
        for row in f[1:]:
            a=dp[:,None]+trans;parent=np.argmin(a,axis=0);pred.append(parent);dp=a[parent,np.arange(k)]+row
        dp+=trans[:,first];end=int(np.argmin(dp));v=int(dp[end])
        if v<best:
            z=[end]
            for p in reversed(pred):z.append(int(p[z[-1]]))
            z.reverse();assert z[0]==first and witness_cost(q,z)==v;best=v;best_z=z
    assert best_z is not None;return best,best_z

def main():
    p=argparse.ArgumentParser();p.add_argument('--core',type=pathlib.Path,required=True);p.add_argument('--out',type=pathlib.Path,required=True);g=p.add_mutually_exclusive_group(required=True);g.add_argument('--queries',type=pathlib.Path);g.add_argument('--archive',type=pathlib.Path);a=p.parse_args();a.out.mkdir(parents=True,exist_ok=True)
    expected=None
    if a.archive:
        d=json.loads((a.archive/'measurements.json').read_text());f=io.StringIO();w=csv.writer(f,lineterminator='\n');w.writerow(FIELDS)
        for m in d['maps']:
            for rx,row in zip(d['rx_degrees_modulo_360'],m['power_db'],strict=True):
                for tx,v in zip(d['tx_degrees'],row,strict=True):w.writerow([m['source_sheet'],rx,tx,v])
        data=f.getvalue().encode();items=list(adapt(data.decode(),'ring',(5,15,30,90),2));source_sha=hashlib.sha256(data).hexdigest()
        with gzip.open(a.archive/'queries-and-proofs.jsonl.gz','rt') as z:expected={(r['sheet'],r['drift_deg']):(r['query'],r['phydb']) for r in map(json.loads,z)}
    else:
        d=json.loads(a.queries.read_text());items=d['queries'];source_sha=d['source_sha256']
    lib=native_functions(a.core.resolve());buf=(C.c_int64*4194303)();out=[]
    with gzip.open(a.out/'beam-proofs.jsonl.gz','wt') as f:
        for row in items:
            q=row['query'];n=len(q[4]);arr=[(C.c_int64*len(v))(*v) for v in q];cq=Query(n,len(q[1]),len(q[3])//4,*(Span(v,len(v)) for v in arr));u=C.c_int();hd=(C.c_int64*(n+1))()
            t=time.perf_counter_ns();assert lib.p84_solve(C.byref(cq),0,buf,len(buf),C.byref(u))==0;assert lib.p84_check(C.byref(cq),Span(buf,u.value))==1;assert lib.p83_result_header(n,buf,u.value,hd)==0;val=int(hd[0]);ranks=list(hd[1:]);assert witness_cost(q,ranks)==val;native_ms=(time.perf_counter_ns()-t)/1e6
            t=time.perf_counter_ns();ref,_=(ring if row['topology']=='ring' else dense_path)(q);dp_ms=(time.perf_counter_ns()-t)/1e6;assert val==ref;packet=list(buf[:u.value]);
            if expected is not None:assert (q,packet)==expected[(row['source_id'],row['drift_deg'])]
            r={k:v for k,v in row.items() if k!='query'};r.update(objective=val,native_ms=native_ms,dp_ms=dp_ms,packet_bytes=8*u.value);out.append(r);f.write(json.dumps({'meta':r,'query':q,'packet':packet},separators=(',',':'))+'\n')
    result={'source_sha256':source_sha,'scope':'native replay; no acquisition, no PostgreSQL','queries':len(out),'archived_packet_matches':len(out) if expected is not None else None,'rows':out};(a.out/'beam-results.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps({k:v for k,v in result.items() if k!='rows'}))
if __name__=='__main__':main()
