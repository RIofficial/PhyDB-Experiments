"""Align transaction commit records with the preserved 1.15 client history."""
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
from statistics import median

root = Path('integration-logs/publish-spike')
old = (Path('integration-logs/native-history/thread-115-finalbuild/mixed')
       / 'r08-thread-115-finalbuild-final-phydb115')
zones = {'UTC': timezone.utc, 'CST': timezone(timedelta(hours=8))}
commit = re.compile(r'tx:\s*(\d+), lsn: ([A-F0-9/]+),.*?desc: COMMIT (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+) (\w+)')
wal = {
    xid: (lsn, datetime.fromisoformat(when).replace(tzinfo=zones[tz]).timestamp())
    for xid, lsn, when, tz in commit.findall((root/'original-wal-transaction.log').read_text())
}
published = {}
for worker in range(2):
    for line in (old/f'publish-{worker}.jsonl').read_text().splitlines():
        row = json.loads(line)
        published[row['root']] = (worker, row)
rows = []
bounds = []
for item in csv.DictReader((root/'original-nearby-xids.csv').open()):
    if not item['root']:
        continue
    worker, client = published[item['root']]
    assert int(item['version']) == client['version']
    lsn, tx_time = wal[item['xid']]
    start = client['started_sec']
    end = start + client['latency_ms']/1000
    # The old untraced client captured its slot clock shortly before entering
    # the timer. Include a millisecond of alignment tolerance on both sides.
    bounds.append((tx_time - end - .001, tx_time - start + .001))
    rows.append((item, worker, client, lsn, tx_time, start, end))
earliest = max(a for a, b in bounds)
latest = min(b for a, b in bounds)
assert earliest <= latest
anchor = (earliest + latest)/2
output = []
for item, worker, client, lsn, tx_time, start, end in rows:
    output.append(dict(worker=worker,version=int(item['version']),xid=int(item['xid']),
        wal_lsn=lsn, commit_utc=datetime.fromtimestamp(tx_time,timezone.utc).isoformat(),
        client_start_s=start, client_end_s=end, client_latency_ms=client['latency_ms'],
        start_to_commit_ms=round((tx_time-anchor-start)*1000,3),
        commit_to_reply_ms=round((anchor+end-tx_time)*1000,3)))
with (root/'original-publish-timeline.csv').open('w',newline='',encoding='utf-8') as f:
    writer=csv.DictWriter(f,list(output[0]))
    writer.writeheader()
    writer.writerows(output)
slow=[x for x in output if x['client_latency_ms']>1000]
assert len(slow)==2
overlap_start=max(x['client_start_s'] for x in slow)
overlap_end=min(x['client_end_s'] for x in slow)
active={}
for role in ('solve','history'):
    replies=[]
    for path in sorted(old.glob(f'{role}-*.jsonl')):
        for line in path.read_text().splitlines():
            job=json.loads(line)
            if overlap_start<=job['started_sec']+job['latency_ms']/1000<=overlap_end:
                replies.append(job['latency_ms'])
    active[role]={'completed_inside_overlap':len(replies),'largest_ms':max(replies)}
result={'wall_clock_alignment_uncertainty_ms':round((latest-earliest)*1000/2,3),
        'simultaneous_publish_operations':slow,'other_operations':active}
(root/'original-publish-timeline.json').write_text(json.dumps(result,indent=2)+'\n')
print(json.dumps(result,indent=2))
