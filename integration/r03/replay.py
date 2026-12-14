#!/usr/bin/env python3
"""Native replay + a bounded SQL-operation model; NOT PostgreSQL execution."""
import argparse, collections, ctypes as c, json, random, statistics, sys, time, zlib
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'r02'))
from replay import Store, h, pack, ZERO
from compare_native import native_functions

LIMIT=1048576
class BatchStore(Store):
    def __init__(self):
        super().__init__(True);self.pending=[];self.pending_bytes=0
    def put(self,t,raw):
        if t not in ('P','A','Q','V'):
            self.c['scalar_put']+=1
            return super().put(t,raw)
        key=self.hash(t,raw); self.c['put']+=1;self.c['queued']+=1
        if self.pending and self.pending_bytes+len(raw)>LIMIT:self.flush()
        self.pending.append((key,t,raw));self.pending_bytes+=len(raw)
        self.c['peak_queue_bytes']=max(self.c['peak_queue_bytes'],self.pending_bytes)
        if t=='V':self.flush()
        return key
    def flush(self):
        assert 1<=len(self.pending)<=70
        assert self.pending_bytes<=35651584
        # SQL helper recomputes all incoming addresses, then deduplicates exact triples.
        self.c['batch_calls']+=1; self.c['batch_hash_rechecks']+=len(self.pending)
        unique=set(self.pending);self.c['within_batch_duplicates']+=len(self.pending)-len(unique)
        staged={};seen=set()
        for key,t,raw in self.pending:
            if t not in ('P','A','Q','V') or not 1<=len(raw)<=33554432 or self.hash(t,raw)!=key:raise ValueError('invalid content')
        for key,t,raw in unique:
            self.c['lookup']+=1
            if key in self.data:
                if self.data[key]!=(t,raw):raise ValueError('corrupt existing object')
                self.c['existing_put']+=1
            else:
                if key in seen:raise ValueError('conflict')
                staged[key]=(t,raw);self.c['insert']+=1;seen.add(key)
        self.data.update(staged);self.pending=[];self.pending_bytes=0

def safety():
    s=BatchStore();raw=pack([0,-1]);key=h('P',raw);s.data[key]=('P',pack([0,0]));s.pending=[(key,'P',raw)];s.pending_bytes=len(raw)
    try:s.flush()
    except ValueError:pass
    else:raise AssertionError('accepted corrupt row')
    s=BatchStore();s.pending=[(key,'P',raw),(key,'P',pack([0,0]))];s.pending_bytes=32
    try:s.flush()
    except ValueError:pass
    else:raise AssertionError('accepted wrong hash')
    s=BatchStore();s.pending=[(key,'P',raw)]*65;s.pending_bytes=65*16;s.flush();assert len(s.data)==1 and s.c['within_batch_duplicates']==64
    s=BatchStore();large=b'x'*(2*LIMIT);s.put('P',large);s.put('P',raw);s.put('V',b'x'*144);assert s.c['batch_calls']==2
    return {'corrupt_row':'rejected','wrong_hash':'rejected','duplicate_65':'passed','large_object_flush':'passed'}

def compression(objects):
    # Test all unique object rows of each model, not de-duplicated across models.
    modes=[('level1',1,zlib.Z_DEFAULT_STRATEGY),('level3',3,zlib.Z_DEFAULT_STRATEGY),('level6',6,zlib.Z_DEFAULT_STRATEGY),('level9',9,zlib.Z_DEFAULT_STRATEGY),('rle6',6,zlib.Z_RLE)]
    results={name:[] for name,_,_ in modes};counts={};rng=random.Random(2026120903)
    for rep in range(5):
        order=modes.copy();rng.shuffle(order)
        for name,level,strategy in order:
            t0=time.perf_counter_ns();payload=0;bytag=collections.Counter();compressed=0;packs=[]
            for tag,raw in objects:
                out=raw
                if tag in ('L','P','Q'):
                    co=zlib.compressobj(level,zlib.DEFLATED,zlib.MAX_WBITS,8,strategy);trial=co.compress(raw)+co.flush()
                    if len(trial)<len(raw):out=trial;compressed+=1
                packs.append((raw,out));payload+=len(out);bytag[tag]+=len(out)
            elapsed=(time.perf_counter_ns()-t0)/1e6
            assert all(r==p or zlib.decompress(p)==r for r,p in packs)
            results[name].append(elapsed);counts[name]={'payload_bytes':payload,'by_tag':dict(bytag),'compressed_objects':compressed}
    return {name:{**counts[name],'encode_ms_median':statistics.median(values),'samples_ms':values} for name,values in results.items()}

def main():
    p=argparse.ArgumentParser();p.add_argument('--core',type=Path,required=True);p.add_argument('--archive',type=Path,required=True);p.add_argument('--out',type=Path,required=True);a=p.parse_args()
    lib=native_functions(a.core.resolve());buf=(c.c_int64*(32*1024*1024//8))();cases=json.loads((a.archive/'history-inputs.json').read_text());runs=json.loads((a.archive/'serial-runs.json').read_text());expected={r['id']:r['roots'] for r in runs if r['method']=='phydb_zlib'}
    totals=[collections.Counter(),collections.Counter()];records=[];cache={};objects=[];peak=0
    for case in cases:
        b,o=Store(True),BatchStore();r0=b.history(case,lib,buf,cache);r1=o.history(case,lib,buf,cache)
        assert r0==r1==expected[case['id']] and b.data==o.data and not o.pending
        totals[0].update(b.c);totals[1].update(o.c);peak=max(peak,o.c['peak_queue_bytes']);objects.extend(o.data.values());records.append({'id':case['id'],'group':case['group'],'versions':len(r0),'baseline':dict(b.c),'candidate':dict(o.c),'roots':r1});print(case['group'],case['replicate'],len(r0),o.c['queued'],o.c['batch_calls'],flush=True)
    out={'scope':'Native replay, SQL operation model, actual Python-zlib encoding; no PostgreSQL execution or WAL measurement','versions':sum(r['versions'] for r in records),'native_queries':len(cache),'baseline':dict(totals[0]),'candidate':dict(totals[1]),'peak_queue_bytes':peak,'object_rows':len(objects),'raw_bytes':sum(len(b) for _,b in objects),'compression':compression(objects),'zlib_version':zlib.ZLIB_RUNTIME_VERSION,'safety':safety(),'cases':records};out['candidate'].pop('peak_queue_bytes',None);a.out.write_text(json.dumps(out,indent=2)+'\n');print(json.dumps({k:v for k,v in out.items() if k!='cases'},indent=2))
if __name__=='__main__':main()
