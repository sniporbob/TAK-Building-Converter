#!/usr/bin/env python3
"""Convert WGS84 building footprints into an offline ATAK .3tz model archive."""

import argparse
import json
import math
import sqlite3
import sys
import tempfile
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

from atak_buildings.archive import write_archive
from atak_buildings.cli import add_options, attribution_for, settings_from_args
from atak_buildings.common import write_json_new
from atak_buildings.prepare import prepare
from atak_buildings.progress import Progress
from atak_buildings.terrain import ConstantGround, Terrain


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input", nargs="+", help="One or more local GeoJSON/GeoJSONL footprint files")
    p.add_argument("output", help="New .3tz model archive")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument(
        "--terrain", help="Original completed HAE terrain .sqlite from ATAK Lidar Converter"
    )
    g.add_argument(
        "--ground-hae", type=float, help="Explicit constant WGS84 HAE meters for a flat test area"
    )
    add_options(p)
    p.add_argument(
        "--tile-zoom",
        type=int,
        default=14,
        help="Initial geographic model tile zoom (default: 14; range 8–20)",
    )
    p.add_argument(
        "--buildings-per-tile",
        type=int,
        default=512,
        help="Maximum polygon parts per leaf; dense groups subdivide (default: 512)",
    )
    p.add_argument(
        "--color",
        default="707070",
        help="Opaque sRGB building color as RRGGBB (default: 707070 concrete gray)",
    )
    p.add_argument(
        "--skirt",
        type=float,
        default=2,
        help="Meters to extend ordinary walls below sampled ground (default: 2)",
    )
    p.add_argument(
        "--cache-tiles",
        type=int,
        default=64,
        help="Decoded ground tiles kept in memory (default: 64, approximately 32 MiB)",
    )
    return p


def run(args):
    settings = settings_from_args(args)
    if Path(args.output).suffix.lower() != ".3tz":
        raise ValueError("Model output must end in .3tz")
    report_path = Path(str(args.output) + ".report.json")
    if not args.plan and (Path(args.output).exists() or report_path.exists()):
        raise ValueError("Output or .report.json exists; choose a new name")
    if not 8 <= args.tile_zoom <= 20 or not 1 <= args.buildings_per_tile <= 10000:
        raise ValueError("tile-zoom must be 8–20; buildings-per-tile must be 1–10000")
    if not math.isfinite(args.skirt) or args.skirt < 0 or args.cache_tiles < 1:
        raise ValueError("skirt must be finite and non-negative; cache-tiles must be positive")
    try:
        color = tuple(bytes.fromhex(args.color.removeprefix("#")))
        if len(color) != 3:
            raise ValueError()
    except ValueError:
        raise ValueError("color must be six hex digits: RRGGBB") from None
    settings.tile_zoom, settings.skirt = args.tile_zoom, args.skirt
    with Progress(args.progress_interval, args.quiet) as progress:
        progress.phase("Checking footprint sources")
        attribution, source_receipts = attribution_for(args.input, args.attribution_file)
        progress.phase(
            "Opening terrain", source=Path(args.terrain).name if args.terrain else "constant HAE"
        )
        ground = (
            Terrain(args.terrain, args.cache_tiles, progress)
            if args.terrain
            else ConstantGround(args.ground_hae)
        )
        try:
            with tempfile.TemporaryDirectory(prefix="atak-buildings-", dir=args.work_dir) as work:
                db, report = prepare(
                    args.input, ground, settings, Path(work) / "footprints.sqlite", progress
                )
                try:
                    report["source_receipts"] = source_receipts
                    print(json.dumps(report["counts"], indent=2), flush=True)
                    if args.plan:
                        progress.phase("Plan complete", elapsed=f"{progress.elapsed:.1f} s")
                        print("Plan complete; no model output created.")
                        return report
                    report = write_archive(
                        db,
                        args.output,
                        report,
                        settings,
                        args.buildings_per_tile,
                        color,
                        attribution,
                        progress,
                    )
                finally:
                    db.close()
            progress.phase("Writing conversion report")
            report["elapsed_seconds"] = progress.elapsed
            write_json_new(report_path, report)
            print(
                f"Created {args.output}: {report['model_tiles']:,} tiles, {report['triangles']:,} triangles in {progress.elapsed:.1f} s. Copy the .3tz to the phone."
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
            "Interrupted; no unfinished archive is installed. Rerun with the same unused output name.",
            file=sys.stderr,
        )
        return 130


if __name__ == "__main__":
    sys.exit(main())
