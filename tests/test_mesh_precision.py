"""A real near-collinear outline must survive float32 model storage."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from atak_buildings.mesh import build_b3dm
from atak_buildings.prepare import Settings, prepare
from atak_buildings.terrain import ConstantGround
from atak_buildings.validate import check_b3dm


class MeshPrecisionTests(unittest.TestCase):
    def test_near_collinear_roof_does_not_abort_archive_validation(self):
        fixture = Path(__file__).parent / "fixtures" / "precision_sliver.geojsonl"
        with tempfile.TemporaryDirectory() as temp:
            db, report = prepare(
                [fixture], ConstantGround(300), Settings(workers=1), Path(temp) / "work.sqlite"
            )
            try:
                self.assertEqual(report["counts"]["building_parts"], 2)
                db.row_factory = sqlite3.Row
                blob, region, count = build_b3dm(
                    list(db.execute("SELECT * FROM buildings ORDER BY id"))
                )
                self.assertEqual(check_b3dm(blob), count)
                self.assertGreater(count, 12)
                self.assertLess(region[0], region[2])
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
