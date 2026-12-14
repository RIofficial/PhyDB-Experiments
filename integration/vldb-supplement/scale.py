"""Fixed-count physical history expansion on the signed-off PostgreSQL extension."""
import argparse
import csv
from pathlib import Path
from time import perf_counter
from uuid import UUID

from psycopg import sql

from checkpoint_audit import require
from pressure import backend_memory
from run import ZERO, audit_one, connect, measure, read_one, wal_position, write_json

BATCH = 100
LEVELS = (1000, 10000, 100000)

# One batch per synchronous SQL transaction. Every internal version uses the public publisher.
BATCH_SQL = """
CREATE FUNCTION pg_temp.publish_batch(uuid, bytea, bigint[], bigint[], bigint[], bigint[],
    bigint[], bigint[], bigint[], bigint[], integer, integer, integer[])
RETURNS bytea LANGUAGE plpgsql AS $$
DECLARE
    head bytea := $2;
    costs bigint[];
    pos integer;
    width integer := cardinality($13);
BEGIN
    FOR v IN $11 .. $11+$12-1 LOOP
        IF v=0 THEN
            costs := $5;
        ELSIF width=0 THEN
            costs := ARRAY(SELECT c+(v%8) FROM unnest($5) WITH ORDINALITY AS x(c,k) ORDER BY k);
        ELSE
            costs := $5;
            pos := $13[(v%width)+1];
            costs[pos] := costs[pos]+v;
        END IF;
        head := phydb_evidence.publish($1,head,$3,$4,costs,$6,$7,$8,$9,$10,true);
    END LOOP;
    RETURN head;
END;
$$;
"""



def create_databases(names):
    with connect() as admin:
        for name in names:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            with connect(name) as db:
                db.execute("CREATE EXTENSION phydb")
                db.execute("CREATE EXTENSION phydb_evidence VERSION '1.15'")
                for key in ("fsync","full_page_writes","synchronous_commit"):
                    require(db.execute(f"SHOW {key}").fetchone()[0]=="on",f"{key} must be on")


def fixture():
    n, width = 32, 5
    offsets = list(range(0,(n+1)*width,width))
    labels = list(range(-2,3))*n
    costs = [3*abs(k-(i%3+1)) + (i*7+k*5)%3 for i in range(n) for k in range(width)]
    edges = [a for i in range(n-1) for a in (i,i+1,2,2)]
    return [offsets,labels,costs,edges,[0]*n,[width-1]*n]


def path_dp(query):
    """Independent dense dynamic programming for the path."""
    offsets, labels, costs, edges, lower, upper = query
    n = len(lower)
    states = []
    for i in range(n):
        vals = {}
        for k in range(lower[i],upper[i]+1):
            idx = offsets[i]+k
            item = costs[idx]
            if i==0:
                vals[k] = (item,(k,))
            else:
                _,_,drift,weight = edges[4*(i-1):4*i]
                x = labels[idx]
                candidates = ((cost+item+weight*abs(x-labels[offsets[i-1]+j]), ranks+(k,))
                              for j,(cost,ranks) in states[-1].items()
                              if abs(x-labels[offsets[i-1]+j])<=drift)
                best = min(candidates,default=None)
                if best is not None:
                    vals[k] = best
        states.append(vals)
    return min(states[-1].values(),default=(-1,()))


def relation_sizes(db):
    return dict(db.execute("""SELECT c.relname,pg_total_relation_size(c.oid)
        FROM pg_class c JOIN pg_namespace n ON c.relnamespace=n.oid
        WHERE n.nspname='phydb_evidence' AND c.relkind='r' ORDER BY c.relname""").fetchall())


def roots_to_file(db, name, out):
    with (out/f"roots-{name}.csv").open("xb") as stream:
        with db.cursor().copy("""COPY (
            SELECT version,encode(root,'hex') AS root,encode(cost_hash,'hex') AS cost_hash,
                   encode(bundle_hash,'hex') AS bundle_hash
            FROM phydb_evidence._versions ORDER BY version
        ) TO STDOUT WITH CSV HEADER""") as rows:
            for data in rows:
                stream.write(data)


