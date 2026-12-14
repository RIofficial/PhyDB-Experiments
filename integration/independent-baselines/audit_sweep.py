"""Control audit reuse while holding models, version counts, and box dimensions fixed."""
import argparse
import json
from pathlib import Path
from random import Random

from checkpoint_audit import require
from external_backends import ARMS, ImmuBridge, System
from final_compare import HistoryInput, audit, prepare_frames, row, write_csv
from physical_binary import Model, Verifier, ZERO
from run import measure, write_json
from workloads import vectors

RATES = (1,9,37)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("repo","out","runtime","core","states"):
        parser.add_argument("--"+field,type=Path,required=True)
    parser.add_argument("--tag",required=True)
    args=parser.parse_args()
    require(args.tag.isalnum() and args.tag.islower() and len(args.tag)<=10,"invalid run tag")
    cases=json.loads((args.repo/"integration-logs/gate5/history-inputs.json").read_bytes())
    require(len(cases)==6 and all(len(case["versions"])==37 for case in cases),
            "expected six 37-version histories")
    workloads={}
    for rate in RATES:
        histories=[]
        for case in cases:
            baseline=vectors(case,0)
            requests=[]
            for i in range(37):
                request=baseline.copy()
                request[2]=[cost+(i%rate) for cost in baseline[2]]
                requests.append(request)
            histories.append(HistoryInput(f"sweep{rate}",case["id"],requests,Model(baseline[:6]),
                                          {},["reuse_sweep"]*37,[]))
        workloads[f"sweep{rate}"]=histories
    verifier=Verifier(args.core)
    prepare_frames(workloads,verifier,args.out,namespaced=True)
    bridge=ImmuBridge(args.runtime,args.states)
    order=list(ARMS)
    Random(19954).shuffle(order)
    rounds=[]
    for turn, order_now in enumerate((order,order[::-1],order[2:]+order[:2]),1):
        group={"order":order_now,"runs":[]}
        rounds.append(group)
        for rate in RATES[turn-1:]+RATES[:turn-1]:
            name=f"sweep{rate}"
            for backend in order_now:
                verifier.reset()
                db=f"{args.tag}{turn}{rate}{ARMS.index(backend)}"
                system=System(backend,db,"C",args.runtime,bridge,args.repo)
                measurements=[]
                logs=[]
                with system.open("sweep") as client:
                    for chain in workloads[name]:
                        root=ZERO
                        every_root=[]
                        for i,request in enumerate(chain.requests):
                            ms,(root,raw,compressed)=measure(lambda:system.publish(
                                client,verifier,chain.model,chain.model_id,i,root,request))
                            if backend!="phydb115":
                                require(root==chain.frames[i][0],"sweep proof or commitment differs")
                            every_root.append(root)
                            logs.append(row(system,name,turn,"publish",ms,model=chain.model_id,
                                            version=i,root=root.hex(),logical_bytes=raw,
                                            compressed_bytes=compressed))
                        ms,val=measure(lambda:audit(system,client,verifier,chain,every_root))
                        require(val["versions"]==37,"sweep audit was incomplete")
                        if backend!="phydb115":
                            require(val["contexts_checked"]==rate and val["cache_hits"]==37-rate,
                                    "sweep did not produce the planned context reuse")
                        measurements.append({"ms":ms,"model":chain.model_id,
                                             "trusted_head":root.hex(),**val})
                        logs.append(row(system,name,turn,"audit",ms, model=chain.model_id,root=root.hex()))
                write_csv(args.out/f"{db}.csv",logs)
                group["runs"].append({"backend":backend,"db":db,"distinct_contexts_per_model":rate,
                                      "versions":222,"audits":measurements})
                write_json(args.out/"sweep-runs.json",rounds)
                print(f"round={turn} {name} {backend} audit_ms={sum(m['ms'] for m in measurements):.3f}",
                      flush=True)


if __name__=="__main__":
    main()
