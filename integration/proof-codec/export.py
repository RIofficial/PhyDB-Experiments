"""Copy same-build serial and paired mixed measurements for PhyDB 1.9."""
import argparse
import csv
import json
from pathlib import Path
from shutil import copy2
from statistics import median


def read(path):
    return json.loads(path.read_bytes())


def copy_logs(source, target):
    target.mkdir(parents=True, exist_ok=True)
    for path in source.iterdir():
        if path.is_file():
            copy2(path,target/path.name)


def mixed(folders, target, candidate):
    detail = {}
    fields = ('run','category','client','step','started_sec','latency_ms','scheduled_late_ms',
              'version','root','parent','query_index','objective','sheet',
              'postgres_roundtrip_ms','client_witness_ms')
    with (target / 'mixed-operations.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fields, extrasaction='ignore')
        writer.writeheader()
        for folder in folders:
            stamp = folder.name
            output = target/'mixed'/stamp
            copy_logs(folder,output)
            copy_logs(folder/'run',output)
            data = read(output/'soak-results.json')
            assert data['audit_status'] == 'passed'
            assert all(data['settings'][key]=='on' for key in ('fsync','synchronous_commit','full_page_writes'))
            count = 0
            for path in sorted(output.glob('*.jsonl')):
                category, sep, client = path.stem.partition('-')
                if not sep or category not in ('history','solve','publish') or not client.isdecimal():
                    continue
                with path.open(encoding='utf-8') as raw:
                    for line in raw:
                        writer.writerow(dict(json.loads(line), run=stamp, category=category, client=client))
                        count += 1
            assert count == data['completed_operations']
            history = data['operations']['history']['latency_ms']
            detail[stamp] = dict(arm=data['arm'], codec=data['settings']['wal_compression'],
                                 history_p50_ms=history['p50'],history_p95_ms=history['p95'],
                                 wal_bytes=data['wal_bytes'],operations=count,
                                 cpu_affinity=data.get('client_cpu_affinity'),
                                 audited_versions=sum(x['versions'] for x in data['audits']))
    results = {}
    for codec,label in (('pglz','pair'),('off','pair'),('off','isolated')):
        paired = [row for stamp,row in detail.items() if stamp.startswith(f'r08-proof-{codec}-{label}-')]
        if not paired:
            continue
        assert len(paired) in (6,10) and all(row['operations']==780 and row['audited_versions']==62 for row in paired)
        key = codec if label=='pair' else f'{codec}-isolated'
        results[key] = {}
        for arm in ('snapshot',candidate):
            relevant = [row for row in paired if row['arm']==arm]
            assert len(relevant)==len(paired)//2 and all(row['codec']==codec for row in relevant)
            results[key][arm] = {key:median(row[key] for row in relevant)
                                   for key in ('history_p50_ms','history_p95_ms','wal_bytes')}
    (target/'mixed-summary.json').write_text(json.dumps({'paired':results,'runs':detail},indent=2)+'\n',
                                             encoding='utf-8')
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target',type=Path)
    parser.add_argument('workspace',type=Path)
    parser.add_argument('serial',type=Path)
    parser.add_argument('--candidate',choices=('phydb19','phydb110','phydb111','phydb112'),default='phydb19')
    args = parser.parse_args()
    copy_logs(args.serial,args.target/'serial')
    folders = sorted(p for p in (args.workspace/'soak-logs').glob('r08-proof-*')
                     if (p/'run/soak-results.json').is_file())
    trials = read(args.target/'serial/runs.json')
    assert len(trials)==3
    for trial in trials:
        assert all(arm['settings']==trial['snapshot']['settings'] for arm in trial.values())
        assert trial['snapshot']['settings']['wal_compression']=='off'
    result = mixed(folders,args.target,args.candidate)
    print(json.dumps(result,indent=2))


if __name__=='__main__':
    main()
