#!/usr/bin/env python3
"""Associate slow client calls with sampled waits; no automatic root-cause verdict."""
import argparse
from collections import Counter
import json
from pathlib import Path


def analyze(folder, threshold_ms):
    status=json.loads((folder/'trace-status.json').read_text())
    if status['error'] is not None:raise ValueError(f"monitor incomplete: {status['error']}")
    samples=[json.loads(line) for line in (folder/'trace-monitor.jsonl').read_text().splitlines()]
    if not samples:raise ValueError('empty monitor trace')
    rows=[];total=0
    for role,count in [('solve',4),('history',2),('publish',2)]:
        for worker in range(count):
            for line in (folder/f'{role}-{worker}.jsonl').read_text().splitlines():
                r=json.loads(line);t=r['trace'];total+=1
                if r['latency_ms']<threshold_ms:continue
                start,end=t['start']['monotonic_ns'],t['end']['monotonic_ns']
                observations=[];waits=Counter()
                for sample in samples:
                    s,e=sample['start']['monotonic_ns'],sample['end']['monotonic_ns']
                    if s>end or e<start:continue
                    for a in sample['activity']:
                        if a['pid']==t['pid']:
                            key=f"{a.get('state')}/{a.get('wait_event_type')}/{a.get('wait_event')}";waits[key]+=1
                            observations.append({'sample_start_ns':s,'sample_end_ns':e,'activity':a,'proc':sample.get('processes',{}).get(str(t['pid']))})
                rows.append({'request_id':t['request_id'],'pid':t['pid'],'latency_ms':r['latency_ms'],
                             'client_thread_cpu_ms':t['client_thread_cpu_ns']/1e6,'scheduler_late_ms':(start-t['scheduled_monotonic_ns'])/1e6,
                             'start':t['start'],'end':t['end'],'observed_states':dict(waits),'observations':observations})
    return {'diagnostic_only':True,'threshold_ms':threshold_ms,'operations':total,'monitor_samples':len(samples),'slow_calls':rows,
            'warning':'Samples are bounded by query start/end timestamps; waits are observations, not proof of cause. Missing waits do not exclude short stalls.'}

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('archive',type=Path);p.add_argument('--threshold-ms',type=float,default=250);a=p.parse_args();print(json.dumps(analyze(a.archive,a.threshold_ms),indent=2))
