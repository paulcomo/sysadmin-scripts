#!/usr/bin/env python3
"""
Mac hardware benchmark ranker.

Takes an inventory CSV, matches each Mac to Geekbench benchmark data, and writes
a ranked CSV that can help with refresh planning or deciding which machines are
best suited for heavier work.

The input CSV is expected to contain columns similar to common Mac inventory
exports:
  Arch, Description, CPU Speed, Cores, Memory

The matching is intentionally pragmatic. Intel Macs are fuzzy-matched by CPU
description; Apple Silicon Macs are matched by chip family, device type, and
core count where possible.
"""

from __future__ import annotations

import argparse
import difflib
from pathlib import Path

import pandas as pd
import requests


APPLE_CHIPS = [
    "m1",
    "m1 pro",
    "m1 max",
    "m1 ultra",
    "m2",
    "m2 pro",
    "m2 max",
    "m2 ultra",
    "m3",
    "m3 pro",
    "m3 max",
    "m4",
    "m4 pro",
    "m4 max",
]

DEVICE_TYPES = ["macbook", "macbook pro", "macbook air", "mac mini", "mac studio", "imac", "mac pro"]


def normalize(value: object) -> str:
    """Normalize hardware strings before fuzzy matching."""
    return (
        str(value)
        .lower()
        .replace("intel", "")
        .replace("core", "")
        .replace("cpu", "")
        .replace("@", "")
        .strip()
    )


def fetch_geekbench_data(url: str) -> list[dict[str, object]]:
    """Download public Geekbench Mac benchmark data."""
    response = requests.get(url, timeout=30)
    response.raise_for_status()
    return response.json()["devices"]


def match_apple_silicon(row: pd.Series, geekbench_data: list[dict[str, object]]) -> tuple[str, object, object]:
    """Match Apple Silicon rows by chip family, Mac model family, and core count."""
    description = normalize(row.get("Description", ""))
    cores = int(row.get("Cores", 0))

    chip = next((candidate for candidate in APPLE_CHIPS if candidate in description), None)
    device = next((candidate for candidate in DEVICE_TYPES if candidate in description), None)
    if not chip or not device:
        return "", "", ""

    for device_record in geekbench_data:
        gb_description = normalize(device_record["description"])
        gb_name = normalize(device_record["name"])
        if chip in gb_description and device in gb_name and f"({cores} cores)" in gb_description:
            return (
                str(device_record["name"]),
                device_record["score"],
                device_record["multicore_score"],
            )

    return "", "", ""


def rank_inventory(input_csv: Path, output_csv: Path, geekbench_url: str) -> None:
    """Load inventory, enrich it with benchmark data, and write ranked output."""
    inventory = pd.read_csv(input_csv)
    geekbench_data = fetch_geekbench_data(geekbench_url)

    intel_lookup = {
        normalize(record["description"]): record
        for record in geekbench_data
        if "GHz" in str(record["description"])
    }

    scored_rows = []
    for _, original_row in inventory.iterrows():
        row = original_row.copy()
        arch = normalize(row.get("Arch", ""))
        description = row.get("Description", "")
        speed = str(row.get("CPU Speed", "")).replace("GHz", "").strip()
        cores = int(row.get("Cores", 0))

        row["Matched Device"] = ""
        row["Geekbench Single"] = ""
        row["Geekbench Multi"] = ""

        if arch == "x86_64":
            cpu_string = normalize(f"{description} @ {speed} GHz ({cores} cores)")
            match = difflib.get_close_matches(cpu_string, intel_lookup.keys(), n=1, cutoff=0.6)
            if match:
                device_record = intel_lookup[match[0]]
                row["Matched Device"] = device_record["name"]
                row["Geekbench Single"] = device_record["score"]
                row["Geekbench Multi"] = device_record["multicore_score"]

        elif arch == "arm64":
            matched_name, single, multi = match_apple_silicon(row, geekbench_data)
            row["Matched Device"] = matched_name
            row["Geekbench Single"] = single
            row["Geekbench Multi"] = multi

        scored_rows.append(row)

    report = pd.DataFrame(scored_rows)
    report["Geekbench Multi"] = pd.to_numeric(report["Geekbench Multi"], errors="coerce")
    report["Memory"] = pd.to_numeric(report["Memory"], errors="coerce")

    # Simple planning score: CPU multicore score plus a small memory weight.
    report["Strength Score"] = report["Geekbench Multi"].fillna(0) + report["Memory"].fillna(0) * 10
    report = report.sort_values("Strength Score", ascending=False)
    report.to_csv(output_csv, index=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Rank Mac inventory using Geekbench data.")
    parser.add_argument("input_csv", type=Path, help="Inventory CSV to read.")
    parser.add_argument("-o", "--output", type=Path, default=Path("mac-hardware-ranking.csv"))
    parser.add_argument(
        "--geekbench-url",
        default="https://browser.geekbench.com/mac-benchmarks.json",
        help="Geekbench Mac benchmark JSON URL.",
    )
    args = parser.parse_args()

    rank_inventory(args.input_csv, args.output, args.geekbench_url)
    print(f"Report saved to {args.output}")


if __name__ == "__main__":
    main()
