#!/usr/bin/env python3
"""Generate isolated ablation builds; never change frozen sources in the repo."""
import argparse, hashlib, shutil
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]

def prepare(out,mode):
    manifest={line.split(None,1)[1].strip():line.split(None,1)[0] for line in (ROOT/'SHA256SUMS').read_text().splitlines() if line.strip()}
    for name,digest in manifest.items():assert hashlib.sha256((ROOT/name).read_bytes()).hexdigest()==digest,name
    out.mkdir(parents=True,exist_ok=False)
    for name in ('core','executor','optimizer','include','storage','tests'):shutil.copytree(ROOT/name,out/name,ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copyfile(ROOT/'CMakeLists.txt',out/'CMakeLists.txt')
    p=out/'core/core84.cpp';s=p.read_text()
    for before,after in [('p81_check(n,k,m,o,x,f,e,l,h,2,p+1,len-1)',f'p81_check(n,k,m,o,x,f,e,l,h,{mode},p+1,len-1)'),('p81_solve(n,k,m,o,x,f,e,l,h,2,out+1,cap-1,&u,st)',f'p81_solve(n,k,m,o,x,f,e,l,h,{mode},out+1,cap-1,&u,st)')]:
        assert s.count(before)==1,before;s=s.replace(before,after)
    p.write_text(s)
    # Separate experimental libraries: incompatible mode-0 proof topology must not be read by mode-2 checker.
    sql=(ROOT/'postgresql/evidence/phydb_evidence--1.0.sql').read_text()
    s=sql[sql.index('CREATE FUNCTION phydb_evidence.publish('):sql.index('CREATE FUNCTION phydb_evidence.head(')]
    assert s.count('proof := phydb_evidence._transfer(offsets, costs, anchor.costs, anchor.header, l, h);')==1
    s=s.replace('CREATE FUNCTION phydb_evidence.publish(','CREATE OR REPLACE FUNCTION phydb_evidence.publish(',1).replace('proof := phydb_evidence._transfer(offsets, costs, anchor.costs, anchor.header, l, h);','proof := NULL; -- R06: disable transfer only at publication; auditor unchanged')
    (out/'no_transfer.sql').write_text(s)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('out',type=Path);p.add_argument('mode',type=int,choices=(0,1,2));a=p.parse_args();prepare(a.out,a.mode)
