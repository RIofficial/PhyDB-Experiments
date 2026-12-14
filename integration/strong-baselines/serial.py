"""Paired serial publication on the original 222-version Gate 5 input."""
import hashlib
import json
from pathlib import Path
from random import Random
from statistics import median
import sys

from packed_study import create_arm
from profile import capture
from run import connect, write_json

arms = ('snapshot', 'packed_fast', 'packed_reuse', 'adaptive', 'phydb115')
repo, out = map(Path, sys.argv[1:])
fixtures = (repo/'integration-logs/gate5/history-inputs.json').read_bytes()
cases = json.loads(fixtures)
assert sum(len(x['versions']) for x in cases) == 222
order = list(arms)
Random(1723).shuffle(order)
trials = []
with connect() as admin:
    assert Path(admin.execute('SHOW data_directory').fetchone()[0]).parent.name.startswith('pg-strong-serial.')
    assert admin.execute('SHOW listen_addresses').fetchone()[0] == ''
    for i in range(5):
        seen = {}
        trial_order = order[i:] + order[:i]
        for arm in trial_order:
            db = f'strong_{i}_{arms.index(arm)}'
            create_arm(admin, db, 'release' if arm=='phydb115' else arm, repo)
            with connect(db) as conn:
                if arm == 'phydb115':
                    conn.execute("ALTER EXTENSION phydb_evidence UPDATE TO '1.15'")
                settings = dict(conn.execute("SELECT name,setting FROM pg_settings WHERE name IN ('fsync','full_page_writes','synchronous_commit','wal_compression','wal_sync_method','autovacuum','server_version')"))
                row = capture(conn, arm, cases, False)
                row['settings'] = settings
                seen[arm] = row
                print(i+1,arm,round(row['versions_s'],2),row['wal_bytes'],flush=True)
        reference = seen['snapshot']
        roots = lambda row: [[v['root'] for v in history['versions']] for history in row['versions']]
        for arm, row in seen.items():
            assert [r['value'] for r in row['reads']] == [r['value'] for r in reference['reads']]
            assert row['settings'] == reference['settings']
            assert roots(row) == roots(reference if arm != 'phydb115' else (trials[0]['arms'][arm] if trials else row))
        trials.append({'order':trial_order,'arms':seen})
        write_json(out/'runs.json',trials)
summary = {a:{k:median(t['arms'][a][k] for t in trials) for k in ('versions_s','wal_bytes')} for a in arms}
write_json(out/'summary.json',{'trials':len(trials),'versions_per_arm_trial':222,
           'input_sha256':hashlib.sha256(fixtures).hexdigest(),'arms':summary})
