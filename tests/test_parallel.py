"""Real process workers, bounded queues, output identity and failure cleanup."""

import json
import multiprocessing
import os
import sqlite3
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

import numpy as np
from shapely.geometry import Polygon, box
from test_converter import WorkingTest, feature

import bake_buildings
import buildings_to_atak
from atak_buildings.archive import write_archive
from atak_buildings.bake import bake
from atak_buildings.parallel import ordered_map
from atak_buildings.prepare import Settings, prepare
from atak_buildings.terrain import Terrain, decode_key, decode_tile, encode_tile, tile_key


def delayed_identity(value):
    time.sleep(0.08 if value == 0 else 0.02)
    return value, os.getpid()


def process_or_parent(value):
    return os.getpid(), callable(value)


def fail_on_one(value):
    if value == 1:
        raise ValueError("intentional worker failure")
    return value


class ProcessQueueTests(unittest.TestCase):
    def test_order_is_stable_and_input_consumption_is_bounded(self):
        pulled = []

        def source():
            for value in range(30):
                pulled.append(value)
                yield value

        result = ordered_map(delayed_identity, source(), workers=2)
        first = next(result)
        self.assertEqual(first[0], 0)
        self.assertEqual(len(pulled), 4)
        values = [first, *result]
        self.assertEqual([v for v, pid in values], list(range(30)))
        self.assertTrue(all(pid != os.getpid() for value, pid in values))

    def test_passthrough_can_contain_unpicklable_data(self):
        results = list(
            ordered_map(
                process_or_parent,
                [lambda: None, 1],
                workers=2,
                should_submit=lambda value: not callable(value),
            )
        )
        self.assertEqual(results[0], (os.getpid(), True))
        self.assertNotEqual(results[1][0], os.getpid())

    def test_worker_error_propagates_and_children_stop(self):
        before = {p.pid for p in multiprocessing.active_children()}
        with self.assertRaisesRegex(ValueError, "intentional worker failure"):
            list(ordered_map(fail_on_one, range(10), workers=2))
        self.assertEqual({p.pid for p in multiprocessing.active_children()} - before, set())

    def test_stopping_consumer_closes_workers_without_consuming_entire_input(self):
        before = {p.pid for p in multiprocessing.active_children()}
        pulled = []

        def source():
            for value in range(1000):
                pulled.append(value)
                yield value

        result = ordered_map(delayed_identity, source(), workers=2)
        self.assertEqual(next(result)[0], 0)
        result.close()
        self.assertEqual(len(pulled), 4)
        self.assertEqual({p.pid for p in multiprocessing.active_children()} - before, set())

    def test_invalid_worker_counts_rejected(self):
        for value in [0, -1, 65, True, 1.5]:
            with self.assertRaisesRegex(ValueError, "workers"):
                list(ordered_map(abs, [1], workers=value))
        for module in [buildings_to_atak, bake_buildings]:
            with tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                if module is buildings_to_atak:
                    args = module.parser().parse_args(
                        [
                            "missing.geojsonl",
                            str(root / "output.3tz"),
                            "--ground-hae",
                            "300",
                            "--workers",
                            "0",
                        ]
                    )
                else:
                    args = module.parser().parse_args(
                        [
                            "missing.geojsonl",
                            "ground.sqlite",
                            str(root / "output.sqlite"),
                            "--workers",
                            "65",
                        ]
                    )
                with self.assertRaisesRegex(ValueError, "workers"):
                    module.run(args)
                self.assertEqual(list(root.iterdir()), [])


