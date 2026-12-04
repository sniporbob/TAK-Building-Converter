"""Flat-roof solids -> glTF 2.0 -> legacy 3D Tiles 1.0 b3dm, without Draco."""

import io
import math
import struct

import mapbox_earcut
import numpy as np
from PIL import Image
from shapely import from_wkb

from .common import json_bytes


def ecef(lon, lat, height):
    longitude, latitude = np.radians(lon), np.radians(lat)
    normal = 6378137.0 / np.sqrt(1 - 0.0066943799901413165 * np.sin(latitude) ** 2)
    return np.stack(
        (
            (normal + height) * np.cos(latitude) * np.cos(longitude),
            (normal + height) * np.cos(latitude) * np.sin(longitude),
            (normal * (1 - 0.0066943799901413165) + height) * np.sin(latitude),
        ),
        axis=-1,
    )


def to_gltf(values):
    # ATAK (and 3D Tiles) applies Y_UP_TO_Z_UP: (x,y,z) -> (x,-z,y).
    # Inverting that rotation here leaves ECEF axes correct after loading.
    return np.asarray(values)[..., [0, 2, 1]] * [1, 1, -1]


def solid_triangles(polygon, bottom, top):
    rings = [
        np.asarray(r.coords[:-1], dtype=np.float64)[:, :2]
        for r in [polygon.exterior, *polygon.interiors]
    ]
    coords = np.concatenate(rings)
    center = coords.mean(axis=0)
    planar = (coords - center) * [111320 * math.cos(math.radians(center[1])), 110574]
    ends = np.cumsum([len(r) for r in rings]).astype(np.uint32)
    triangles = mapbox_earcut.triangulate_float64(planar, ends).reshape(-1, 3)
    if not len(triangles):
        raise ValueError("Roof triangulation is empty")
    # Earcut's triangles must cover the courtyard-aware footprint, not its hull.
    a, b, c = (planar[triangles[:, k]] for k in range(3))
    area = float(
        np.abs(
            (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
        ).sum()
        / 2
    )
    expected = polygon.area * 111320 * math.cos(math.radians(center[1])) * 110574
    if not math.isclose(area, expected, rel_tol=1e-6, abs_tol=1e-5):
        raise ValueError("Roof triangulation does not cover the footprint")
    roof = ecef(coords[:, 0], coords[:, 1], top)
    floor = ecef(coords[:, 0], coords[:, 1], bottom)
    up = ecef(center[0], center[1], 1) - ecef(center[0], center[1], 0)
    for triangle in triangles:
        p = roof[triangle]
        if np.dot(np.cross(p[1] - p[0], p[2] - p[0]), up) < 0:
            triangle = triangle[::-1]
        yield roof[triangle]
        yield floor[triangle[::-1]]
    start = 0
    for ring in rings:
        for i in range(len(ring)):
            a, b = start + i, start + (i + 1) % len(ring)
            yield np.array([floor[a], floor[b], roof[b]])
            yield np.array([floor[a], roof[b], roof[a]])
        start += len(ring)


def solid_color_png(color):
    """A tiny opaque sRGB base-color texture, embedded in the GLB itself."""
    output = io.BytesIO()
    Image.new("RGBA", (2, 2), (*color, 255)).save(output, format="PNG")
    return output.getvalue()


def build_b3dm(rows, color=(112, 112, 112)):
    """Rows use sqlite3.Row with the buildings schema. Return bytes and region."""
    west, south = min(r["west"] for r in rows), min(r["south"] for r in rows)
    east, north = max(r["east"] for r in rows), max(r["north"] for r in rows)
    low, high = min(r["bottom"] for r in rows), max(r["top"] for r in rows)
    center = ecef((west + east) / 2, (south + north) / 2, (low + high) / 2)
    positions, normals, batches = [], [], []
    table = {"source_id": [], "height_m": [], "height_source": [], "ground_hae_m": []}
    for batch, row in enumerate(rows):
        for triangle in solid_triangles(from_wkb(row["geometry"]), row["bottom"], row["top"]):
            normal = np.cross(triangle[1] - triangle[0], triangle[2] - triangle[0])
            length = np.linalg.norm(normal)
            if length < 1e-10:
                continue
            positions.extend(to_gltf(triangle - center))
            normals.extend([to_gltf(normal / length)] * 3)
            batches.extend([batch] * 3)
        table["source_id"].append(row["source_id"])
        table["height_m"].append(row["height"])
        table["height_source"].append(row["height_source"])
        table["ground_hae_m"].append(row["base"])
    positions = np.asarray(positions, dtype="<f4")
    normals = np.asarray(normals, dtype="<f4")
    batches = np.asarray(batches, dtype="<f4")
    if not len(positions) or not np.isfinite(positions).all():
        raise ValueError("Building mesh is empty or non-finite")
    # Nearly collinear source vertices can form slivers that collapse or
    # reverse when local ECEF coordinates are stored as float32. Check the
    # actual encoded positions; omit those unrepresentable faces rather than
    # accepting inconsistent winding or weakening archive validation.
    encoded = positions.reshape(-1, 3, 3).astype(np.float64)
    cross = np.cross(encoded[:, 1] - encoded[:, 0], encoded[:, 2] - encoded[:, 0])
    stable = np.sum(cross * normals[::3], axis=1) > 0
    if not stable.all():
        positions = positions.reshape(-1, 3, 3)[stable].reshape(-1, 3)
        normals = normals.reshape(-1, 3, 3)[stable].reshape(-1, 3)
        batches = batches.reshape(-1, 3)[stable].reshape(-1)
    if not len(positions):
        raise ValueError("Building mesh collapses at float32 storage precision")
    texcoords = np.full((len(positions), 2), 0.5, dtype="<f4")
    arrays = [positions, normals, batches, texcoords]
    texture_png = solid_color_png(color)
    binary = b"".join(a.tobytes() for a in arrays) + texture_png
    views, accessors, offset = [], [], 0
    for k, array in enumerate(arrays):
        views.append(
            {"buffer": 0, "byteOffset": offset, "byteLength": array.nbytes, "target": 34962}
        )
        accessor = {
            "bufferView": k,
            "componentType": 5126,
            "count": len(array),
            "type": ("VEC3", "VEC3", "SCALAR", "VEC2")[k],
        }
        if k == 0:
            accessor.update(min=array.min(axis=0).tolist(), max=array.max(axis=0).tolist())
        accessors.append(accessor)
        offset += array.nbytes
    image_view = len(views)
    views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(texture_png)})
    gltf = {
        "asset": {"version": "2.0", "generator": "ATAK Building Converter"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "buffers": [{"byteLength": len(binary)}],
        "bufferViews": views,
        "accessors": accessors,
        "images": [{"bufferView": image_view, "mimeType": "image/png", "name": "Building color"}],
        "samplers": [{"magFilter": 9728, "minFilter": 9728, "wrapS": 33071, "wrapT": 33071}],
        "textures": [{"source": 0, "sampler": 0}],
        "materials": [
            {
                "name": "Building concrete gray",
                "doubleSided": False,
                "alphaMode": "OPAQUE",
                "pbrMetallicRoughness": {
                    # Some ATAK renderers substitute white for factor-only
                    # materials. A real embedded texture selects their textured
                    # path; a white factor also avoids multiplying gray twice.
                    "baseColorFactor": [1.0, 1.0, 1.0, 1.0],
                    "baseColorTexture": {"index": 0, "texCoord": 0},
                    "metallicFactor": 0.0,
                    "roughnessFactor": 1.0,
                },
            }
        ],
        "meshes": [
            {
                "primitives": [
                    {
                        "attributes": {"POSITION": 0, "NORMAL": 1, "_BATCHID": 2, "TEXCOORD_0": 3},
                        "material": 0,
                        "mode": 4,
                    }
                ]
            }
        ],
    }
    j = json_bytes(gltf)
    j += b" " * (-len(j) % 4)
    binary += b"\0" * (-len(binary) % 4)
    # A multiple-of-eight embedded GLB also meets b3dm's overall alignment.
    if (12 + 8 + len(j) + 8 + len(binary)) % 8:
        j += b" " * 4
    glb = (
        struct.pack("<4sII", b"glTF", 2, 12 + 8 + len(j) + 8 + len(binary))
        + struct.pack("<I4s", len(j), b"JSON")
        + j
        + struct.pack("<I4s", len(binary), b"BIN\0")
        + binary
    )
    feature = json_bytes({"BATCH_LENGTH": len(rows), "RTC_CENTER": center.tolist()})
    feature += b" " * (-(28 + len(feature)) % 8)
    batch_table = json_bytes(table)
    batch_table += b" " * (-len(batch_table) % 8)
    length = 28 + len(feature) + len(batch_table) + len(glb)
    blob = (
        struct.pack("<4s6I", b"b3dm", 1, length, len(feature), 0, len(batch_table), 0)
        + feature
        + batch_table
        + glb
    )
    region = [math.radians(v) for v in (west, south, east, north)] + [low - 0.05, high + 0.05]
    return blob, region, len(positions) // 3
