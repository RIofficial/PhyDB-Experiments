#!/usr/bin/env python3
"""Actual native solve/check + independent optimistic publication model.
No PostgreSQL execution, no measured SQL lock hold or WAL improvement."""
import argparse, collections, ctypes as c, json, struct, sys, time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'r03'));sys.path.insert(0,str(ROOT/'r02'))
# Import R03 by path because R02 uses the same module name.
import importlib.util
spec=importlib.util.spec_from_file_location('batch03',ROOT/'r03'/'replay.py');batch03=importlib.util.module_from_spec(spec);spec.loader.exec_module(batch03)
from replay import h,pack,ZERO,transfer
from compare_native import native_functions,witness_cost
from checkpoint_audit import native_check
from run import c_native
from workloads import vectors

class Stale(Exception): pass
class Head:
    def __init__(self):self.version=-1;self.root=ZERO
    def cas(self,expected,new):
        if expected!=(self.version,self.root):raise Stale
        self.version+=1;self.root=new

def get_anchor(s,previous,k,b,mh,lib,q):
    if previous==ZERO:return None,None
    v=s.get(previous,'V');ch=v[80:112];qb=s.get(v[112:],'Q');ah=qb[:32]
    if ah==ZERO:return ch,None
    a=s.get(ah,'A');assert a[:32]==mh
    ac,ph=a[32:64],a[64:];f=list(struct.unpack('<'+'q'*k,s.read(ac,k,0,b)))
    raw=s.get(ph,'P');p=list(struct.unpack('<'+'q'*(len(raw)//8),raw));o,x,_,e,l,u=q
    t=time.perf_counter_ns();head=list(native_check(lib,len(l),k,len(e)//4,[o,x,f,e,l,u],p));s.c['anchor_ns']+=time.perf_counter_ns()-t
    s.c['anchor_math_checks']+=1;return ch,(ah,ac,f,head)

def query(s,lib,buf,q,anchor):
    o,x,f,e,l,u=q;t=time.perf_counter_ns()
    p=transfer(o,f,anchor[2],anchor[3],l,u) if anchor else None
    if p is None:
        row,p=c_native(lib,q,buf);head=list(native_check(lib,len(l),len(f),len(e)//4,q,p));assert head[0]==row['objective'];s.c['full_queries']+=1
    else:
        head=p[1:];assert witness_cost(q,head[1:])==head[0];s.c['transfers']+=1
    return p,head,time.perf_counter_ns()-t

def next_anchor(anchor,p,head,f,ah=None,ch=None):
    if head[0]==-1:return None
    if p[0]!=2:return ah,ch,f,head
    return anchor

def history(case,lib,buf,threshold):
    s=batch03.BatchStore();head_state=Head();roots=[];peak=0
    for i in range(len(case['versions'])):
        o,x,f,e,l,u,rl,ru=vectors(case,i);n=len(l);k=len(f);b=(k+127)//128
        model_raw=pack([n,k,len(e)//4]+o+x+e+l+u);mh=h('M',model_raw)
        if i==0:s.data[mh]=('M',model_raw)
        observed=(head_state.version,head_state.root);prev=observed[1];assert s.get(mh,'M')==model_raw
        old_cost,anchor=get_anchor(s,prev,k,b,mh,lib,[o,x,f,e,l,u]);before=dict(s.data)
        boxes=[(l,u)]+[(rl[j:j+n],ru[j:j+n]) for j in range(0,len(rl),n)]
        prefix=[];size=0;working=anchor
        if threshold:
            for j,(lo,hi) in enumerate(boxes):
                p,hdr,ns=query(s,lib,buf,[o,x,f,e,lo,hi],working);raw=pack(p);assert 16<=len(raw)<=33554432
                prefix.append((raw,p[0],hdr));size+=len(raw);s.c['pre_queries']+=1;s.c['pre_query_ns']+=ns
                if j==0:working=next_anchor(working,p,hdr,f)
                if size>=threshold:break
        peak=max(peak,size);assert size<=threshold+33554432;assert s.data==before and not s.pending
        # Atomic CAS guard in real SQL is SELECT FOR UPDATE + root/version comparison.
        assert observed==(head_state.version,head_state.root)
        if anchor and anchor[1]==old_cost:
            ch=old_cost if f==anchor[2] else s.verified_write(f,anchor[2],0,b)
        else:ch=s.write(f,0,b,old_cost)
        payload=b''
        for j,(lo,hi) in enumerate(boxes):
            if j<len(prefix):raw,kind,hdr=prefix[j];p=[kind]
            else:
                p,hdr,ns=query(s,lib,buf,[o,x,f,e,lo,hi],anchor);raw=pack(p);s.c['locked_queries']+=1;s.c['locked_query_ns']+=ns
            ph=s.put('P',raw)
            if j==0:
                ah=s.put('A',mh+ch+ph) if hdr[0]!=-1 and p[0]!=2 else None
                anchor=next_anchor(anchor,p,hdr,f,ah,ch)
            payload+=pack(lo+hi)+ph
        qb=s.put('Q',(anchor[0] if anchor else ZERO)+pack([len(boxes)])+payload)
        new=s.put('V',pack([i,k])+prev+mh+ch+qb);head_state.cas(observed,new);roots.append(new.hex())
    return s,roots,peak

def races():
    # Enumerate all legal read/CAS orders of two optimistic writers.
    import itertools
    count=0;stale=0
    for order in itertools.permutations(('r0','r1','w0','w1')):
        if any(order.index('r'+str(i))>order.index('w'+str(i)) for i in range(2)):continue
        state=Head();obs={};accepted=0
        for ev in order:
            i=int(ev[1]);
            if ev[0]=='r':obs[i]=(state.version,state.root)
            else:
                try:state.cas(obs[i],bytes([i+1])*32);accepted+=1
                except Stale:stale+=1
        assert state.version==accepted-1;count+=1
    return {'legal_interleavings':count,'stale_rejections':stale}

def main():
    p=argparse.ArgumentParser();p.add_argument('--core',type=Path,required=True);p.add_argument('--archive',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args()
    lib=native_functions(a.core.resolve());buf=(c.c_int64*(32*1024*1024//8))();cases=json.loads((a.archive/'history-inputs.json').read_text());expected={r['id']:r['roots'] for r in json.loads((a.archive/'serial-runs.json').read_text()) if r['method']=='phydb_zlib'}
    totals={str(x):collections.Counter() for x in (0,1,1048576)};peaks={k:0 for k in totals};rows=[]
    for case in cases:
        ref=None;rec={'id':case['id'],'versions':len(case['versions']),'arms':{}}
        for limit in (0,1,1048576):
            store,roots,peak=history(case,lib,buf,limit);assert roots==expected[case['id']]
            if ref is None:ref=store.data
            else:assert ref==store.data
            totals[str(limit)].update(store.c);peaks[str(limit)]=max(peaks[str(limit)],peak);rec['arms'][str(limit)]=dict(store.c)
        rows.append(rec);print(case['id'],len(roots),flush=True)
    out={'scope':'Native execution and in-memory protocol model, no PostgreSQL execution','versions':sum(r['versions'] for r in rows),'totals':{k:dict(v) for k,v in totals.items()},'peak_prefix_bytes':peaks,'races':races(),'cases':rows};a.out.write_text(json.dumps(out,indent=2)+'\n');print(json.dumps({k:v for k,v in out.items() if k!='cases'},indent=2))
if __name__=='__main__':main()
