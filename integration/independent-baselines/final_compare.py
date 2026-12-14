"""Run paired storage, native integrity, and full physical certification experiments."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import csv
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
from random import Random
import struct
import threading
import time
from uuid import UUID, uuid5, NAMESPACE_URL
import zlib

from checkpoint_audit import require
from compare_native import witness_cost
from external_backends import ARMS, STORAGE_ARMS, ImmuBridge, System
from physical_binary import AuditCache, Model, Verifier, ZERO
from pressure import phy_scenarios
from read_study import load_chains
from run import measure, write_json
from soak_matrix import RATES, distribution, layout
from workloads import vectors

LOG = ("phase", "workload", "round", "backend", "role", "client", "model", "version",
       "latency_ms", "started_s", "late_ms", "objective", "root", "logical_bytes", "compressed_bytes",
       "case", "proof_cache_hit")
BATCH = 32


@dataclass
class HistoryInput:
    name: str
    model_id: str
    requests: list
    model: Model
    pinned: dict
    regimes: list
    frames: list


def workloads(repo, scenarios, smoke):
    gate = repo / "integration-logs/gate5/history-inputs.json"
    fixtures = json.loads(gate.read_bytes())
    require(sum(len(case["versions"]) for case in fixtures) == 222, "wrong synthetic gate input")
    history = []
    for case in fixtures[:1] if smoke else fixtures:
        requests = [vectors(case, v) for v in range(4 if smoke else len(case["versions"]))]
        archived = (repo / "integration-logs/strong-baselines/strong-serial/runs.json")
        recorded = json.loads(archived.read_bytes())[0]["arms"]["phydb115"]["versions"]
        reference = next(r for r in recorded if r["model"] == case["id"])
        pins = {"phydb115":[bytes.fromhex(v["root"]) for v in reference["versions"][:len(requests)]]}
        history.append(HistoryInput("synthetic", case["id"], requests, Model(requests[0][:6]), pins,
                                    [r["regime"] for r in case["versions"][:len(requests)]], []))
    archive = repo / "integration-logs/server-study/soak-logs"
    by_sheet = {s.sheet:s for s in scenarios}
    raw = load_chains(archive, 0, "snapshot")
    phy = load_chains(archive, 1, "phydb12")
    require(raw.keys() == phy.keys() and sum(map(len, raw.values())) == 3602,
            "wrong archived physical histories")
    repeat = []
    for model, rows in raw.items():
        native = phy[model]
        require([s for _, s in rows] == [s for _, s in native], "different archived request order")
        n = 4 if smoke else len(rows)
        req = [[*by_sheet[s].query, *by_sheet[s].restricted] for _, s in rows[:n]]
        repeat.append(HistoryInput("beam", str(model), req, Model(req[0][:6]),
                                   {"flat":[v for v, _ in rows[:n]], "phydb115":[v for v, _ in native[:n]]},
                                   [sheet for _, sheet in rows[:n]], []))
    return {"synthetic":history, "beam":repeat}


def prepare_frames(history, verifier, output, namespaced=False):
    metadata = {}
    for name, chains in history.items():
        with (output / f"{name}-evidence.bin").open("xb") as out:
            for chain in chains:
                root = ZERO
                for index, request in enumerate(chain.requests):
                    parent = root
                    root, compressed, raw_size = verifier.publish(chain.model, index, parent, request)
                    if "flat" in chain.pinned:
                        require(root == chain.pinned["flat"][index], "binary frame differs from archived root")
                    chain.frames.append((root, compressed, raw_size))
                    out.write(UUID(chain.model_id).bytes + struct.pack(">II", index, len(compressed)))
                    out.write(compressed)
                group = metadata.setdefault(name,{}) if namespaced else metadata
                group[chain.model_id] = {"size":len(chain.frames), "flat_head":root.hex(),
                                            "model_hash":chain.model.digest.hex()}
    write_json(output / "fixture-heads.json", metadata)


def negative_binary(input_case, verifier):
    original, value, _ = input_case.frames[0]
    raw = bytearray(zlib.decompress(value))
    # Rebind a malformed first certificate to a new external commitment.
    k, nr, _ = struct.unpack_from("<qqq", raw, 64)
    first_kind = 64 + 24 + 8 * (k + 2 * nr) + 8
    struct.pack_into("<q", raw, first_kind, 99)
    root = verifier.root(input_case.model, 0, ZERO, raw[64:])
    raw[:32] = root
    checks = {
        "wrong_root": (value, bytes.fromhex("ab"*32), "trusted root"),
        "invalid_math_with_recomputed_root": (zlib.compress(raw,1), root, "mathematical certificate rejected"),
        "trailing_compressed_data": (value + b"x", original, "invalid packed frame"),
    }
    for name, (frame, expected, message) in checks.items():
        try:
            verifier.check(input_case.model, 0, frame, expected, query_index=0)
        except ValueError as error:
            require(message in str(error), f"{name}: wrong negative result ({error})")
        else:
            raise AssertionError(f"{name} accepted")
    return dict.fromkeys(checks, True)


def write_csv(path, rows):
    with path.open("x", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, LOG)
        writer.writeheader()
        writer.writerows(rows)


def row(system, work, turn, role, elapsed, **values):
    return dict(phase=system.phase, workload=work, round=turn, backend=system.name,
                role=role, latency_ms=elapsed, **values)


def stats_for(rows):
    return {name:distribution([r["latency_ms"] for r in rows if r["role"] == name])
            for name in sorted({r["role"] for r in rows})}


def pss(pid):
    try:
        data = Path(f"/proc/{pid}/smaps_rollup").read_bytes()
        return next(int(line.split()[1]) for line in data.splitlines() if line.startswith(b"Pss:"))
    except (OSError, StopIteration):
        return None


class Memory:
    def __init__(self, pid):
        self.pid = pid
        self.stop = threading.Event()
        self.samples = []

    def sample(self):
        try:
            children = Path(f"/proc/{self.pid}/task/{self.pid}/children").read_text().split()
        except OSError:
            children = []
        server = [pss(pid) for pid in (self.pid, *map(int, children))]
        self.samples.append({"seconds":time.monotonic(), "client_pss_kib":pss(os.getpid()),
                             "server_pss_kib":sum(filter(None,server)) if server[0] is not None else None})

    def __enter__(self):
        def monitor():
            while not self.stop.wait(1):
                self.sample()
        self.sample()
        self.thread = threading.Thread(target=monitor)
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join()
        self.sample()

    def summary(self):
        return {"samples":self.samples,
                "peak_client_pss_kib": max(r["client_pss_kib"] or 0 for r in self.samples),
                "peak_server_pss_kib": max(r["server_pss_kib"] or 0 for r in self.samples)}


def timing_delta(after, before):
    return {k:after[k] - before[k] for k in before}


def native_check(system, client, chains, observed):
    if system.name == "immudb":
        # The application captures this digest while the local publisher is trusted.
        # Seed the SDK's independent persistent state and authenticate every requested key.
        pinned = client.state()
        require(pinned["tx"] == sum(len(h.requests) for h in chains), "wrong immudb transaction count")
        client.call(7, b"", json.dumps(pinned).encode())
        start = time.perf_counter_ns()
        per_entry = []
        for chain in chains:
            for i, item in enumerate(chain.frames):
                ms, actual = measure(lambda:client.get(chain.model_id, i, verified=True))
                require(actual == item[1], "immudb verified value differs from original")
                per_entry.append((chain.model_id,i,ms))
        elapsed = (time.perf_counter_ns() - start) / 1e6
        require(client.state() == pinned, "immudb tip changed during native audit")
        return {"passed":True, "ms":elapsed, "entries":len(per_entry), "pinned_tip":pinned}, per_entry
    if system.gauss:
        stages = {}
        for function in ("ledger_hist_check", "ledger_gchain_check"):
            ms, result = measure(lambda:client.conn.execute(
                f"SELECT pg_catalog.{function}('bench','history')").fetchone()[0])
            require(result, f"openGauss {function} rejected the history")
            stages[function] = {"ms":ms, "passed":result}
        return stages, []
    require(observed == client.state(), "plain PostgreSQL row count changed")
    return {"supported_native_ledger_proof": False}, []


def storage(system, chains, workload, turn, output):
    logs = []
    with system.open("serial") as client, Memory(system.pid) as memory:
        before = system.accounting(client)
        pos = system.position(client, checkpoint=True)
        count = 0
        for chain in chains:
            model = chain.model_id
            for i, (root, data, raw_size) in enumerate(chain.frames):
                ms, _ = measure(lambda:client.put(model,i,data))
                logs.append(row(system,workload,turn,"write",ms, model=model,version=i,root=root.hex(),
                                logical_bytes=raw_size,compressed_bytes=len(data),case=chain.regimes[i]))
                count += 1
        after_pos = system.position(client)
        for chain in chains:
            model = chain.model_id
            for i, (root, data, _) in enumerate(chain.frames):
                ms, received = measure(lambda:client.get(model,i))
                require(received == data, "native storage roundtrip changed bytes")
                logs.append(row(system,workload,turn,"read",ms,model=model,version=i,root=root.hex()))
        after = system.accounting(client)
        native, per_entry = native_check(system, client, chains, count)
    rows_native = [dict(row(system,workload,turn,"verified_get",ms,model=model,version=i),phase="B")
                   for model,i,ms in per_entry]
    if system.gauss:
        rows_native.extend(dict(row(system,workload,turn,name,entry["ms"]),phase="B")
                           for name,entry in native.items())
    write_csv(output, [*logs, *rows_native])
    ms = sum(r["latency_ms"] for r in logs if r["role"] == "write")
    return {"versions":count,"requests":stats_for(logs),"write_versions_s":1000*count/ms,
            "before":before,"after":after,"write_cost":timing_delta(after_pos,pos),
            "native_integrity":native,"memory":memory.summary()}


def audit(system, client, verifier, chain, roots, cache_size=256):
    target = roots[-1]
    if not system.blob:
        if system.name == "phydb115":
            n, = client.execute("SELECT phydb_evidence.audit(%s,%s,0)", (chain.model_id,target)).fetchone()
            return {"versions":n}
        fn = "audit" if cache_size else "audit_nocache"
        n, checks, hits = client.execute(f"SELECT * FROM bench_strong.{fn}(%s,%s,0,true)",
                                         (chain.model_id,target)).fetchone()
        return {"versions":n, "contexts_checked":checks, "cache_hits":hits}
    cache = AuditCache(cache_size)
    for stop in range(len(roots) - 1, -1, -BATCH):
        indices = range(stop,max(-1,stop-BATCH),-1)
        for i, payload in zip(indices,client.many(chain.model_id,indices)):
            target, _ = verifier.check(chain.model,i,payload,target,cache)
    require(target == ZERO, "authentication did not reach pinned genesis")
    return {"versions":len(roots),"contexts_checked":cache.checks,"proofs_checked":cache.packets,
            "cache_hits":cache.hits}


def fixed(system, verifier, chains, name, turn, output):
    logs, audits = [], []
    with system.open("serial") as client, Memory(system.pid) as memory:
        before = system.accounting(client)
        begin = system.position(client, checkpoint=True)
        references = []
        for chain in chains:
            model_id, model = chain.model_id, chain.model
            roots, root = [], ZERO
            for index,args in enumerate(chain.requests):
                ms,(root,raw,compressed) = measure(lambda:system.publish(
                    client,verifier,model,model_id,index,root,args))
                pin = chain.pinned.get(system.name) if system.name == "phydb115" else (
                    chain.pinned.get("flat") or [entry[0] for entry in chain.frames])
                if pin is not None:
                    require(root == pin[index], "published commitment differs from trusted/reference history")
                roots.append(root)
                logs.append(row(system,name,turn,"publish",ms,model=model_id,version=index,root=root.hex(),
                                logical_bytes=raw,compressed_bytes=compressed,case=chain.regimes[index],
                                proof_cache_hit=verifier.local.publish_reused if system.blob else None))
            references.append((chain,roots))
        end = system.position(client)
        after = system.accounting(client)
        for chain,roots in references:
            for index,root in enumerate(roots):
                args = chain.requests[index]
                qi = index % (1 + len(args[6]) // chain.model.n)
                ms,result = measure(lambda:system.historical(
                    client,verifier,chain.model,chain.model_id,index,root,qi))
                objective, *ranks = result
                if objective != -1:
                    lower = args[6][(qi-1)*chain.model.n:qi*chain.model.n] if qi else args[4]
                    upper = args[7][(qi-1)*chain.model.n:qi*chain.model.n] if qi else args[5]
                    require(witness_cost([*args[:4],lower,upper],ranks) == objective,
                            "historical result disagrees with witness")
                logs.append(row(system,name,turn,"history",ms,model=chain.model_id,version=index,
                                objective=objective,root=root.hex(),case=chain.regimes[index],
                                proof_cache_hit=verifier.local.read_reused if system.blob else None))
        for limit in ([256,0] if name == "beam" and system.name != "phydb115" else [256]):
            for chain,roots in references:
                ms,observed = measure(lambda:audit(system,client,verifier,chain,roots,limit))
                require(observed["versions"] == len(roots),"wrong number of audited versions")
                audits.append({"model":chain.model_id,"ms":ms,"cache_limit_requested":limit,
                               "trusted_head":roots[-1].hex(),"earliest":0,**observed})
    write_csv(output, [*logs, *(row(system,name,turn,"audit",entry["ms"],
                                  model=entry["model"],root=entry["trusted_head"],
                                  case=str(entry["cache_limit_requested"])) for entry in audits)])
    written = [r for r in logs if r["role"] == "publish"]
    return {"versions":len(written),"publish_versions_s":1000*len(written)/sum(r["latency_ms"] for r in written),
            "requests":stats_for(logs),"audits":audits,"before":before,"after":after,
            "write_cost":timing_delta(end,begin),"memory":memory.summary(),
            "objectives":[[r["model"],r["version"],r["objective"]] for r in logs if r["role"] == "history"]}


def mixed(system, verifier, scenarios, turn, seconds, output):
    cases = [[*s.query,*s.restricted] for s in scenarios]
    models = [Model(s.query) for s in scenarios]
    require(len({m.digest for m in models}) == 1,"mixed benchmark models differ")
    model_ids = [str(uuid5(NAMESPACE_URL, f"phydb-external-final-mixed/{i}")) for i in range(2)]
    initial = 32
    histories = [[],[]]
    with system.open("control") as admin:
        for worker, model_id in enumerate(model_ids):
            root = ZERO
            for i in range(initial):
                case = (i+worker) % len(cases)
                root,_,_ = system.publish(admin,verifier,models[case],model_id,i,root,cases[case])
                histories[worker].append((root,case))
        marker = system.position(admin, checkpoint=True)
        before = system.accounting(admin)

        started = []
        barrier = threading.Barrier(9, action=lambda:started.append(time.monotonic()+0.2))
        stop = threading.Event()
        workers = layout(8)

        def execute(role, worker):
            logs, step, slot, missed = [], 0, 0, 0
            try:
                with system.open(f"{role}-{worker}") as client:
                    barrier.wait(timeout=45)
                    start = started[0]
                    end, interval = start+seconds, 1/RATES[role]
                    while not stop.is_set():
                        planned = start + slot*interval
                        if planned >= end or stop.wait(max(0,planned-time.monotonic())):
                            break
                        now = time.monotonic()
                        if now >= end:
                            break
                        actual = max(slot,int((now-start)/interval))
                        missed += actual-slot
                        slot = actual
                        planned = start+slot*interval
                        clock = time.perf_counter_ns()
                        fields = {"client":worker,"started_s":now-start,"late_ms":max(0,now-planned)*1000}
                        if role == "solve":
                            case = (worker+step) % len(cases)
                            model, scenario = models[case], scenarios[case]
                            result, _ = system.solve(client,verifier,model,scenario.query)
                            require(result[0] == scenario.expected[0] ==
                                    witness_cost(scenario.query,result[1:]),"mixed solve differs")
                            fields["objective"] = result[0]
                        elif role == "history":
                            index, qi = (step*17) % initial, step%2
                            root,case = histories[worker][index]
                            scenario = scenarios[case]
                            result = system.historical(client,verifier,models[case],
                                                       model_ids[worker],index,root,qi)
                            query = scenario.query if not qi else [*scenario.query[:4],*scenario.restricted]
                            require(result[0] == scenario.expected[qi] ==
                                    witness_cost(query,result[1:]),"mixed history differs")
                            fields.update(model=model_ids[worker], version=index, objective=result[0],
                                          root=root.hex(),
                                          proof_cache_hit=verifier.local.read_reused if system.blob else None)
                        else:
                            case = (step*3+worker*5+1) % len(cases)
                            index, parent = len(histories[worker]), histories[worker][-1][0]
                            root,raw,compressed = system.publish(client,verifier,models[case],
                                                                 model_ids[worker],index,parent,cases[case])
                            histories[worker].append((root,case))
                            fields.update(model=model_ids[worker],version=index,root=root.hex(),
                                          logical_bytes=raw,compressed_bytes=compressed,
                                          proof_cache_hit=verifier.local.publish_reused if system.blob else None)
                        elapsed = (time.perf_counter_ns()-clock)/1e6
                        logs.append(row(system,"mixed",turn,role,elapsed,case=scenarios[case].sheet,**fields))
                        step += 1
                        slot += 1
                    return logs,missed
            except BaseException:
                stop.set()
                barrier.abort()
                raise

        with Memory(system.pid) as memory, ThreadPoolExecutor(8) as pool:
            jobs = [pool.submit(execute,*w) for w in workers]
            try:
                barrier.wait(timeout=45)
            except threading.BrokenBarrierError:
                for job in jobs:
                    job.result()
                raise
            completed = [job.result() for job in jobs]
        end_pos = system.position(admin)
        after = system.accounting(admin)
        audits = []
        for i, hist in enumerate(histories):
            chain = HistoryInput("mixed", model_ids[i], [], models[0], {}, [], [])
            ms, result = measure(lambda:audit(system,admin,verifier,chain,[r for r,_ in hist]))
            require(result["versions"] == len(hist),"mixed audit incomplete")
            audits.append({"model":model_ids[i],"ms":ms,"trusted_head":hist[-1][0].hex(),**result})
    logs = [entry for rows,_ in completed for entry in rows]
    write_csv(output, [*logs, *(row(system,"mixed",turn,"audit",entry["ms"],
                                  model=entry["model"],root=entry["trusted_head"]) for entry in audits)])
    return {"requests":stats_for(logs),"audits":audits,"before":before,"after":after,
            "planned_s":seconds,"preseed_versions_per_model":initial,
            "missed_slots":dict(zip((f"{r}-{w}" for r,w in workers),(n for _,n in completed))),
            "memory":memory.summary(),"write_cost":timing_delta(end_pos,marker)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("repo","out","runtime","core","states"):
        parser.add_argument("--"+field,type=Path,required=True)
    parser.add_argument("--tag",required=True)
    parser.add_argument("--smoke",action="store_true")
    args = parser.parse_args()
    require(args.tag.isalnum() and len(args.tag)<=10 and args.tag.islower(),"invalid run tag")
    out = args.out
    scenarios = phy_scenarios(json.loads((args.repo/"integration-logs/real-phy/measurements.json").read_bytes()))
    history = workloads(args.repo,scenarios,args.smoke)
    verifier = Verifier(args.core)
    prepare_frames(history,verifier,out)
    write_json(out/"binary-rejection.json",negative_binary(history["synthetic"][0],verifier))
    bridge = ImmuBridge(args.runtime,args.states)
    result = {"rounds_requested":1 if args.smoke else 3,"smoke":args.smoke,
              "system":{"python":platform.python_version(),"uname":list(platform.uname()),
                        "logical_cpus":os.cpu_count(),"core_sha256":sha256(args.core.read_bytes()).hexdigest(),
                        "verifier_library":str(args.core),
                        "libpq":__import__("psycopg").pq.version()},
              "rounds":[]}
    original=list(ARMS)
    Random(16783).shuffle(original)
    for turn in range(result["rounds_requested"]):
        cycle = (original, original[::-1], original[2:] + original[:2])[turn]
        group={"order":cycle,"runs":[]}
        result["rounds"].append(group)
        objectives={}
        for phase, name in (("A","synthetic"),("A","beam"),("C","synthetic"),("C","mixed"),("C","beam")):
            for backend in cycle:
                if phase=="A" and backend not in STORAGE_ARMS:
                    continue
                verifier.reset()
                db=f"{args.tag}{turn}{phase.lower()}{name[0]}{ARMS.index(backend)}"
                system=System(backend,db,phase,args.runtime,bridge,args.repo)
                point={"phase":phase,"workload":name,"backend":backend,"db":db,**system.settings()}
                print(f"start round={turn + 1} phase={phase} workload={name} backend={backend}",flush=True)
                path=out/f"{db}.csv"
                if phase=="A":
                    point.update(storage(system,history[name],name,turn+1,path))
                elif name=="mixed":
                    point.update(mixed(system,verifier,scenarios,turn+1,2 if args.smoke else 30,path))
                else:
                    point.update(fixed(system,verifier,history[name],name,turn+1,path))
                    values=point.pop("objectives")
                    require(values==objectives.setdefault(name,values),"historical objectives diverged across backends")
                group["runs"].append(point)
                write_json(out/"runs.json",result)
                print(f"done  round={turn + 1} phase={phase} workload={name} backend={backend}",flush=True)


if __name__ == "__main__":
    main()
