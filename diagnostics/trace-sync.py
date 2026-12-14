from pathlib import Path
import os
import re
import subprocess
import sys
import time

workspace = Path(sys.argv[1]).resolve()
tag, arm, tag_rollout = sys.argv[2:5]
assert workspace.parent == Path.home() and workspace.name.startswith('phydb-study.')
assert re.fullmatch(r'[a-z0-9-]+', tag) and arm in ('phydb115', 'snapshot')
assert tag_rollout in ('natural', 'delay')
pg = workspace/'install-pg/bin'
exe = (pg/'postgres').resolve()
dest = Path.cwd()/'integration-logs/publish-spike'/f'{tag}-{arm}.strace'
assert not dest.exists()
deadline = time.monotonic() + 60
uid = workspace.stat().st_uid
while time.monotonic() < deadline:
    locations = list(workspace.glob(f'pg-r08-{tag}-{arm}.*/data/postmaster.pid'))
    if locations:
        assert len(locations) == 1
        pidfile = locations[0]
        sock = pidfile.parent.parent
        if not (sock/'.s.PGSQL.55497').is_socket():
            time.sleep(.08)
            continue
        postmaster, *_ = pidfile.read_text().splitlines()
        assert Path(f'/proc/{postmaster}/exe').resolve() == exe
        sql = """SELECT application_name,pid FROM pg_stat_activity
                 WHERE application_name IN ('phydb-r01-publish-0','phydb-r01-publish-1')
                 ORDER BY application_name"""
        result = subprocess.run(['runuser','-u','phydbdev','--',str(pg/'psql'),'-XqAt',
                                 '-h',str(sock),'-p','55497','-d','postgres','-c',sql],
                                capture_output=True,text=True,timeout=3)
        pids = [s.split('|')[1] for s in result.stdout.splitlines()] if result.returncode == 0 else []
        if len(pids) == 2:
            for pid in pids:
                proc = Path('/proc')/pid
                assert proc.stat().st_uid == uid and (proc/'exe').resolve() == exe
                status = dict(line.split(':',1) for line in (proc/'status').read_text().splitlines() if ':' in line)
                assert status['PPid'].strip() == postmaster
            args = ['strace','-qq','-ttt','-T','-s','0','-y','-e',
                    'trace=fdatasync,fsync,pwrite64,pwritev,pwritev2,sync_file_range,io_uring_enter',
                    '-o',str(dest),'-p',pids[0],'-p',pids[1]]
            if tag_rollout == 'natural':
                raise SystemExit(subprocess.run(args,timeout=100).returncode)
            assert tag.startswith('pubspike-injected-')
            # Keep both real syscalls and delay returning from one fsync under
            # the lock, once, in the first isolated publishing backend.
            tracers = []
            try:
                for number, pid in enumerate(pids):
                    path = dest.with_suffix(f'.publisher{number}.strace')
                    assert not path.exists()
                    command = args[:-6] + ['-o',str(path),'-p',pid]
                    if number == 0:
                        command[1:1] = ['-e','inject=fdatasync:delay_exit=2190ms:when=6']
                    tracers.append(subprocess.Popen(command))
                codes = [tracer.wait(timeout=100) for tracer in tracers]
                raise SystemExit(max(codes))
            finally:
                for tracer in tracers:
                    if tracer.poll() is None:
                        tracer.terminate()
    time.sleep(.10)
raise SystemExit('private publishing backends did not appear')
