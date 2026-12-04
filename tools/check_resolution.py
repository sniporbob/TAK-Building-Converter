#!/usr/bin/env python3
"""Calculate the companion Lidar Converter's geographic terrain sample spacing."""

import argparse
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from atak_buildings import __version__  # noqa: E402


def sample_spacing(zoom, latitude):
    """Return local WGS84 east/west and north/south spacing in meters.

    This uses the ellipsoid's local metric, which is adequate for displaying
    terrain sample distances rounded to centimeters. Samples include both
    tile edges, so a 256-sample tile contains 255 intervals.
    """
    if not 0 <= zoom <= 28 or not isinstance(zoom, int):
        raise ValueError("zoom must be an integer from 0 to 28")
    if not math.isfinite(latitude) or not -85.05112878 <= latitude <= 85.05112878:
        raise ValueError("latitude must be finite and within ±85.05112878 degrees")
    a, flattening = 6378137.0, 1 / 298.257223563
    eccentricity_squared = flattening * (2 - flattening)
    phi = math.radians(latitude)
    denominator = 1 - eccentricity_squared * math.sin(phi) ** 2
    meridional = a * (1 - eccentricity_squared) / denominator**1.5
    prime_vertical = a / math.sqrt(denominator)
    step_radians = math.radians(180 / (2**zoom * 255))
    return prime_vertical * math.cos(phi) * step_radians, meridional * step_radians


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--latitude", type=float, default=36, help="Latitude in degrees (default: 36)"
    )
    parser.add_argument(
        "--zoom",
        nargs="+",
        type=int,
        default=[16, 17, 19],
        help="One or more stored terrain zooms (default: 16 17 19)",
    )
    parser.add_argument(
        "--json", action="store_true", help="Print structured results instead of a table"
    )
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args(argv)
    try:
        rows = []
        for zoom in args.zoom:
            ew, ns = sample_spacing(zoom, args.latitude)
            rows.append({"zoom": zoom, "east_west_m": ew, "north_south_m": ns})
    except ValueError as error:
        parser.error(str(error))
    if args.json:
        print(
            json.dumps(
                {
                    "latitude_degrees": args.latitude,
                    "ellipsoid": "WGS84",
                    "samples_per_side": 256,
                    "intervals_per_side": 255,
                    "rows": rows,
                },
                indent=2,
            )
        )
    else:
        print(f"WGS84 spacing at {args.latitude:g}° latitude; 256 samples / 255 intervals per tile")
        print("Zoom    East–west (m)    North–south (m)")
        for row in rows:
            print(
                f"{row['zoom']:>4}    {row['east_west_m']:>13.6f}    {row['north_south_m']:>15.6f}"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
