#!/usr/bin/env python3
"""Frozen-core cross-task offline replay. No new beam campaign; no SQL timing.
UWB: 128-row medians of a historical custom affine decoder, not calibrated localization.
WLAN: archived derived 32-bin band powers, not new raw IQ decoding.
"""
import argparse, ctypes as C, csv, gzip, hashlib, io, json, pathlib, random, statistics, sys, time, zipfile
import numpy as np
import scipy
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import maximum_flow
ROOT=pathlib.Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'postgresql'),str(ROOT/'integration/benchmark')]
from compare_native import Query, Span, native_functions, witness_cost
from flow_baseline import threshold_network, verify_certificate, pack_cut
HIST={'data/Data_set.zip':'cc5843a0f99fcdaa079103a2f1039728f8529f61157833b36ea0ed6c39d478d1','stage44_measured_features.npz':'d08dca52ed3173288121c694986456793be4aefc1cd69472ffbb24398746b700'}
ANCHORS={'LOS':[[.86,5.70,1.35],[.24,.51,1.73],[1.43,.40,1.76],[.83,2.12,1.10],[2.05,5.05,1.30]],'NLOS1':[[2.1,3.34,1.7],[.26,3.71,2.28],[.89,5.74,1.10],[10.58,5.14,1.77],[10.58,2.74,1.77]],'NLOS2':[[2.63,3.34,1.76],[.26,3.35,1.23],[.89,5.74,1.10],[10.58,5.14,1.77],[10.58,2.74,1.77]]}
GROUPS=[(1,2,3,4,5,6),(5,7,8,9,10,11),(10,12,13,14,15,16),(15,17,18,19,20,21)]
M=2**40; SCALE=299792458/(499.2e6*128)
def sha(b):return hashlib.sha256(b).hexdigest()
def load_hist(path):
    with zipfile.ZipFile(path) as z:
        ans={}
        for suffix,digest in HIST.items():
            names=[n for n in z.namelist() if n.endswith('/'+suffix)];assert len(names)==1,(suffix,names)
            b=z.read(names[0]);assert sha(b)==digest;ans[suffix]=b
    return ans

