"""Boundary screening reuses foundation samples and skips unsupported buildings."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import numpy as np
from shapely import from_wkb
from shapely.geometry import box, mapping

from atak_buildings.common import geographic_tile, tile_bounds
from atak_buildings.prepare import Settings, prepare
from atak_buildings.terrain import MissingGround, Terrain, encode_tile, tile_key


class TerrainCropTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        x, y = geographic_tile(-83.93, 35.96, 16)
        self.x, self.y = x // 2 * 2, y // 2 * 2
        self.path = self.root / "ground.sqlite"
        with sqlite3.connect(self.path) as db:
            db.executescript(
                "CREATE TABLE tiles(key INTEGER PRIMARY KEY,provider TEXT,tile BLOB); CREATE TABLE ATAK_metadata(key TEXT,value TEXT);"
            )
            db.executemany(
                "INSERT INTO ATAK_metadata VALUES(?,?)",
                {
                    "srid": "4326",
                    "content": "terrain",
                    "mimeType": "application/vnd.mapbox-terrain-rgb",
                    "heights": "hae",
                }.items(),
            )
        self.add_tile(0, 0)

    def add_tile(self, dx, dy, heights=None, coarse=False):
        z, x, y = (15, self.x // 2, self.y // 2) if coarse else (16, self.x + dx, self.y + dy)
        heights = np.full((256, 256), 250.0 if coarse else 300.0) if heights is None else heights
        metadata = {"srid": 4326, "heights": "ellipsoidal", "tileIndex": {"z": z, "x": x, "y": y}}
        with sqlite3.connect(self.path) as db:
            db.execute(
                "INSERT OR REPLACE INTO tiles VALUES(?,?,?)",
                (tile_key(z, x, y), "test", encode_tile(heights, metadata)),
            )

    def rectangle(self, dx=0, dy=0, left=0.2, top=0.2, right=0.4, bottom=0.4):
        w, s, e, n = tile_bounds(16, self.x + dx, self.y + dy)
        return box(w + (e - w) * left, n - (n - s) * bottom, w + (e - w) * right, n - (n - s) * top)

    def run_prepare(self, geometries, settings=None):
        source = self.root / "buildings.geojsonl"
        source.write_text(
            "\n".join(
                json.dumps(
                    {"type": "Feature", "properties": {"height": 12}, "geometry": mapping(g)}
                )
                for g in geometries
            )
            + "\n"
        )
        ground = Terrain(self.path)
        self.addCleanup(ground.close)
        db, report = prepare(
            [source], ground, settings or Settings(workers=1), self.root / "work.sqlite"
        )
        self.addCleanup(db.close)
        return ground, db, report

    def test_irregular_three_tile_coverage_skips_missing_quadrant(self):
        self.add_tile(1, 0)
        self.add_tile(0, 1)
        self.add_tile(0, 0, coarse=True)
        _, _, report = self.run_prepare(
            [self.rectangle(0, 0), self.rectangle(1, 0), self.rectangle(0, 1), self.rectangle(1, 1)]
        )
        self.assertEqual(report["counts"]["building_parts"], 3)
        self.assertEqual(report["counts"]["outside_terrain_parts"], 1)

    def test_building_crossing_outer_edge_is_skipped_without_cutting(self):
        inside = self.rectangle()
        crossing = self.rectangle(left=0.8, right=1.2)
        _, db, report = self.run_prepare([inside, crossing])
        self.assertEqual(report["counts"]["building_parts"], 1)
        self.assertEqual(report["counts"]["outside_terrain_parts"], 1)
        saved = from_wkb(db.execute("SELECT geometry FROM buildings").fetchone()[0])
        self.assertTrue(saved.equals(inside))

    def test_partial_edge_tile_uses_existing_nodata_samples(self):
        heights = np.full((256, 256), 300.0)
        heights[:, 128:] = np.nan
        self.add_tile(0, 0, heights)
        _, _, report = self.run_prepare(
            [self.rectangle(left=0.1, right=0.2), self.rectangle(left=0.45, right=0.55)]
        )
        self.assertEqual(report["counts"]["building_parts"], 1)
        self.assertEqual(report["counts"]["outside_terrain_parts"], 1)

    def test_coarse_overview_cannot_expand_fine_coverage(self):
        self.add_tile(0, 0, coarse=True)
        ground = Terrain(self.path)
        self.addCleanup(ground.close)
        point = self.rectangle(1, 1).representative_point()
        self.assertEqual(ground.sample(point.x, point.y), 250)
        with self.assertRaises(MissingGround):
            ground.sample_finest(point.x, point.y)

    def test_shared_edge_samples_use_supported_side(self):
        ground, _, report = self.run_prepare([self.rectangle(left=0.8, right=1.0)])
        self.assertEqual(report["counts"]["building_parts"], 1)
        self.assertEqual(ground.used_zooms, {16})

    def test_inside_building_uses_only_original_nine_samples(self):
        ground, _, report = self.run_prepare([self.rectangle()])
        self.assertEqual(report["counts"]["building_parts"], 1)
        self.assertEqual(ground.stats["sample_requests"], 9)
        self.assertEqual(ground.stats["tile_queries"], 1)

    def test_opt_out_restores_coarse_fallback(self):
        self.add_tile(0, 0, coarse=True)
        _, _, report = self.run_prepare(
            [self.rectangle(), self.rectangle(1, 1)], Settings(terrain_crop=False)
        )
        self.assertEqual(report["counts"]["building_parts"], 2)


if __name__ == "__main__":
    unittest.main()
