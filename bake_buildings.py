#!/usr/bin/env python3
"""Create a separate terrain .sqlite with building roofs baked into elevation."""

import argparse
import json
import sqlite3
import sys
import tempfile
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

from atak_buildings.bake import bake
from atak_buildings.cli import add_options, attribution_for, settings_from_args
from atak_buildings.common import write_json_new
from atak_buildings.prepare import prepare
from atak_buildings.progress import Progress
from atak_buildings.terrain import Terrain


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input", help="Local GeoJSON/GeoJSONL footprints")
    p.add_argument("terrain", help="Original completed HAE terrain .sqlite")
    p.add_argument("output", help="New building-enhanced .sqlite")
    add_options(p)
    p.add_argument(
        "--cache-tiles",
        type=int,
        default=64,
        help="Decoded source tiles kept in memory (default: 64)",
    )
    return p


def run(args):
    settings = settings_from_args(args)
    report_path = Path(str(args.output) + ".report.json")
    if Path(args.output).suffix.lower() != ".sqlite":
        raise ValueError("Baked terrain output must end in .sqlite")
    if not args.plan and (Path(args.output).exists() or report_path.exists()):
        raise ValueError("Output or .report.json already exists; choose a new name")
    if args.cache_tiles < 1:
        raise ValueError("cache-tiles must be positive")
    with Progress(args.progress_interval, args.quiet) as progress:
        progress.phase("Checking footprint sources")
        attribution, receipts = attribution_for([args.input], args.attribution_file)
        progress.phase("Opening terrain", source=Path(args.terrain).name)
        ground = Terrain(args.terrain, args.cache_tiles, progress)
        try:
            with tempfile.TemporaryDirectory(prefix="atak-bake-", dir=args.work_dir) as work:
                db, report = prepare(
                    [args.input], ground, settings, Path(work) / "footprints.sqlite", progress
                )
                try:
                    report["source_receipts"] = receipts
                    print(json.dumps(report["counts"], indent=2), flush=True)
                    print(
                        f"Terrain zooms {ground.min_zoom}–{ground.max_zoom}; baking preserves the existing sampling resolution.",
                        flush=True,
                    )
                    if args.plan:
                        progress.phase("Plan complete", elapsed=f"{progress.elapsed:.1f} s")
                        print("Plan complete; no baked terrain created.")
                        return report
                    report = bake(
                        db, ground, args.output, report, attribution, progress, workers=args.workers
                    )
                finally:
                    db.close()
            progress.phase("Writing conversion report")
            report["elapsed_seconds"] = progress.elapsed
            write_json_new(report_path, report)
            print(
                f"Created {args.output}: {report['bake']['modified_tiles']:,} modified terrain tiles in {progress.elapsed:.1f} s. Keep the original terrain separately."
            )
            return report
        finally:
            ground.close()


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    try:
        run(args)
        return 0
    except (ValueError, OSError, sqlite3.Error, BrokenProcessPool) as error:
        print("Error:", error, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print(
            "Interrupted; partial working output is removed. A completed output, if present, is retained.",
            file=sys.stderr,
        )
        return 130


if __name__ == "__main__":
    sys.exit(main())
