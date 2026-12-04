#!/usr/bin/env python3
"""Check a completed .3tz archive without modifying it."""

import argparse
import json
import sys
import zipfile

from atak_buildings import __version__
from atak_buildings.progress import Progress, add_progress_options
from atak_buildings.validate import check_archive


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", help=".3tz model archive")
    p.add_argument(
        "--quick", action="store_true", help="Skip triangle-normal and full ZIP CRC scans"
    )
    p.add_argument("--version", action="version", version=__version__)
    add_progress_options(p)
    args = p.parse_args(argv)
    try:
        with Progress(args.progress_interval, args.quiet) as progress:
            progress.phase("Validating model archive")
            result = check_archive(args.archive, args.quick, progress)
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, KeyError, TypeError, OSError, zipfile.BadZipFile) as error:
        print("Error:", error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
