"""Opt-in diagnostics. No latency numbers from this mode are baseline benchmarks."""
import json
import os
from pathlib import Path
from threading import Event, Thread
from time import monotonic_ns, time_ns


def clocks():
    return {'monotonic_ns':monotonic_ns(), 'unix_ns':time_ns()}


def proc_sample(pid):
    base=Path('/proc')/str(pid); out={}
    for name in ('schedstat','io','stat'):
        try:out[name]=(base/name).read_text().strip()
        except OSError as e:out[name+'_error']=str(e)
    return out


def host_sample():
    out={}
    for name in ('pressure/cpu','pressure/io','pressure/memory','stat','diskstats','vmstat'):
        try:out[name]=Path('/proc',name).read_text().strip()
        except OSError as e:out[name+'_error']=str(e)
    return out


ACTIVITY="""SELECT coalesce(json_agg(a),'[]'::json) FROM (
SELECT pid,application_name,state,wait_event_type,wait_event,query_start,xact_start,
       backend_type,pg_blocking_pids(pid) AS blocking_pids
FROM pg_stat_activity WHERE application_name LIKE 'phydb-r01-%'
OR backend_type IN ('checkpointer','autovacuum worker','walwriter','background writer')) a"""
COUNTERS={name:f'SELECT coalesce(json_agg(t),\'[]\'::json) FROM {name} t' for name in ('pg_stat_wal','pg_stat_checkpointer','pg_stat_io','pg_stat_database','pg_stat_user_functions')}


class Sampler:
    def __init__(self,connect,out,interval=.1):
        self.connect=connect;self.out=Path(out);self.interval=interval;self.stop=Event();self.error=None
        self.thread=Thread(target=self.run,name='r01-observer',daemon=True)
    def __enter__(self):
        self.thread.start();return self
    def __exit__(self,*exc):
        self.stop.set();self.thread.join(timeout=10)
        if self.thread.is_alive():self.error='observer did not stop within 10 s'
        (self.out/'trace-status.json').write_text(json.dumps({'error':self.error,'interval_s':self.interval,'diagnostic_only':True})+'\n')
    def run(self):
        try:
            with self.connect() as conn,(self.out/'trace-monitor.jsonl').open('w',buffering=1) as f:
                conn.execute("SET statement_timeout='2s'")
                i=0
                while not self.stop.is_set():
                    start=clocks();a=conn.execute(ACTIVITY).fetchone()[0]
                    row={'start':start,'activity':a,'processes':{str(x['pid']):proc_sample(x['pid']) for x in a if (x['application_name'] or '').startswith('phydb-r01-')}}
                    if i%10==0:
                        row['host']=host_sample();row['counters']={k:conn.execute(sql).fetchone()[0] for k,sql in COUNTERS.items()}
                    row['end']=clocks();f.write(json.dumps(row,default=str)+'\n');i+=1
                    self.stop.wait(self.interval)
        except Exception as e:self.error=f'{type(e).__name__}: {e}'


def enabled():return os.environ.get('PHYDB_R01_TRACE')=='1'
