#!/usr/bin/env python3
"""Unit checks for the monitor using a fake SQL connection and an actual /proc reader."""
import json
import os
from pathlib import Path
import tempfile
import time
from r01_trace import Sampler
from analyze_trace import analyze

class Conn:
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def execute(self,sql):self.sql=sql;return self
    def fetchone(self):
        return ([{'pid':os.getpid(),'application_name':'phydb-r01-mock','state':'active','wait_event_type':'IO','wait_event':'test'}],) if 'pg_stat_activity' in self.sql else ([],)

with tempfile.TemporaryDirectory() as d:
    p=Path(d)
    with Sampler(Conn,d,.01):
        deadline=time.monotonic()+2
        while not (p/'trace-monitor.jsonl').exists() or not (p/'trace-monitor.jsonl').stat().st_size:
            assert time.monotonic()<deadline
            time.sleep(.01)
    samples=[json.loads(x) for x in (p/'trace-monitor.jsonl').read_text().splitlines()]
    assert samples and samples[0]['processes'] and 'host' in samples[0]
    assert json.loads((p/'trace-status.json').read_text())['error'] is None
    for role,count in [('solve',4),('history',2),('publish',2)]:
        for i in range(count):(p/f'{role}-{i}.jsonl').touch()
    row={'latency_ms':500,'trace':{'request_id':'solve-0-0','pid':os.getpid(),'start':samples[0]['start'],'end':samples[0]['end'],'client_thread_cpu_ns':1000,'scheduled_monotonic_ns':samples[0]['start']['monotonic_ns']}}
    (p/'solve-0.jsonl').write_text(json.dumps(row)+'\n')
    result=analyze(p,250)
    assert result['operations']==1 and len(result['slow_calls'])==1 and result['slow_calls'][0]['observed_states']['active/IO/test']>=1
    print('PASS mock observer, /proc sampling, slow-call matching; no PostgreSQL connection used')
