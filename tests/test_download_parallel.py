"""Parallel filtering of one gzip, bounded concurrent acquisition and safe failures."""

import contextlib
import gzip
import hashlib
import io
import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import CancelledError
from pathlib import Path
from unittest.mock import patch

from shapely.geometry import Polygon, box, mapping

import download_buildings
from atak_buildings.common import json_bytes
from atak_buildings.download import _source_files, download, fetch_cached


class Response(io.BytesIO):
    def __init__(self, url, data, after=None):
        super().__init__(data)
        self.url = url
        self.headers = {"Content-Length": str(len(data))}
        self.after = after

    def geturl(self):
        return self.url

    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            if self.after:
                self.after()


class DownloadParallelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache = self.root / "cache"
        self.index = self.root / "index.csv"
        self.rows = [
            {
                "Location": "UnitedStates",
                "QuadKey": "032003002",
                "Url": f"https://example.org/part-{i}.gz",
            }
            for i in range(3)
        ]
        self.write_index(self.rows[:1])

    def write_index(self, rows):
        self.index.write_text(
            "Location,QuadKey,Url\n"
            + "".join(f"{r['Location']},{r['QuadKey']},{r['Url']}\n" for r in rows)
        )

    def feature(self, index=0, geometry=None):
        return {
            "type": "Feature",
            "id": str(index),
            "properties": {"height": 12},
            "geometry": mapping(
                geometry if geometry is not None else box(-83.939, 35.951, -83.938, 35.952)
            ),
        }

    def seed(self, row, blob):
        self.cache.mkdir(exist_ok=True)
        name = hashlib.sha256(row["Url"].encode()).hexdigest() + ".csv.gz"
        target = self.cache / name
        target.write_bytes(blob)
        Path(str(target) + ".json").write_text(
            json.dumps(
                {
                    "url": row["Url"],
                    "sha256": hashlib.sha256(blob).hexdigest(),
                    "size_bytes": len(blob),
                }
            )
        )
        return target

    def args(self, name="out", workers=1, threads=1, offline=True):
        args = download_buildings.parser().parse_args(
            [
                str(self.root / (name + ".geojsonl")),
                "--bbox",
                "-83.94",
                "35.95",
                "-83.92",
                "35.97",
                "--region",
                "UnitedStates",
                "--index-file",
                str(self.index),
                "--cache-dir",
                str(self.cache),
                "--workers",
                str(workers),
                "--download-threads",
                str(threads),
                "--quiet",
            ]
        )
        args.offline = offline
        return args

    def run_download(self, args):
        with contextlib.redirect_stdout(io.StringIO()):
            return download(args)

    def assert_no_output(self, args):
        self.assertFalse(Path(args.output).exists())
        self.assertFalse(Path(args.output + ".sources.json").exists())
        self.assertFalse(any(p.name.endswith(".partial") for p in self.root.rglob("*")))

    def test_single_partition_parallel_chunks_are_ordered_and_byte_identical(self):
        lines = [json_bytes(self.feature(i)) for i in range(3500)]
        lines.insert(30, b"")
        lines.insert(2050, b"")
        self.seed(self.rows[0], gzip.compress(b"\n".join(lines) + b"\n"))
        with patch(
            "urllib.request.urlopen", side_effect=AssertionError("offline must not use HTTP")
        ):
            one = self.run_download(self.args("serial"))
            two = self.run_download(self.args("parallel", workers=2, threads=3))
        self.assertEqual(
            (self.root / "serial.geojsonl").read_bytes(),
            (self.root / "parallel.geojsonl").read_bytes(),
        )
        self.assertEqual(two["features"], 3500)
        self.assertEqual(two["features_with_positive_height"], 3500)
        self.assertEqual(two["parallel"]["rows_scanned"], 3502)
        self.assertGreater(two["parallel"]["chunks_filtered"], 2)
        self.assertEqual(one["partitions"], two["partitions"])
        self.assertEqual(one["output_sha256"], two["output_sha256"])
        self.assertEqual(
            [
                json.loads(line)["id"]
                for line in (self.root / "parallel.geojsonl").read_text().splitlines()
            ],
            [str(i) for i in range(3500)],
        )

    def test_administrative_boundary_is_initialized_in_workers(self):
        boundary = Polygon(
            [
                (-83.94, 35.95),
                (-83.92, 35.95),
                (-83.92, 35.96),
                (-83.93, 35.96),
                (-83.93, 35.97),
                (-83.94, 35.97),
            ]
        )
        features = [
            self.feature(0),
            self.feature(1, box(-83.925, 35.965, -83.924, 35.966)),
            self.feature(2, box(-83.931, 35.965, -83.929, 35.966)),
        ]
        self.seed(self.rows[0], gzip.compress(b"\n".join(json_bytes(f) for f in features) + b"\n"))
        args = self.args(workers=2)
        args.state = "TN"
        args.county = "Knox"
        args.bbox = None
        with (
            patch(
                "atak_buildings.admin.resolve_boundary",
                return_value=(
                    boundary,
                    {"display_name": "Knox County, Tennessee", "geoid": "47093"},
                ),
            ),
            patch("urllib.request.urlopen", side_effect=AssertionError("offline")),
        ):
            result = self.run_download(args)
        self.assertEqual(result["features"], 1)
        self.assertEqual(json.loads(Path(args.output).read_text())["id"], "0")
        self.assertIn("Census Bureau", result["attribution"])

    def test_download_threads_overlap_and_output_stays_in_index_order(self):
        self.write_index(self.rows)
        lock = threading.Lock()
        active = peak = 0
        finished = []

        def serve(request, **kwargs):
            nonlocal active, peak
            index = int(request.full_url.split("part-")[1].split(".")[0])
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.08 if index == 0 else 0.01)

            def done():
                nonlocal active
                with lock:
                    active -= 1
                    finished.append(index)

            blob = gzip.compress(json_bytes(self.feature(index)) + b"\n")
            return Response(request.full_url, blob, done)

        with patch("urllib.request.urlopen", side_effect=serve) as requests:
            result = self.run_download(self.args(workers=2, threads=2, offline=False))
        self.assertEqual(requests.call_count, 3)
        self.assertEqual(peak, 2)
        self.assertNotEqual(finished, [0, 1, 2])
        self.assertEqual(
            [
                json.loads(line)["id"]
                for line in (self.root / "out.geojsonl").read_text().splitlines()
            ],
            ["0", "1", "2"],
        )
        self.assertEqual([r["url"] for r in result["partitions"]], [r["Url"] for r in self.rows])

    def test_prefetch_is_bounded_and_stops_when_consumer_closes(self):
        rows = [dict(self.rows[0], Url=f"https://example.org/part-{i}.gz") for i in range(20)]
        blob = gzip.compress(json_bytes(self.feature()) + b"\n")
        calls = []

        def serve(request, **kwargs):
            calls.append(request.full_url)
            time.sleep(0.02)
            return Response(request.full_url, blob)

        with patch("urllib.request.urlopen", side_effect=serve):
            result = _source_files(rows, self.args(threads=2, offline=False), None)
            self.assertEqual(next(result)[0], 1)
            self.assertLessEqual(len(calls), 4)
            result.close()
        self.assertLessEqual(len(calls), 4)
        self.assertFalse(any(t.name.startswith("building-source") for t in threading.enumerate()))

    def test_cache_corruption_is_rejected_without_final_output(self):
        target = self.seed(self.rows[0], gzip.compress(json_bytes(self.feature()) + b"\n"))
        target.write_bytes(b"corrupt")
        args = self.args(workers=2, threads=2)
        with patch("urllib.request.urlopen", side_effect=AssertionError("offline")):
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                self.run_download(args)
        self.assert_no_output(args)

    def test_worker_error_preserves_original_line_number_and_cleans_output(self):
        blob = (
            b"\n".join([json_bytes(self.feature(i)) for i in range(1024)] + [b"", b"{invalid"])
            + b"\n"
        )
        self.seed(self.rows[0], gzip.compress(blob))
        for workers in [1, 2]:
            args = self.args(f"failed-{workers}", workers=workers)
            with self.assertRaisesRegex(ValueError, "Partition 032003002, line 1026:"):
                self.run_download(args)
            self.assert_no_output(args)
        self.assertFalse(any(t.name.startswith("building-source") for t in threading.enumerate()))

    def test_truncated_gzip_does_not_install_output(self):
        blob = gzip.compress(json_bytes(self.feature()) + b"\n")[:-6]
        self.seed(self.rows[0], blob)
        args = self.args(workers=2)
        with self.assertRaisesRegex(ValueError, "cannot read compressed source"):
            self.run_download(args)
        self.assert_no_output(args)

    def test_plan_does_not_start_acquisition_threads_or_cpu_processes(self):
        args = self.args(workers=4, threads=3)
        args.plan = True
        with (
            patch("atak_buildings.download.ThreadPoolExecutor") as threads,
            patch("atak_buildings.parallel.ProcessPoolExecutor") as processes,
        ):
            self.assertEqual(self.run_download(args)["state"], "plan")
        threads.assert_not_called()
        processes.assert_not_called()
        self.assert_no_output(args)

    def test_invalid_concurrency_rejected_before_network_or_cache_writes(self):
        for name, value in [
            ("workers", 0),
            ("workers", 65),
            ("download_threads", 0),
            ("download_threads", 17),
        ]:
            args = self.args()
            setattr(args, name, value)
            with patch("urllib.request.urlopen", side_effect=AssertionError("no HTTP")):
                with self.assertRaisesRegex(ValueError, name.replace("_", "-")):
                    self.run_download(args)
            self.assert_no_output(args)
            self.assertFalse(self.cache.exists())

    def test_cancelled_download_does_not_install_partial_cache(self):
        stop = threading.Event()

        class CancelResponse(Response):
            def read(self, size=-1):
                stop.set()
                return super().read(size)

        blob = gzip.compress(json_bytes(self.feature()) + b"\n")
        with patch(
            "urllib.request.urlopen", return_value=CancelResponse(self.rows[0]["Url"], blob)
        ):
            with self.assertRaises(CancelledError):
                fetch_cached(self.rows[0]["Url"], self.cache, cancel_event=stop)
        self.assertEqual(list(self.cache.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
