"""Pinned audit comparison on the previously saved pair of 1,801-version chains."""
from contextlib import closing
import json
from pathlib import Path
from random import Random
from statistics import median
import sys

import psycopg
from read_study import load_chains
from run import measure, write_json

repo, out, workspace = map(Path, sys.argv[1:])
sources = repo/'integration-logs/server-study/soak-logs'
phy = load_chains(sources,1,'phydb12')
snap = load_chains(sources,0,'snapshot')
assert phy.keys() == snap.keys()
assert all([item[1] for item in phy[m]] == [item[1] for item in snap[m]] for m in phy)
arms = ('snapshot','snapshot_memo','packed_memo','phydb115')
queries = {
    'snapshot': 'SELECT bench_snapshot.audit(%s,%s,0)',
    'snapshot_memo': 'SELECT * FROM bench_strong.audit(%s,%s,0,false)',
    'packed_memo':'SELECT * FROM bench_strong.audit(%s,%s,0,true)',
    'phydb115':'SELECT phydb_evidence.audit(%s,%s,0)',
}
order = list(arms)
Random(1723).shuffle(order)

def connect(port):
    return psycopg.connect(host=str(workspace),port=port,dbname='postgres',autocommit=True,
                           prepare_threshold=0,options='-c jit=off -c max_parallel_workers_per_gather=0 -c statement_timeout=120000')

def reject(conn, query, params, state, mutation=None):
    try:
        with conn.transaction(force_rollback=True):
            if mutation:
                params = mutation(conn,params)
            conn.execute(query,params).fetchone()
    except psycopg.Error as error:
        assert error.sqlstate == state, (error.sqlstate,str(error))
    else:
        raise AssertionError('invalid snapshot passed audit')

def changed_cost(conn, params):
    conn.execute('UPDATE bench_snapshot.version SET costs[1]=costs[1]+1 WHERE id=%s AND version=10',params[:1])
    return params

def changed_frame(conn, params):
    conn.execute("""UPDATE bench_packed.version SET cost_size=cost_size+8 WHERE id=%s AND version=10""",params[:1])
    return params

def changed_model(conn, params):
    conn.execute('UPDATE bench_packed.model SET offsets[2]=offsets[2]+1 WHERE id=%s',params[:1])
    return params


def forged_head(conn, params):
    model, old = params
    new, = conn.execute("""
      UPDATE bench_snapshot.version AS v
      SET packets[1]=phydb_evidence._pack(ARRAY[0,-1]::bigint[]),
          root=bench_snapshot.hash_version(v.version,v.parent,m.model_hash,v.costs,v.rl,v.rh,
                       array_prepend(phydb_evidence._pack(ARRAY[0,-1]::bigint[]),v.packets[2:]))
      FROM bench_snapshot.model m
      WHERE m.id=v.id AND m.id=%s AND v.root=%s RETURNING v.root
    """, (model,old)).fetchone()
    conn.execute("UPDATE bench_snapshot.model SET root=%s WHERE id=%s",(new,model))
    return model,new

def relation_bytes(conn,schema):
    return conn.execute("""SELECT sum(pg_total_relation_size(c.oid))::bigint FROM pg_class c
                         JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relkind='r'""",
                         (schema,)).fetchone()[0]

def main():
    trials=[]
    with closing(connect(55541)) as a, closing(connect(55542)) as b:
        assert a.execute("SELECT extversion FROM pg_extension WHERE extname='phydb_evidence'").fetchone()[0] == '1.15'
        assert all(conn.execute('SHOW listen_addresses').fetchone()[0]=='' for conn in (a,b))
        for repeat in range(5):
            for arm in order[repeat%4:]+order[:repeat%4]:
                conn, pins = (a,phy) if arm=='phydb115' else (b,snap)
                observations=[]
                for model, chain in pins.items():
                    head = chain[-1][0]
                    ms, row = measure(lambda: conn.execute(queries[arm],(model,head)).fetchone())
                    assert row[0] == len(chain) == 1801
                    if len(row)==3:
                        assert row[1]+row[2]==row[0]
                    observations.append({'model':str(model),'head':head.hex(),'ms':ms,'versions':row[0],
                                         'verified_contexts':row[1] if len(row)==3 else None,
                                         'cache_hits':row[2] if len(row)==3 else None})
                trials.append({'round':repeat+1,'arm':arm,'ms':sum(x['ms'] for x in observations),
                               'versions':sum(x['versions'] for x in observations),'models':observations})
                print(repeat+1,arm,round(trials[-1]['ms'],3),flush=True)
            write_json(out/'audit-runs.json',trials)
        sizes={'phydb115':relation_bytes(a,'phydb_evidence'),
               'snapshot':relation_bytes(b,'bench_snapshot'),'packed_memo':relation_bytes(b,'bench_packed')}
        model=next(iter(snap))
        head=snap[model][-1][0]
        reject(b,queries['snapshot_memo'],(model,bytes(32)),'22023')
        reject(b,queries['snapshot_memo'],(model,head),'XX001',changed_cost)
        reject(b,queries['packed_memo'],(model,head),'XX001',changed_frame)
        reject(b,queries['packed_memo'],(model,head),'XX001',changed_model)
        reject(b,queries['snapshot_memo'],(model,head),'22023',forged_head)
        for arm, conn, pins in (('phydb115',a,phy),('snapshot_memo',b,snap),('packed_memo',b,snap)):
            assert conn.execute(queries[arm],(model,pins[model][-1][0])).fetchone()[0]==1801
    write_json(out/'audit-summary.json',{'audit_ms_median':{arm:median(t['ms'] for t in trials if t['arm']==arm) for arm in arms},
               'versions':3602,'trials':5,'relation_bytes':sizes,
               'rejections':['wrong head','changed raw costs','damaged compressed costs','changed compressed model','authentic new root with invalid mathematics']})

if __name__=='__main__':
    main()
