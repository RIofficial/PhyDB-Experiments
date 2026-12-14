"""Deterministic synthetic workloads made after the frozen PhyDB 1.0 release."""

import random
import uuid


SEED = 2026120905
REGIMES = ('unchanged', 'local', 'uniform_shift', 'global_random')
SOLVER_CASES = 8
VERSION_COUNT = 37
REPLICATES = 3


def links(kind, n):
    if kind == 'tree':
        return [(i, i + 1) for i in range(n - 1)]
    if kind == 'mixed':
        return [(i, j) for i in range(n) for j in range(i + 1, min(n, i + 3)) if i // 8 == j // 8]
    return [(i, j) for i in range(n) for j in (i + 1, i + 7)
            if j < n and (j != i + 1 or j % 7 != 0)]


def make_model(name, kind, n, width):
    rng = random.Random(f'{SEED}/{name}')
    offsets = list(range(0, n * width + 1, width))
    prototypes = [-2 + 2 * rank for rank in range(width)]
    labels = [value + rng.randint(-1, 0) for _ in range(n) for value in prototypes]
    costs = [rng.randint(0, 28) for _ in labels]
    edges = [value for i, j in links(kind, n) for value in (i, j, rng.randint(2, 5), rng.randint(0, 6))]
    lo = [0] * n
    hi = [width - 1] * n
    return [offsets, labels, costs, edges, lo, hi]


def solver_cases():
    for group, kind, n, width in (
        ('small_tree', 'tree', 6, 3), ('small_cycles', 'grid', 6, 3),
        ('medium_tree', 'tree', 64, 5), ('medium_grid', 'grid', 49, 6),
        ('mixed_components', 'mixed', 96, 5), ('large_grid', 'grid', 224, 6),
    ):
        for i in range(SOLVER_CASES):
            base = make_model(f'{group}/{i}', kind, n, width)
            if group == 'small_cycles':
                base[3].extend([0, n-1, 4, 3])
            yield {'group': group, 'case': i, 'box': 'global', 'vectors': base}
            restricted = [*base[:4], [0] * n, [width - 2] * n]
            yield {'group': group, 'case': i, 'box': 'restricted', 'vectors': restricted}
            pins = [j % width for j in range(n)]
            yield {'group': group, 'case': i, 'box': 'fixed', 'vectors': [*base[:4], pins, pins]}


def history_cases(prefix='serial', replicas=REPLICATES, version_count=VERSION_COUNT):
    for replicate in range(replicas):
        for group, kind, n, width in (('tree', 'tree', 96, 5), ('grid', 'grid', 98, 5)):
            key = f'{prefix}/{group}/{replicate}'
            rng = random.Random(f'{SEED}/{key}/updates')
            base = make_model(key, kind, n, width)
            lower = [0] * n + [1] * n
            upper = [width - 2] * n + [width - 1] * n
            model_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f'phydb-gate5/{SEED}/{key}'))
            costs = base[2].copy()
            versions = []
            for v in range(version_count):
                regime = 'genesis' if v == 0 else REGIMES[(v - 1 + replicate) % len(REGIMES)]
                if regime == 'local':
                    start = rng.randrange(n) * width
                    costs[start:start + width] = [rng.randint(0, 28) for _ in range(width)]
                elif regime == 'uniform_shift':
                    costs = [cost + 1 for cost in costs]
                elif regime == 'global_random':
                    costs = [rng.randint(0, 28) for _ in costs]
                versions.append({'regime': regime, 'costs': costs.copy()})
            yield {'id': model_id, 'group': group, 'replicate': replicate, 'prefix': prefix,
                   'model': base[:2] + base[3:], 'restricted_lower': lower, 'restricted_upper': upper,
                   'versions': versions}


def vectors(case, version):
    offsets, labels, edges, lo, hi = case['model']
    return [offsets, labels, case['versions'][version]['costs'], edges, lo, hi,
            case['restricted_lower'], case['restricted_upper']]
