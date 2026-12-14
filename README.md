# PhyDB Experiments

Workloads and evaluation tools for [PhyDB](https://github.com/RIofficial/PhyDB). The solver and the server live in the application repository. [ENGINE_COMMIT](ENGINE_COMMIT) pins the exact source revision used to assemble an experiment tree.

**中文说明**　本仓库只发布实验代码。软件、桌面端和服务端在 [PhyDB](https://github.com/RIofficial/PhyDB)。确定性合成输入可直接生成。实测任务需自行取得对应数据集，历史回放还需要原实验的请求顺序和可信根。请在独立的测试环境中运行。

## Generate a workload without installing the server

From a Git clone of this repository, run `python3 synthetic.py` with Python 3.10 or newer. The generator uses the standard library and checks the SHA-256 digest against the original history input. Two topologies, three replicas and 37 versions per model yield 222 publications. Each model starts with a genesis version and cycles through unchanged, local, uniform shift and global random updates.

## Prepare a reproducible tree

Use Linux x86-64 as an unprivileged user. Start in the directory containing both clones. The scripts expect the original relative paths so the preparation step exports tracked files from both repositories into a new directory, validates the engine manifest and leaves both checkouts untouched. Use Git clones with the pinned revision available.

```sh
git clone https://github.com/RIofficial/PhyDB.git
git clone https://github.com/RIofficial/PhyDB-Experiments.git
cd PhyDB-Experiments
export PHYDB_TREE="$PWD/work"
python3 prepare.py ../PhyDB "$PHYDB_TREE"
python3 synthetic.py --write "$PHYDB_TREE/integration-logs/gate5/history-inputs.json"
python3 -m venv .venv
export GATE5_PYTHON="$PWD/.venv/bin/python"
"$GATE5_PYTHON" -m pip install -r integration/benchmark/requirements.txt
cd "$PHYDB_TREE"
```

## Run a small database check

Build the [application engine](https://github.com/RIofficial/PhyDB#build-the-engine) against an isolated, relocatable PostgreSQL 18.7 installation. The prefix below must contain `install-pg/bin/pg_config`, PGXS, and `install-core/lib/libphydb_core.so.1`. Both extensions must already be installed. The build script clones the installation, rebuilds the extensions in a disposable workspace and records binary hashes.

```bash
set -eo pipefail
export BASE_PREFIX="$HOME/phydb-prefix"
export PHYDB_RESULTS="$HOME/phydb-results"
mkdir -p "$PHYDB_RESULTS"
PHYDB_WORKSPACE=$(bash integration/release/build.sh "$BASE_PREFIX" | awk '/^Release workspace /{print $3}')
export PHYDB_WORKSPACE
test -f "$PHYDB_WORKSPACE/release-binaries.sha256"
bash integration/vldb-supplement/run.sh smoke scale --smoke
```

The two synthetic histories each reach 10, 20 and 50 versions. The driver checks durability settings, verifies chain lengths against trusted roots and compares the final historical answer with an independent expectation. Inspect `$PHYDB_RESULTS/VLDB-supplement/smoke/scale-results.json`. Each rerun needs a fresh tag. The full scale run uses 1,000, 10,000 and 100,000 versions. Its restart check expects 100,000 versions.

## Measurement inputs and baselines

| Task | Code | Required inputs |
| --- | --- | --- |
| Indoor 60 GHz | [prepare.py](integration/real-phy/prepare.py) | Workbook from the [pinned measurement repository](https://github.com/72784/MMWAVE-Dataset/tree/cdca9c734dff4173117f6ec54ef11f4ee36167e3) |
| Outdoor 60 GHz | [mmwave_study.py](integration/performance/mmwave_study.py) | [Multipath measurements](https://doi.org/10.5281/zenodo.21109349) and the direction model implemented in the driver |
| Cross-task verification | [r07](integration/r07), [r08](integration/r08), [external comparison](integration/external-comparison) | Task-specific measurement archives and solver dependencies |
| Full and compressed snapshots | [benchmark](integration/benchmark), [strong baselines](integration/strong-baselines) | Generated histories and, for replay, trusted reference roots |
| Mixed clients and tail latency | [server study](integration/server-study), [tail study](integration/tail-study), [diagnostics](diagnostics) | Disposable clusters, archived traces for forensic tools |
| immudb and openGauss Ledger | [deployment](integration/independent-baselines/README.md), [protocol](integration/independent-baselines/FINAL.md) | Independent services, Go SDK, historical pins and request order |
| Transfer, ablations and scale | [supplement](integration/vldb-supplement) | Synthetic scale fixture or held-out indoor maps |

For the measured transfer and ablation smoke test, set `WORKBOOK` to the downloaded indoor workbook and run from the prepared tree

```bash
"$GATE5_PYTHON" -m pip install openpyxl
"$GATE5_PYTHON" integration/real-phy/prepare.py "$WORKBOOK" integration-logs/real-phy/measurements.json
bash integration/vldb-supplement/run.sh mech-smoke mechanisms --smoke
```

The independent database comparison separates storage operations, native ledger checks and full mathematical certification. The exact historical replay in `final_compare.py` also needs `integration-logs/strong-baselines/strong-serial/runs.json` and the paired request traces in `integration-logs/server-study/soak-logs`. It checks the original order and pinned roots. The standalone synthetic check and scale smoke test do not read those archives.

Historic gate procedures describe prior build layouts and may require additional system packages, earlier binaries or collected traces. Only run cluster, recovery and diagnostic scripts in a dedicated environment. Raw measurement files, private configurations, original output archives and manuscripts are excluded from this repository.

## License

PhyDB experiment code is distributed under [Apache-2.0](LICENSE). Other projects and datasets retain their own licenses.
