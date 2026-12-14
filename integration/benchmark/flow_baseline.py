"""Independent threshold compiler and OR-Tools flow certificates for the frozen SQL model."""

from bisect import bisect_left
from collections import deque
import ctypes as c
from dataclasses import dataclass
import struct
from time import perf_counter_ns

import numpy as np
from ortools.graph.python import max_flow

from compare_native import witness_cost


@dataclass
class Network:
    size: int
    offset: int
    arcs: list
    hard: frozenset
    nodes: list


def threshold_network(query):
    offsets, x, costs, edges, lo, hi = query
    labels = [x[a:b] for a, b in zip(offsets, offsets[1:])]
    nodes = []
    next_node = 2
    base_cost = 0
    finite = {}
    hard = set()

    def add(a, b, weight):
        if a != b and a != 1 and b != 0 and weight:
            finite[a, b] = finite.get((a, b), 0) + weight

    def imply(a, b):
        if a != b and a != 1 and b != 0:
            hard.add((a, b))

    for i, (a, low, high) in enumerate(zip(offsets, lo, hi)):
        # A threshold node means rank >= t. Out-of-box thresholds are constants.
        switches = [0] * (low + 1) + list(range(next_node, next_node + high - low))
        next_node += high - low
        switches += [1] * (len(labels[i]) - high)
        nodes.append(switches)
        base_cost += costs[a + low]
        for t in range(low + 1, high + 1):
            node = switches[t]
            delta = costs[a + t] - costs[a + t - 1]
            if delta >= 0:
                add(node, 1, delta)
            else:
                add(0, node, -delta)
                base_cost += delta
            imply(node, switches[t - 1])

    def threshold(i, label):
        return nodes[i][bisect_left(labels[i], label)]

    for start in range(0, len(edges), 4):
        i, j, drift, weight = edges[start:start + 4]
        # Integrate the disagreement of physical thresholds over adjacent label values.
        if weight:
            knots = sorted(set(labels[i]) | set(labels[j]))
            for a, b in zip(knots, knots[1:]):
                u, v = threshold(i, b), threshold(j, b)
                add(u, v, (b - a) * weight)
                add(v, u, (b - a) * weight)
        for u, v in ((i, j), (j, i)):
            for rank in range(lo[u], hi[u] + 1):
                imply(nodes[u][rank], threshold(v, labels[u][rank] - drift))

    penalty = sum(finite.values()) + 1
    if penalty * (len(hard) + 1) >= 2**62:
        raise ValueError('baseline graph exceeds its signed capacity budget')
    arcs = [(a, b, finite.get((a, b), 0) + (penalty if (a, b) in hard else 0))
            for a, b in sorted(finite.keys() | hard)]
    return Network(next_node, base_cost, arcs, frozenset(hard), nodes)


def hard_path(net):
    adjacent = [[] for _ in range(net.size)]
    for tail, head in sorted(net.hard):
        adjacent[tail].append(head)
    parent = {0: None}
    queue = deque([0])
    while queue and 1 not in parent:
        tail = queue.popleft()
        for head in adjacent[tail]:
            if head not in parent:
                parent[head] = tail
                queue.append(head)
    if 1 not in parent:
        return None
    path = [1]
    while path[-1] != 0:
        path.append(parent[path[-1]])
    return path[::-1]


def capacities(net):
    if not net.arcs:
        return (np.empty(0, dtype=np.int32), np.empty(0, dtype=np.int32), np.empty(0, dtype=np.int64))
    tails, heads, weights = zip(*net.arcs)
    return np.asarray(tails, dtype=np.int32), np.asarray(heads, dtype=np.int32), np.asarray(weights, dtype=np.int64)


def ortools_solve(net, vectors):
    if not net.arcs:
        return 0, 0, [0], []
    setup = perf_counter_ns()
    solver = max_flow.SimpleMaxFlow()
    arc_indexes = solver.add_arcs_with_capacity(*vectors)
    start = perf_counter_ns()
    if solver.solve(0, 1) != solver.OPTIMAL:
        raise RuntimeError('OR-Tools did not complete exact maximum flow')
    elapsed = perf_counter_ns() - start
    return start - setup, elapsed, solver.get_source_side_min_cut(), solver.flows(arc_indexes).tolist()


