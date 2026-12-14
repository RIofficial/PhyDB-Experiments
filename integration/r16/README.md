# PhyDB R16

The research branch starts at `phydb-pg18.7-evidence-1.6-rc1`. It adds the optional `phydb_evidence` 1.7 upgrade for PostgreSQL 18.7.

## Install or upgrade

Build in a separate prefix with `integration/release/build.sh BASELINE_PREFIX`, using the existing PostgreSQL and frozen native kernel. For an existing database, retain a backup and the external checkpoint pins. Install the new shared libraries and SQL files, then run:

```sql
ALTER EXTENSION phydb_evidence UPDATE TO '1.7';
```

For a new instance, create `phydb` 1.1 and create `phydb_evidence` with `VERSION '1.7'`. The upgrade preserves the Format-83 canonical encoding and hash preimages, the signed floor, existing object rows, grants on existing entry points and the transaction boundary. The existing backup provides a rollback path.

## Reproduce the study

Run as a non-root Linux user, with a PostgreSQL 18.7 frozen 1.6 build and the existing integration fixtures. Use `GATE5_PYTHON` for the benchmark environment. The source evidence histories and binaries used for the paired test must come from the same frozen artifacts. Use stopped databases for the 3,602-version comparison.

```bash
export PHYDB_EVIDENCE_PREBUILT=1 PHYDB_EVIDENCE_TEST_VERSION=1.7 PHYDB_STUDY_RELEASE=1
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1

# Confirm the unchanged kernel and generate baseline timings and WAL traces.
sha256sum -c SHA256SUMS
bash integration/r16/profile.sh "$frozen_16"
bash integration/r16/profile.sh "$frozen_16" --diagnostic-only --detail

# Use the new build for the controlled screening and the formal SQL upgrade.
bash integration/r16/screen.sh "$study" --plan single --repeats 3
bash integration/r16/screen.sh "$study" --plan combine --repeats 3 \
  --combination bounds --combination native_put+bounds \
  --combination native_put+bounds+inline --combination native_put+native_get+bounds
bash integration/r16/screen.sh "$study" --plan final --repeats 3
bash integration/gate2.sh "$study"
bash integration/gate3.sh "$study"
bash integration/performance/read-study.sh "$study" "$old_phydb_data" "$old_snapshot_data"
bash integration/r16/audit-pair.sh "$study" "$old_phydb_data" "$old_phydb_pins"
bash integration/performance/r12-study.sh "$study"

# Eighteen 30-second paired runs, then one five-minute acceptance.
bash integration/r16/mixed.sh "$study"
bash integration/server-study/soak.sh "$study" phydb17 300 8 capped r16-final
bash integration/r16/offline.sh "$study"
```

Provide `PHYDB_MMWAVE_CLUSTERS` for the outdoor replay. The existing history inputs are in `integration-logs/gate5/history-inputs.json`. Setup and topology fixtures are documented in [the unified release](../release/README.md). Profiling uses a separate temporary cluster. The detailed hash timing forces a SQL function boundary, so its totals are diagnostic. The candidate sweeps disable autovacuum uniformly in private clusters. The mixed tests use the regular release autovacuum setting and a common binary ad hoc solver across arms. The five-minute run uses the 1.7 solver.

The comparison reports medians across three rotated trials. R09 uses a snapshot commitment with predecessor proof references and belongs in its own result column. The installed 1.7 only enables native object publication and native bounds checking. Native read, alternate codec, storage and partitioning candidates are used by the screening harness.

The local report and evidence live in `integration-logs/r16/`. Collect `runs.json` and `summary.json` from each sweep into the matching subdirectory `single`, `combination` and `final-serial`. Copy `baseline-runs.json` and `profile.json.gz` from the baseline profiling run. The exporter builds raw operation and WAL CSV tables and copies the 19 raw workload runs and their summary.

```bash
python integration/r16/export.py integration-logs/r16 --prefix "$study"
```

The serial certificate export takes the stopped `data` directory printed by the final screen and the exported final `runs.json`. It independently checks the 222 candidate versions against their measured roots and confirms root parity in all three trials.
