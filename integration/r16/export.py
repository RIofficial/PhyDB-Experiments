"""Export raw R16 measurements and reproducible per-operation CSV tables."""
import argparse
from collections import defaultdict
import csv
import gzip
import json
from pathlib import Path
from shutil import copy2
from statistics import median


def serial(root):
    fields = ('stage','repeat','arm','model','version','regime','root','publish_ms','commit_roundtrip_ms')
    with (root/'serial-operations.csv').open('w',newline='',encoding='utf-8') as stream:
        out = csv.DictWriter(stream,fields)
        out.writeheader()
        for stage, path in [('baseline',root/'baseline-runs.json'),
                            *((name,root/name/'runs.json') for name in ('single','combination','final-serial'))]:
            for repeat, trial in enumerate(json.loads(path.read_bytes())):
                for arm, result in trial.items():
                    for model in result['versions']:
                        for i,item in enumerate(model['versions']):
                            out.writerow({'stage':stage,'repeat':repeat,'arm':arm,'model':model['model'],
                                          'version':i,**item})


def wal(root):
    with gzip.open(root/'profile.json.gz','rt',encoding='utf-8') as stream:
        data = json.load(stream)
    fields = ('arm','start_lsn','end_lsn','xid','resource_manager','record_type','record_length',
              'main_data_length','fpi_length','description','block_ref','prev_lsn')
    with (root/'wal-records.csv').open('w',newline='',encoding='utf-8') as stream:
        out = csv.DictWriter(stream,fields)
        out.writeheader()
        for arm, result in data.items():
            for row in result['wal_records']:
                out.writerow({'arm':arm,**row})


def gather_mixed(root, prefix):
    source = prefix/'soak-logs'
    target = root/'mixed'
    target.mkdir(exist_ok=True)
    runs = sorted(source.glob('r08-r16-pair-*'))
    assert len(runs)==18
    runs.append(source/'r08-r16-final-phydb17')
    fields = ('run','arm','file','step','started_sec','latency_ms','scheduled_late_ms','version',
              'sheet','root','parent','query_index','objective','packet_bytes')
    results = defaultdict(list)
    with (root/'mixed-operations.csv').open('w',newline='',encoding='utf-8') as stream:
        out = csv.DictWriter(stream,fields,extrasaction='ignore')
        out.writeheader()
        for folder in runs:
            dst = target/folder.name
            dst.mkdir(exist_ok=True)
            for path in (folder/'run').iterdir():
                if path.is_file() and path.suffix in ('.json','.jsonl'):
                    copy2(path,dst/path.name)
            for name in ('runtime.log','soak.log','stop.log','binaries.log','server.log'):
                copy2(folder/name,dst/name)
            result = json.loads((dst/'soak-results.json').read_bytes())
            assert result['audit_status']=='passed'
            final = folder==runs[-1]
            assert result['completed_operations']==(7800 if final else 780)
            assert sum(a['versions'] for a in result['audits'])==(602 if final else 62)
            count = 0
            for path in sorted(dst.glob('*.jsonl')):
                with path.open(encoding='utf-8') as rows:
                    for line in rows:
                        out.writerow({'run':folder.name,'arm':result['arm'],'file':path.stem,**json.loads(line)})
                        count += 1
            assert count==result['completed_operations']
            if not final:
                results[result['arm']].append(result)
    assert len(results)==6 and all(len(v)==3 for v in results.values())
    merged = {}
    for arm, trials in results.items():
        merged[arm] = {
            'operations_per_round': 780,
            'latency_ms':{op:{m:median(r['operations'][op]['latency_ms'][m] for r in trials) for m in ('p50','p95')}
                          for op in ('history','publish','solve')},
            'wal_bytes':median(r['wal_bytes'] for r in trials),
            'relation_bytes':median(r['relation_bytes'] for r in trials),
        }
    (target/'summary.json').write_text(json.dumps(merged,indent=2)+'\n',encoding='utf-8')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root',type=Path)
    p.add_argument('--prefix',type=Path)
    args=p.parse_args()
    serial(args.root)
    wal(args.root)
    if args.prefix:
        gather_mixed(args.root,args.prefix)


if __name__=='__main__':
    main()