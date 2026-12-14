"""Paired screening with exact Format-83 and snapshot reference roots."""
import argparse
import json
import os
import random
from pathlib import Path
from statistics import median

from packed_study import create_arm
from profile import ARMS, capture, compare
from run import connect, write_json
from variants import VARIANTS, configure


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for field in ('data','repo','out'):
        p.add_argument(f'--{field}',type=Path,required=True)
    p.add_argument('--plan', choices=('single','combine','final'), default='single')
    p.add_argument('--repeats',type=int, choices=(1,3,4,5),default=3)
    p.add_argument('--combination', action='append',default=[])
    args=p.parse_args()
    variants = list(VARIANTS) if args.plan=='single' else args.combination
    if args.plan == 'final':
        variants = ['candidate']
    else:
        assert variants and all(part in VARIANTS for v in variants for part in v.split('+'))
    arms = [*ARMS,*variants]
    ordered = arms.copy()
    random.Random(16018).shuffle(ordered)
    cases=json.loads((args.repo/'integration-logs/gate5/history-inputs.json').read_bytes())
    runs=[]
    with connect() as admin:
        assert args.data.parent.name.startswith('pg-r16-candidates.')
        assert os.getuid()!=0 and Path(os.environ['PGHOST']).resolve()==args.data.parent
        assert admin.execute('SHOW data_directory').fetchone()[0]==str(args.data)
        assert admin.execute('SHOW listen_addresses').fetchone()[0]==''
        for repeat in range(args.repeats):
            trial={}
            for arm in ordered[repeat:]+ordered[:repeat]:
                db=f'c_{repeat}_{arms.index(arm)}'
                create_arm(admin,db,'release' if arm in variants else arm,args.repo)
                with connect(db) as conn:
                    if arm == 'candidate':
                        conn.execute("ALTER EXTENSION phydb_evidence UPDATE TO '1.7'")
                    elif arm in variants:
                        configure(conn,arm)
                    trial[arm]=capture(conn,arm,cases,False)
                print(repeat,arm,round(trial[arm]['versions_s'],1),trial[arm]['wal_bytes'],
                      round(trial[arm]['history_ms']['p50'],3),flush=True)
            compare(trial)
            for arm in variants:
                assert [[x['root'] for x in model['versions']] for model in trial[arm]['versions']] == [
                    [x['root'] for x in model['versions']] for model in trial['release']['versions']]
            runs.append(trial)
            write_json(args.out/'runs.json',runs)
    summary = {arm:{
        'publish_versions_s':median(x[arm]['versions_s'] for x in runs),
        'wal_bytes':median(x[arm]['wal_bytes'] for x in runs),
        'history_p50_ms':median(x[arm]['history_ms']['p50'] for x in runs),
    } for arm in arms}
    write_json(args.out/'summary.json', summary)


if __name__=='__main__':
    main()