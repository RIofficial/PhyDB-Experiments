#!/usr/bin/env python3
"""Extract complete power sweeps from the pinned leading byte range of the public SensorLab ZIP."""

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
from statistics import median
import struct
import zlib


SOURCE = 'https://log-a-tec.eu/dataset-files/ws_traffic_20170606.zip'
SOURCE_DESCRIPTION = 'https://log-a-tec.eu/datasets.html'
MEMBER = b'ws_traffic_20170606.json'
PREFIX_SHA256 = '6a252a2e235ee0b2438ebd8e0c2ff73f72034fc2a6d23710ec1e95d5cd5aa013'
MEMBER_HEADER = struct.Struct('<4s5H3I2H')
BINS = 1024
BINS_PER_BAND = 64
BLOCKS = 48
SWEEPS_PER_BLOCK = 32
MAX_DECOMPRESSED_PREFIX = 16 * 1024 * 1024


def member_prefix(data):
    at = 0
    while at + MEMBER_HEADER.size <= len(data):
        signature, _, flags, method, _, _, _, packed, _, name_len, extra_len = MEMBER_HEADER.unpack_from(data, at)
        if signature != b'PK\x03\x04' or flags & 9:
            raise ValueError('unexpected ZIP member or unsupported flags')
        name_at = at + MEMBER_HEADER.size
        content_at = name_at + name_len + extra_len
        if data[name_at:name_at + name_len] == MEMBER:
            if method != 8:
                raise ValueError('expected the pinned DEFLATE entry')
            return zlib.decompressobj(-15).decompress(data[content_at:content_at + packed], MAX_DECOMPRESSED_PREFIX)
        at = content_at + packed
    raise ValueError('measurement entry not present in the downloaded prefix')


def measurement_blocks(raw):
    complete_lines = raw.split(b'\n')[:-1]
    want = BLOCKS * SWEEPS_PER_BLOCK
    if len(complete_lines) < want:
        raise ValueError(f'{len(complete_lines)} complete measurements, expected at least {want}')
    times, sweeps = [], []
    for line in complete_lines[:want]:
        row = json.loads(line)
        timestamp = datetime.fromisoformat(row['Time'])
        power = row['Measurements']
        if len(power) != BINS or any(type(value) is not int for value in power):
            raise ValueError(f'invalid 1024-bin power sweep at {timestamp}')
        if times and timestamp <= times[-1]:
            raise ValueError(f'measurement timestamps are out of order at {timestamp}')
        times.append(timestamp)
        sweeps.append([median(power[i:i + BINS_PER_BAND]) for i in range(0, BINS, BINS_PER_BAND)])

    blocks = []
    for i in range(0, want, SWEEPS_PER_BLOCK):
        end = i + SWEEPS_PER_BLOCK
        blocks.append({'start_row': i + 1, 'timestamps': [t.isoformat() for t in times[i:end]],
                       'median_power_dbm': sweeps[i:end]})
    intervals = [(b - a).total_seconds() for a, b in zip(times, times[1:])]
    return blocks, {'min': min(intervals), 'median': median(intervals), 'max': max(intervals)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('prefix', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    data = args.prefix.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != PREFIX_SHA256:
        raise ValueError(f'publisher ZIP byte-range hash differs: {digest}')
    blocks, intervals = measurement_blocks(member_prefix(data))
    result = {'source': SOURCE, 'source_description': SOURCE_DESCRIPTION, 'partial_zip_bytes': len(data),
              'partial_zip_sha256': digest, 'member': MEMBER.decode('ascii'), 'source_bins_per_sweep': BINS,
              'source_bandwidth_khz': 192, 'center_offsets_khz': list(range(6, 192, 12)),
              'timestamps_as_published': True, 'consecutive_sample_interval_seconds': intervals, 'blocks': blocks}
    args.output.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(f'{len(blocks)} blocks, {len(blocks) * SWEEPS_PER_BLOCK} complete PSD sweeps')


if __name__ == '__main__':
    main()
