#!/usr/bin/env python3
"""SQL replay of exact archived R07 queries; no new measurement or language-matched benchmark."""
import argparse,gzip,json,sys
from pathlib import Path
root=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(root/'integration/benchmark'),str(root/'integration/real-phy'),str(root/'postgresql')]
from soak_matrix import safety,atomic_json
from run import connect,sql_certified
from compare_native import witness_cost
p=argparse.ArgumentParser();p.add_argument('--data',required=True,type=Path);p.add_argument('--out',required=True,type=Path);a=p.parse_args();rows=[]
with connect() as conn,gzip.open(root/'integration/r07/results/queries-and-proofs.jsonl.gz','rt') as f:
    safety(conn,a.data.resolve())
    for line in f:
        rec=json.loads(line);q=rec['query'];r,packet=sql_certified(conn,q);assert r['objective']==rec['meta']['objective'] and packet==rec['packet']
        assert witness_cost(q,packet[2:2+len(q[4])])==r['objective']
        rows.append({'task':rec['meta']['task'],'source':rec['meta']['source'],**r,'packet_equal':True})
assert len(rows)==468;atomic_json(a.out,{'scope':'SQL replay of offline archived measurements','queries':len(rows),'rows':rows});print('PASS',len(rows))