def compare_cut_kernel(lib, net, vectors):
    """The same precompiled graph on both C++ solvers; independent check is outside the timer."""
    tails, heads, weights = vectors
    f = np.empty(len(tails), dtype=np.int64)
    side = np.empty(net.size, dtype=np.uint8)
    value = c.c_int64()
    as_i32 = c.POINTER(c.c_int32)
    as_i64 = c.POINTER(c.c_int64)
    as_u8 = c.POINTER(c.c_uint8)
    lib.cut81.argtypes = [c.c_int, c.c_int, as_i32, as_i32, as_i64, as_i64, as_u8, as_i64]
    args = (net.size, len(tails), tails.ctypes.data_as(as_i32), heads.ctypes.data_as(as_i32),
            weights.ctypes.data_as(as_i64), f.ctypes.data_as(as_i64), side.ctypes.data_as(as_u8), c.byref(value))
    start = perf_counter_ns()
    status = lib.cut81(*args)
    elapsed = perf_counter_ns() - start
    if status != 0:
        raise RuntimeError(f'cut81 failed with code {status}')
    return elapsed, np.flatnonzero(side).tolist(), f.tolist()


def pack_cut(query, net, source_side, flows):
    side = set(source_side) | {0}
    if 1 in side:
        raise ValueError('cut contains sink')
    ranks = tuple(max(t for t, node in enumerate(nodes) if node in side) for nodes in net.nodes)
    objective = witness_cost(query, ranks)
    if objective is None:
        raise ValueError('flow solver returned an infeasible cut')
    values = (1, objective, len(ranks), len(flows), *ranks, *flows)
    return struct.pack(f'<{len(values)}q', *values)


def verify_certificate(query, packet):
    """Rebuild the network and verify only from the supplied witness and certificate."""
    net = threshold_network(query)
    values = struct.unpack(f'<{len(packet) // 8}q', packet)
    if values[0] == 0:
        path = values[2:]
        if values[1] != len(path) or len(path) < 2 or path[0] != 0 or path[-1] != 1 or any(
            step not in net.hard for step in zip(path, path[1:])
        ):
            raise ValueError('invalid infeasibility path')
        return -1
    kind, objective, n, m = values[:4]
    if kind != 1 or n != len(query[4]) or m != len(net.arcs) or len(values) != 4 + n + m:
        raise ValueError('invalid flow certificate framing')
    ranks, flows = values[4:4 + n], values[4 + n:]
    if witness_cost(query, ranks) != objective:
        raise ValueError('inconsistent physical witness')
    side = {0}
    for rank, nodes in zip(ranks, net.nodes):
        side.update(nodes[:rank + 1])
    if any(tail in side and head not in side for tail, head in net.hard):
        raise ValueError('physical witness crosses a hard arc')
    balance = [0] * net.size
    cut = 0
    for (tail, head, cap), flow in zip(net.arcs, flows):
        if not 0 <= flow <= cap:
            raise ValueError('flow exceeds capacity')
        balance[tail] += flow
        balance[head] -= flow
        if tail in side and head not in side:
            cut += cap
    if balance[0] != cut or balance[1] != -cut or any(balance[2:]) or cut + net.offset != objective:
        raise ValueError('flow conservation, cut equality or objective offset differs')
    return objective


def run_case(lib, query):
    start = perf_counter_ns()
    net = threshold_network(query)
    path = hard_path(net)
    vectors = capacities(net)
    prepared = perf_counter_ns()
    ort_setup_ns = ort_ns = cut_ns = None
    if path:
        values = (0, len(path), *path)
        packet = struct.pack(f'<{len(values)}q', *values)
    else:
        ort_setup_ns, ort_ns, side, flows = ortools_solve(net, vectors)
        packet = pack_cut(query, net, side, flows)
    solved = perf_counter_ns()
    value = verify_certificate(query, packet)
    checked = perf_counter_ns()

    if not path and net.arcs:
        cut_ns, side, flows = compare_cut_kernel(lib, net, vectors)
        if verify_certificate(query, pack_cut(query, net, side, flows)) != value:
            raise ValueError('same-graph cut kernels returned different optima')
    return {
        'objective': value, 'packet_bytes': len(packet), 'packet': packet.hex(), 'arcs': len(net.arcs),
        'compile_ms': (prepared - start) / 1e6, 'ortools_solve_ms': None if ort_ns is None else ort_ns / 1e6,
        'ortools_load_ms': None if ort_setup_ns is None else ort_setup_ns / 1e6,
        'cut81_same_graph_ms': None if cut_ns is None else cut_ns / 1e6,
        'emit_ms': (solved - prepared) / 1e6, 'verify_ms': (checked - solved) / 1e6, 'total_ms': (checked - start) / 1e6,
    }
