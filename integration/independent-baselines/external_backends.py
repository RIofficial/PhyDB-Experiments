"""Native database clients and accounting for the independent comparator arms."""
from contextlib import contextmanager
import ctypes as c
import json
import os
from pathlib import Path
import struct

import psycopg
from psycopg import sql

from checkpoint_audit import require
from packed_study import PACKED_PUBLISH, create_arm
from run import PUBLISH, connect, sql_certified

FRAME = struct.Struct(">HI")
STORAGE_ARMS = ("immudb", "opengauss", "pgsnapshot")
ARMS = ("phydb115", *STORAGE_ARMS)


def key(model_id, index):
    return f"p/{model_id}/{index:08}".encode("ascii")


def lsn_position(raw):
    high, low = raw.split("/")
    return (int(high, 16) << 32) + int(low, 16)


def files_below(path):
    return {str(p.relative_to(path)): p.stat().st_size for p in path.rglob("*") if p.is_file()}


def raw_disk(path):
    files = files_below(path)
    return {"database_files_bytes": sum(files.values()), "files_bytes": files}


def postgres_account(conn, namespace, ledger=False):
    filters = "n.nspname = %s"
    if ledger:
        filters += """ OR (n.nspname='blockchain' AND c.relname='bench_history_hist')
                       OR (n.nspname='pg_catalog' AND c.relname='gs_global_chain')"""
    query = f"""
        SELECT n.nspname || '.' || c.relname,
               pg_relation_size(c.oid), pg_indexes_size(c.oid), pg_total_relation_size(c.oid)
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relkind='r' AND ({filters}) ORDER BY 1
    """
    relations = {row[0]: {"heap_main_bytes": row[1], "index_main_bytes": row[2], "total_bytes": row[3]}
                 for row in conn.execute(query, (namespace,)).fetchall()}
    return {"relations": relations, **{col: sum(r[col] for r in relations.values())
                                     for col in ("heap_main_bytes", "index_main_bytes", "total_bytes")}}


class ImmuBridge:
    def __init__(self, runtime, states):
        self.directory = runtime
        self.states = states
        self.lib = c.CDLL(str(runtime / "bin/libimmu-bench.so"))
        self.lib.bridge_open.argtypes = [c.c_char_p] * 3 + [c.POINTER(c.c_int64), c.POINTER(c.c_void_p)]
        self.lib.bridge_close.argtypes = [c.c_int64, c.POINTER(c.c_void_p)]
        self.lib.bridge_call.argtypes = ([c.c_int64, c.c_int, c.c_char_p, c.c_char_p, c.c_int, c.c_int,
                                        c.POINTER(c.c_void_p), c.POINTER(c.c_int), c.POINTER(c.c_void_p)])
        self.lib.bridge_free.argtypes = [c.c_void_p]
        self.lib.bridge_free.restype = None

    def check(self, status, problem):
        if status:
            try:
                raise RuntimeError(c.string_at(problem).decode("utf-8", "replace"))
            finally:
                self.lib.bridge_free(problem)

    @contextmanager
    def open(self, db, tag):
        folder = self.states / f"{db}-{tag}"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle, problem = c.c_int64(), c.c_void_p()
        self.check(self.lib.bridge_open(db.encode(), os.fsencode(self.directory / "immu-password"),
                                       os.fsencode(folder), c.byref(handle), c.byref(problem)), problem)
        try:
            yield ImmuConnection(self, handle)
        finally:
            self.check(self.lib.bridge_close(handle, c.byref(problem)), problem)


class ImmuConnection:
    def __init__(self, bridge, handle):
        self.bridge, self.handle = bridge, handle

    def call(self, operation, name=b"", value=b""):
        size, data, problem = c.c_int(), c.c_void_p(), c.c_void_p()
        lib = self.bridge.lib
        self.bridge.check(lib.bridge_call(self.handle, operation, name, value, len(name), len(value),
                                          c.byref(data), c.byref(size), c.byref(problem)), problem)
        if not size.value:
            return b""
        try:
            return c.string_at(data, size.value)
        finally:
            lib.bridge_free(data)

    def put(self, model, version, payload, immutable=False):
        self.call(8 if immutable else 1, key(model, version), payload)

    def get(self, model, version, verified=False):
        return self.call(3 if verified else 2, key(model, version))

    def many(self, model, indices):
        names = [key(model, index) for index in indices]
        raw = self.call(4, b"\0".join(names))
        rows, cursor = {}, 0
        while cursor < len(raw):
            kl, dl = FRAME.unpack_from(raw, cursor)
            start = cursor + FRAME.size
            cursor = start + kl + dl
            require(cursor <= len(raw), "invalid immudb batch frame")
            name = raw[start:start + kl]
            require(name not in rows, "duplicate immudb batch key")
            rows[name] = raw[start + kl:cursor]
        require(set(rows) == set(names), "immudb batch omitted or added keys")
        return [rows[name] for name in names]

    def state(self):
        return json.loads(self.call(5))


