"""Compare measured client wall time with PostgreSQL duration from matching requests."""
import argparse
from collections import defaultdict
import csv
import json
from pathlib import Path
import re
from statistics import median, quantiles

QUERY = re.compile(r'\[(\d+)\].*duration:\s*([0-9.]+) ms\s+execute [^:\r\n]+: SELECT \w+\.result_at')


def distribution(values):
    return dict(n=len(values), p50=median(values),
                p95=quantiles(values,n=20,method='inclusive')[-1])


def measure(folder):
    by_backend = defaultdict(list)
    for pid, elapsed in QUERY.findall((folder/'server.log').read_text(encoding='utf-8',errors='replace')):
        by_backend[int(pid)].append(float(elapsed))
    rows = []
    for client in sorted(folder.glob('history-*.jsonl')):
        requests = [json.loads(line) for line in client.read_text(encoding='utf-8').splitlines()]
        pid = requests[0]['trace']['pid']
        assert len(by_backend[pid])==len(requests)==60
        for row, elapsed in zip(requests,by_backend[pid]):
            roundtrip = row['postgres_roundtrip_ms']
            assert roundtrip + 0.002 >= elapsed
            rows.append(dict(step=row['step'],pid=pid,end_to_end_ms=row['latency_ms'],
                             postgres_roundtrip_ms=roundtrip,postgres_execute_ms=elapsed,
                             outside_execute_ms=roundtrip-elapsed,client_witness_ms=row['client_witness_ms']))
    assert len(rows)==120
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('result_dir',type=Path)
    args=parser.parse_args()
    summary={}
    with (args.result_dir/'tail-diagnostic.csv').open('w',encoding='utf-8',newline='') as out:
        writer=None
        for arm in ('snapshot','phydb111'):
            rows=measure(args.result_dir/'mixed'/f'r08-proof-diagnostic-{arm}')
            if writer is None:
                writer=csv.DictWriter(out,['arm',*rows[0]])
                writer.writeheader()
            for row in rows:
                writer.writerow(dict(row,arm=arm))
            summary[arm]={key:distribution([r[key] for r in rows]) for key in rows[0] if key.endswith('_ms')}
    (args.result_dir/'tail-diagnostic.json').write_text(json.dumps(summary,indent=2)+'\n',encoding='utf-8')


if __name__=='__main__':
    main()
