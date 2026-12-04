#!/usr/bin/env python3
"""Check the converter's installed dependencies and SQLite RTree support."""

import importlib
import sqlite3
import sys
from pathlib import Path


def main():
    print("Python:", sys.version.split()[0])
    failures = []
    if sys.version_info < (3, 10):
        failures.append("Python 3.10+ is required")
    for name in ("numpy", "PIL", "shapely", "mapbox_earcut", "ijson"):
        try:
            module = importlib.import_module(name)
            print(f"{name}: {getattr(module, '__version__', 'available')}")
        except ImportError as error:
            failures.append(f"{name}: {error}")
    try:
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE VIRTUAL TABLE test USING rtree(id,west,east,south,north)")
        print("SQLite RTree: available")
    except sqlite3.Error as error:
        failures.append("SQLite RTree unavailable: " + str(error))
    license_file = Path(__file__).resolve().parent.parent / "docs/licenses/CDLA-Permissive-2.0.txt"
    if not license_file.exists() or license_file.stat().st_size < 1000:
        failures.append(
            "Missing full Microsoft data license; restore docs/licenses/CDLA-Permissive-2.0.txt"
        )
    for failure in failures:
        print("FAIL:", failure)
    print("Environment check " + ("failed" if failures else "passed"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
