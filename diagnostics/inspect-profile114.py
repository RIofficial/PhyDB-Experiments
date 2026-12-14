import json,re,csv
from pathlib import Path
from statistics import median,quantiles
from collections import defaultdict
import os
root=Path(os.environ['PHYDB_WORKSPACE'])/'soak-logs'
output=Path('integration-logs/threaded-p95')
rx=re.compile(r'\[(\d+)\].*duration:\s*([0-9.]+) ms\s+execute [^:\r\n]+: SELECT \w+\.result_at')
report={}
rows=[]
for arm in ['snapshot','phydb114']:
    folder=root/f'r08-thread-profile114-{arm}'
    back=defaultdict(list)
    for pid,elapsed in rx.findall((folder/'server.log').read_text(errors='replace')):
        back[int(pid)].append(float(elapsed))
    samples=[]
    for client in sorted((folder/'run').glob('history-*.jsonl')):
        work=[json.loads(x) for x in client.read_text().splitlines()]
        pid=work[0]['trace']['pid']
        assert len(back[pid])==len(work)==60,(pid,len(back[pid]),len(work))
        for row, elapsed in zip(work,back[pid]):
            trip=row['postgres_roundtrip_ms']
            assert trip+.002>=elapsed
            samples.append(dict(arm=arm,step=row['step'],version=row['version'],request_ms=row['latency_ms'],roundtrip_ms=trip,postgres_ms=elapsed,outside_execute_ms=trip-elapsed,witness_ms=row['client_witness_ms'],thread_cpu_ms=row['trace']['client_thread_cpu_ns']/1e6))
    rows+=samples
    report[arm]={}
    for field in samples[0]:
        if field.endswith('_ms'):
            v=[x[field] for x in samples]
            report[arm][field]=dict(p50=median(v),p95=quantiles(v,n=20,method='inclusive')[-1])
with (output/'profile114.csv').open('w',newline='') as stream:
    writer=csv.DictWriter(stream,fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
(output/'profile114.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report))
