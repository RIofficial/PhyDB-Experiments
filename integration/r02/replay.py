#!/usr/bin/env python3
"""Replay archived format-83 history with actual frozen native solves/checks.
Python models SQL object accesses; it is not a PostgreSQL timing test."""
import argparse, collections, ctypes as c, hashlib, json, struct, random
from pathlib import Path
from compare_native import native_functions, witness_cost
from checkpoint_audit import native_check
from run import c_native
from workloads import vectors
ZERO=bytes(32)
def pack(a): return struct.pack('<'+'q'*len(a),*a)
def h(t,b): return hashlib.sha256(t.encode()+b).digest()
def transfer(o,f,old,head,l,u):
    if head is None or head[0]<0:return None
    if not all(a<=x<=b for a,x,b in zip(l,head[1:],u)):return None
    lower=head[0]+sum(min(f[j]-old[j] for j in range(o[i]+l[i],o[i]+u[i]+1)) for i in range(len(l)))
    upper=head[0]+sum(f[o[i]+x]-old[o[i]+x] for i,x in enumerate(head[1:]))
    return [2,upper,*head[1:]] if lower==upper else None
class Store:
    def __init__(self,opt):self.opt=opt;self.data={};self.c=collections.Counter()
    def get(self,key,t):
        self.c['lookup']+=1; self.c['get']+=1
        tag,raw=self.data[key];self.c['hash']+=1
        if t!=tag or h(tag,raw)!=key:raise ValueError('corrupt object')
        return raw
    def hash(self,t,raw):self.c['hash']+=1;return h(t,raw)
    def put(self,t,raw):
        key=self.hash(t,raw);self.c['lookup']+=1;self.c['put']+=1
        if key in self.data:
            self.c['existing_put']+=1
            if self.opt:
                tag,actual=self.data[key]
                if tag!=t or len(actual)!=len(raw) or actual!=raw:raise ValueError('collision')
            elif self.get(key,t)!=raw:raise ValueError('collision')
        else:self.data[key]=(t,raw);self.c['insert']+=1
        return key
    def read(self,key,k,a,b):
        self.c['tree_read_nodes']+=1
        if b-a==1:
            raw=self.get(key,'L')
            if len(raw)!=8*min(128,k-a*128):raise ValueError('length')
            return raw
        raw=self.get(key,'N');m=(a+b)//2
        return self.read(raw[:32],k,a,m)+self.read(raw[32:],k,m,b)
    def write(self,f,a,b,prior):
        self.c['tree_write_nodes']+=1
        t='L' if b-a==1 else 'N'
        old=self.get(prior,t) if prior is not None else None
        if old is not None:self.c['prior_tree_get']+=1
        if t=='L':
            raw=pack(f[a*128:b*128]);assert old is None or len(old)==len(raw)
        else:
            m=(a+b)//2
            raw=self.write(f,a,m,old[:32] if old else None)+self.write(f,m,b,old[32:] if old else None)
        return prior if old==raw else self.put(t,raw)
    def verified_write(self,f,old,a,b):
        self.c['verified_tree_nodes']+=1
        t='L' if b-a==1 else 'N'
        if t=='L':raw=pack(f[a*128:b*128])
        else:
            m=(a+b)//2;raw=self.verified_write(f,old,a,m)+self.verified_write(f,old,m,b)
        return self.hash(t,raw) if f[a*128:b*128]==old[a*128:b*128] else self.put(t,raw)
    def history(self,case,lib,buf,cache):
        roots=[];prev=ZERO;previous_cost=None;previous_bundle=None;anchor=None
        for i in range(len(case['versions'])):
            o,x,f,e,l,u,rl,ru=vectors(case,i);n=len(l);k=len(f);b=(k+127)//128
            raw=pack([n,k,len(e)//4]+o+x+e+l+u);mh=h('M',raw)
            if i==0:self.data[mh]=('M',raw)
            assert self.get(mh,'M')==raw
            if i:
                v=self.get(prev,'V');assert v[80:112]==previous_cost and v[112:]==previous_bundle
                bundle=self.get(previous_bundle,'Q');ah=bundle[:32]
                if ah!=ZERO:
                    a=self.get(ah,'A');assert a[:32]==mh
                    ac,ph=a[32:64],a[64:];acost=list(struct.unpack('<'+'q'*k,self.read(ac,k,0,b)))
                    p=list(struct.unpack('<'+'q'*(len(self.data[ph][1])//8),self.get(ph,'P')))
                    head=native_check(lib,n,k,len(e)//4,[o,x,acost,e,l,u],p)
                    self.c['anchor_math_checks']+=1;anchor=(ah,ac,acost,list(head))
                else:anchor=None
            if self.opt and anchor and anchor[1]==previous_cost:
                self.c['eligible']+=1
                if f==anchor[2]:ch=previous_cost;self.c['whole_tree_reuse']+=1
                else:ch=self.verified_write(f,anchor[2],0,b);self.c['verified_delta']+=1
            else:ch=self.write(f,0,b,previous_cost)
            payload=b''
            for j,(lo,hi) in enumerate([(l,u)]+[(rl[j:j+n],ru[j:j+n]) for j in range(0,len(rl),n)]):
                p=transfer(o,f,anchor[2],anchor[3],lo,hi) if anchor else None
                q=[o,x,f,e,lo,hi]
                key=(case['id'],i,j)
                if key not in cache:
                    row,packet=c_native(lib,q,buf);cache[key]=(row['objective'],packet)
                objective,full=cache[key]
                if p is None:
                    p=full;head=list(native_check(lib,n,k,len(e)//4,q,p));self.c['full_queries']+=1
                else:
                    head=p[1:];assert head[0]==objective and witness_cost(q,head[1:])==objective;self.c['transfers']+=1
                assert head[0]==objective
                ph=self.put('P',pack(p))
                if j==0:
                    if head[0]==-1:anchor=None
                    elif p[0]!=2:anchor=(self.put('A',mh+ch+ph),ch,f,head)
                payload+=pack(lo+hi)+ph
            qb=self.put('Q',(anchor[0] if anchor else ZERO)+pack([1+len(rl)//n])+payload)
            prev=self.put('V',pack([i,k])+prev+mh+ch+qb);roots.append(prev.hex());previous_cost=ch;previous_bundle=qb
        return roots

def corruption_tests():
    for opt in (False,True):
        s=Store(opt);key=s.put('L',pack([1,2]));s.data[key]=('L',pack([2,1]));
        try:s.put('L',pack([1,2]))
        except ValueError:pass
        else:raise AssertionError('corrupt put accepted')
        try:s.read(key,2,0,1)
        except ValueError:pass
        else:raise AssertionError('corrupt prior tree accepted')

def tree_boundaries():
    rng=random.Random(2026120902);count=0
    for k in (1,2,127,128,129,255,256,257,511,512,513,1023,1024,1025,8192,60000):
        for mode in ('same','single','all'):
            f=[rng.randrange(101) for _ in range(k)];new=f.copy()
            if mode=='single':new[k//2]+=1
            if mode=='all':new=[x+1 for x in new]
            b,o=Store(False),Store(True);leaves=(k+127)//128
            prior=b.write(f,0,leaves,None);assert o.write(f,0,leaves,None)==prior
            assert o.read(prior,k,0,leaves)==pack(f)
            x=b.write(new,0,leaves,prior)
            y=prior if f==new else o.verified_write(new,f,0,leaves)
            assert x==y and b.data==o.data and o.read(y,k,0,leaves)==pack(new)
            count+=1
    return count

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--core',type=Path,required=True);p.add_argument('--archive',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args()
    lib=native_functions(a.core.resolve());buf=(c.c_int64*(32*1024*1024//8))();cases=json.loads((a.archive/'history-inputs.json').read_text());runs=json.loads((a.archive/'serial-runs.json').read_text());expected={r['id']:r['roots'] for r in runs if r['method']=='phydb_zlib'}
    totals=[collections.Counter(),collections.Counter()];records=[];cache={}
    for case in cases:
        b,o=Store(False),Store(True);r0=b.history(case,lib,buf,cache);r1=o.history(case,lib,buf,cache)
        assert r0==r1==expected[case['id']],(case['id'],[(i,x,y,z) for i,(x,y,z) in enumerate(zip(r0,r1,expected[case['id']])) if x!=y or x!=z][:1]);assert b.data==o.data
        totals[0].update(b.c);totals[1].update(o.c);records.append({'id':case['id'],'group':case['group'],'versions':len(r0),'objects':len(b.data),'baseline':dict(b.c),'candidate':dict(o.c),'roots':r1});print(case['group'],case['replicate'],len(r0),b.c['lookup'],o.c['lookup'],flush=True)
    corruption_tests();out={'scope':'Offline SQL access-count model with frozen native solve/verification; NOT PostgreSQL execution or timing','versions':sum(r['versions'] for r in records),'unique_native_queries':len(cache),'roots_matched':sum(r['versions'] for r in records),'baseline':dict(totals[0]),'candidate':dict(totals[1]),'modeled_corruption_checks':4,'tree_boundary_cases':tree_boundaries(),'cases':records};a.out.write_text(json.dumps(out,indent=2)+'\n');print(json.dumps({k:v for k,v in out.items() if k!='cases'},indent=2))
if __name__=='__main__':main()
