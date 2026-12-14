> Historical procedure. Start with the repository README for the split source layout, environment variables and input requirements.

# Independent database baselines on E:

The deployment uses the existing Ubuntu 22.04 WSL distribution `PhyDB-Bench` as user `phydbdev`. Its virtual disk is under `E:\Codex\workspace\phydb-bench-wsl`. The project checkout used in the scripts is `E:\Codex\workspace\phydb-tail`. Copy the shell entry points here to `E:\PhyDB-External-Baselines` to keep the recorded paths. Runtime files remain in `~/phydb-external-runtime` on ext4, while result files are in `$PHYDB_RESULTS`.

## Install and start

1. Clone the official immudb source at tag `v1.9.7` to `~/phydb-immudb-v1.9.7`. Run `build-immudb.sh`. The observed revision was `6ac516b2236607f3afdfbd1cff7d0cb86f1cf1a9`. Build the replay client against the same SDK from that checkout.

   ```bash
   cd ~/phydb-immudb-v1.9.7
   cp $PHYDB_TREE/integration/independent-baselines/immu-replay.go ~/phydb-external-runtime/immu-replay.go
   go build -mod=readonly -o ~/phydb-external-runtime/bin/immu-replay ~/phydb-external-runtime/immu-replay.go
   ```

2. Place the Ubuntu 22.04 openGauss package from the official PPA in `downloads/opengauss_6.0.0_amd64.deb`. Run `extract-opengauss.sh`, `stage-opengauss.sh` and `gauss-deps.sh` from WSL. The extraction script checks the package hash. The actual server is openGauss 6.0.1 build `e27495c8`.
3. Run `bash $PHYDB_TREE/integration/independent-baselines/start.sh`. On a fresh openGauss cluster, the first SQL probe can require the initial password change. Run `gauss-first-login.sh` once in that case. It updates the private credential and restarts the startup checks. Subsequent starts use `start.sh` directly.
4. The immudb service uses loopback port 55602 with synchronized writes. openGauss uses port 55603 and the private Unix socket at `~/phydb-external-runtime/gauss-socket`. Service credentials and the immudb client's trusted state stay in the runtime directory.

The public source linked by the GlassDB paper contains its QLDB and LedgerDB experimental baselines. Native GlassDB deployment requires the corresponding implementation or a runnable release.

## Reproduce the pinned workload

The deployed fixture includes two models and 3,602 physical snapshots from the stopped reference PostgreSQL data directory used in the original endurance experiment. The original data directory is cloned before export. To regenerate the transport in a fresh output directory, use the frozen core and the original trusted root record.

```bash
cd $PHYDB_TREE
fixture=$PHYDB_RESULTS/fixture
mkdir -p "$fixture"
bash integration/independent-baselines/export-input.sh "$fixture"
PYTHONPATH=postgresql ~/stage85/bench-venv-verified/bin/python \
    integration/independent-baselines/fixture.py "$fixture" "$fixture/versions.jsonl" \
    ~/stage85/install-core/lib/libphydb_core.so.1 \
    integration-logs/server-study/soak-logs/r08-endurance-0-snapshot/run/soak-results.json \
    --pack "$fixture/transport.bin"
```

On clean isolated instances, create the results directory and run `run-immudb.sh` and `run-opengauss.sh` serially. Keep the existing benchmark databases and output directory when setting up a new collection. The immudb client expects an empty database. The openGauss runner creates a new `phydb_external` blockchain schema. Each runner records individual requests and exports the losslessly decoded readback. Use `verify.sh` for the common certificate and root audit. Check that SHA-256 agrees across the readback from both database servers and the original `fixture/versions.jsonl`.

The clients run the same serialized evidence through each database's native local interfaces. Native proofs and ledger consistency checks are reported separately from the common physical certificate verification. Deployment logs and the Chinese results summary are under `E:\PhyDB-External-Baselines`.
