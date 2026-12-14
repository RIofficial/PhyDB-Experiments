#!/usr/bin/env python3
"""Offline audit of Codex's archived certificates, not a new PostgreSQL run."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
from statistics import median
import subprocess
import sys

from checkpoint_audit import native_check
from compare_native import native_functions, witness_cost
from report import read_results
from run import c_native
from pressure import tree_optimum
from workloads import vectors
import ctypes as c


def load(p):
    return json.loads(p.read_bytes())


def distribution(xs):
    xs = sorted(xs)
    def q(p):
        i = p * (len(xs) - 1); j = int(i)
        return xs[j] + (i-j)*(xs[min(j+1,len(xs)-1)]-xs[j])
    return {'n':len(xs), 'p50':q(.5), 'p95':q(.95), 'p99':q(.99), 'p999':q(.999), 'max':xs[-1]}


def tail(archive):
    meta = load(archive/'soak-results.json')
    rows = []
    for worker in meta['workers']:
        name = f"{worker['role']}-{worker['worker']}"
        for i, line in enumerate((archive/f'{name}.jsonl').read_text().splitlines()):
            r = json.loads(line)
            rows.append({'worker':name,'role':worker['role'],'pid':worker['pid'],'index':i, **r,
                         'end_sec_estimate':r['started_sec']+r['latency_ms']/1000})
    spikes = sorted((r for r in rows if r['latency_ms']>1000),key=lambda r:r['started_sec'])
    # Connected components of overlapping *estimated client intervals*, not causal events.
    groups=[]
    for r in spikes:
        if not groups or r['started_sec']>groups[-1]['end_sec_estimate']:
            groups.append({'start_sec':r['started_sec'],'end_sec_estimate':r['end_sec_estimate'],'calls':[]})
        g=groups[-1];g['end_sec_estimate']=max(g['end_sec_estimate'],r['end_sec_estimate']);g['calls'].append(r)
    return {'operations':len(rows),'seconds':meta['seconds_observed'],'spike_count':len(spikes),
            'spike_groups':groups,'by_role':{role:distribution([r['latency_ms'] for r in rows if r['role']==role]) for role in ('solve','history','publish')},
            'warning':'Intervals use started_sec plus measured latency; timestamp is client-side. Overlap does not establish root cause.'}


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--repo',type=Path,required=True);ap.add_argument('--core',type=Path,required=True);ap.add_argument('--out',type=Path,required=True);a=ap.parse_args()
    base=a.repo/'integration-logs'; a.out.mkdir(parents=True,exist_ok=True)
    lib=native_functions(a.core.resolve());gate=base/'gate5'; data=read_results(gate)
    specs=load(gate/'solver-inputs.json');pack=(c.c_int64*(32*1024*1024//8))()
    with gzip.open(gate/'solver-certificates.jsonl.gz','rt') as f: certs=list(map(json.loads,f))
    results=[]
    for spec,cert,row in zip(specs,certs,data['solver'],strict=True):
        q=spec['vectors'];n=len(q[4]);head=native_check(lib,n,len(q[1]),len(q[3])//4,q,cert['phydb'])
        live,packet=c_native(lib,q,pack)
        assert head[0]==live['objective']==row['objective']
        results.append({'group':spec['group'],'i':row['i'],'objective':head[0], 'packet_equal':packet==cert['phydb'], **live})
    history={r['id']:r for r in load(gate/'history-inputs.json')};cache={};witnesses=0
    for run in data['series']:
        case=history[run['id']]
        for version, headers in zip((0,len(case['versions'])//2,len(case['versions'])-1),run['sample_headers'],strict=True):
            v=vectors(case,version);n=len(v[4]);qs=[v[:6]]+[[*v[:4],v[6][i*n:(i+1)*n],v[7][i*n:(i+1)*n]] for i in range(len(v[6])//n)]
            for i,(q,h) in enumerate(zip(qs,headers,strict=True)):
                key=(run['id'],version,i)
                if key not in cache:cache[key]=c_native(lib,q,pack)[0]['objective']
                assert h[0]==cache[key] and (h[0]==-1 or witness_cost(q,h[1:])==h[0]);witnesses+=1
    limit=load(base/'pressure'/'limit-input.json');q=limit['query'];n=len(q[4]);lo=limit['restricted_lower'];hi=limit['restricted_upper'];qs=[q]+[[*q[:4],lo[i:i+n],hi[i:i+n]] for i in range(0,len(lo),n)]
    for q,expected in zip(qs,limit['expected_objectives'],strict=True):
        assert tree_optimum(q)==c_native(lib,q,pack)[0]['objective']==expected
    for script,args,name in [('integration/real-phy/verify.py',[base/'real-phy'/'measurements.json',base/'real-phy','--core',a.core.resolve()],'phy-verified.json'),('integration-logs/pressure/verify-archive.py',[base/'pressure',base/'real-phy'/'measurements.json'],'pressure-verified.json')]:
        proc=subprocess.run([sys.executable,str(a.repo/script),*map(str,args)],check=True,capture_output=True,text=True);(a.out/name).write_text(proc.stdout)
    result={'gate5_native_proofs':len(results),'gate5_independent_flow_proofs':len(results),'gate5_exact_packet_matches':sum(r['packet_equal'] for r in results),'gate5_publication_archive_rows':len(data['publishes']),'gate5_sample_headers_verified':witnesses,'unique_history_queries_resolved':len(cache),'full_size_batch_native_and_independent_dp':len(qs),'phy_queries':load(a.out/'phy-verified.json')['verified_query_pairs'],'pressure_operations_archive':tail(base/'pressure')['operations'],'new_postgresql_run':False,'native_replay':results}
    (a.out/'archive-audit.json').write_text(json.dumps(result,indent=2)+'\n');(a.out/'tail-analysis.json').write_text(json.dumps(tail(base/'pressure'),indent=2)+'\n')
    print(json.dumps({k:v for k,v in result.items() if k!='native_replay'},indent=2))

if __name__=='__main__':main()
