"""Parallel/spatial preparation retains geometry, counters and source ordering."""

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

import numpy as np
from shapely.geometry import MultiPolygon, Polygon, box
from test_converter import feature

import buildings_to_atak
from atak_buildings.common import geographic_tile, tile_bounds
from atak_buildings.parallel import WorkerActivity
from atak_buildings.prepare import Settings, prepare
from atak_buildings.terrain import ConstantGround, Terrain, encode_tile, tile_key


class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def source(self, features):
        p = self.root / "footprints.geojsonl"
        p.write_text("\n".join(json.dumps(f) for f in features) + "\n")
        return p

    def run_prepare(self, path, ground, settings, label):
        db, report = prepare([path], ground, settings, self.root / (label + ".sqlite"))
        self.addCleanup(db.close)
        rows = [
            tuple(row)
            for row in db.execute(
                "SELECT geometry,west,south,east,north,lon,lat,base,bottom,top,height,minimum,height_source,source_id,tx,ty FROM buildings ORDER BY id"
            )
        ]
        return rows, report

    def terrain(self, tiles=1, cache=64):
        x, y = geographic_tile(-83.93, 35.96, 16)
        p = self.root / "ground.sqlite"
        with sqlite3.connect(p) as db:
            db.executescript(
                "CREATE TABLE tiles(key INTEGER PRIMARY KEY,provider TEXT,tile BLOB);CREATE TABLE ATAK_metadata(key TEXT,value TEXT);"
            )
            db.executemany(
                "INSERT INTO ATAK_metadata VALUES (?,?)",
                {
                    "srid": "4326",
                    "content": "terrain",
                    "mimeType": "application/vnd.mapbox-terrain-rgb",
                    "heights": "hae",
                }.items(),
            )
            for index in range(tiles):
                meta = {
                    "srid": 4326,
                    "heights": "ellipsoidal",
                    "tileIndex": {"z": 16, "x": x + index, "y": y},
                }
                db.execute(
                    "INSERT INTO tiles VALUES (?,?,?)",
                    (
                        tile_key(16, x + index, y),
                        "test",
                        encode_tile(np.full((256, 256), 300.0 + index), meta),
                    ),
                )
        ground = Terrain(p, cache)
        self.addCleanup(ground.close)
        return ground, x, y

    def rectangle(self, x, y, index=0):
        w, s, e, n = tile_bounds(16, x, y)
        left = 0.08 + 0.035 * (index % 20)
        top = 0.08 + 0.035 * (index // 20)
        return box(
            w + (e - w) * left,
            n - (n - s) * (top + 0.02),
            w + (e - w) * (left + 0.02),
            n - (n - s) * top,
        )

    def test_normalization_parallel_matches_serial_with_repairs_parts_and_duplicates(self):
        hole = Polygon(
            [(-83.93, 35.96), (-83.929, 35.96), (-83.929, 35.961), (-83.93, 35.961)],
            holes=[
                [(-83.9298, 35.9602), (-83.9298, 35.9605), (-83.9295, 35.9605), (-83.9295, 35.9602)]
            ],
        )
        bowtie = Polygon(
            [
                (-83.92, 35.96),
                (-83.919, 35.961),
                (-83.92, 35.961),
                (-83.919, 35.96),
                (-83.92, 35.96),
            ]
        )
        values = [
            feature(hole, height=12),
            feature(hole, height=12),
            feature(bowtie, height=9),
            feature(
                MultiPolygon(
                    [box(-83.91, 35.96, -83.909, 35.961), box(-83.90, 35.96, -83.899, 35.961)]
                ),
                height=15,
            ),
        ]
        p = self.source(values)
        a, ar = self.run_prepare(p, ConstantGround(300), Settings(workers=1), "serial")
        b, br = self.run_prepare(p, ConstantGround(300), Settings(workers=2), "parallel")
        self.assertEqual(a, b)
        self.assertEqual(ar["counts"], br["counts"])
        self.assertEqual(br["counts"]["duplicate_parts"], 1)
        self.assertEqual(br["counts"]["repaired_features"], 1)

    def test_spatial_order_reduces_cache_misses_without_extra_samples(self):
        ground, x, y = self.terrain(12, cache=2)
        p = self.source(
            [
                feature(self.rectangle(x + tile, y, copy), height=12)
                for copy in range(4)
                for tile in range(12)
            ]
        )
        rows, report = self.run_prepare(p, ground, Settings(workers=1), "ordered")
        self.assertEqual(len(rows), 48)
        self.assertEqual(report["ground"]["performance"]["sample_requests"], 48 * 9)
        self.assertEqual(report["ground"]["performance"]["tile_decodes"], 12)
        self.assertEqual(
            [row[13] for row in rows], [f"footprints.geojsonl:{i + 1}" for i in range(48)]
        )

    def test_parallel_ground_rows_match_serial_and_processes_are_observed(self):
        ground, x, y = self.terrain(12)
        p = self.source(
            [
                feature(self.rectangle(x + tile, y, copy), height=12)
                for copy in range(60)
                for tile in range(12)
            ]
        )
        a, ar = self.run_prepare(p, ground, Settings(workers=1), "one")
        other = Terrain(ground.path)
        self.addCleanup(other.close)
        b, br = self.run_prepare(p, other, Settings(workers=2), "two")
        self.assertEqual(a, b)
        self.assertEqual(ar["counts"], br["counts"])
        self.assertEqual(br["ground"]["performance"]["sample_requests"], len(b) * 9)
        activity = br["preparation"]["ground_sampling"]
        self.assertEqual(activity["processes_seen"], 2)
        self.assertGreater(activity["observed_overlapping_jobs"], 1)
        self.assertNotIn(str(os.getpid()), activity["processes"])

    def test_duplicates_outside_boundary_are_counted_as_outside_not_retained_duplicates(self):
        ground, x, y = self.terrain()
        inside = self.rectangle(x, y)
        outside = self.rectangle(x + 1, y)
        p = self.source(
            [
                feature(inside, height=12),
                feature(outside, height=12),
                feature(outside, height=12),
                feature(inside, height=12),
            ]
        )
        _, report = self.run_prepare(p, ground, Settings(workers=2), "crops")
        self.assertEqual(report["counts"]["building_parts"], 1)
        self.assertEqual(report["counts"]["outside_terrain_parts"], 2)
        self.assertEqual(report["counts"]["duplicate_parts"], 1)

    def test_parallel_missing_ground_error_keeps_source_context(self):
        ground, x, y = self.terrain()
        p = self.source(
            [feature(self.rectangle(x, y), height=12), feature(self.rectangle(x + 2, y), height=12)]
        )
        with self.assertRaisesRegex(ValueError, "footprints.geojsonl, feature 2: No valid terrain"):
            prepare(
                [p], ground, Settings(workers=2, terrain_crop=False), self.root / "failed.sqlite"
            )

    def test_parallel_missing_ground_skip_retains_matching_counts(self):
        ground, x, y = self.terrain()
        p = self.source(
            [feature(self.rectangle(x, y), height=12), feature(self.rectangle(x + 2, y), height=12)]
        )
        rows, report = self.run_prepare(
            p, ground, Settings(workers=2, terrain_crop=False, missing_ground="skip"), "skips"
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(report["counts"]["missing_ground_skipped"], 1)

    def test_parallel_opt_out_uses_coarse_fallback_and_reports_its_zoom(self):
        ground, x, y = self.terrain()
        ground.close()
        # An adjacent fine cell is supported only by this coarse parent.
        coarse_x, coarse_y = x // 2, y // 2
        metadata = {
            "srid": 4326,
            "heights": "ellipsoidal",
            "tileIndex": {"z": 15, "x": coarse_x, "y": coarse_y},
        }
        with sqlite3.connect(ground.path) as db:
            db.execute(
                "INSERT INTO tiles VALUES (?,?,?)",
                (
                    tile_key(15, coarse_x, coarse_y),
                    "coarse",
                    encode_tile(np.full((256, 256), 250.0), metadata),
                ),
            )
        fresh = Terrain(ground.path)
        self.addCleanup(fresh.close)
        other_x = x + 1 if x % 2 == 0 else x - 1
        path = self.source([feature(self.rectangle(other_x, y), height=12)])
        rows, report = self.run_prepare(
            path, fresh, Settings(workers=2, terrain_crop=False), "coarse"
        )
        self.assertEqual(rows[0][7], 250.0)
        self.assertEqual(report["ground"]["sampled_zooms"], [15])

    def test_preparation_worker_override_is_serial_and_validated(self):
        p = self.source([feature(height=12)])
        _, report = self.run_prepare(
            p, ConstantGround(300), Settings(workers=4, prepare_workers=1), "override"
        )
        self.assertEqual(report["preparation"]["workers"], 1)
        self.assertEqual(
            set(report["preparation"]["normalization"]["processes"]), {str(os.getpid())}
        )
        for value in [0, 65]:
            args = buildings_to_atak.parser().parse_args(
                [
                    str(p),
                    str(self.root / "output.3tz"),
                    "--ground-hae",
                    "300",
                    "--prepare-workers",
                    str(value),
                ]
            )
            with self.assertRaisesRegex(ValueError, "prepare-workers"):
                buildings_to_atak.run(args)

    def test_duplicate_height_provenance_and_first_source_are_preserved(self):
        geometry = box(-83.93, 35.96, -83.929, 35.961)
        p = self.source(
            [feature(geometry), feature(geometry, height=8), feature(geometry, height=8)]
        )
        rows, report = self.run_prepare(p, ConstantGround(300), Settings(workers=2), "provenance")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][12:14], ("default-assumption", "footprints.geojsonl:1"))
        self.assertEqual(report["counts"]["duplicate_parts"], 2)
        self.assertEqual(report["counts"]["default-assumption"], 1)
        self.assertNotIn("property:height", report["counts"])

    def test_activity_counts_real_overlap_and_bounds_its_event_sample(self):
        a = WorkerActivity()
        a.add((1, 1.0, 3.0, 1.0))
        a.add((2, 2.0, 4.0, 1.0))
        r = a.report(4.0)
        self.assertEqual(r["observed_overlapping_jobs"], 2)
        self.assertEqual(r["processes_seen"], 2)
        self.assertEqual(r["average_cpu_cores_in_jobs"], 0.5)
        for i in range(400):
            a.add((1, 10.0 + i, 10.5 + i, 0.1))
        self.assertEqual(a.report(500.0)["overlap_sample_jobs"], 256)


if __name__ == "__main__":
    unittest.main()