class SQLBlob:
    def __init__(self, conn, gauss):
        self.conn = conn
        self.gauss = gauss

    def put(self, model, version, payload):
        self.conn.execute("INSERT INTO bench.history VALUES (%s,%s,%b)", (model, version, payload))

    def get(self, model, version):
        return self.conn.execute("SELECT data FROM bench.history WHERE model=%s AND version=%s",
                                 (model, version), binary=True).fetchone()[0]

    def many(self, model, indices):
        rows = self.conn.execute("""SELECT version,data FROM bench.history
            WHERE model=%s AND version BETWEEN %s AND %s ORDER BY version DESC""",
                                 (model, min(indices), max(indices)), binary=True).fetchall()
        require([r[0] for r in rows] == list(indices), "SQL batch omitted, added, or reordered rows")
        return [r[1] for r in rows]

    def state(self):
        return self.conn.execute("SELECT count(*) FROM bench.history").fetchone()[0]


class System:
    def __init__(self, name, db, phase, runtime, bridge, repo):
        self.name, self.db, self.phase = name, db, phase
        self.runtime, self.bridge = runtime, bridge
        self.blob = phase == "A" or name in ("immudb", "opengauss")
        self.gauss = name == "opengauss"
        self.namespace = "bench" if self.blob else (
            "phydb_evidence" if name == "phydb115" else "bench_packed")
        if name == "immudb":
            with bridge.open("defaultdb", "administrator") as admin:
                admin.call(6, db.encode())
            self.base = runtime / "immu" / db
            self.pid = int((runtime / "immu.pid").read_text())
            return
        with self.sql_open("postgres") as admin:
            if not self.blob:
                create_arm(admin, db, "release" if name == "phydb115" else "packed_reuse", repo)
            else:
                admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db)))
        with self.sql_open(db) as conn:
            if self.blob:
                conn.execute("CREATE SCHEMA bench WITH BLOCKCHAIN" if self.gauss else "CREATE SCHEMA bench")
                conn.execute("""CREATE TABLE bench.history (
                    model varchar(36) NOT NULL, version bigint NOT NULL, data bytea NOT NULL,
                    PRIMARY KEY (model,version)
                )""")
                if not self.gauss:
                    conn.execute("ALTER TABLE bench.history ALTER COLUMN data SET STORAGE EXTERNAL")
            elif name == "phydb115":
                conn.execute("ALTER EXTENSION phydb_evidence UPDATE TO '1.15'")
            else:
                # Install the existing single-pass mathematical reuse audit without its
                # archive import. Resolve any compressed immediate-parent proof references.
                source = (repo / "integration/strong-baselines/snapshot-audit.sql").read_text()
                source = source.split("-- Stage independently encoded full snapshots")[0]
                source = source.replace("ARRAY[64]", "ARRAY[256]")
                source = source.replace(
                    "v.packet_count,CASE WHEN v.packet_size<>0 THEN bench_packed._decode(v.packet_data,v.packet_size) END",
                    "v.packet_count,bench_packed._packet_frame(v)")
                source += source[source.index("CREATE FUNCTION bench_strong.audit"):source.index(
                    "REVOKE ALL ON SCHEMA")].replace("bench_strong.audit(", "bench_strong.audit_nocache(").replace(
                    "IF array_position(remembered,context_key) IS NULL THEN", "IF true THEN")
                conn.execute(source, prepare=False)
            self.base = Path(conn.execute("SHOW data_directory").fetchone()[0])
            self.pid = int((self.base / "postmaster.pid").read_text().splitlines()[0])

    def sql_open(self, db):
        if not self.gauss:
            return connect(db)
        return psycopg.connect(host=str(self.runtime / "gauss-socket"), port=55603, dbname=db,
                               user="phydbdev", autocommit=True, prepare_threshold=None)

    @contextmanager
    def open(self, tag):
        if self.name == "immudb":
            with self.bridge.open(self.db, tag) as client:
                yield client
        else:
            with self.sql_open(self.db) as conn:
                yield SQLBlob(conn, self.gauss) if self.blob else conn

    def settings(self):
        if self.name == "immudb":
            cfg = (self.runtime / "immudb.toml").read_text()
            safe = dict(line.split(" = ", 1) for line in cfg.splitlines() if
                        line.startswith(("synced = ", "address = ", "port = ", "dir = ")))
            require(safe.get("synced") == "true", "immudb synchronized commits are required")
            return {"settings": safe, "version": "v1.9.7", "revision": "6ac516b2236607f3afdfbd1cff7d0cb86f1cf1a9"}
        with self.sql_open(self.db) as conn:
            names = ("fsync", "full_page_writes", "synchronous_commit", "wal_compression",
                     "wal_sync_method", "shared_buffers", "autovacuum", "server_version",
                     "max_connections", "checkpoint_timeout")
            rows = conn.execute("SELECT name,setting FROM pg_settings").fetchall()
            settings = {n: v for n, v in rows if n in names}
            for label in ("fsync", "full_page_writes", "synchronous_commit"):
                require(settings.get(label) == "on", f"expected {label}=on")
            info = {"settings": settings, "version": conn.execute("SELECT version()").fetchone()[0]}
            if not self.blob:
                info["extensions"] = dict(conn.execute("SELECT extname,extversion FROM pg_extension"))
            return info

    def position(self, client, checkpoint=False):
        if self.name == "immudb":
            files = files_below(self.base)
            return {"tx_commit_file_bytes": sum(v for k, v in files.items() if k.startswith(("tx/", "commit/"))),
                    "merkle_file_bytes": sum(v for k, v in files.items() if k.startswith("aht/")),
                    "value_file_bytes": sum(v for k, v in files.items() if k.startswith("val_"))}
        conn = client.conn if self.blob else client
        if checkpoint:
            conn.execute("CHECKPOINT")
        function = "pg_current_xlog_insert_location" if self.gauss else "pg_current_wal_insert_lsn"
        return {"wal_lsn_bytes": lsn_position(conn.execute(f"SELECT {function}()::text").fetchone()[0])}

    def accounting(self, client):
        if self.name == "immudb":
            totals = raw_disk(self.base)
            totals["index_file_bytes"] = sum(v for k, v in totals["files_bytes"].items() if k.startswith("index_"))
            return totals
        conn = client.conn if self.blob else client
        totals = postgres_account(conn, self.namespace, self.gauss)
        totals["database_files_bytes"] = conn.execute("SELECT pg_database_size(current_database())").fetchone()[0]
        xlog = self.base / ("pg_xlog" if self.gauss else "pg_wal")
        totals["cluster_preallocated_log_files_bytes"] = raw_disk(xlog)["database_files_bytes"]
        return totals

    def publish(self, client, verifier, model, model_id, index, parent, args):
        if self.blob:
            root, frame, logical_bytes = verifier.publish(model, index, parent, args)
            if self.name == "immudb":
                client.put(model_id, index, frame, immutable=True)
            else:
                client.put(model_id, index, frame)
            return root, logical_bytes, len(frame)
        if self.name == "phydb115":
            root, = client.execute(PUBLISH, (model_id, parent, *args, True)).fetchone()
        else:
            root, = client.execute(PACKED_PUBLISH, (model_id, parent, *args, False, True, True, True)).fetchone()
        return bytes(root), None, None

    def historical(self, client, verifier, model, model_id, index, root, query_index):
        if self.blob:
            _, result = verifier.check(model, index, client.get(model_id, index), root,
                                       query_index=query_index, reuse_read=True)
            return result
        result, = client.execute(f"SELECT {self.namespace}.result_at(%s,%s,%s)",
                                 (model_id, root, query_index)).fetchone()
        return tuple(result)

    def solve(self, client, verifier, model, args):
        if self.blob:
            return verifier.solve(model, args)
        result, packet = sql_certified(client, args, binary=True)
        return tuple(packet[1:2 + len(args[4])]) if result["objective"] != -1 else (-1,), 8 * len(packet)
