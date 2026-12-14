#!/usr/bin/env python3
"""Recheck archived R07 query inputs, proofs and independent reference; no acquisition/SQL."""
import argparse, ctypes as C, gzip, json, hashlib, sys
from pathlib import Path
from collections import Counter
root=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(root/'integration/r07'),str(root/'integration/benchmark'),str(root/'postgresql')]
from evaluate import dense_path, Query, Span, native_functions, witness_cost
from flow_baseline import verify_certificate
from run import c_native

def main():
    p=argparse.ArgumentParser();p.add_argument('--core',required=True,type=Path);p.add_argument('--out',required=True,type=Path);a=p.parse_args()
    lib=native_functions(a.core.resolve());buf=(C.c_int64*(32*1024*1024//8))();counts=Counter();rows=[]
    source=root/'integration/r07/results/queries-and-proofs.jsonl.gz'
    with gzip.open(source,'rt') as f:
        for line in f:
            r=json.loads(line);q=r['query'];meta=r['meta'];ref,_=dense_path(q);actual,packet=c_native(lib,q,buf)
            assert ref==meta['objective']==actual['objective'] and packet==r['packet']
            n=len(q[4]);header=(C.c_int64*(n+1))();packed=(C.c_int64*len(packet))(*packet)
            assert lib.p83_result_header(n,packed,len(packet),header)==0
            assert witness_cost(q,list(header[1:]))==ref
            if r['scipy_certificate_hex'] is not None:
                assert verify_certificate(q,bytes.fromhex(r['scipy_certificate_hex']))==ref;counts['scipy']+=1
            counts[meta['task']]+=1;counts['queries']+=1
            counts['edges']+=len(q[3])//4
            rows.append({'task':meta['task'],'source':meta['source'],'objective':ref,'packet_equal':True})
    assert counts['queries']==468 and counts['scipy']==27 and counts['UWB']==420 and counts['WLAN']==48
    result={'scope':'archived offline inputs, independent DP and archived independent flow proof verification; no new PostgreSQL or PHY acquisition','source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),'counts':dict(counts),'rows':rows}
    a.out.write_text(json.dumps(result,indent=2)+'\n');print(dict(counts))
if __name__=='__main__':main()
