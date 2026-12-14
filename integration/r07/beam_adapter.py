#!/usr/bin/env python3
"""Adapt explicitly calibrated integer-degree, rectangular measured power maps.
Input CSV columns: source_id,rx_deg,tx_deg,power_db. Never infer angle from beam ID,
interpolate missing pairs, or fill a partial scan. Ring requires a full uniform RX sweep.
The metadata and source licence remain caller obligations; adapter is not acquisition.
"""
import argparse,csv,gzip,hashlib,json,io,pathlib
from collections import defaultdict
from decimal import Decimal,ROUND_HALF_UP

FIELDS=['source_id','rx_deg','tx_deg','power_db']
def read_maps(text,topology):
    rd=csv.DictReader(io.StringIO(text));assert rd.fieldnames==FIELDS,'expected exact CSV header'
    maps=defaultdict(dict)
    for r in rd:
        assert None not in r and all(v is not None for v in r.values()) and r['source_id'].strip()
        # Use only explicit calibrated angles on the integer-degree lattice.
        rx,tx=int(r['rx_deg']),int(r['tx_deg']);v=Decimal(r['power_db']);assert v.is_finite()
        assert -180<=rx<=360 and -180<=tx<=180
        if topology=='ring':rx%=360
        key=(rx,tx);a=maps[r['source_id']];assert key not in a,'duplicate beam pair';a[key]=v
    assert maps,'empty data'
    for name,a in sorted(maps.items()):
        rx=sorted({r for r,t in a});tx=sorted({t for r,t in a});assert 3<=len(rx)<=1024 and len(tx)>=2 and len(rx)*len(tx)<=60000
        assert len(a)==len(rx)*len(tx),'missing pair in rectangular map'
        if topology=='ring':
            jumps=[b-a for a,b in zip(rx,rx[1:])]+[rx[0]+360-rx[-1]];assert len(set(jumps))==1,'not a complete uniform RX sweep'
        power=[[a[r,t] for t in tx] for r in rx];yield name,rx,tx,power

def make_query(tx,power,drift,weight,topology):
    n,k=len(power),len(tx);edges=[(i,i+1,drift,weight) for i in range(n-1)]
    if topology=='ring':edges.append((0,n-1,drift,weight))
    costs=[int(((max(row)-v)*100).to_integral_value(rounding=ROUND_HALF_UP)) for row in power for v in row]
    assert all(0<=v<=10**11 for v in costs)
    return [list(range(0,(n+1)*k,k)),tx*n,costs,[v for e in sorted(edges) for v in e],[0]*n,[k-1]*n]

def adapt(text,topology,drifts,weight):
    assert topology in ('ring','path') and 0<=weight<=10**6 and all(0<=d<=360 for d in drifts)
    for name,rx,tx,power in read_maps(text,topology):
        for d in drifts:
            yield {'source_id':name,'rx_deg':rx,'tx_deg':tx,'topology':topology,'drift_deg':d,'weight_centidb_per_degree':weight,'query':make_query(tx,power,d,weight,topology)}

def selftest(archive):
    p=archive/'measurements.json';d=json.loads(p.read_text());rx=d['rx_degrees_modulo_360'];tx=d['tx_degrees'];f=io.StringIO();w=csv.writer(f,lineterminator='\n');w.writerow(FIELDS)
    for a in d['maps']:
        for r,row in zip(rx,a['power_db'],strict=True):
            for t,v in zip(tx,row,strict=True):w.writerow([a['source_sheet'],r,t,v])
    text=f.getvalue();got={(r['source_id'],r['drift_deg']):r['query'] for r in adapt(text,'ring',(5,15,30,90),2)}
    with gzip.open(archive/'queries-and-proofs.jsonl.gz','rt') as z:expected={(r['sheet'],r['drift_deg']):r['query'] for r in map(json.loads,z)}
    assert got==expected and len(got)==224
    rows=text.splitlines();bad=[('\n'.join(rows+[rows[1]])+'\n','duplicate'),('\n'.join(rows[:1]+rows[2:])+'\n','missing'),(text.replace(rows[1],rows[1].rsplit(',',1)[0]+',NaN',1),'nonfinite'),('source_id,rx_deg,tx_deg,power_db\nA,0,0,0\nA,0,5,1\nA,10,0,0\nA,10,5,1\nA,20,0,0\nA,20,5,1\n','partial ring')]
    for t,name in bad:
        try:list(adapt(t,'ring',(15,),2))
        except (AssertionError,ValueError):pass
        else:raise AssertionError('accepted '+name)
    print(json.dumps({'archived_queries_bytewise_integer_equal':len(got),'invalid_maps_rejected':len(bad),'scope':'adapter validation on original campaign, not new environment'}))

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--selftest',type=pathlib.Path);p.add_argument('--csv',type=pathlib.Path);p.add_argument('--out',type=pathlib.Path);p.add_argument('--topology',choices=('ring','path'));p.add_argument('--drift',type=int,nargs='+',default=[5,15,30,90]);p.add_argument('--weight',type=int,default=2);a=p.parse_args()
    if a.selftest:selftest(a.selftest);return
    assert a.csv and a.out and a.topology
    data=a.csv.read_bytes();rows=list(adapt(data.decode('utf-8-sig'),a.topology,a.drift,a.weight));a.out.write_text(json.dumps({'source_sha256':hashlib.sha256(data).hexdigest(),'queries':rows},indent=2)+'\n');print('adapted',len(rows),'queries (no solver run)')
if __name__=='__main__':main()
