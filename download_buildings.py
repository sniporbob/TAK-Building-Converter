#!/usr/bin/env python3
"""Download Microsoft buildings for a bounding box or US state/county."""

import argparse
import math
import sys
from concurrent.futures.process import BrokenProcessPool

from atak_buildings import __version__
from atak_buildings.download import DEFAULT_INDEX_URL, download
from atak_buildings.progress import Progress, add_progress_options


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", help="New local .geojsonl file")
    area = p.add_mutually_exclusive_group(required=True)
    area.add_argument("--bbox", nargs=4, type=float, metavar=("WEST", "SOUTH", "EAST", "NORTH"))
    area.add_argument("--state", help="US state name, postal abbreviation or FIPS, e.g. TN")
    p.add_argument("--county", help="County name or FIPS within --state, e.g. Knox or 093")
    p.add_argument("--version", action="version", version=__version__)
    add_progress_options(p)
    p.add_argument(
        "--workers",
        type=int,
        default=4,
        help="CPU processes for footprint filtering (default: 4; range 1–64)",
    )
    p.add_argument(
        "--download-threads",
        type=int,
        default=4,
        help="Concurrent source downloads/cache checks (default: 4; range 1–16)",
    )
    p.add_argument(
        "--region", help="Optional exact Microsoft Location value, e.g. UnitedStates (no spaces)"
    )
    p.add_argument(
        "--cache-dir",
        default=".cache/buildings",
        help="Reusable source download cache (default: .cache/buildings)",
    )
    p.add_argument(
        "--index-url",
        default=DEFAULT_INDEX_URL,
        help="HTTPS index URL (default: dated 2026-11-12 Microsoft snapshot)",
    )
    p.add_argument(
        "--index-file", help="Use an already downloaded CSV index instead of --index-url"
    )
    p.add_argument(
        "--partition-buffer",
        type=float,
        default=0.002,
        help="Expand partition selection, in degrees, to catch boundary footprints (default: 0.002)",
    )
    p.add_argument(
        "--plan", action="store_true", help="Cache index/boundary lookups and list partitions only"
    )
    p.add_argument(
        "--offline",
        action="store_true",
        help="Use verified cached files only; never contact the network",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=60,
        help="Per-network-operation timeout in seconds (default: 60)",
    )
    p.add_argument(
        "--retries", type=int, default=3, help="Retries after a failed download (default: 3)"
    )
    return p


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    try:
        if args.county and not args.state:
            raise ValueError("--county requires --state")
        if not math.isfinite(args.timeout) or args.timeout <= 0 or not 0 <= args.retries <= 10:
            raise ValueError("timeout must be finite and positive; retries must be 0–10")
        if not math.isfinite(args.partition_buffer) or not 0 <= args.partition_buffer <= 1:
            raise ValueError("partition-buffer must be finite, between 0 and 1 degree")
        with Progress(args.progress_interval, args.quiet) as progress:
            download(args, progress)
        return 0
    except (ValueError, OSError, EOFError, BrokenProcessPool) as error:
        print("Error:", error, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print(
            "Interrupted; completed source downloads remain cached. Rerun the command.",
            file=sys.stderr,
        )
        return 130


if __name__ == "__main__":
    sys.exit(main())
