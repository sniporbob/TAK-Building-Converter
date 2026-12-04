"""Geometry, datum alignment, packaging, downloader, and derivative regression tests."""

import gzip
import io
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
from shapely.geometry import MultiPolygon, Polygon, box, mapping

import bake_buildings
import buildings_to_atak
from atak_buildings.archive import write_archive
from atak_buildings.common import (
    geographic_tile,
    iter_features,
    json_bytes,
    new_output,
    tile_bounds,
    validate_bbox,
)
from atak_buildings.download import fetch_cached, quad_bounds, select_partitions
from atak_buildings.mesh import ecef, solid_triangles, to_gltf
from atak_buildings.prepare import Settings, height_info, meters, prepare
from atak_buildings.terrain import (
    ConstantGround,
    MissingGround,
    Terrain,
    decode_key,
    decode_tile,
    encode_tile,
    tile_key,
)
from atak_buildings.validate import check_archive


def feature(geometry=None, **properties):
    return {
        "type": "Feature",
        "properties": properties,
        "geometry": mapping(
            geometry if geometry is not None else box(-83.93, 35.96, -83.9298, 35.9602)
        ),
    }


class WorkingTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def footprints(self, features, name="buildings.geojsonl"):
        path = self.root / name
        path.write_bytes(b"\n".join(json_bytes(f) for f in features) + b"\n")
        return path

    def prepared(self, features, settings=None):
        path = self.footprints(features)
        db, report = prepare(
            [path], ConstantGround(300), settings or Settings(workers=1), self.root / "work.sqlite"
        )
        self.addCleanup(db.close)
        return db, report

    def terrain(self, zoom=16, height=None, include_coarse=False):
        path = self.root / "ground.sqlite"
        z = zoom
        x, y = geographic_tile(-83.93, 35.96, z)
        height = np.full((256, 256), 300.0) if height is None else height
        with sqlite3.connect(path) as db:
            db.executescript(
                "CREATE TABLE tiles(key INTEGER PRIMARY KEY, provider TEXT, tile BLOB); CREATE TABLE ATAK_metadata(key TEXT,value TEXT);"
            )
            metadata = {
                "srid": "4326",
                "content": "terrain",
                "mimeType": "application/vnd.mapbox-terrain-rgb",
                "heights": "hae",
            }
            db.executemany("INSERT INTO ATAK_metadata VALUES (?,?)", metadata.items())
            tile_meta = {
                "srid": 4326,
                "heights": "ellipsoidal",
                "tileIndex": {"z": z, "x": x, "y": y},
                "dataSource": "Synthetic test",
            }
            db.execute(
                "INSERT INTO tiles VALUES (?,?,?)",
                (tile_key(z, x, y), "Test", encode_tile(height, tile_meta)),
            )
            if include_coarse:
                cz, cx, cy = z - 1, x // 2, y // 2
                tile_meta = dict(tile_meta, tileIndex={"z": cz, "x": cx, "y": cy})
                db.execute(
                    "INSERT INTO tiles VALUES (?,?,?)",
                    (
                        tile_key(cz, cx, cy),
                        "Test",
                        encode_tile(np.full((256, 256), 250.0), tile_meta),
                    ),
                )
        return path, (z, x, y), tile_bounds(z, x, y)