class ParallelOutputTests(WorkingTest):
    def test_model_payloads_and_order_match_serial(self):
        geometries = [
            box(-83.93 + index * 0.015, 35.96, -83.9298 + index * 0.015, 35.9602)
            for index in range(6)
        ]
        db, report = self.prepared([feature(g, height=12) for g in geometries])
        one, two = self.root / "one.3tz", self.root / "two.3tz"
        for workers, path in [(1, one), (2, two)]:
            r = json.loads(json.dumps(report))
            r["settings"]["workers"] = workers
            write_archive(db, path, r, Settings(workers=workers))
        with zipfile.ZipFile(one) as a, zipfile.ZipFile(two) as b:
            self.assertEqual(a.namelist(), b.namelist())
            for name in a.namelist():
                if name.endswith(".b3dm"):
                    self.assertEqual(a.read(name), b.read(name))
            self.assertEqual(
                json.loads(a.read("tileset.json"))["root"],
                json.loads(b.read("tileset.json"))["root"],
            )

    def test_baked_arrays_nodata_and_unmodified_blobs_match_serial(self):
        heights = np.full((256, 256), 300.0)
        heights[:8, :8] = np.nan
        path, (z, x, y), _ = self.terrain(height=heights, include_coarse=True)
        untouched_key = tile_key(z, x + 4, y + 4)
        untouched_blob = encode_tile(
            np.full((256, 256), 300.0),
            {"srid": 4326, "heights": "ellipsoidal", "tileIndex": {"z": z, "x": x + 4, "y": y + 4}},
        )
        with sqlite3.connect(path) as source:
            source.execute(
                "INSERT INTO tiles VALUES (?,?,?)", (untouched_key, "Test", untouched_blob)
            )
        original = path.read_bytes()
        ground = Terrain(path)
        self.addCleanup(ground.close)
        db, report = prepare(
            [self.footprints([feature(height=12)])],
            ground,
            Settings(workers=1),
            self.root / "work.sqlite",
        )
        self.addCleanup(db.close)
        outputs = []
        for workers in [1, 2]:
            out = self.root / f"bake-{workers}.sqlite"
            r = json.loads(json.dumps(report))
            bake(db, ground, out, r, "test credits", workers=workers)
            outputs.append(out)
        with sqlite3.connect(outputs[0]) as a, sqlite3.connect(outputs[1]) as b:
            left = list(a.execute("SELECT key,tile FROM tiles ORDER BY key"))
            right = list(b.execute("SELECT key,tile FROM tiles ORDER BY key"))
        self.assertEqual(dict(left)[untouched_key], untouched_blob)
        self.assertEqual(dict(right)[untouched_key], untouched_blob)
        self.assertEqual([k for k, _ in left], [k for k, _ in right])
        for (key, blob), (other, value) in zip(left, right):
            heights, _ = decode_tile(blob, *decode_key(key))
            other_heights, _ = decode_tile(value, *decode_key(other))
            self.assertTrue(np.array_equal(heights, other_heights, equal_nan=True))
        self.assertEqual(path.read_bytes(), original)

    def test_failed_model_worker_does_not_install_archive(self):
        db, report = self.prepared([feature(height=12)])
        bad = Polygon([(0, 0), (0, 1), (0, 2), (0, 0)])
        db.execute("UPDATE buildings SET geometry=?", (bad.wkb,))
        output = self.root / "failure.3tz"
        with self.assertRaisesRegex(ValueError, "triangulation is empty"):
            write_archive(db, output, report, Settings(workers=2))
        self.assertFalse(output.exists())
        self.assertFalse(any(p.name.endswith(".partial") for p in self.root.iterdir()))

    def test_failed_bake_worker_does_not_install_database(self):
        path, _, _ = self.terrain()
        ground = Terrain(path)
        self.addCleanup(ground.close)
        db, report = prepare(
            [self.footprints([feature(height=12)])],
            ground,
            Settings(workers=1),
            self.root / "work.sqlite",
        )
        self.addCleanup(db.close)
        key = ground.db.execute("SELECT key FROM tiles").fetchone()[0]
        ground.close()
        with sqlite3.connect(path) as source:
            source.execute("UPDATE tiles SET tile=? WHERE key=?", (b"broken PNG", key))
        # Reopen the established snapshot without re-running constructor validation.
        ground.db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        output = self.root / "failure.sqlite"
        with self.assertRaisesRegex(ValueError, "not a PNG"):
            bake(db, ground, output, report, "credits", workers=2)
        self.assertFalse(output.exists())
        self.assertFalse(any(p.name.endswith(".partial") for p in self.root.iterdir()))


if __name__ == "__main__":
    unittest.main()
