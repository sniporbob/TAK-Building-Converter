"""Embedded color texture compatibility and unchanged building geometry."""

import io
import json
import struct
import unittest

import numpy as np
from PIL import Image
from shapely.geometry import box
from shapely.geometry.polygon import orient

from atak_buildings.mesh import build_b3dm
from atak_buildings.validate import check_b3dm


def sample_row():
    polygon = orient(box(-83.93, 35.96, -83.9298, 35.9602), sign=1.0)
    w, s, e, n = polygon.bounds
    return {
        "geometry": polygon.wkb,
        "west": w,
        "south": s,
        "east": e,
        "north": n,
        "bottom": 298.0,
        "top": 310.0,
        "base": 300.0,
        "height": 10.0,
        "height_source": "synthetic",
        "source_id": "test-building",
    }


def unpack(blob):
    _, _, _, fj, fb, bj, bb = struct.unpack_from("<4s6I", blob)
    glb_start = 28 + fj + fb + bj + bb
    json_length = struct.unpack_from("<I", blob, glb_start + 12)[0]
    document = json.loads(blob[glb_start + 20 : glb_start + 20 + json_length])
    binary_start = glb_start + 28 + json_length
    return document, blob[binary_start:], binary_start


def attribute_bytes(document, binary, name):
    attributes = document["meshes"][0]["primitives"][0]["attributes"]
    accessor = document["accessors"][attributes[name]]
    view = document["bufferViews"][accessor["bufferView"]]
    start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
    components = {"SCALAR": 1, "VEC2": 2, "VEC3": 3}[accessor["type"]]
    return binary[start : start + accessor["count"] * components * 4]


class AppearanceTests(unittest.TestCase):
    def test_default_concrete_gray_is_embedded_and_opaque(self):
        blob, _, _ = build_b3dm([sample_row()])
        document, binary, _ = unpack(blob)
        material = document["materials"][0]
        self.assertEqual(material["pbrMetallicRoughness"]["baseColorFactor"], [1, 1, 1, 1])
        self.assertEqual(material["alphaMode"], "OPAQUE")
        image = document["images"][0]
        self.assertNotIn("uri", image)
        view = document["bufferViews"][image["bufferView"]]
        start = view["byteOffset"]
        with Image.open(io.BytesIO(binary[start : start + view["byteLength"]])) as texture:
            self.assertEqual(texture.size, (2, 2))
            self.assertTrue(np.all(np.asarray(texture) == [112, 112, 112, 255]))
        uv = np.frombuffer(attribute_bytes(document, binary, "TEXCOORD_0"), dtype="<f4")
        self.assertTrue(np.all(uv == 0.5))
        self.assertEqual(check_b3dm(blob), 12)

    def test_custom_color_uses_srgb_pixels_without_double_tint(self):
        blob, _, _ = build_b3dm([sample_row()], color=(64, 128, 192))
        document, binary, _ = unpack(blob)
        image = document["images"][0]
        view = document["bufferViews"][image["bufferView"]]
        start = view["byteOffset"]
        with Image.open(io.BytesIO(binary[start : start + view["byteLength"]])) as texture:
            self.assertEqual(texture.getpixel((0, 0)), (64, 128, 192, 255))
        self.assertEqual(
            document["materials"][0]["pbrMetallicRoughness"]["baseColorFactor"], [1, 1, 1, 1]
        )

    def test_color_choice_does_not_change_geometry(self):
        first, region_a, count_a = build_b3dm([sample_row()], color=(112, 112, 112))
        second, region_b, count_b = build_b3dm([sample_row()], color=(10, 20, 30))
        a, ab, _ = unpack(first)
        b, bb, _ = unpack(second)
        self.assertEqual(region_a, region_b)
        self.assertEqual(count_a, count_b)
        for semantic in ("POSITION", "NORMAL", "_BATCHID"):
            self.assertEqual(attribute_bytes(a, ab, semantic), attribute_bytes(b, bb, semantic))

    def test_corrupt_embedded_texture_is_rejected(self):
        blob, _, _ = build_b3dm([sample_row()])
        document, _, binary_start = unpack(blob)
        image = document["images"][0]
        view = document["bufferViews"][image["bufferView"]]
        broken = bytearray(blob)
        broken[binary_start + view["byteOffset"] + view["byteLength"] - 5] ^= 1
        with self.assertRaises(ValueError):
            check_b3dm(broken)


if __name__ == "__main__":
    unittest.main()
