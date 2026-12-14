"""Write the same archived request sequence into fresh comparator layouts."""
import json
from pathlib import Path
import sys

from packed_study import create_arm
from pressure import phy_scenarios
from read_study import load_chains
from run import ZERO, connect, measure, wal_position, write_json
from soak_matrix import audit_verified, publish, read_verified

repo, out = map(Path, sys.argv[1:])
logs = repo/'integration-logs/server-study/soak-logs'
phy = load_chains(logs,1,'phydb12')
snap = load_chains(logs,0,'snapshot')
assert phy.keys() == snap.keys()
assert all([r[1] for r in phy[m]] == [r[1] for r in snap[m]] for m in phy)
scenarios = {r.sheet:r for r in phy_scenarios(json.loads((repo/'integration-logs/real-phy/measurements.json').read_bytes()))}
namespaces = {'phydb115':'phydb_evidence','snapshot':'bench_snapshot','snapreuse':'bench_packed'}
configuration = {'phydb115':'release','snapshot':'snapshot','snapreuse':'packed_reuse'}
outcomes = {}
with connect() as admin:
    assert Path(admin.execute('SHOW data_directory').fetchone()[0]).parent.name.startswith('pg-strong-replay.')
    assert admin.execute('SHOW listen_addresses').fetchone()[0] == ''
    for arm in ('snapreuse','phydb115','snapshot'):
        db='replay_'+arm
        create_arm(admin,db,configuration[arm],repo)
        with connect(db) as conn:
            if arm=='phydb115':
                conn.execute("ALTER EXTENSION phydb_evidence UPDATE TO '1.15'")
            settings=dict(conn.execute("SELECT name,setting FROM pg_settings WHERE name IN ('fsync','full_page_writes','synchronous_commit','wal_compression','wal_sync_method','autovacuum','server_version')"))
            if outcomes:
                assert settings == next(iter(outcomes.values()))['settings']
            source=phy if arm=='phydb115' else snap
            storage=[]
            total_ms=0
            for model, rows in source.items():
                conn.execute('CHECKPOINT')
                start=wal_position(conn)
                root=ZERO
                versions=[]
                for index, (expected, sheet) in enumerate(rows):
                    elapsed, root=measure(lambda:publish(conn,arm,model,root,scenarios[sheet]))
                    assert root==expected,(arm,str(model),index,root.hex(),expected.hex())
                    total_ms+=elapsed
                    versions.append({'version':index,'root':root.hex(),'sheet':sheet,'ms':elapsed})
                end=wal_position(conn)
                assert audit_verified(conn,arm,model,root)==1801
                for index in (0,600,1200,1800):
                    for query in (0,1):
                        value,*_=read_verified(conn,arm,model,rows[index][0],query)
                        assert value==scenarios[rows[index][1]].expected[query]
                storage.append({'model':str(model),'wal_bytes':end-start,'versions':versions})
                print(arm,model,len(versions),end-start,flush=True)
            size=conn.execute("""SELECT sum(pg_total_relation_size(c.oid))::bigint FROM pg_class c
                         JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relkind='r'""",
                         (namespaces[arm],)).fetchone()[0]
        outcomes[arm]={'versions':3602,'wal_bytes':sum(m['wal_bytes'] for m in storage),
                       'relation_bytes':size,'settings':settings,'models':storage,'duration_ms':total_ms}
        write_json(out/'replay.json',outcomes)
