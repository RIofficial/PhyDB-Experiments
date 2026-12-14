#!/usr/bin/env python3
"""Compare the installed SQL extension, frozen C ABI, and independent enumeration."""

import argparse
import ctypes as c
import itertools as it
import json
from pathlib import Path
import subprocess


class Span(c.Structure):
    _fields_ = [("data", c.POINTER(c.c_int64)), ("count", c.c_size_t)]


class Query(c.Structure):
    _fields_ = [("n", c.c_int), ("k", c.c_int), ("m", c.c_int)] + [
        (name, Span) for name in ("offsets", "labels", "costs", "edges", "lower", "upper")
    ]


def native_functions(library):
    lib = c.CDLL(str(library))
    lib.p84_solve.argtypes = [c.POINTER(Query), c.c_int, c.POINTER(c.c_int64),
                             c.c_size_t, c.POINTER(c.c_int)]
    lib.p84_check.argtypes = [c.POINTER(Query), Span]
    lib.p83_result_header.argtypes = [c.c_int, c.POINTER(c.c_int64), c.c_int,
                                     c.POINTER(c.c_int64)]
    return lib


def native_result(lib, arrays):
    _, labels, _, edges, lower, _ = arrays
    n = len(lower)
    buffers = [(c.c_int64 * len(values))(*values) for values in arrays]
    query = Query(n, len(labels), len(edges) // 4,
                  *(Span(buffer, len(buffer)) for buffer in buffers))
    packet = (c.c_int64 * 4096)()
    header = (c.c_int64 * (n + 1))()
    used = c.c_int()
    assert lib.p84_solve(c.byref(query), 0, packet, len(packet), c.byref(used)) == 0
    assert lib.p84_check(c.byref(query), Span(packet, used.value)) == 1
    assert lib.p83_result_header(n, packet, used.value, header) == 0
    return tuple(packet[:used.value]), tuple(header[:1] if header[0] == -1 else header)


def witness_cost(arrays, ranks):
    offsets, labels, costs, edges, lower, upper = arrays
    if any(not lo <= rank <= hi for rank, lo, hi in zip(ranks, lower, upper)):
        return None
    indices = [offset + rank for offset, rank in zip(offsets, ranks)]
    value = sum(costs[index] for index in indices)
    for start in range(0, len(edges), 4):
        i, j, allowed, weight = edges[start:start + 4]
        distance = abs(labels[indices[i]] - labels[indices[j]])
        if distance > allowed:
            return None
        value += weight * distance
    return value


def exhaustive_minimum(arrays):
    ranges = [range(lo, hi + 1) for lo, hi in zip(arrays[4], arrays[5])]
    costs = (witness_cost(arrays, ranks) for ranks in it.product(*ranges))
    return min((cost for cost in costs if cost is not None), default=-1)


def cases(fixture):
    rank_boxes = [(0, 0), (0, 1), (1, 1)]
    for costs, box_a, box_b, drift, weight in it.product(
            it.product(range(2), repeat=4), rank_boxes, rank_boxes, range(3), (0, 2)):
        yield ([0, 2, 4], [-1, 1, 0, 2], costs, [0, 1, drift, weight],
               [box_a[0], box_b[0]], [box_a[1], box_b[1]]), None

    for edges in (
        [],
        [0, 1, 3, 1, 1, 2, 3, 2],
        [0, 1, 3, 1, 0, 2, 3, 4, 1, 2, 3, 2],
    ):
        for costs in it.product((0, 3), repeat=6):
            yield ([0, 2, 4, 6], [-2, 1, 0, 3, -1, 2], costs, edges,
                   [0, 0, 0], [1, 1, 1]), None

    boxes = [(fixture["base_lower"], fixture["base_upper"]), *fixture["restrictions"]]
    edges = list(it.chain.from_iterable(fixture["edges"]))
    for version in fixture["versions"]:
        for (lo, hi), header in zip(boxes, version["headers"]):
            yield (fixture["offsets"], fixture["labels"], version["costs"], edges,
                   lo, hi), tuple(header)


def sql_array(values):
    return "ARRAY[" + ",".join(map(str, values)) + "]::bigint[]"


def parse_array(text):
    return tuple(map(int, text.removeprefix("{").removesuffix("}").split(",")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--psql", required=True)
    parser.add_argument("--core", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    args = parser.parse_args()
    lib = native_functions(args.core)
    inputs = list(cases(json.loads(args.fixture.read_text(encoding="utf-8"))))
    rows = ",\n".join(f"({index},{','.join(map(sql_array, arrays))})"
                      for index, (arrays, _) in enumerate(inputs))
    sql = f"""
        WITH models(id,o,x,f,e,l,h) AS (VALUES {rows}),
             packets AS MATERIALIZED (SELECT *, phydb_solve(o,x,f,e,l,h) AS p FROM models)
        SELECT id, p, phydb_verify(o,x,f,e,l,h,p), phydb_result(o,x,f,e,l,h,p)
        FROM packets ORDER BY id;
    """
    output = subprocess.run([args.psql, "-XqAt", "-v", "ON_ERROR_STOP=1"],
                            input=sql, text=True, stdout=subprocess.PIPE, check=True)
    actual = output.stdout.splitlines()
    assert len(actual) == len(inputs), (len(actual), len(inputs))

    infeasible = fixture_cases = 0
    for index, ((arrays, fixture_header), line) in enumerate(zip(inputs, actual)):
        row_id, packet, accepted, header = line.split("|")
        assert int(row_id) == index and accepted == "t", (index, line)
        packet, header = parse_array(packet), parse_array(header)
        assert (packet, header) == native_result(lib, arrays), (index, packet, header)
        assert header[0] == exhaustive_minimum(arrays), (index, header, arrays)
        if header[0] == -1:
            infeasible += 1
            assert packet == (0, -1) and header == (-1,), (index, packet, header)
        else:
            assert witness_cost(arrays, header[1:]) == header[0], (index, header, arrays)
        if fixture_header is not None:
            fixture_cases += 1
            assert header == fixture_header, (index, header, fixture_header)

    print(f"SQL packets and headers matched the native ABI for {len(inputs)} queries")
    print(f"Independent exhaustive enumeration matched {len(inputs)} optima, "
          f"including {infeasible} infeasible queries")
    print(f"Frozen format-83 fixture matched {fixture_cases} query headers")


if __name__ == "__main__":
    main()
