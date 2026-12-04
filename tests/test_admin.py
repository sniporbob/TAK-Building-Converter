"""Administrative selectors resolve safely, cache offline and filter real polygons."""

import contextlib
import gzip
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from shapely.geometry import Polygon, box, mapping, shape

import download_buildings
from atak_buildings.admin import choose_record, resolve_boundary
from atak_buildings.common import json_bytes
from atak_buildings.download import download

STATE = {"STATE": "47", "GEOID": "47", "STUSAB": "TN", "NAME": "Tennessee", "BASENAME": "Tennessee"}
COUNTY = {
    "STATE": "47",
    "COUNTY": "093",
    "GEOID": "47093",
    "NAME": "Knox County",
    "BASENAME": "Knox",
}
BOUNDARY = Polygon(
    [
        (-83.94, 35.95),
        (-83.92, 35.95),
        (-83.92, 35.96),
        (-83.93, 35.96),
        (-83.93, 35.97),
        (-83.94, 35.97),
    ]
)


class Response(io.BytesIO):
    def __init__(self, url, data):
        super().__init__(data)
        self.url = url
        self.headers = {"Content-Length": str(len(data))}

    def geturl(self):
        return self.url


class AdminTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache = self.root / "cache"
        self.index = self.root / "index.csv"
        self.index.write_text(
            "Location,QuadKey,Url\nUnitedStates,032003002,https://example.org/buildings.gz\nElsewhere,032003002,https://example.org/elsewhere.gz\n"
        )
        self.features = []
        for name, geom in [
            ("inside", box(-83.939, 35.951, -83.938, 35.952)),
            ("bbox-only", box(-83.925, 35.965, -83.924, 35.966)),
            ("crossing", box(-83.931, 35.965, -83.929, 35.966)),
        ]:
            self.features.append(
                {
                    "type": "Feature",
                    "id": name,
                    "properties": {"height": 12},
                    "geometry": mapping(geom),
                }
            )

    def serve(self, request, **kwargs):
        url = request.full_url
        if url == "https://example.org/buildings.gz":
            blob = gzip.compress(b"\n".join(json_bytes(f) for f in self.features) + b"\n")
        else:
            query = parse_qs(urlsplit(url).query)
            if query["returnGeometry"] == ["true"]:
                attrs = STATE if "/0/query?" in url else COUNTY
                body = {
                    "type": "FeatureCollection",
                    "features": [
                        {"type": "Feature", "properties": attrs, "geometry": mapping(BOUNDARY)}
                    ],
                }
            else:
                attrs = STATE if "/0/query?" in url else COUNTY
                body = {"features": [{"attributes": attrs}]}
            blob = json_bytes(body)
        return Response(url, blob)

    def args(self, name="result", area=None):
        return download_buildings.parser().parse_args(
            [
                str(self.root / (name + ".geojsonl")),
                *(area or ["--state", "TN", "--county", "Knox"]),
                "--index-file",
                str(self.index),
                "--cache-dir",
                str(self.cache),
                "--quiet",
            ]
        )

    def resolve(self, state="TN", county="Knox", **kwargs):
        return resolve_boundary(state, county, self.cache, retries=0, **kwargs)

    def test_names_fips_and_abbreviation_share_offline_cache(self):
        with patch("urllib.request.urlopen", side_effect=self.serve) as calls:
            geom, receipt = self.resolve()
        self.assertEqual(calls.call_count, 3)
        self.assertEqual(receipt["geoid"], "47093")
        self.assertTrue(geom.equals(BOUNDARY))
        with patch("urllib.request.urlopen", side_effect=AssertionError("network forbidden")):
            for state in ["Tennessee", "tn", "47"]:
                for county in ["Knox County", "093", "47093", "knox"]:
                    other, source = self.resolve(state, county, offline=True)
                    self.assertTrue(other.equals(geom))
                    self.assertEqual(source["responses"], receipt["responses"])

    def test_state_only_selects_state_geometry(self):
        with patch("urllib.request.urlopen", side_effect=self.serve) as calls:
            _, receipt = self.resolve("Tennessee", None)
        self.assertEqual(calls.call_count, 2)
        self.assertIsNone(receipt["county_fips"])
        self.assertEqual(receipt["geoid"], "47")

    def test_unknown_name_is_not_sent_as_sql(self):
        with patch("urllib.request.urlopen", side_effect=self.serve) as calls:
            with self.assertRaisesRegex(ValueError, "Unknown state"):
                self.resolve("TN' OR 1=1")
        self.assertEqual(calls.call_count, 1)
        self.assertEqual(
            parse_qs(urlsplit(calls.call_args.args[0].full_url).query)["where"], ["1=1"]
        )

    def test_wrong_state_county_fips_rejected(self):
        with patch("urllib.request.urlopen", side_effect=self.serve):
            with self.assertRaisesRegex(ValueError, "Unknown county"):
                self.resolve("TN", "21093")

    def test_ambiguous_county_requires_official_name(self):
        records = [
            {
                "attributes": {
                    "STATE": "51",
                    "COUNTY": "159",
                    "GEOID": "51159",
                    "NAME": "Richmond County",
                    "BASENAME": "Richmond",
                }
            },
            {
                "attributes": {
                    "STATE": "51",
                    "COUNTY": "760",
                    "GEOID": "51760",
                    "NAME": "Richmond city",
                    "BASENAME": "Richmond",
                }
            },
        ]
        with self.assertRaisesRegex(ValueError, "Ambiguous county"):
            choose_record(records, "Richmond", state="51")
        self.assertEqual(choose_record(records, "Richmond city", state="51")["GEOID"], "51760")

    def test_service_error_and_incomplete_result_not_cached(self):
        for body, message in [
            ({"error": {"message": "unavailable"}}, "Census query failed"),
            (
                {"features": [{"attributes": STATE}], "exceededTransferLimit": True},
                "incomplete result",
            ),
        ]:
            with patch(
                "urllib.request.urlopen",
                side_effect=lambda request, **kw: Response(request.full_url, json_bytes(body)),
            ):
                with self.assertRaisesRegex(ValueError, message):
                    self.resolve()
            self.assertEqual(list((self.cache / "boundaries").iterdir()), [])

    def test_offline_missing_boundary_never_requests_network(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("network forbidden")):
            with self.assertRaisesRegex(ValueError, "Not cached"):
                self.resolve(offline=True)

    def test_wrong_returned_geometry_identifier_rejected(self):
        original = self.serve

        def wrong(request, **kwargs):
            response = original(request, **kwargs)
            if parse_qs(urlsplit(request.full_url).query).get("returnGeometry") == ["true"]:
                data = json.loads(response.read())
                data["features"][0]["properties"] = dict(COUNTY, GEOID="47001")
                return Response(request.full_url, json_bytes(data))
            return response

        with patch("urllib.request.urlopen", side_effect=wrong):
            with self.assertRaisesRegex(ValueError, "GEOID does not match"):
                self.resolve()

    def test_downloader_filters_polygon_and_preserves_whole_geometry(self):
        with (
            patch("urllib.request.urlopen", side_effect=self.serve),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            manifest = download(self.args())
        lines = (self.root / "result.geojsonl").read_text().splitlines()
        self.assertEqual(len(lines), 1)
        kept = json.loads(lines[0])
        self.assertEqual(kept["id"], "inside")
        self.assertTrue(shape(kept["geometry"]).equals(shape(self.features[0]["geometry"])))
        self.assertEqual(manifest["administrative_boundary"]["geoid"], "47093")
        self.assertIn("Census Bureau", manifest["attribution"])
        args = self.args("offline", ["--state", "Tennessee", "--county", "47093"])
        args.offline = True
        with (
            patch("urllib.request.urlopen", side_effect=AssertionError("network forbidden")),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            download(args)
        self.assertEqual(
            (self.root / "offline.geojsonl").read_bytes(),
            (self.root / "result.geojsonl").read_bytes(),
        )

    def test_bbox_path_keeps_previous_intersection_behavior(self):
        with (
            patch("urllib.request.urlopen", side_effect=self.serve) as calls,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            manifest = download(
                self.args(
                    area=[
                        "--bbox",
                        "-83.94",
                        "35.95",
                        "-83.92",
                        "35.97",
                        "--region",
                        "UnitedStates",
                    ]
                )
            )
        self.assertEqual(calls.call_count, 1)
        self.assertEqual(manifest["features"], 3)
        self.assertNotIn("administrative_boundary", manifest)

    def test_plan_fetches_boundary_but_no_footprint_partition(self):
        args = self.args()
        args.plan = True
        with (
            patch("urllib.request.urlopen", side_effect=self.serve) as calls,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            report = download(args)
        self.assertEqual(calls.call_count, 3)
        self.assertEqual(report["state"], "plan")
        self.assertFalse(Path(args.output).exists())

    def test_cli_county_requires_state_and_bbox_is_exclusive(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(
                download_buildings.main(
                    [
                        str(self.root / "invalid.geojsonl"),
                        "--bbox",
                        "-84",
                        "35",
                        "-83",
                        "36",
                        "--county",
                        "Knox",
                    ]
                ),
                2,
            )
            with self.assertRaises(SystemExit):
                self.args(area=["--state", "TN", "--bbox", "-84", "35", "-83", "36"])
            with self.assertRaises(SystemExit):
                self.args(area=["--county", "Knox"])

    def test_state_selector_rejects_conflicting_country(self):
        args = self.args()
        args.region = "Canada"
        with patch("urllib.request.urlopen", side_effect=AssertionError("network forbidden")):
            with self.assertRaisesRegex(ValueError, "UnitedStates"):
                download(args)


if __name__ == "__main__":
    unittest.main()
