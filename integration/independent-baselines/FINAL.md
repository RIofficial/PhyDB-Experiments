> Historical procedure. Start with the repository README for the split source layout, environment variables and input requirements.

# Final independent database comparison

This study extends the deployment described in README.md. It preserves the source and installed binaries of PhyDB 1.15. Only benchmark clients, comparator schemas, and orchestration are added.

## Run on the E: benchmark environment

Use the existing PhyDB-Bench WSL distribution as phydbdev. The official immudb v1.9.7 source and the deployed openGauss 6.0.1 instance must be present. Start both using the existing start.sh entry point, then execute these commands serially from the repository root. Choose new lower-case tags for a new collection so every created database and output path is unique.

~~~bash
bash integration/independent-baselines/final-build.sh
bash integration/independent-baselines/final-run.sh finalb
bash integration/independent-baselines/final-sweep.sh fbsweep
PYTHONPATH=postgresql:integration/benchmark:integration/performance \
    ~/stage85/bench-venv-verified/bin/python integration/independent-baselines/immu_postflight.py \
    $PHYDB_RESULTS/final-finalb ~/phydb-external-runtime
python3 integration/independent-baselines/summarize_final.py \
    $PHYDB_RESULTS/final-finalb \
    $PHYDB_RESULTS/final-fbsweep
~~~

final-run.sh starts a disposable PostgreSQL 18.7 cluster with the signed-off installation prefix and validates its binary manifest. It checks the manifest again before shutdown. The benchmark uses the frozen shared library already installed in the prefix for the common trusted external verifier. Within Python, ctypes calls the existing sized ABI directly. The official immudb Go SDK runs as a C-shared client library with binary arguments, through local gRPC. openGauss uses psycopg's extended protocol and binary bytea results. JSON is used for fixture metadata and logging outside the request measurements. The fixture files containing actual evidence use binary framing.

## Measurement boundaries

- Layer A stores a byte-identical pre-generated zlib snapshot in each available engine. The PostgreSQL A arm is a heap snapshot table. The openGauss arm still pays the native ledger update cost. The PhyDB API couples publication and certification, so A does not assign a timing to PhyDB.
- Layer B uses the official immudb SDK with the trusted transaction state pinned after the local publish stage. All selected keys have inclusion and consistency proofs checked. The openGauss arm uses both native ledger checks. These outputs remain under their native trust models. The SQL snapshot has no native ledger proof and PhyDB's public integrity audit is measured in C.
- Layer C certifies all base and restricted results at publication. Both external arms may reuse a previously solved and verified packet bundle for identical model, cost, and bounds. A historical lookup reads and hashes evidence against the caller's version pin before using any cached mathematical result. Audit starts at a trusted head and verifies the full retained parent chain, with a fresh bounded cache and batched retrieval. The caches live in the trusted client and are reset per isolated arm. PostgreSQL's compressed snapshot remains a separate, in-server implementation and supports both proof references and per-audit mathematical reuse.
- Fixed serial replay verifies historical objective values across all arms. Witness checking is outside the historical request timer in the fixed replay. Mixed timing includes the common witness check. The mixed history clients query the fixed 32-version warm prefix while publishers append, giving all backends the same access sequence independently of publication speed. The role rates remain 5, 2, and 1 requests/s per solve, history, and publish client.
- The sweep uses six identical model structures across policies with 37 versions in each history. For each model it cycles 1, 9, or 37 absolute cost offsets while keeping topology and box dimensions fixed. All models are republished in fresh databases and audited after publication. This varies the number of certificate contexts at a fixed chain length.

The logical trust comparison uses one writer for each model. The external clients pin heads and use append-only version keys enforced by an immudb precondition or SQL uniqueness. It does not exercise signed pruning or concurrent writes to the same model. It does not substitute a native ledger hash check for proof verification. Process PSS is sampled and storage counters are labeled by engine. The postflight check uses the SDK to flush indexes of the benchmark databases synchronously and confirms each immutable transaction tip stays fixed. SQL WAL LSN growth and immudb file growth have separate columns.

The benchmark records output CSVs, short run logs, trusted heads, full binary evidence for fixed workloads, native integrity results, and the original settings. Use new E: output directories for reruns and preserve the original release evidence.
