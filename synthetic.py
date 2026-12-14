"""Recreate the deterministic 222-version input without a database."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from integration.benchmark.workloads import history_cases

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", type=Path, help="Create a new input JSON file")
    args = parser.parse_args()
    cases = list(history_cases())
    counts = Counter(v["regime"] for m in cases for v in m["versions"])
    if len(cases) != 6 or sum(counts.values()) != 222 or counts["genesis"] != 6:
        raise RuntimeError("Unexpected history shape")
    data = (json.dumps(cases, ensure_ascii=False, indent=2) + "\n").encode()
    if sha256(data).hexdigest() != "3e64112d0322fd996247125557120ecdeb6357172d13137f4d30bc3bc2933def":
        raise RuntimeError("Synthetic fixture differs from the original input")
    if args.write:
        args.write.parent.mkdir(parents=True, exist_ok=True)
        with args.write.open("xb") as output:
            output.write(data)
    print("Models", len(cases), "versions", sum(counts.values()))
    print(dict(counts))
    print("SHA256", sha256(data).hexdigest())