def scale_one(db, name, levels, out, all_results):
    model = UUID("2145d916-6c82-5322-b671-a23b48594662")
    query = fixture()
    objective,dpranks = path_dp(query)
    genesis = db.execute("""SELECT phydb_result(%s::bigint[],%s::bigint[],%s::bigint[],
        %s::bigint[],%s::bigint[],%s::bigint[],
        phydb_solve(%s::bigint[],%s::bigint[],%s::bigint[],%s::bigint[],%s::bigint[],%s::bigint[]))""",
                         (*query,*query)).fetchone()[0]
    require(genesis[0]==objective,"independent DP disagrees with frozen input")
    ranks = genesis[1:]
    rl = [max(0,r-1) for r in ranks]
    rh = [min(4,r+1) for r in ranks]
    safe_indices = [query[0][i]+(rank+1)%5+1 for i,rank in enumerate(ranks)]
    edit_indices = [] if name=="repeat" else safe_indices
    write_json(out/f"fixture-{name}.json",{
        "model":str(model),"arguments":[*query,rl,rh],"independent_base_objective":objective,
        "independent_witness":dpranks,"published_witness":ranks,"changed_cost_positions_1based":edit_indices,
        "rule":"genesis unchanged; uniform shift v%8" if not edit_indices else
        "genesis unchanged; for each v>0 raise unselected cost at positions[v % len(positions)] by v",
    })
    db.execute(BATCH_SQL)
    statement = "SELECT pg_temp.publish_batch(" + ",".join(["%s"]*2+["%s::bigint[]"]*8+[
        "%s","%s","%s::integer[]"])+")"
    head, published, elapsed, wal_cum = ZERO, 0, 0., 0
    initial_sizes = relation_sizes(db)
    all_results[name] = []
    with (out/f"batches-{name}.csv").open("x",newline="") as stream:
        writer=csv.writer(stream)
        writer.writerow(("first_version","last_version","commit_ms","trusted_head"))
        for limit in levels:
            db.execute("CHECKPOINT")
            start_wal=wal_position(db)
            peak=backend_memory(db)
            start=time0=perf_counter()
            while published<limit:
                count=min(BATCH,limit-published)
                args=(model,head,*query,rl,rh,published,count,edit_indices)
                ms, result=measure(lambda:db.execute(statement,args).fetchone()[0])
                head=bytes(result)
                writer.writerow((published,published+count-1,ms,head.hex()))
                published+=count
                if perf_counter()-time0>2:
                    sample=backend_memory(db)
                    peak={key:max(peak[key],sample[key]) for key in peak}
                    time0=perf_counter()
            stream.flush()
            stage_s=perf_counter()-start
            elapsed+=stage_s
            wal_step=wal_position(db)-start_wal
            wal_cum+=wal_step
            audits=[]
            for _ in range(3):
                ms,count=measure(lambda:audit_one(db,"phydb_zlib",model,head))
                require(count==limit,"fixed-count audit did not reach genesis")
                audits.append(ms)
            expected=objective if edit_indices else objective+len(ranks)*((limit-1)%8)
            require(all(read_one(db,"phydb_zlib",model,head,i)[0]==expected for i in (0,1)),
                    "historical read objective at the final root disagrees with independent expectation")
            sample=backend_memory(db)
            peak={key:max(peak[key],sample[key]) for key in peak}
            rel=relation_sizes(db)
            distributions=db.execute("""SELECT count(DISTINCT cost_hash),count(DISTINCT bundle_hash)
                FROM phydb_evidence._versions""").fetchone()
            item={"versions":limit,"head":head.hex(),"earliest":0,"versions_per_transaction":BATCH,
                  "cumulative_publish_seconds":elapsed,"stage_publish_seconds":stage_s,
                  "stage_wal_bytes":wal_step,"cumulative_wal_bytes":wal_cum,
                  "relations_bytes":rel,"relation_growth_bytes":sum(rel.values())-sum(initial_sizes.values()),
                  "audit_ms":audits,"backend_kib":peak,"distinct_costs":distributions[0],
                  "distinct_bundles":distributions[1],"last_objective":expected}
            all_results[name].append(item)
            write_json(out/"scale-results.json",all_results)
            print(name,limit,round(elapsed,3),audits,flush=True)
    roots_to_file(db,name,out)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("out",type=Path)
    p.add_argument("--smoke",action="store_true")
    args=p.parse_args()
    levels=(10,20,50) if args.smoke else LEVELS
    names=[f"scale_{a}" for a in ("repeat","shape")]
    create_databases(names)
    records={}
    for dbname in names:
        with connect(dbname) as db:
            scale_one(db,dbname[6:],levels,args.out,records)


if __name__=="__main__":
    main()
