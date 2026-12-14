"""Independent proof-transfer and storage experiments on disposable evidence databases."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from random import Random
from statistics import median
from uuid import NAMESPACE_URL, uuid5

import numpy as np
from psycopg import sql

from checkpoint_audit import Snapshot, fetch_snapshot, ints, require
from compare_native import witness_cost
from evaluate import ring_dp
from pressure import phy_scenarios
from run import PUBLISH, ZERO, audit_one, connect, measure, read_one, wal_position, write_json
from scale import create_databases, relation_sizes

REPO = Path(__file__).resolve().parents[2]
SQL_BATCH = """SELECT query_index, objective, ranks, cardinality(packet)
                FROM phydb_solve_batch(""" + ",".join(["%s::bigint[]"]*8) + ") ORDER BY query_index"
PUBLISH_SIG = "phydb_evidence.publish(uuid,bytea," + ",".join(["bigint[]"]*8) + ",boolean)"
AUDIT_SIG = "phydb_evidence.audit(uuid,bytea,bigint,bytea)"
ARMS = ("full","no_transfer","legacy_manifest")


def variants(scenarios, index, smoke=False):
    case = scenarios[index]
    costs = case.query[2]
    other = scenarios[(index+1)%len(scenarios)].query[2]
    offsets = case.query[0]
    n = len(offsets)-1
    _, ranks = ring_dp(case.query)
    rng = Random(217129+index)
    levels = (3,) if smoke else (3, 20, 80)
    yield ("identity",0,0),costs.copy()
    for magnitude in levels:
        for fraction in ((1,) if smoke else (1,max(2,n//4))):
            chosen = sorted(rng.sample(range(n),fraction))
            for label in ("row_offsets","raise_unselected","signed_local","measured_substitute","favor_alternative"):
                proposal = costs.copy()
                for i in chosen:
                    start,end = offsets[i:i+2]
                    if label=="row_offsets":
                        proposal[start:end] = [c+magnitude*(i+1) for c in costs[start:end]]
                    elif label=="raise_unselected":
                        proposal[start+(ranks[i]+1)%(end-start)] += magnitude
                    elif label=="signed_local":
                        proposal[start:end] = [max(0,c+rng.randint(-magnitude,magnitude)) for c in costs[start:end]]
                    elif label=="measured_substitute":
                        proposal[start:end] = [a+max(-magnitude,min(magnitude,b-a))
                                                for a,b in zip(costs[start:end],other[start:end])]
                    else:
                        proposal[start+ranks[i]] += magnitude
                        best_other = min((costs[j],j) for j in range(start,end) if j-start != ranks[i])[1]
                        proposal[best_other]=max(0,proposal[best_other]-magnitude)
                yield (label,fraction,magnitude),proposal


def normalized(costs, offsets, lo, hi):
    key=[]
    offset=0
    for i,(l,h) in enumerate(zip(lo,hi)):
        active=costs[offsets[i]+l:offsets[i]+h+1]
        best=min(active)
        key.append(tuple(c-best for c in active))
        offset+=best
    return tuple(key),offset


class IncrementalRing:
    """Recompute only the affected suffix for each conditioned first label."""
    def __init__(self,query):
        offsets, labels, costs, edges, lo, hi=query
        self.n=len(lo)
        self.width=offsets[1]
        self.costs=np.asarray(costs,dtype=np.int64).reshape(self.n,self.width)
        labels=np.asarray(labels[:self.width],dtype=np.int64)
        diff=np.abs(labels[:,None]-labels[None,:])
        self.inf=10**12
        self.transition=np.where(diff<=edges[2],diff*edges[3],self.inf)
        r=np.arange(self.width)
        self.allowed=(r>=np.asarray(lo)[:,None]) & (r<=np.asarray(hi)[:,None])
        _,self.layers=self.score(costs,prepare=True)

    def score(self,costs,prepare=False):
        updated=np.array(costs,dtype=np.int64).reshape(self.n,self.width)
        changed=np.flatnonzero(np.any((updated!=self.costs)&self.allowed,axis=1))
        unary=np.where(self.allowed,updated,self.inf)
        if prepare or len(changed) and changed[0]==0:
            r=np.arange(self.width)
            state=np.full((self.width,self.width),self.inf,dtype=np.int64)
            state[r,r]=unary[0]
            prefix=1
        elif len(changed)==0:
            return int(np.min(self.layers[-1]+self.transition.T)),None
        else:
            prefix=int(changed[0])
            state=self.layers[prefix-1]
        layers=[state] if prepare else None
        for row in unary[prefix:]:
            state=np.min(state[:,:,None]+self.transition[None,:,:],axis=1)+row
            if prepare:
                layers.append(state)
        optimum=int(np.min(state+self.transition.T))
        return (-1 if optimum>=self.inf else optimum),layers


def cached_packet_kinds(conn,model,root,n):
    frame=conn.execute("""SELECT phydb_evidence._get(id,bundle_hash,'Q')
        FROM phydb_evidence._versions WHERE id=%s AND root=%s""",(model,root)).fetchone()[0]
    count,=ints(frame[32:40])
    kinds=[]
    for i in range(count):
        at=40+i*(16*n+32)+16*n
        proof=conn.execute("SELECT phydb_evidence._get(%s,%s,'P')",(model,frame[at:at+32])).fetchone()[0]
        kinds.append(ints(proof[:8])[0])
    return kinds


def run_transfer(out, scenarios, smoke):
    rows=[]
    with connect("local_transfer") as conn:
        for index,sc in enumerate(scenarios):
            model=uuid5(NAMESPACE_URL,f"phydb-vldb-transfer/{sc.sheet}")
            q=sc.query
            args=[*q,*sc.restricted]
            anchor=bytes(conn.execute(PUBLISH,(model,ZERO,*args,True)).fetchone()[0])
            hdr=read_one(conn,"phydb_zlib",model,anchor,0)
            original=[q,[*q[:4],*sc.restricted]]
            incremental=[IncrementalRing(query) for query in original]
            normalized_cache=[normalized(q[2],q[0],query[4],query[5]) for query in original]
            optimum=[ring_dp(query)[0] for query in original]
            for (label,edits,amplitude),costs in variants(scenarios,index,smoke):
                newq=[q[0],q[1],costs,*q[3:]]
                actual=[newq,[*newq[:4],*sc.restricted]]
                expected=[ring_dp(query)[0] for query in actual]
                incremental_ms, inc=measure(lambda:[dp.score(costs)[0] for dp in incremental])
                require(inc==expected,"incremental ring DP differs from independent exact recurrence")
                exact_ms, standalone=measure(lambda:conn.execute(SQL_BATCH,(*newq,*sc.restricted),binary=True).fetchall())
                require([entry[1] for entry in standalone]==expected,"fresh certified solver disagrees")
                with conn.transaction(force_rollback=True):
                    pub_ms,new=measure(lambda:conn.execute(PUBLISH,(model,anchor,*newq,*sc.restricted,True)).fetchone()[0])
                    kinds=cached_packet_kinds(conn,model,new,len(q[4]))
                    for j, query in enumerate(actual):
                        answer=read_one(conn,"phydb_zlib",model,new,j)
                        require(answer[0]==expected[j] and witness_cost(query,answer[1:])==answer[0],
                                "SQL publication published the wrong exact result")
                        key,offset=normalized(costs,q[0],query[4],query[5])
                        old_key,old_offset=normalized_cache[j]
                        raw_repeat=all(costs[q[0][i]+l:q[0][i]+h+1]==q[2][q[0][i]+l:q[0][i]+h+1]
                                       for i,(l,h) in enumerate(zip(query[4],query[5])))
                        old_witness=witness_cost(query,hdr[1:])
                        if key==old_key:
                            require(expected[j]==optimum[j]+offset-old_offset,"normalization cache misbound objective")
                        qshape=key!=old_key
                        # A full-query fallback may replace the anchor before restricted queries run.
                        same_anchor_cert = j==0 or kinds[0]==2
                        rows.append({"sheet":sc.sheet,"regime":label,"edited_rows":edits,"amplitude":amplitude,
                                     "query":"base" if j==0 else "restricted","raw_same":raw_repeat,
                                     "normalized_cache_hit":not qshape,"shape_changed":qshape,
                                     "kind":kinds[j],"original_anchor_retained":same_anchor_cert,
                                     "old_witness_still_optimal":old_witness==expected[j],
                                     "objective":answer[0],"root":bytes(new).hex(),"publication_ms":pub_ms,
                                     "incremental_dp_pair_ms":incremental_ms,"fresh_certified_pair_ms":exact_ms})
                restored=conn.execute("SELECT root FROM phydb_evidence._heads WHERE id=%s",(model,)).fetchone()[0]
                require(restored==anchor,"trial did not return to same trusted anchor")
    with (out/"local-transfer.csv").open("x",newline="") as stream:
        writer=csv.DictWriter(stream,tuple(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    grouped={}
    for name in ("base","restricted"):
        cases=[r for r in rows if r["query"]==name]
        shapes=[r for r in cases if r["shape_changed"] and r["original_anchor_retained"]]
        grouped[name]={"total":len(cases),"raw_cache_hits":sum(r["raw_same"] for r in cases),
                       "normalized_cache_hits":sum(r["normalized_cache_hit"] for r in cases),
                       "shape_changed_same_anchor":len(shapes),
                       "shape_transfer":sum(r["kind"]==2 for r in shapes),
                       "shape_fallback":sum(r["kind"]!=2 for r in shapes),
                       "shape_fallback_still_optimal":sum(r["kind"]!=2 and r["old_witness_still_optimal"] for r in shapes)}
    write_json(out/"local-transfer.json",grouped)
    print("local transfer",grouped,flush=True)


def function(db,signature):
    return db.execute("SELECT pg_get_functiondef(%s::regprocedure)",(signature,)).fetchone()[0]


def patch_once(source,old,new):
    require(source.count(old)==1,f"unexpected frozen function definition for {old[:50]}")
    return source.replace(old,new,1)


def install_experiment(db, arm, out):
    patch=function(db,PUBLISH_SIG)
    if arm=="no_transfer":
        patch=patch_once(patch,"proof := phydb_evidence._transfer(offsets, costs, anchor.costs, anchor.header, l, h);",
                          "proof := NULL; -- Benchmark ablation: use the same exact fallback on every query.")
    elif arm=="legacy_manifest":
        patch=patch_once(patch,
            "    INSERT INTO phydb_evidence._versions (id,version,root,model_hash,cost_hash,bundle_hash,parent83,labels83)" +
            "\n    VALUES (model_id,version83,new_root,NULL,cost_hash,bundle_hash,expected_head,model.k);",
            """    PERFORM phydb_evidence._put(model_id,'V',phydb_evidence._manifest_bytes(
               version83,model.k,expected_head,model_hash,cost_hash,bundle_hash),false);
    INSERT INTO phydb_evidence._versions (id,version,root,model_hash,cost_hash,bundle_hash)
    VALUES (model_id,version83,new_root,model_hash,cost_hash,bundle_hash);""")
    if arm!="full":
        path=out/f"{arm}-scratch.sql"
        if not path.exists():
            path.write_text(patch,encoding="utf-8")
        db.execute(patch)
    else:
        audit=function(db,AUDIT_SIG)
        audit=patch_once(audit,"FUNCTION phydb_evidence.audit(","FUNCTION pg_temp.audit_uncached(")
        audit=patch_once(audit,"IF NOT (proof_key = ANY(checked)) THEN","IF true THEN")
        audit=patch_once(audit,"proof_key := entry.cost_hash || entry.bundle_hash;","")
        audit=patch_once(audit,"IF cardinality(checked) < 256 THEN checked := array_append(checked, proof_key); END IF;","")
        db.execute(audit)
        path=out/"audit-uncached-scratch.sql"
        if not path.exists():
            path.write_text(audit,encoding="utf-8")


def verification_pair(db, model, root, count, flip):
    times={"cached":[],"uncached":[]}
    for run in range(3):
        order=("cached","uncached") if (run+flip)%2==0 else ("uncached","cached")
        for policy in order:
            if policy=="cached":
                ms,found=measure(lambda:audit_one(db,"phydb_zlib",model,root))
            else:
                ms,found=measure(lambda:db.execute("SELECT pg_temp.audit_uncached(%s,%s,0,NULL::bytea)",
                                                   (model,root)).fetchone()[0])
            require(found==count,"paired proof audit rejected a valid history")
            times[policy].append(ms)
    return times


def replay(db, arm, workload, out, flip):
    install_experiment(db,arm,out)
    roots,objectives,logs=[],[],[]
    initial=relation_sizes(db)
    db.execute("CHECKPOINT")
    start=wal_position(db)
    heads={}
    for model,sc,cases in workload:
        root=ZERO
        for i,costs in enumerate(cases):
            q=[sc.query[0],sc.query[1],costs,*sc.query[3:]]
            ms,root=measure(lambda:db.execute(PUBLISH,(model,root,*q,*sc.restricted,True)).fetchone()[0])
            root=bytes(root)
            logs.append((str(model),i,root.hex(),ms))
        heads[model]=root
    wal=wal_position(db)-start
    versions=0
    audit={}
    for model,sc,cases in workload:
        own=[r for r in logs if r[0]==str(model)]
        head=heads[model]
        for _,index,root,_ in own:
            q=[sc.query[0],sc.query[1],cases[index],*sc.query[3:]]
            pair=[]
            for j,query in enumerate((q,[*q[:4],*sc.restricted])):
                answer=read_one(db,"phydb_zlib",model,bytes.fromhex(root),j)
                val=ring_dp(query)[0]
                require(answer[0]==val and witness_cost(query,answer[1:])==answer[0],"published control changed a result")
                pair.append(val)
            objectives.append(pair)
            roots.append(root)
        require(audit_one(db,"phydb_zlib",model,head)==len(cases),"full audit count differs")
        versions+=len(cases)
        if arm=="full":
            audit[str(model)]=verification_pair(db,model,head,len(cases),flip)
    rel=relation_sizes(db)
    return {"versions":versions,"wal_bytes":wal,"relation_growth_bytes":sum(rel.values())-sum(initial.values()),
            "publication_median_ms":median(r[3] for r in logs),
            "audit_ablation":audit,"roots":roots,"objectives":objectives,"requests":logs}


def closure(snapshot, root):
    """Collect direct verification dependencies while keeping the parent chain in the catalog."""
    objects={}
    def take(key,tag):
        if key in objects:
            require(objects[key]==tag,"object referenced with two tags")
            return snapshot.get(key,tag)
        objects[key]=tag
        return snapshot.get(key,tag)
    def tree(key, first, last):
        if last-first==1:
            take(key,"L")
        else:
            node=take(key,"N")
            middle=(first+last)//2
            tree(node[:32],first,middle)
            tree(node[32:],middle,last)
    manifest=take(root,"V")
    _,k=ints(manifest[:16])
    halves=(k+127)//128
    model=take(manifest[48:80],"M")
    n,=ints(model[:8])
    tree(manifest[80:112],0,halves)
    bundle=take(manifest[112:],"Q")
    anchor=bundle[:32]
    if anchor!=ZERO:
        a=take(anchor,"A")
        take(a[:32],"M")
        tree(a[32:64],0,halves)
        take(a[64:],"P")
    count,=ints(bundle[32:40])
    for i in range(count):
        start=40+i*(16*n+32)+16*n
        take(bundle[start:start+32],"P")
    return objects


def sharing_study(db, heads, order):
    """Store equal Format-83 closures once per content hash or once per version."""
    by_policy={}
    import os
    psql=Path(os.environ["PHYDB_WORKSPACE"])/"install-pg/bin/psql"
    # fetch_snapshot uses PGDATABASE for its separate read-only client.
    old=os.environ.get("PGDATABASE")
    os.environ["PGDATABASE"]=db.info.dbname
    try:
        history={}
        for model in heads:
            snapshot=Snapshot(fetch_snapshot(str(psql),model))
            require(snapshot.catalog,"missing authenticated history")
            rows=[]
            for v,(root,_,_,_) in sorted(snapshot.catalog.items()):
                keys=closure(snapshot,root)
                for h,tag in sorted(keys.items()):
                    raw=snapshot.get(h,tag)
                    stored_tag,codec,raw_len,packed=snapshot.objects[h]
                    require(stored_tag==tag and raw_len==len(raw),"canonical pack size differs")
                    rows.append((model,v,h,tag,codec,raw_len,bytes.fromhex(packed)))
            history[model]=rows
    finally:
        if old is None:
            os.environ.pop("PGDATABASE")
        else:
            os.environ["PGDATABASE"]=old
    for policy in order:
        table=sql.Identifier(f"closure_{policy}")
        db.execute(sql.SQL("""CREATE TABLE {} (id uuid, slot bigint, hash bytea, tag text,
                        codec smallint, raw_length integer, payload bytea,
                        PRIMARY KEY(id,slot,hash))""").format(table))
        all_objects={}
        for model,rows in history.items():
            for model,v,h,*data in rows:
                key=(model,v if policy=="unshared" else 0,h)
                previous=all_objects.setdefault(key,tuple(data))
                require(previous==tuple(data),"content address maps to different bytes")
        db.execute("CHECKPOINT")
        start=wal_position(db)
        def persist():
            with db.cursor().copy(sql.SQL("COPY {} FROM STDIN").format(table)) as writer:
                for key,obj in all_objects.items():
                    writer.write_row((*key,*obj))
        elapsed,_=measure(persist)
        wal=wal_position(db)-start
        copied=db.execute(sql.SQL("SELECT id,slot,hash,tag,codec,raw_length,payload FROM {}").format(table)).fetchall()
        readback={tuple(r[:3]):tuple(r[3:]) for r in copied}
        require(readback==all_objects,"stored evidence closure differs byte-for-byte")
        for model,rows in history.items():
            for model,v,h,*data in rows:
                require(readback[(model,v if policy=="unshared" else 0,h)]==tuple(data),
                        "a version lost an authenticated dependency")
        size=db.execute("SELECT pg_total_relation_size(%s::regclass)",(f"closure_{policy}",)).fetchone()[0]
        by_policy[policy]={"object_rows":len(copied),"relation_bytes":size,"wal_bytes":wal,
                           "stored_payload_bytes":sum(len(x[-1]) for x in copied),
                           "bulk_write_ms":elapsed}
    return by_policy


def run_ablation(out, scenarios, smoke):
    rounds=1 if smoke else 3
    create_databases([f"mech{r}_{a}" for r in range(rounds) for a in ARMS])
    workload=[]
    for i,sc in enumerate(scenarios[:1 if smoke else 4]):
        model=uuid5(NAMESPACE_URL,f"phydb-vldb-ablation/{sc.sheet}")
        cases=[costs for _,costs in variants(scenarios,i,smoke)]
        # Match all arms. Repeating the sequence provides exactly repeated evidence dependencies.
        workload.append((model,sc,cases*(1 if smoke else 3)))
    results=[]
    for r in range(rounds):
        paired = ARMS[r:]+ARMS[:r]
        arms={}
        for a in paired:
            with connect(f"mech{r}_{a}") as db:
                arms[a]=replay(db,a,workload,out,r)
                if a=="full":
                    heads=[model for model,_,_ in workload]
                    arms[a]["sharing_ablation"]=sharing_study(db,heads,("shared","unshared") if r%2==0 else
                                                               ("unshared","shared"))
            print("ablation",r+1,a,arms[a]["versions"],flush=True)
        require(all(item["objectives"]==arms["full"]["objectives"] for item in arms.values()),
                "ablation historical objectives differ")
        require(arms["full"]["roots"]==arms["legacy_manifest"]["roots"],"legacy layout changed canonical roots")
        for a in paired:
            with (out/f"ablation-{r+1}-{a}.csv").open("x",newline="") as stream:
                writer=csv.writer(stream)
                writer.writerow(("model","version","trusted_root","publication_ms"))
                writer.writerows(arms[a].pop("requests"))
            arms[a].pop("objectives")
            arms[a]["trusted_heads"]=[arms[a]["roots"][sum(len(row[2]) for row in workload[:i+1])-1]
                                      for i in range(len(workload))]
            arms[a].pop("roots")
        results.append({"order":paired,"arms":arms})
        write_json(out/"ablation-results.json",results)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("out",type=Path)
    p.add_argument("--smoke",action="store_true")
    args=p.parse_args()
    measurements=REPO/"integration-logs/real-phy/measurements.json"
    raw=measurements.read_bytes()
    scenarios=phy_scenarios(json.loads(raw))
    if args.smoke:
        scenarios=scenarios[:2]
    write_json(args.out/"transfer-input-index.json",{"sha256":hashlib.sha256(raw).hexdigest(),
               "sheets":[s.sheet for s in scenarios],"smoke":args.smoke})
    create_databases(["local_transfer"])
    run_transfer(args.out,scenarios,args.smoke)
    run_ablation(args.out,scenarios,args.smoke)


if __name__=="__main__":
    main()
