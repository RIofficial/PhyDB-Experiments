"""Archive complete PhyDB compact layout runs and summarize paired outcomes."""
import argparse
import csv
import json
from pathlib import Path
from shutil import copy2
from statistics import median


def load(path):
    return json.loads(path.read_bytes())


def gather_mixed(entries, output):
    stats = {}
    columns = ('run','category','client','step','started_sec','latency_ms','scheduled_late_ms',
               'version','root','parent','query_index','objective','sheet')
    with (output / 'mixed-operations.csv').open('w', newline='', encoding='utf-8') as stream:
        csv_out = csv.DictWriter(stream, columns, extrasaction='ignore')
        csv_out.writeheader()
        for source in entries:
            stamp = source.name
            target = output / 'mixed' / stamp
            target.mkdir(parents=True, exist_ok=True)
            for path in source.glob('*.log'):
                copy2(path, target / path.name)
            rows = 0
            for path in sorted((source/'run').iterdir()):
                if path.suffix not in ('.json','.jsonl'):
                    continue
                copy2(path, target / path.name)
                if path.suffix == '.jsonl':
                    category, client = path.stem.split('-')
                    with path.open(encoding='utf-8') as incoming:
                        for record in incoming:
                            row = json.loads(record)
                            csv_out.writerow(dict(row, run=stamp, category=category, client=client))
                            rows += 1
            result = load(target / 'soak-results.json')
            assert result['completed_operations'] == rows
            assert result['audit_status'] == 'passed'
            for name in ('fsync','synchronous_commit','full_page_writes'):
                assert result['settings'][name] == 'on'
            arm = result['arm']
            distribution = result['operations']['history']['latency_ms']
            stats[stamp] = {
                'arm': arm, 'wal_compression':result['settings']['wal_compression'],
                'ops':rows,'history_p50_ms':distribution['p50'],'history_p95_ms':distribution['p95'],
                'wal_bytes':result['wal_bytes'],
                'audited_versions':sum(x['versions'] for x in result['audits']),
            }
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root',type=Path)
    parser.add_argument('run',type=Path)
    parser.add_argument('--serial-off',type=Path,required=True)
    parser.add_argument('--serial-pglz',type=Path,required=True)
    parser.add_argument('--probe',type=Path)
    args = parser.parse_args()
    for label, source in [('serial-off',args.serial_off),('serial-pglz',args.serial_pglz)]:
        target = args.root/label
        target.mkdir(parents=True,exist_ok=True)
        for path in source.iterdir():
            if path.is_file():
                copy2(path,target/path.name)
        trials = load(target/'runs.json')
        assert len(trials) == 3
        for trial in trials:
            assert trial['snapshot']['settings']['wal_compression'] == label.removeprefix('serial-')
            assert all(arm['settings'] == trial['snapshot']['settings'] for arm in trial.values())
    roots = sorted(p for p in (args.run/'soak-logs').glob('r08-compact-*')
                   if (p/'run/soak-results.json').is_file())
    if args.probe:
        roots += sorted(p for p in args.probe.glob('r08-compact-probe-*')
                        if (p/'run/soak-results.json').is_file())
    runs = gather_mixed(roots,args.root)
    paired = {arm: {key:median(row[key] for stamp,row in runs.items()
                              if stamp.startswith('r08-compact-pglz-pair-') and row['arm']==arm)
                    for key in ('history_p50_ms','history_p95_ms','wal_bytes')}
              for arm in ('phydb18','snapshot')}
    report = {'primary_pair':paired,'runs':runs}
    (args.root/'mixed-summary.json').write_text(json.dumps(report, indent=2)+'\n',encoding='utf-8')
    print(json.dumps(paired))


if __name__ == '__main__':
    main()
