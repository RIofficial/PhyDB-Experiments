"""Replay the pinned history into an openGauss blockchain table."""
import argparse
import csv
import json
from pathlib import Path
from struct import Struct
from time import perf_counter
import zlib

import psycopg

HEADER = Struct(">HI")
VERSION_COUNT = 3602
SCHEMA = "phydb_external"
TABLE = "history"


def read_transport(path):
    with path.open("rb") as source:
        while header := source.read(HEADER.size):
            key_size, payload_size = HEADER.unpack(header)
            if not (0 < key_size <= 256 and 0 < payload_size <= 4 << 20):
                raise ValueError("Invalid transport frame")
            key = source.read(key_size)
            payload = source.read(payload_size)
            if len(key) != key_size or len(payload) != payload_size:
                raise ValueError("Truncated transport frame")
            yield key.decode("ascii"), payload


def relation_bytes(cursor):
    cursor.execute("""
        select n.nspname || '.' || c.relname, pg_total_relation_size(c.oid)
        from pg_class as c join pg_namespace as n on n.oid = c.relnamespace
        where (n.nspname = 'phydb_external' and c.relname = 'history')
           or (n.nspname = 'blockchain' and c.relname = 'phydb_external_history_hist')
           or (n.nspname = 'pg_catalog' and c.relname = 'gs_global_chain')
        order by 1
    """)
    return dict(cursor.fetchall())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("results", type=Path)
    parser.add_argument("socket", type=Path)
    args = parser.parse_args()
    rows = list(read_transport(args.fixture / "transport.bin"))
    if len(rows) != VERSION_COUNT or len({key for key, _ in rows}) != VERSION_COUNT:
        raise ValueError("Unexpected transport fixture count")
    with psycopg.connect(
        host=str(args.socket), port=55603, dbname="postgres", user="phydbdev",
        autocommit=True, prepare_threshold=None, cursor_factory=psycopg.ClientCursor,
    ) as connection, connection.cursor() as cursor, (
        args.results / "opengauss-requests.csv"
    ).open("x", newline="") as metrics:
        cursor.execute("select version()")
        version = cursor.fetchone()[0]
        settings = {}
        for setting in ("fsync", "synchronous_commit", "full_page_writes"):
            cursor.execute("show " + setting)
            settings[setting] = cursor.fetchone()[0]
            if settings[setting] != "on":
                raise RuntimeError(f"Expected {setting}=on")
        cursor.execute("create schema phydb_external with blockchain")
        cursor.execute("""
            create table phydb_external.history (
                version_key varchar(256) primary key, payload bytea not null
            )
        """)
        before = relation_bytes(cursor)
        if len(before) != 3:
            raise RuntimeError(f"Missing ledger relations: {before}")
        writer = csv.writer(metrics)
        writer.writerow(("operation", "key", "ms"))
        publish_ms = retrieval_ms = 0.0
        for key, value in rows:
            start = perf_counter()
            cursor.execute(
                "insert into phydb_external.history (version_key,payload) values (%s,%s)",
                (key, value),
            )
            ms = (perf_counter() - start) * 1000
            publish_ms += ms
            writer.writerow(("ledger_insert", key, f"{ms:.6f}"))
        cursor.execute("select count(*) from phydb_external.history")
        if cursor.fetchone()[0] != VERSION_COUNT:
            raise RuntimeError("Unexpected version count in ledger")
        after = relation_bytes(cursor)
        checks = {}
        for name in ("ledger_hist_check", "ledger_gchain_check"):
            start = perf_counter()
            cursor.execute("select pg_catalog." + name + "(%s, %s)", (SCHEMA, TABLE))
            valid = cursor.fetchone()[0]
            checks[name] = {"accepted": valid, "ms": (perf_counter() - start) * 1000}
            if not valid:
                raise RuntimeError(f"{name} failed")
        with (args.results / "opengauss-actual.jsonl").open("xb") as output:
            for key, expected in rows:
                start = perf_counter()
                cursor.execute("select payload from phydb_external.history where version_key=%s",
                               (key,))
                row = cursor.fetchone()
                ms = (perf_counter() - start) * 1000
                if row is None or row[0] != expected:
                    raise RuntimeError(f"Server payload differs from fixture for {key}")
                retrieval_ms += ms
                writer.writerow(("ledger_select", key, f"{ms:.6f}"))
                output.write(zlib.decompress(row[0]))
        print(json.dumps({
            "versions": VERSION_COUNT, "version": version, "durability": settings,
            "publish_ms": publish_ms, "retrieval_ms": retrieval_ms, "native_checks": checks,
            "relations_before_bytes": before, "relations_after_bytes": after,
        }, indent=2))


if __name__ == "__main__":
    main()