class HeightTests(unittest.TestCase):
    def test_units_and_sentinels(self):
        self.assertAlmostEqual(meters("10 ft"), 3.048)
        self.assertAlmostEqual(meters(10, "feet"), 3.048)
        self.assertEqual(meters("10 m", "feet"), 10)
        for value in (None, -1, "NaN", "inf", True, "10;12"):
            self.assertIsNone(meters(value))

    def test_null_height_is_an_assumption(self):
        for value in (None, -1, 0):
            self.assertEqual(
                height_info({"height": value}, Settings(workers=1)), (8, 0, "default-assumption")
            )

    def test_levels_fallback(self):
        self.assertEqual(
            height_info({"building:levels": "3"}, Settings(workers=1)), (9, 0, "levels-assumption")
        )

    def test_explicit_property_disables_levels(self):
        self.assertEqual(
            height_info({"height": 99, "building:levels": 4}, Settings(height_property="custom"))[
                0
            ],
            8,
        )

    def test_no_silent_height_clamping(self):
        with self.assertRaisesRegex(ValueError, "exceeds"):
            height_info({"height": 2000}, Settings(workers=1))
        with self.assertRaisesRegex(ValueError, "min_height"):
            height_info({"height": 3, "min_height": 4}, Settings(workers=1))

    def test_missing_height_policies(self):
        self.assertIsNone(height_info({}, Settings(missing_height="skip")))
        with self.assertRaisesRegex(ValueError, "no usable height"):
            height_info({}, Settings(missing_height="error"))


class TerrainTests(WorkingTest):
    def test_geographic_key_roundtrip(self):
        for z in (0, 1, 8, 16, 22, 28):
            for x, y in ((0, 0), ((2 << z) - 1, (1 << z) - 1)):
                self.assertEqual(decode_key(tile_key(z, x, y)), (z, x, y))

    def test_encoding_and_nodata(self):
        values = np.linspace(-90, 500, 256 * 256).reshape(256, 256)
        values[0, 0] = np.nan
        metadata = {"srid": 4326, "heights": "ellipsoidal", "tileIndex": {"z": 2, "x": 3, "y": 1}}
        decoded, found = decode_tile(encode_tile(values, metadata), 2, 3, 1)
        self.assertTrue(np.isnan(decoded[0, 0]))
        self.assertLessEqual(np.nanmax(np.abs(decoded - values)), 0.050001)
        self.assertEqual(found, metadata)

    def test_inclusive_edge_sampling_uses_255_intervals(self):
        u, v = np.meshgrid(np.arange(256), np.arange(256))
        path, tile, (w, s, e, n) = self.terrain(height=300 + u * 0.2 + v * 0.3)
        ground = Terrain(path)
        self.addCleanup(ground.close)
        self.assertAlmostEqual(
            ground.sample(w + (e - w) * 0.375, n - (n - s) * 0.25),
            300 + 255 * 0.375 * 0.2 + 255 * 0.25 * 0.3,
            places=6,
        )

    def test_nodata_falls_back_without_zero_fill(self):
        path, _, (w, s, e, n) = self.terrain(
            height=np.full((256, 256), np.nan), include_coarse=True
        )
        ground = Terrain(path)
        self.addCleanup(ground.close)
        self.assertEqual(ground.sample((w + e) / 2, (s + n) / 2), 250)
        self.assertEqual(ground.used_zooms, {15})
        with self.assertRaises(MissingGround):
            ground.sample(0, 0)

    def test_invalid_png_and_datum_rejected(self):
        metadata = {"srid": 4326, "heights": "orthometric", "tileIndex": {"z": 1, "x": 1, "y": 1}}
        blob = encode_tile(np.zeros((256, 256)), metadata)
        with self.assertRaisesRegex(ValueError, "ellipsoidal"):
            decode_tile(blob, 1, 1, 1)
        corrupt = bytearray(blob)
        corrupt[-5] ^= 1
        with self.assertRaises(ValueError):
            decode_tile(corrupt, 1, 1, 1)

    def test_unfinished_terrain_rejected(self):
        path, _, _ = self.terrain()
        with sqlite3.connect(path) as db:
            db.executescript(
                "CREATE TABLE atak_terrain_job(id INTEGER,state TEXT); INSERT INTO atak_terrain_job VALUES(1,'paused');"
            )
        with self.assertRaisesRegex(ValueError, "unfinished"):
            Terrain(path)


