#!/usr/bin/env python3
"""Native-validated history replay; logical payload only, not PG I/O or latency."""
import argparse, collections, ctypes as C, json, sys, zlib
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'r02'))
import replay
from compare_native import native_functions

def measure_payload(store, roots):
    def enc(tag,raw):
        if tag not in ('L','P','Q'):return len(raw)
        v=zlib.compress(raw,6);assert zlib.decompress(v)==raw;return min(len(raw),len(v))
    bytag=collections.defaultdict(lambda:{'objects':0,'raw':0,'compressed':0})
    for tag,raw in store.data.values():
        r=bytag[tag];r['objects']+=1;r['raw']+=len(raw);r['compressed']+=enc(tag,raw)
    def walk(root):
        tag,raw=store.data[root];assert replay.h(tag,raw)==root and tag in ('L','N')
        if tag=='L':return (1,len(raw),enc(tag,raw))
        a,b=walk(raw[:32]),walk(raw[32:]);return (1+a[0]+b[0],len(raw)+a[1]+b[1],len(raw)+a[2]+b[2])
    # A separate physical tree per version duplicates cost objects only. No claim of equivalent SQL layout.
    count=[0,0,0]
    for root in roots:
        v=store.get(bytes.fromhex(root),'V');assert len(v)==144
        for i,x in enumerate(walk(v[80:112])):count[i]+=x
    return {'by_tag':dict(bytag),'raw':sum(r['raw'] for r in bytag.values()),'compressed':sum(r['compressed'] for r in bytag.values()),'objects':len(store.data),'cost_tree_unique':{k:sum(bytag[t][k] for t in ('L','N')) for k in ('objects','raw','compressed')},'cost_tree_per_version':dict(zip(('objects','raw','compressed'),count))}

def main():
    p=argparse.ArgumentParser();p.add_argument('--core',type=Path,required=True);p.add_argument('--archive',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args();lib=native_functions(a.core.resolve());buf=(C.c_int64*4194304)();cases=json.loads((a.archive/'history-inputs.json').read_text());expected={r['id']:r['roots'] for r in json.loads((a.archive/'serial-runs.json').read_text()) if r['method']=='phydb_zlib'};rows=[];cache={};transfer=replay.transfer
    for case in cases:
        arms={}
        for name in ('full','no_transfer'):
            s=replay.Store(False);replay.transfer=transfer if name=='full' else lambda *args:None
            try:roots=s.history(case,lib,buf,cache)
            finally:replay.transfer=transfer
            if name=='full':assert roots==expected[case['id']]
            else:assert s.c['transfers']==0
            arms[name]={'counts':dict(s.c),'roots':roots,**measure_payload(s,roots)}
        assert len(arms['full']['roots'])==len(arms['no_transfer']['roots'])
        rows.append({'id':case['id'],'group':case['group'],'arms':arms})
    totals={}
    for name in ('full','no_transfer'):
        t=collections.Counter();cost=collections.Counter();dup=collections.Counter()
        for r in rows:
            arm=r['arms'][name];t.update({k:arm[k] for k in ('raw','compressed','objects')});t.update({k:arm['counts'].get(k,0) for k in ('full_queries','transfers','anchor_math_checks')});cost.update(arm['cost_tree_unique']);dup.update(arm['cost_tree_per_version'])
        totals[name]={**t,'cost_tree_unique':dict(cost),'cost_tree_per_version':dict(dup)}
    out={'scope':'Native solves cached once for paired logical history replay, every used full proof and transfer independently checked; no PostgreSQL timing. No-sharing is a cost-tree payload projection, not a storage implementation.','versions':sum(len(r['arms']['full']['roots']) for r in rows),'unique_native_queries':len(cache),'totals':totals,'cases':rows};a.out.write_text(json.dumps(out,indent=2)+'\n');print(json.dumps({k:v for k,v in out.items() if k!='cases'},indent=2))
if __name__=='__main__':main()
