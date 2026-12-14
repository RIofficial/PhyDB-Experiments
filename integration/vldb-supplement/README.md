# VLDB supplement for frozen PhyDB 1.15

Set `PHYDB_WORKSPACE`, `GATE5_PYTHON` and `PHYDB_RESULTS` as described in the top-level README. Run from the prepared tree. The launcher validates the prebuilt PostgreSQL 18.7 and PhyDB artifacts and creates a disposable private PostgreSQL cluster. It does not install or rebuild an extension. Use a fresh tag for each run because result directories and database names are used as immutable run identifiers.

~~~bash
bash integration/vldb-supplement/run.sh scale-final scale
bash integration/vldb-supplement/run.sh mechanisms-final mechanisms
bash integration/vldb-supplement/postflight.sh scale-final
python3 integration/vldb-supplement/report.py $PHYDB_RESULTS/VLDB-supplement
~~~

Run serially to keep other timed jobs out of the measurement windows. Smoke runs accept the extra --smoke option and use different tags. The official report expects the full run tags shown above. The release install prefix is the one used by the independent database final comparison.

## What the comparisons identify

- Local cost changes use eight held-out indoor 60 GHz measured cost inputs. Control samples retain original costs or add per-variable constants. Changed samples edit selected rows, including rows that interpolate toward other measured inputs. Each SQL trial publishes from the same genuine anchor and rolls back after objective and certificate inspection. Compare input shape after removing per-variable additive constants from the active domain. The suffix-repair ring DP tests mathematical agreement and is timed separately from actual certified publication and fresh native certificate generation.
- Publication variants change only the transfer branch or only manifest placement in their own freshly created database. The effective scratch SQL is exported. The audit-cache comparison uses a temporary copied audit on the same database, with deduplication and cache-maintenance work removed. The storage-sharing comparison bulk-loads the same authenticated object closures into identical tables with shared or per-version keys, then checks every dependency byte. It is a storage-layer experiment with COPY.
- The scale workload fixes the mathematical model, query boxes, transaction size, and durability across 1,000, 10,000 and 100,000 versions. The change-heavy history uses one cost increase at a label excluded by the old optimum, which exercises shape changes without forcing every update into an unrelated optimization problem. The caller retains each trusted commit root. The postflight restarts the generated cluster read-only and validates the final head and complete history in both databases.

The local measurement JSON is at integration-logs/real-phy/measurements.json. The report preserves each measurement boundary and local artifact links. All publication variants remain isolated from the frozen source and production installations.
