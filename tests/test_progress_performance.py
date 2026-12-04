"""NAS startup regression, I/O diagnostics, and status during a blocked operation."""

import io
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import buildings_to_atak
from atak_buildings.common import geographic_tile
from atak_buildings.progress import Progress
from atak_buildings.terrain import TILE_RANGE_SQL, Terrain, encode_tile, tile_key


class HeartbeatBuffer(io.StringIO):
    def __init__(self):
        super().__init__()
        self.heartbeat = threading.Event()

    def write(self, text):
        written = super().write(text)
        if threading.current_thread().name == "atak-progress" and "Waiting for NAS" in text:
            self.heartbeat.set()
        return written


class ProgressTests(unittest.TestCase):
    def test_heartbeat_while_main_thread_waits(self):
        output = HeartbeatBuffer()
        with Progress(0.01, stream=output) as progress:
            progress.phase("Opening terrain")
            with progress.activity("Waiting for NAS"):
                self.assertTrue(
                    output.heartbeat.wait(2), "No progress during a blocked main-thread operation"
                )
        self.assertIn("Opening terrain", output.getvalue())
        self.assertIn("Waiting for NAS", output.getvalue())
        self.assertFalse(progress._thread.is_alive())

    def test_quiet_mode_suppresses_progress(self):
        output = io.StringIO()
        with Progress(0.01, quiet=True, stream=output) as progress:
            progress.phase("Opening terrain")
            progress.update(features=100)
            progress.emit()
        self.assertEqual(output.getvalue(), "")
        self.assertIsNone(progress._thread)

    def test_zero_interval_keeps_phase_messages_without_thread(self):
        output = io.StringIO()
        with Progress(0, stream=output) as progress:
            progress.phase("Preparing buildings", features=0)
            progress.update(features=50)
            progress.phase("Building 3D models", completed="0/50")
        self.assertEqual(len(output.getvalue().splitlines()), 2)
        self.assertIsNone(progress._thread)

    def test_thread_stops_after_error(self):
        progress = Progress(0.01, stream=io.StringIO())
        with self.assertRaisesRegex(RuntimeError, "failure"):
            with progress:
                progress.phase("Opening terrain")
                raise RuntimeError("failure")
        self.assertFalse(progress._thread.is_alive())

    def test_invalid_interval_rejected(self):
        for interval in (-1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                Progress(interval)


class TerrainPerformanceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.path = self.root / "ground.sqlite"
        self.z = 16
        self.x, self.y = geographic_tile(-83.93, 35.96, self.z)
        self.key = tile_key(self.z, self.x, self.y)
        self.blobs = []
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
            for x in (self.x, self.x + 1):
                metadata = {
                    "srid": 4326,
                    "heights": "ellipsoidal",
                    "tileIndex": {"z": self.z, "x": x, "y": self.y},
                }
                blob = encode_tile(np.full((256, 256), 300.0), metadata)
                self.blobs.append(blob)
                db.execute(
                    "INSERT INTO tiles VALUES(?,?,?)", (tile_key(self.z, x, self.y), "Test", blob)
                )

    def test_large_database_startup_does_not_scan_all_entries(self):
        with sqlite3.connect(self.path) as db:
            db.executemany(
                "INSERT OR IGNORE INTO tiles VALUES(?,?,?)",
                ((self.key + i, "unused", b"padding") for i in range(1, 30001)),
            )
        connection = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        steps = [0]

        def count_steps():
            steps[0] += 1
            return int(steps[0] > 10000)

        connection.set_progress_handler(count_steps, 1)
        with patch("atak_buildings.terrain.sqlite3.connect", return_value=connection):
            ground = Terrain(self.path)
        self.addCleanup(ground.close)
        self.assertEqual((ground.min_zoom, ground.max_zoom), (16, 16))
        self.assertLess(steps[0], 1000)
        self.assertEqual(ground.stats["tile_queries"], 1)

    def test_indexed_extrema_return_same_bounds_as_original_query(self):
        with sqlite3.connect(self.path) as db:
            original = db.execute("SELECT MIN(key),MAX(key) FROM tiles").fetchone()
            optimized = db.execute(TILE_RANGE_SQL).fetchone()
        self.assertEqual(original, optimized)

    def test_cache_counters_measure_actual_tile_fetches(self):
        ground = Terrain(self.path, cache_tiles=1)
        self.addCleanup(ground.close)
        ground.tile(self.z, self.x, self.y)
        ground.tile(self.z, self.x + 1, self.y)
        original = ground.tile(self.z, self.x, self.y)
        self.assertEqual(float(original[0][0, 0]), 300)
        stats = ground.fingerprint()["performance"]
        self.assertEqual(stats["tile_queries"], 3)
        self.assertEqual(stats["tile_cache_hits"], 1)
        self.assertEqual(stats["tile_cache_misses"], 3)
        self.assertEqual(stats["tile_decodes"], 3)
        self.assertEqual(stats["tile_blob_bytes"], len(self.blobs[0]) * 2 + len(self.blobs[1]))

    def test_model_cli_shows_status_before_and_during_terrain_open(self):
        footprint = self.root / "buildings.geojsonl"
        footprint.write_text(
            json.dumps(
                {
                    "type": "Feature",
                    "properties": {"height": 10},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [-83.93001, 35.96],
                                [-83.93, 35.96],
                                [-83.93, 35.96001],
                                [-83.93001, 35.96001],
                                [-83.93001, 35.96],
                            ]
                        ],
                    },
                }
            )
            + "\n"
        )
        output = HeartbeatBuffer()
        real_terrain = Terrain

        def delayed_open(path, cache_tiles, progress):
            with progress.activity("Waiting for NAS"):
                self.assertTrue(output.heartbeat.wait(2))
            return real_terrain(path, cache_tiles, progress)

        with (
            patch("buildings_to_atak.Terrain", side_effect=delayed_open),
            patch("sys.stderr", output),
        ):
            result = buildings_to_atak.main(
                [
                    str(footprint),
                    str(self.root / "models.3tz"),
                    "--terrain",
                    str(self.path),
                    "--progress-interval",
                    "0.01",
                    "--plan",
                ]
            )
        self.assertEqual(result, 0)
        self.assertIn("Opening terrain", output.getvalue())
        self.assertIn("Waiting for NAS", output.getvalue())
        self.assertIn("Preparing buildings", output.getvalue())


if __name__ == "__main__":
    unittest.main()
