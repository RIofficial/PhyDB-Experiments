"""Measure immudb file footprints after a synchronous native index flush."""
import json
from pathlib import Path
import sys

from checkpoint_audit import require
from external_backends import ImmuBridge, raw_disk
from run import write_json


def main(out, runtime):
    result = json.loads((out/"runs.json").read_bytes())
    require(not result["smoke"] and len(result["rounds"]) == 3, "formal runs required")
    dbs = [r["db"] for g in result["rounds"] for r in g["runs"] if r["backend"] == "immudb"]
    require(len(dbs) == 15 and len(set(dbs)) == 15, "unexpected benchmark databases")
    bridge = ImmuBridge(runtime, runtime/"postflight-states")
    footprints = {}
    for db in dbs:
        path = runtime/"immu"/db
        before = raw_disk(path)
        with bridge.open(db,"index-flush") as client:
            pin = client.state()
            client.call(9)
            require(client.state() == pin, "index flush changed the transaction tip")
        after = raw_disk(path)
        for snapshot in (before,after):
            snapshot["index_file_bytes"] = sum(v for name,v in snapshot["files_bytes"].items()
                                               if name.startswith("index_"))
        footprints[db] = {"tip":pin,"before":before,"after":after}
    write_json(out/"immudb-storage-after-index-flush.json",footprints)


if __name__ == "__main__":
    main(*map(Path,sys.argv[1:]))
