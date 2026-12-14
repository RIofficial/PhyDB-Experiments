"""Measure old and new instrumented solvers with identical packet and tick obligations."""

import argparse
import ctypes as c
import gzip
import json
from pathlib import Path

from compare_native import Query, Span, native_functions
from pressure import all_limits_case
from run import measure, stats, write_json


class ControlStats(c.Structure):
    _fields_ = [('ticks', c.c_uint64), ('polls', c.c_uint64), ('reason', c.c_int)]


class Instrumented:
    def __init__(self, path):
        lib = c.CDLL(str(path))
        self.solve = lib.phydb_r05_solve
        self.solve.argtypes = [c.POINTER(Query), c.c_int, c.POINTER(c.c_int64), c.c_size_t, c.POINTER(c.c_int),
                               c.c_void_p, c.c_void_p, c.c_uint64, c.POINTER(ControlStats)]
        self.solve.restype = c.c_int

    def run(self, query, output, cap, limit=0):
        used, control = c.c_int(), ControlStats()
        rc = self.solve(c.byref(query), 0, output, cap, c.byref(used), None, None, limit, c.byref(control))
        return rc, used.value, control


def measured_cases(beam):
    tree, _ = all_limits_case()
    result = {'tree': tree}
    with gzip.open(beam, 'rt', encoding='utf-8') as source:
        row = next(x for x in map(json.loads, source) if x['sheet'] == 'RX04' and x['drift_deg'] == 15)
        result['ring'] = row['query']
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('--base','--old','--new','--beam','--out'):
        parser.add_argument(flag, type=Path, required=True)
    args = parser.parse_args()
    base = native_functions(args.base)
    arms = {'old': Instrumented(args.old), 'new': Instrumented(args.new)}
    result = {}
    for shape, q in measured_cases(args.beam).items():
        src = [(c.c_int64 * len(a))(*a) for a in q]
        query = Query(len(q[4]), len(q[1]), len(q[3]) // 4, *(Span(a, len(a)) for a in src))
        cap = 4194304
        buf = (c.c_int64 * cap)()
        used = c.c_int()
        assert base.p84_solve(c.byref(query), 0, buf, cap, c.byref(used)) == 0
        expected = buf[:used.value]
        for limit in (1, 1023, 1024, 1025):
            for arm in arms.values():
                rc, n, stats83 = arm.run(query, buf, cap, limit)
                assert (rc, n, stats83.reason, stats83.ticks) == (-5, 0, 2, limit)
        timing = {'base': [], 'old': [], 'new': []}
        order = list(timing)
        ticks = {}
        for repeat in range(30):
            for name in order[repeat % 3:] + order[:repeat % 3]:
                if name == 'base':
                    ms, rc = measure(lambda: base.p84_solve(c.byref(query), 0, buf, cap, c.byref(used)))
                    n = used.value
                else:
                    ms, (rc, n, control) = measure(lambda: arms[name].run(query, buf, cap))
                    ticks[name] = control.ticks
                    assert control.reason == 0
                assert rc == 0 and buf[:n] == expected
                timing[name].append(ms)
        assert ticks['old'] == ticks['new']
        result[shape] = {'timing': {arm: stats(values) for arm, values in timing.items()},
                         'ticks': ticks, 'quota_tests_per_arm': 4, 'packet_equal': True}
    write_json(args.out, result)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