def decode(raw):
    # Same decoder as historical stage19; no ground-truth fitting.
    cols=[f't{i}' for i in range(1,22)]+[s for j in range(1,5) for s in (f'tagPoll{j}',f'tagPollAck{j}')]+['tagRange']
    inp=io.BytesIO(raw);assert inp.readline().decode().strip().split(';')==cols
    mat=np.loadtxt(inp,delimiter=';',dtype=np.int64);assert mat.shape==(10000,30);assert np.all((mat>=0)&(mat<2*M))
    x=dict(zip(cols,mat.T%M));rt=[]
    def delta(a,b):
        q=(x[a]-x[b])%M;assert np.all((q>0)&(q<M//2));return q
    for j,(u,v,w,r,y,q) in enumerate(GROUPS,1):
        t=lambda i:f't{i}';pp=f'tagPoll{j}';pn=f'tagPoll{j+1}' if j<4 else 'tagRange';pa=f'tagPollAck{j}'
        period=delta(t(y),t(u));tagr=period/delta(pn,pp);ar=period/delta(t(q),t(v))
        rt.append((delta(pa,pp)*tagr-.5*(delta(t(r),t(u))+delta(t(w),t(v))*ar))*SCALE)
    a=np.array(rt).T;assert np.isfinite(a).all();return a

def query(labels,cost,drift,w,ring=False):
    cost=np.asarray(cost,dtype=np.int64);n,k=cost.shape;assert k==len(labels) and n>=2 and np.min(cost)>=0
    edges=[(i,i+1,drift,w) for i in range(n-1)]+([(0,n-1,drift,w)] if ring else [])
    return [list(range(0,(n+1)*k,k)),list(map(int,labels))*n,cost.ravel().tolist(),[v for e in sorted(edges) for v in e],[0]*n,[k-1]*n]

def cases(hist,manifest):
    with zipfile.ZipFile(io.BytesIO(hist['data/Data_set.zip'])) as z:
        for file in sorted(n for n in z.namelist() if n.endswith('.csv') and n.split('/')[0] in ANCHORS):
            scene=file.split('/')[0];raw=z.read(file);rt=decode(raw);nwin=len(rt)//128;obs=np.rint(np.median(rt[:nwin*128].reshape(nwin,128,4),axis=1)*100).astype(np.int64)
            A=np.array(ANCHORS[scene]);B=np.linalg.norm(A[1:]-A[0],axis=1)
            manifest.append({'source':file,'sha256':sha(raw),'records':len(rt),'used_rows':nwin*128,'windows':nwin,'decoded_m_range':[float(rt.min()),float(rt.max())],'median_cm_range':[int(obs.min()),int(obs.max())]})
            for j,b in enumerate(B):
                bound=int(np.floor(b*100/5))*5;labels=np.arange(-bound,bound+1,5,dtype=np.int64)
                for start in range(0,nwin,16):
                    y=obs[start:start+16,j];cost=np.abs(y[:,None]-labels[None,:])
                    for d in (5,20,100):
                        yield dict(task='UWB',scene=scene,source=file,channel=j+1,start=start,windows=len(y),drift=d,unit='cm',weight=1,observations_cm=y.tolist(),query=query(labels,cost,d,1))
    with np.load(io.BytesIO(hist['stage44_measured_features.npz']),allow_pickle=False) as z:
        for name in ('rep2','rep3'):
            a=z[name];assert a.shape==(256,256,4) and a.dtype==np.int64
            # Fixed second band offset -128 bins, no tuning or strongest-band selection.
            power=a[:,:,1];labels=np.arange(-1280,1280,10,dtype=np.int64)-128
            manifest.append({'source':name,'shape':list(a.shape),'used_windows':256,'band_offset_bins':-128,'band_width_bins':32,'feature_sha256':sha(a.astype('<i8').tobytes())})
            for start in range(0,256,32):
                p=power[start:start+32];cost=p.max(axis=1,keepdims=True)-p
                for d in (20,80,320):
                    yield dict(task='WLAN',scene='same_campaign',source=name,channel=1,start=start,windows=len(p),drift=d,unit='FFT bins',weight=1,query=query(labels,cost,d,1))

def dense_path(q):
    # Independent exhaustive transition DP; does not call graph compiler or monotone window kernel.
    o,x,f,e,l,h=q;n=len(l);k=o[1];assert o==list(range(0,(n+1)*k,k));assert x==x[:k]*n
    assert e[::4]==list(range(n-1)) and e[1::4]==list(range(1,n));assert len(set(e[2::4]))==len(set(e[3::4]))==1
    labels=np.array(x[:k],dtype=np.int64);delta=np.abs(labels[:,None]-labels[None,:]);inf=10**14
    trans=np.where(delta<=e[2],delta*e[3],inf);f=np.array(f,dtype=np.int64).reshape(n,k);f=np.where((np.arange(k)>=np.array(l)[:,None])&(np.arange(k)<=np.array(h)[:,None]),f,inf)
    dp=f[0].copy();prev=[]
    for row in f[1:]:
        a=dp[:,None]+trans;parent=np.argmin(a,axis=0);prev.append(parent);dp=a[parent,np.arange(k)]+row
    z=[int(np.argmin(dp))];value=int(dp[z[0]])
    for p in reversed(prev):z.append(int(p[z[-1]]))
    z.reverse();assert value<inf and witness_cost(q,z)==value;return value,z

def scipy_check(q):
    net=threshold_network(q); arc={(a,b):c for a,b,c in net.arcs}
    # Signed 32-bit residual capacity is bounded by both directions' capacity sum; total flow is bounded by source cut.
    assert all(c+arc.get((b,a),0)<2**31 for (a,b),c in arc.items())
    assert sum(c for (a,b),c in arc.items() if a==0)<2**31
    rr,cc,dd=zip(*net.arcs);cap=csr_matrix((np.array(dd,dtype=np.int64),(rr,cc)),shape=(net.size,net.size));res=maximum_flow(cap,0,1,method='dinic');flow=res.flow.tocsr();remain=(cap-flow).tocsr();side={0};todo=[0]
    for u in todo:
        for idx in range(remain.indptr[u],remain.indptr[u+1]):
            v=int(remain.indices[idx])
            if remain.data[idx]>0 and v not in side:side.add(v);todo.append(v)
    # SciPy exposes antisymmetric net flow. Decompose to nonnegative arc flows.
    fl=[max(0,int(flow[a,b])) for a,b,_ in net.arcs];packet=pack_cut(q,net,side,fl);val=verify_certificate(q,packet)
    assert val==int(res.flow_value)+net.offset;return val,packet.hex()

def main():
    p=argparse.ArgumentParser();p.add_argument('--history',type=pathlib.Path,required=True);p.add_argument('--core',type=pathlib.Path,required=True);p.add_argument('--out',type=pathlib.Path,required=True);a=p.parse_args()
    hist=load_hist(a.history);manifest=[];lib=native_functions(a.core.resolve());buf=(C.c_int64*4194303)();rng=random.Random(2026120907);a.out.mkdir(parents=True,exist_ok=True);rows=[];seen=set()
    with gzip.open(a.out/'queries-and-proofs.jsonl.gz','wt') as packets:
        for case in cases(hist,manifest):
            q=case.pop('query');n=len(q[4]);k=q[0][1];arr=[(C.c_int64*len(v))(*v) for v in q];cquery=Query(n,len(q[1]),len(q[3])//4,*(Span(v,len(v)) for v in arr));used=C.c_int();hd=(C.c_int64*(n+1))();ts={'native':[],'dp':[]};proof=None
            for rep in range(3):
                order=['native','dp'];rng.shuffle(order)
                for arm in order:
                    t=time.perf_counter_ns()
                    if arm=='native':
                        rc=lib.p84_solve(C.byref(cquery),0,buf,len(buf),C.byref(used));assert rc==0;assert lib.p84_check(C.byref(cquery),Span(buf,used.value))==1;assert lib.p83_result_header(n,buf,used.value,hd)==0
                        val=int(hd[0]);z=list(hd[1:]);assert witness_cost(q,z)==val
                    else:ref,rz=dense_path(q)
                    ts[arm].append((time.perf_counter_ns()-t)/1e6)
                assert val==ref
            proof=list(buf[:used.value]);bad=(C.c_int64*len(proof))(*proof);bad[1]+=1;assert lib.p84_check(C.byref(cquery),Span(bad,len(bad)))==0
            sourcekey=(case['source'],case['drift']);extra=None
            if sourcekey not in seen:
                seen.add(sourcekey);sv,sp=scipy_check(q);assert sv==val;extra=sp
            costs=np.array(q[2]).reshape(n,k);labels=np.array(q[1][:k]);greedy=np.argmin(costs,axis=1);sel=labels[z];jumps=np.abs(np.diff(sel));greedyj=np.abs(np.diff(labels[greedy]));assert np.max(jumps)<=case['drift'];assert val==sum(int(costs[i,r]) for i,r in enumerate(z))+int(jumps.sum())*case['weight']
            r=dict(case,objective=val,variables=n,labels_per_var=k,edges=n-1,greedy_violations=int((greedyj>case['drift']).sum()),selected_violations=int((jumps>case['drift']).sum()),mean_data_cost=float(np.mean(costs[np.arange(n),z])),mean_greedy_cost=float(np.mean(costs[np.arange(n),greedy])),jump_sum=int(jumps.sum()),packet_bytes=8*len(proof),native_ms=statistics.median(ts['native']),dp_ms=statistics.median(ts['dp']),raw_timings=ts,scipy_checked=extra is not None)
            rows.append(r);packets.write(json.dumps({'meta':r,'query':q,'packet':proof,'scipy_certificate_hex':extra},separators=(',',':'))+'\n')
            if len(rows)%48==0:print('PASS',len(rows),flush=True)
    summary=[]
    for task,scene,drift in sorted({(r['task'],r['scene'],r['drift']) for r in rows}):
        rr=[r for r in rows if (r['task'],r['scene'],r['drift'])==(task,scene,drift)];summary.append(dict(task=task,scene=scene,drift=drift,queries=len(rr),edges=sum(r['edges'] for r in rr),greedy_violations=sum(r['greedy_violations'] for r in rr),selected_violations=sum(r['selected_violations'] for r in rr),median_mean_data_cost=statistics.median(r['mean_data_cost'] for r in rr),median_mean_greedy_cost=statistics.median(r['mean_greedy_cost'] for r in rr),native_sum_ms=sum(r['native_ms'] for r in rr),dp_sum_ms=sum(r['dp_ms'] for r in rr),packet_bytes=sum(r['packet_bytes'] for r in rr),scipy_checked=sum(r['scipy_checked'] for r in rr)))
    with (a.out/'summary.csv').open('w') as f:w=csv.DictWriter(f,fieldnames=list(summary[0]));w.writeheader();w.writerows(summary)
    report={'scope':'native offline cross-task replay, no new beam environment, no SQL','history_sha256':sha(a.history.read_bytes()),'input_sha256':HIST,'core_sha256':sha(a.core.read_bytes()),'numpy':np.__version__,'scipy':scipy.__version__,'manifest':manifest,'queries':len(rows),'scipy_checked':sum(r['scipy_checked'] for r in rows),'repeats':3,'corruption_rejected':len(rows),'rows':rows,'summary':summary}
    (a.out/'results.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(summary,indent=2),flush=True)
if __name__=='__main__':main()