class InputTests(WorkingTest):
    def test_malformed_collection_reports_a_value_error(self):
        path = self.root / "broken.geojson"
        path.write_text('{"type":"FeatureCollection","features":[', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Malformed or truncated"):
            list(iter_features(path))

    def test_multipolygon_parts_survive(self):
        first = box(-83.93, 35.96, -83.9298, 35.9602)
        second = box(-83.92, 35.96, -83.9198, 35.9602)
        _, report = self.prepared([feature(MultiPolygon([first, second]), height=12)])
        self.assertEqual(report["counts"]["building_parts"], 2)

    def test_geojson_and_gzip_streaming(self):
        value = json.loads(json_bytes(feature(height=12)))
        path = self.root / "collection.geojson"
        path.write_bytes(json_bytes({"features": [value], "type": "FeatureCollection"}))
        self.assertEqual(list(iter_features(path)), [value])
        path = self.root / "buildings.csv.gz"
        with gzip.open(path, "wt") as out:
            out.write(json.dumps(value) + "\n")
        self.assertEqual(list(iter_features(path)), [value])

    def test_late_legacy_crs_is_rejected(self):
        path = self.root / "collection.geojson"
        path.write_bytes(
            json_bytes(
                {
                    "type": "FeatureCollection",
                    "features": [feature()],
                    "crs": {"type": "name", "properties": {"name": "EPSG:3857"}},
                }
            )
        )
        with self.assertRaisesRegex(ValueError, "Legacy"):
            list(iter_features(path))

    def test_invalid_bbox_and_projected_coordinates(self):
        for bbox in ((1, 2, 0, 3), (-180, -90, 180, 90), (0, 0, float("nan"), 1)):
            with self.assertRaises(ValueError):
                validate_bbox(bbox)
        path = self.footprints([feature(box(100000, 100000, 100010, 100010), height=10)])
        with self.assertRaisesRegex(ValueError, "WGS84"):
            prepare([path], ConstantGround(0), Settings(workers=1), self.root / "work.sqlite")

    def test_parts_dedup_and_height_sources(self):
        geometry = box(-83.93, 35.96, -83.9298, 35.9602)
        db, report = self.prepared(
            [
                feature(geometry, height=12),
                feature(geometry, height=12),
                feature(box(-83.92, 35.96, -83.9198, 35.9602)),
            ]
        )
        self.assertEqual(report["counts"]["building_parts"], 2)
        self.assertEqual(report["counts"]["duplicate_parts"], 1)
        self.assertEqual(report["counts"]["default-assumption"], 1)

    def test_geometry_repair(self):
        bowtie = Polygon(
            [
                (-83.93, 35.96),
                (-83.929, 35.961),
                (-83.93, 35.961),
                (-83.929, 35.96),
                (-83.93, 35.96),
            ]
        )
        db, report = self.prepared([feature(bowtie, height=12)])
        self.assertEqual(report["counts"]["repaired_features"], 1)
        self.assertEqual(report["counts"]["building_parts"], 2)

    def test_bbox_keeps_whole_footprint(self):
        geom = box(-83.93, 35.96, -83.9298, 35.9602)
        db, report = self.prepared(
            [feature(geom, height=12)], Settings(bbox=(-83.9299, 35.9601, -83.9297, 35.9603))
        )
        self.assertEqual(report["bounds_wsen"], list(geom.bounds))


class MeshTests(WorkingTest):
    def test_ecef_axes_and_loader_rotation(self):
        self.assertTrue(np.allclose(ecef(0, 0, 300), [6378437, 0, 0]))
        values = np.array([[10, 20, 30], [-1, 4, 8]])
        gltf = to_gltf(values)
        after = np.stack([gltf[:, 0], -gltf[:, 2], gltf[:, 1]], axis=1)
        self.assertTrue(np.array_equal(after, values))

    def test_courtyard_is_open_and_solid_closed(self):
        polygon = Polygon(
            [(-83.93, 35.96), (-83.929, 35.96), (-83.929, 35.961), (-83.93, 35.961)],
            [[(-83.9298, 35.9602), (-83.9298, 35.9608), (-83.9292, 35.9608), (-83.9292, 35.9602)]],
        )
        from shapely.geometry.polygon import orient

        triangles = np.array(list(solid_triangles(orient(polygon), 298, 312)))
        self.assertEqual(len(triangles), 32)
        local = triangles - ecef(-83.9295, 35.9605, 300)
        volume = np.sum(np.einsum("ij,ij->i", local[:, 0], np.cross(local[:, 1], local[:, 2]))) / 6
        self.assertGreater(volume, 0)
        # Count every undirected edge twice; courtyard roof does not cap the hole.
        from collections import Counter

        edges = Counter()
        for triangle in triangles:
            for a, b in ((0, 1), (1, 2), (2, 0)):
                edges[tuple(sorted((tuple(triangle[a]), tuple(triangle[b]))))] += 1
        self.assertTrue(all(v == 2 for v in edges.values()))

    def test_archive_and_dense_tile_subdivision(self):
        values = [
            feature(box(-83.93 + i * 0.00015, 35.96, -83.9299 + i * 0.00015, 35.9601), height=12)
            for i in range(6)
        ]
        db, report = self.prepared(values)
        output = self.root / "buildings.3tz"
        write_archive(db, output, report, Settings(workers=1), buildings_per_tile=2)
        result = check_archive(output)
        self.assertGreaterEqual(result["model_tiles"], 3)
        self.assertEqual(result["triangles"], 6 * 12)
        with zipfile.ZipFile(output) as z:
            self.assertEqual(z.namelist()[-1], "@3dtilesIndex1@")
            manifest = json.loads(z.read("manifest.json"))
            self.assertEqual(manifest["counts"]["building_parts"], 6)

    def test_corrupt_archive_index_fails(self):
        db, report = self.prepared([feature(height=12)])
        output = self.root / "buildings.3tz"
        write_archive(db, output, report, Settings(workers=1))
        broken = self.root / "broken.3tz"
        with zipfile.ZipFile(output) as src, zipfile.ZipFile(broken, "w") as dst:
            for info in src.infolist():
                data = src.read(info.filename)
                if info.filename == "@3dtilesIndex1@":
                    data = b"\0" * len(data)
                dst.writestr(info, data)
        with self.assertRaisesRegex(ValueError, "index"):
            check_archive(broken)


class BakeTests(WorkingTest):
    def test_baking_updates_all_zooms(self):
        ground_path, (z, x, y), (w, s, e, n) = self.terrain(include_coarse=True)
        path = self.footprints(
            [
                feature(
                    box(w + (e - w) * 0.1, s + (n - s) * 0.1, w + (e - w) * 0.9, s + (n - s) * 0.9),
                    height=12,
                )
            ]
        )
        output = self.root / "baked.sqlite"
        self.assertEqual(bake_buildings.main([str(path), str(ground_path), str(output)]), 0)
        report = json.loads(Path(str(output) + ".report.json").read_text())
        self.assertEqual(set(report["bake"]["raised_samples_by_zoom"]), {"15", "16"})

    def test_roofs_change_terrain_without_modifying_source_or_holes(self):
        ground_path, (z, x, y), (w, s, e, n) = self.terrain()
        outer = box(w + (e - w) * 0.1, s + (n - s) * 0.1, w + (e - w) * 0.9, s + (n - s) * 0.9)
        inner = box(w + (e - w) * 0.4, s + (n - s) * 0.4, w + (e - w) * 0.6, s + (n - s) * 0.6)
        path = self.footprints([feature(outer.difference(inner), height=12)])
        original = ground_path.read_bytes()
        output = self.root / "baked.sqlite"
        result = bake_buildings.main([str(path), str(ground_path), str(output)])
        self.assertEqual(result, 0)
        self.assertEqual(original, ground_path.read_bytes())
        with sqlite3.connect(output) as db:
            values, _ = decode_tile(db.execute("SELECT tile FROM tiles").fetchone()[0], z, x, y)
        self.assertEqual(values[128, 128], 300)
        self.assertEqual(values[64, 64], 312)
        self.assertEqual(values[0, 0], 300)
        with self.assertRaisesRegex(ValueError, "already contains"):
            Terrain(output)


class DownloadTests(WorkingTest):
    def test_truncated_download_does_not_install_cache(self):
        class Response(io.BytesIO):
            headers = {"Content-Length": "20"}

            def geturl(self):
                return "https://example.org/short.gz"

        with patch("urllib.request.urlopen", return_value=Response(b"short")):
            with self.assertRaisesRegex(ValueError, "Download failed"):
                fetch_cached("https://example.org/short.gz", self.root, retries=0)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_quadkey_bounds_and_partition_selection(self):
        self.assertTrue(np.allclose(quad_bounds("0"), [-180, 0, 0, 85.0511287798066]))
        path = self.root / "index.csv"
        path.write_text(
            "Location,QuadKey,Url,Size\nUnitedStates,032003002,https://example.org/a.gz,1MB\nElsewhere,3,https://example.org/b.gz,2MB\n"
        )
        rows = select_partitions(path, (-83.94, 35.95, -83.92, 35.97), region="UnitedStates")
        self.assertEqual(len(rows), 1)

    def test_verified_cache_and_offline_mode(self):
        url = "https://example.org/source.gz"
        blob = gzip.compress(b"example")

        class Response(io.BytesIO):
            headers = {"Content-Length": str(len(blob))}

            def geturl(self):
                return url

        with patch("urllib.request.urlopen", return_value=Response(blob)) as request:
            path, receipt = fetch_cached(url, self.root, retries=0)
        self.assertEqual(request.call_count, 1)
        with patch("urllib.request.urlopen", side_effect=AssertionError("network forbidden")):
            cached, found = fetch_cached(url, self.root, offline=True)
        self.assertEqual(path, cached)
        path.write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "checksum"):
            fetch_cached(url, self.root, offline=True)

    def test_offline_miss_and_http_rejected(self):
        with self.assertRaisesRegex(ValueError, "Not cached"):
            fetch_cached("https://example.org/a", self.root, offline=True)
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            fetch_cached("http://example.org/a", self.root)


