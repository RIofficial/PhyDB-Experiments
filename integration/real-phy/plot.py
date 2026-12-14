#!/usr/bin/env python3
"""Plot the measured RX04 pair with greedy and certified TX choices."""

import argparse
import json
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('measurements', type=Path)
    parser.add_argument('results', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    data = json.loads(args.measurements.read_bytes())
    results = json.loads(args.results.read_bytes())
    drift = results['default_drift_deg']
    sheets = ('RX04', 'RX04_BLOCKED')
    measured = {scan['source_sheet']: np.asarray(scan['power_db']).T for scan in data['maps']
                if scan['source_sheet'] in sheets}
    selected = {row['sheet']: row for row in results['measurements'] if row['drift_deg'] == drift and row['sheet'] in sheets}
    rx = np.asarray(data['rx_degrees_modulo_360'])
    tx = np.asarray(data['tx_degrees'])
    vmin = min(grid.min() for grid in measured.values())
    vmax = max(grid.max() for grid in measured.values())

    plt.rcParams.update({'font.family': 'serif', 'font.serif': ['Times New Roman', 'DejaVu Serif'], 'font.size': 11})
    fig, axes = plt.subplots(2, 1, figsize=(8.6, 6.0), sharex=True, sharey=True)
    fig.subplots_adjust(left=.12, right=.83, bottom=.13, top=.88, hspace=.27)
    for ax, sheet in zip(axes, sheets, strict=True):
        grid = measured[sheet]
        row = selected[sheet]
        heat = ax.pcolormesh(rx, tx, grid, shading='nearest', cmap='viridis', vmin=vmin, vmax=vmax)
        ax.scatter(rx, row['greedy_tx_degrees'], marker='x', color='white', linewidths=.9, s=26,
                   label='Highest measured power')
        ax.plot(rx, row['tx_degrees'], '.-', color='#ff995c', linewidth=1.3, markersize=4,
                label=f'Certified choice ($D = {drift}°$)')
        ax.set_title(sheet, loc='left', fontsize=11)
        ax.set_yticks([-45, -30, -15, 0, 15, 30, 45])
        ax.set_ylabel('TX angle (°)')
    axes[-1].set_xticks(range(0, 360, 30))
    axes[-1].set_xlabel('RX orientation (°)')
    fig.legend(*axes[0].get_legend_handles_labels(), loc='upper center', ncol=2, frameon=True,
               facecolor='#333333', labelcolor='white', fontsize=10)
    cax = fig.add_axes([.855, .13, .022, .75])
    fig.colorbar(heat, cax=cax, label='Relative received power (dB)')
    fig.savefig(args.output, dpi=240)
    plt.close(fig)


if __name__ == '__main__':
    main()
