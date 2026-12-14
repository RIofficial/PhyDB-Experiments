#!/usr/bin/env python3
"""Read the pinned publisher XLSX and validate its measured angle and power cells."""

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re

import openpyxl


WORKBOOK_SHA256 = 'bafbfdc00007138961458a737f1d7fb53bf562fc5a57dfc43803a907631dbf27'
SOURCE = 'https://github.com/72784/MMWAVE-Dataset/tree/cdca9c734dff4173117f6ec54ef11f4ee36167e3'
PAPER = 'https://arxiv.org/html/2512.00036v2#S4'
TX_ANGLES = list(range(-45, 46, 5))
RX_ANGLES = list(range(0, 360, 10))
PILOT_LOCATIONS = {1, 2, 3, 4}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def inspect_sheet(sheet):
    match = re.fullmatch(r'RX(\d+)(_BLOCKED)?', sheet.title)
    check(match, f'unrecognized measurement sheet {sheet.title}')
    location = int(match[1])
    rows = iterate_sheet(sheet)
    _, header = next(rows)
    check(len(header) == 20 and str(header[0]).startswith('AoA/AoD'), f'wrong header on {sheet.title}')
    check([int(angle) for angle in header[1:]] == TX_ANGLES, f'wrong Tx axis on {sheet.title}')

    power = {}
    source_rows = {}
    for row_number, cells in rows:
        check(len(cells) == 20, f'incomplete measurement on {sheet.title}:{row_number}')
        angle, *values = cells
        check(type(angle) in (int, float) and float(angle).is_integer(), f'invalid Rx angle on {sheet.title}:{row_number}')
        angle = int(angle) % 360
        check(angle in RX_ANGLES and angle not in power, f'duplicate or unexpected Rx angle on {sheet.title}:{row_number}')
        check(all(type(p) in (int, float) and math.isfinite(p) for p in values), f'invalid power on {sheet.title}:{row_number}')
        power[angle] = values
        source_rows[angle] = row_number

    check(sorted(power) == RX_ANGLES, f'incomplete sweep on {sheet.title}')
    return {'source_sheet': sheet.title, 'receiver_location': location,
            'condition': 'blocked_label' if match[2] else 'plain_label',
            'split': 'pilot' if location in PILOT_LOCATIONS else 'held_out',
            'workbook_rows': [source_rows[a] for a in RX_ANGLES],
            'power_db': [power[a] for a in RX_ANGLES]}


def iterate_sheet(sheet):
    for index, row in enumerate(sheet.iter_rows(), 1):
        if all(cell.value is None for cell in row):
            continue
        check(all(cell.data_type not in ('f', 'e') for cell in row), f'non-measurement formula or error on {sheet.title}:{index}')
        yield index, [cell.value for cell in row]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workbook', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    digest = hashlib.sha256(args.workbook.read_bytes()).hexdigest()
    check(digest == WORKBOOK_SHA256, f'publisher workbook hash differs: {digest}')
    workbook = openpyxl.load_workbook(args.workbook, read_only=True, data_only=False)
    try:
        check('Sheet Info' in workbook.sheetnames, 'publisher metadata sheet is missing')
        metadata = [value for row in workbook['Sheet Info'].iter_rows(values_only=True) for value in row if value is not None]
        measurements = [inspect_sheet(sheet) for sheet in workbook if sheet.title != 'Sheet Info']
    finally:
        workbook.close()

    conditions = Counter((m['receiver_location'], m['condition']) for m in measurements)
    distinct_locations = {m['receiver_location'] for m in measurements}
    check(len(measurements) == 56 and all(n == 1 for n in conditions.values()), 'wrong map count or duplicate map')
    check(distinct_locations == set(range(1, 57)) - {53}, 'unexpected receiver location set')
    check(conditions[4, 'plain_label'] == conditions[4, 'blocked_label'] == 1, 'missing RX04 pair')
    values = [p for m in measurements for row in m['power_db'] for p in row]
    spec = {'workbook_sha256': digest, 'publisher': SOURCE, 'measurement_paper': PAPER,
            'read_engine': f'openpyxl {openpyxl.__version__}, no formula evaluation',
            'workbook_metadata': metadata, 'rx_degrees_modulo_360': RX_ANGLES, 'tx_degrees': TX_ANGLES,
            'pilot_locations': sorted(PILOT_LOCATIONS), 'map_count': len(measurements),
            'location_count': len(distinct_locations), 'power_cell_count': len(values),
            'min_power_db': min(values), 'max_power_db': max(values), 'maps': measurements}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f"Verified {spec['map_count']} maps at {spec['location_count']} positions, {spec['power_cell_count']} measured cells")


if __name__ == '__main__':
    main()