class CLITests(WorkingTest):
    def test_bad_source_receipt_is_not_ignored(self):
        path = self.footprints([feature(height=12)])
        Path(str(path) + ".sources.json").write_text('{"output_sha256":"wrong"}', encoding="utf-8")
        output = self.root / "buildings.3tz"
        self.assertEqual(buildings_to_atak.main([str(path), str(output), "--ground-hae", "300"]), 2)
        self.assertFalse(output.exists())

    def test_output_appearing_during_work_is_preserved(self):
        output = self.root / "result"
        with self.assertRaises(FileExistsError):
            with new_output(output) as temp:
                temp.write_bytes(b"replacement")
                output.write_bytes(b"other writer")
        self.assertEqual(output.read_bytes(), b"other writer")

    def test_complete_model_cli_and_plan(self):
        path = self.footprints([feature(height=12)])
        output = self.root / "buildings.3tz"
        arguments = [str(path), str(output), "--ground-hae", "300"]
        self.assertEqual(buildings_to_atak.main(arguments + ["--plan"]), 0)
        self.assertFalse(output.exists())
        self.assertEqual(buildings_to_atak.main(arguments), 0)
        self.assertTrue(Path(str(output) + ".report.json").exists())
        before = output.read_bytes()
        self.assertEqual(buildings_to_atak.main(arguments), 2)
        self.assertEqual(before, output.read_bytes())

    def test_atomic_failure_does_not_install_output(self):
        output = self.root / "result"
        with self.assertRaisesRegex(ValueError, "test failure"):
            with new_output(output) as temp:
                temp.write_bytes(b"partial")
                raise ValueError("test failure")
        self.assertFalse(output.exists())
        output.write_bytes(b"original")
        with self.assertRaises(ValueError):
            with new_output(output):
                pass
        self.assertEqual(output.read_bytes(), b"original")


if __name__ == "__main__":
    unittest.main()
