#!/usr/bin/env python3
"""Check isolated generated ABI variants on all archived objectives."""
import argparse, ctypes as C, json
from pathlib import Path
from native import inputs,witness
from compare_native import native_functions,Query,Span

def main():
    p=argparse.ArgumentParser();p.add_argument('--repo',type=Path,required=True);p.add_argument('--cores',type=Path,nargs=3,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();buf=(C.c_int64*4194304)();cases=list(inputs(a.repo));out={}
    for mode,path in enumerate(a.cores):
        lib=native_functions(path.resolve());count=bad=0
        for group,key,q,obj in cases:
            n,k,m=len(q[4]),len(q[1]),len(q[3])//4;arr=[(C.c_int64*len(v))(*v) for v in q];query=Query(n,k,m,*(Span(v,len(v)) for v in arr));u=C.c_int();assert lib.p84_solve(C.byref(query),0,buf,len(buf),C.byref(u))==0;assert lib.p84_check(C.byref(query),Span(buf,u.value))==1;assert buf[0]==0 and buf[1]==obj
            if obj!=-1:assert witness(q,buf[2:2+n])==obj;old=buf[1];buf[1]=old+1;assert lib.p84_check(C.byref(query),Span(buf,u.value))==0;bad+=1;buf[1]=old
            count+=1
        out[str(mode)]={'queries':count,'mutated_objective_rejected':bad}
    a.out.write_text(json.dumps(out,indent=2)+'\n');print(json.dumps(out,indent=2))
if __name__=='__main__':main()
