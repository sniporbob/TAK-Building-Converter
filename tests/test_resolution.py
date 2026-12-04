"""Guard the geographic sample distances involved in the README correction."""

import math
import unittest

from atak_buildings.common import geographic_tile, tile_bounds
from tools.check_resolution import sample_spacing


class ResolutionTests(unittest.TestCase):
    def test_zoom16_matches_actual_grid_and_meter_scale(self):
        x, y = geographic_tile(-83.92, 36, 16)
        west, south, east, north = tile_bounds(16, x, y)
        self.assertAlmostEqual(east - west, 0.00274658203125)
        self.assertAlmostEqual(north - south, 0.00274658203125)
        ew, ns = sample_spacing(16, 36)
        self.assertAlmostEqual(ew, 0.9711449602, places=8)
        self.assertAlmostEqual(ns, 1.1951294018, places=8)
        # Independent geographic rule-of-thumb cross-check, using actual bounds.
        self.assertAlmostEqual(ns, (north - south) * 111000 / 255, delta=0.002)
        self.assertAlmostEqual(
            ew, (east - west) * 111320 * math.cos(math.radians(36)) / 255, delta=0.002
        )

    def test_zoom19_is_fifteen_centimeters_not_one_and_half_meters(self):
        ew, ns = sample_spacing(19, 36)
        self.assertAlmostEqual(ew, 0.1213931200, places=8)
        self.assertAlmostEqual(ns, 0.1493911752, places=8)
        first = sample_spacing(16, 36)
        self.assertAlmostEqual(ew * 8, first[0])
        self.assertAlmostEqual(ns * 8, first[1])

    def test_latitude_and_zoom_inputs_are_bounded(self):
        for zoom, latitude in ((-1, 36), (29, 36), (16, math.nan), (16, 90)):
            with self.assertRaises(ValueError):
                sample_spacing(zoom, latitude)


if __name__ == "__main__":
    unittest.main()
