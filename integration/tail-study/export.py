"""Export the unchanged mixed workload and validate its five matched comparisons."""
import argparse
import csv
import json
from pathlib import Path
from shutil import copyfile
from statistics import median, quantiles

ARMS = ('snapshot','phydb111','phydb112')
FIELDS = ('run','arm','worker','step','started_sec','latency_ms','scheduled_late_ms',
          'version','root','parent','query_index','objective','sheet')


def save(source,destination,writer):
    destination.mkdir(parents=True,exist_ok=True)
    for folder in (source,source/'run'):
        for path in folder.iterdir():
            if path.is_file():
                copyfile(path,destination/path.name)
    result = json.loads((destination/'soak-results.json').read_bytes())
    assert result['audit_status']=='passed'
    assert result['settings']['wal_compression']=='off'
    assert all(result['settings'][key]=='on' for key in ('fsync','synchronous_commit','full_page_writes'))
    read_latency = []
    observed = 0
    for path in sorted(destination.glob('*.jsonl')):
        if path.stem.split('-')[0] not in ('history','publish','solve'):
            continue
        with path.open(encoding='utf-8') as stream:
            for line in stream:
                row=json.loads(line)
                writer.writerow(dict(row,run=source.name,arm=result['arm'],worker=path.stem))
                observed+=1
                if path.stem.startswith('history-'):
                    read_latency.append(row['latency_ms'])
    assert observed==result['completed_operations']
    return result,read_latency


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace',type=Path)
    parser.add_argument('out',type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--process',action='store_true')
    modes.add_argument('--threaded-tag', help='export a comparison with the original thread driver')
    parser.add_argument('--candidate', choices=('phydb113','phydb114','phydb115'), default='phydb113')
    parser.add_argument('--seconds', type=int, choices=(30,60), default=30)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    candidate = args.candidate if args.threaded_tag else 'phydb112'
    arms = ('snapshot',candidate) if args.threaded_tag or args.process else ARMS
    mode = 'process' if args.process else 'thread'
    trials={arm:[] for arm in arms}
    pooled={arm:[] for arm in arms}
    final=None
    measurements=None
    environment=None
    sources=args.workspace/'soak-logs'
    with (args.out/'mixed-operations.csv').open('w',newline='',encoding='utf-8') as stream:
        writer=csv.DictWriter(stream,FIELDS,extrasaction='ignore')
        writer.writeheader()
        for rep in range(5):
            for arm in arms:
                tag = args.threaded_tag or f'tail-{mode}'
                folder=sources/f'r08-{tag}-{rep}-{arm}'
                row,history=save(folder,args.out/'mixed'/folder.name,writer)
                assert row['arm']==arm and row['clients']==8 and row['seconds_requested']==args.seconds
                assert bool(row.get('client_processes'))==args.process
                if args.threaded_tag:
                    assert row['load']=='capped' and not row['client_cpu_affinity'] and not row['diagnostic_only']
                    assert {key:item['latency_ms']['n'] for key,item in row['operations'].items()} == {
                        'solve':20*args.seconds,'history':4*args.seconds,'publish':2*args.seconds
                    }
                    assert row['versions']['phydb_evidence'] == ('1.2' if arm=='snapshot' else '1.'+arm[6:])
                    observed_environment = (row['settings'],row['postgresql'],row['platform'],row.get('client_runtime'))
                    if environment is None:
                        environment = observed_environment
                    assert observed_environment == environment
                assert len(history)==4*args.seconds and row['completed_operations']==26*args.seconds
                assert sum(a['versions'] for a in row['audits'])==2*args.seconds+2
                if measurements is None:
                    measurements=row['measurements_sha256']
                assert row['measurements_sha256']==measurements
                trials[arm].append({key:row['operations'][key]['latency_ms'] for key in ('history','publish','solve')})
                pooled[arm].extend(history)
        suffix = f'{args.threaded_tag}-final-{candidate}' if args.threaded_tag else 'tail-final-phydb112'
        folder=sources/f'r08-{suffix}'
        finish=folder/'run/soak-results.json'
        if finish.exists() and bool(json.loads(finish.read_bytes()).get('client_processes'))==args.process:
            final,_=save(folder,args.out/'mixed'/folder.name,writer)
            audited = sum(a['versions'] for a in final['audits'])
            if args.threaded_tag:
                assert final['clients']==8 and final['seconds_requested']==300 and final['load']=='capped'
                counts = {role:item['latency_ms']['n'] for role,item in final['operations'].items()}
                assert final['completed_operations']==sum(counts.values()) and audited==counts['publish']+2
            else:
                assert final['completed_operations']==7800 and audited==602
    p95s={arm:[t['history']['p95'] for t in data] for arm,data in trials.items()}
    report=dict(
        history_p95_ms=p95s,
        median_history_p95_ms={arm:median(data) for arm,data in p95s.items()},
        pooled_history_p95_ms={arm:quantiles(data,n=20,method='inclusive')[-1] for arm,data in pooled.items()},
        wins_against_snapshot=sum(x<y for x,y in zip(p95s[candidate],p95s['snapshot'])),
        median_publish_p95_ms={arm:median(t['publish']['p95'] for t in data) for arm,data in trials.items()},
        measurements_sha256=measurements,
        client_mode=mode,
        trials=trials,
        final=final,
    )
    if args.threaded_tag:
        report.update(candidate=candidate, tag=args.threaded_tag, seconds_per_run=args.seconds,
                      client_runtime=environment[-1], stable_history_p95_win=(
            report['wins_against_snapshot'] >= 4 and
            report['median_history_p95_ms'][candidate] < report['median_history_p95_ms']['snapshot'] and
            report['pooled_history_p95_ms'][candidate] < report['pooled_history_p95_ms']['snapshot']
        ))
    (args.out/'mixed-summary.json').write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(report['median_history_p95_ms'],report['wins_against_snapshot'])


if __name__=='__main__':
    main()
