"""Read-only structural checks, independent of the archive writer."""

import hashlib
import io
import json
import math
import struct
import zipfile
from pathlib import PurePosixPath

import numpy as np
from PIL import Image


def require(test, message):
    if not test:
        raise ValueError(message)


def check_b3dm(blob, quick=False):
    require(len(blob) >= 28, "Truncated b3dm header")
    magic, version, length, fj, fb, bj, bb = struct.unpack_from("<4s6I", blob)
    require(
        magic == b"b3dm" and version == 1 and length == len(blob),
        "Invalid b3dm magic/version/length",
    )
    glb_start = 28 + fj + fb + bj + bb
    require(fj > 0 and glb_start % 8 == 0 and length % 8 == 0, "Invalid b3dm section alignment")
    require(glb_start + 20 <= len(blob), "Missing embedded GLB")
    feature = json.loads(blob[28 : 28 + fj])
    count = feature.get("BATCH_LENGTH")
    rtc = feature.get("RTC_CENTER")
    require(isinstance(count, int) and count > 0, "Invalid BATCH_LENGTH")
    require(
        isinstance(rtc, list) and len(rtc) == 3 and all(math.isfinite(v) for v in rtc),
        "Invalid RTC_CENTER",
    )
    batch = json.loads(blob[28 + fj + fb : 28 + fj + fb + bj])
    require(
        all(isinstance(a, list) and len(a) == count for a in batch.values()),
        "Batch metadata length mismatch",
    )
    glb = blob[glb_start:]
    gmagic, gversion, glength = struct.unpack_from("<4sII", glb)
    require(gmagic == b"glTF" and gversion == 2 and glength == len(glb), "Invalid GLB header")
    jlength, jtype = struct.unpack_from("<I4s", glb, 12)
    require(jtype == b"JSON" and jlength % 4 == 0, "Invalid GLB JSON chunk")
    document = json.loads(glb[20 : 20 + jlength])
    offset = 20 + jlength
    require(offset + 8 <= len(glb), "Missing GLB binary chunk")
    blength, btype = struct.unpack_from("<I4s", glb, offset)
    binary = glb[offset + 8 :]
    require(btype == b"BIN\0" and blength == len(binary), "Invalid GLB binary chunk")
    require(document.get("asset", {}).get("version") == "2.0", "Expected glTF 2.0")
    require(not document.get("extensionsRequired"), "Unexpected required glTF extensions")
    require(all("uri" not in b for b in document["buffers"]), "GLB refers to an external buffer")
    require(document["buffers"][0]["byteLength"] <= len(binary), "GLB buffer too short")
    attributes = document["meshes"][0]["primitives"][0]["attributes"]
    arrays = {}
    for semantic in ("POSITION", "NORMAL", "_BATCHID"):
        accessor = document["accessors"][attributes[semantic]]
        view = document["bufferViews"][accessor["bufferView"]]
        components = 1 if accessor["type"] == "SCALAR" else 3
        require(
            accessor["componentType"] == 5126 and accessor["count"] > 0, "Invalid mesh accessor"
        )
        start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
        end = start + accessor["count"] * components * 4
        require(start % 4 == 0 and end <= len(binary), "Mesh accessor outside buffer")
        values = np.frombuffer(binary[start:end], dtype="<f4").reshape(-1, components)
        require(np.isfinite(values).all(), "Non-finite mesh values")
        arrays[semantic] = values
    positions, normals, batches = (arrays[n] for n in ("POSITION", "NORMAL", "_BATCHID"))
    require(
        len(positions) == len(normals) == len(batches) and len(positions) % 3 == 0,
        "Triangle counts disagree",
    )
    require(
        np.all(batches == np.floor(batches)) and batches.min() >= 0 and batches.max() < count,
        "Batch IDs out of range",
    )
    if document.get("textures") or document.get("images"):
        primitive = document["meshes"][0]["primitives"][0]
        material = document["materials"][primitive["material"]]
        texture_info = material.get("pbrMetallicRoughness", {}).get("baseColorTexture")
        require(isinstance(texture_info, dict), "Missing base color texture reference")
        texture_index = texture_info.get("index", -1)
        textures = document.get("textures", [])
        require(
            isinstance(texture_index, int) and 0 <= texture_index < len(textures),
            "Invalid color texture index",
        )
        image_index = textures[texture_index].get("source", -1)
        images = document.get("images", [])
        require(
            isinstance(image_index, int) and 0 <= image_index < len(images),
            "Invalid color image index",
        )
        image = images[image_index]
        require(
            "uri" not in image and image.get("mimeType") == "image/png",
            "Color image must be an embedded PNG",
        )
        image_view = image.get("bufferView", -1)
        require(
            isinstance(image_view, int) and 0 <= image_view < len(document["bufferViews"]),
            "Invalid image buffer view",
        )
        view = document["bufferViews"][image_view]
        start, size = view.get("byteOffset", 0), view["byteLength"]
        require(
            view.get("buffer") == 0 and 0 <= start < start + size <= len(binary),
            "Image outside GLB buffer",
        )
        try:
            with Image.open(io.BytesIO(binary[start : start + size])) as decoded:
                require(decoded.format == "PNG", "Embedded color image is not PNG")
                decoded.verify()
        except (OSError, SyntaxError) as error:
            raise ValueError("Invalid embedded color PNG") from error
        uv_name = "TEXCOORD_" + str(texture_info.get("texCoord", 0))
        require(uv_name in attributes, "Missing texture coordinates")
        accessor = document["accessors"][attributes[uv_name]]
        require(
            accessor["type"] == "VEC2"
            and accessor["componentType"] == 5126
            and accessor["count"] == len(positions),
            "Invalid texture coordinate accessor",
        )
        view = document["bufferViews"][accessor["bufferView"]]
        start = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
        end = start + len(positions) * 8
        require(0 <= start < end <= len(binary), "Texture coordinates outside GLB buffer")
        require(
            np.isfinite(np.frombuffer(binary[start:end], dtype="<f4")).all(),
            "Non-finite texture coordinates",
        )
    if not quick:
        require(np.allclose(np.linalg.norm(normals, axis=1), 1, atol=1e-4), "Non-unit normals")
        # Explicitly check handedness after the loader's Y-up to Z-up rotation.
        triangles = positions.reshape(-1, 3, 3).astype(np.float64)
        cross = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
        require(
            np.all(np.sum(cross * normals[::3], axis=1) > 0),
            "Normals disagree with triangle winding",
        )
    return len(positions) // 3


def check_archive(path, quick=False, progress=None):
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        names = [i.filename for i in infos]
        name_set = set(names)
        require(
            len(names) == len(name_set) and names and names[-1] == "@3dtilesIndex1@",
            "Duplicate names or missing final 3TZ index",
        )
        require("tileset.json" in names, "Missing root tileset.json")
        for info in infos:
            require(
                not info.filename.startswith("/")
                and ".." not in PurePosixPath(info.filename).parts
                and "\\" not in info.filename,
                "Unsafe archive filename",
            )
            require(
                info.compress_type == zipfile.ZIP_STORED and not info.flag_bits & 8,
                "Expected stored entries with complete local headers",
            )
        require(not infos[-1].comment, "3TZ index must not have a ZIP comment")
        index = archive.read("@3dtilesIndex1@")
        require(len(index) == (len(infos) - 1) * 24, "3TZ index entry count mismatch")
        expected = sorted(
            [
                (hashlib.md5(i.filename.encode(), usedforsecurity=False).digest(), i.header_offset)
                for i in infos[:-1]
            ],
            key=lambda p: struct.unpack("<QQ", p[0]),
        )
        actual = [
            (index[i : i + 16], struct.unpack_from("<Q", index, i + 16)[0])
            for i in range(0, len(index), 24)
        ]
        require(actual == expected, "3TZ index hashes, offsets or ordering are invalid")
        tileset = json.loads(archive.read("tileset.json"))
        require(tileset.get("asset", {}).get("version") == "1.0", "Expected a 3D Tiles 1.0 tileset")
        referenced = set()
        triangles = 0

        def visit(node, parent_region=None, parent_error=math.inf):
            nonlocal triangles
            region = node["boundingVolume"]["region"]
            require(
                len(region) == 6 and all(math.isfinite(v) for v in region),
                "Invalid bounding region",
            )
            w, s, e, n, low, high = region
            require(
                -math.pi <= w < e <= math.pi
                and -math.pi / 2 <= s < n <= math.pi / 2
                and low < high,
                "Invalid region ordering",
            )
            if parent_region:
                require(
                    all(region[k] >= parent_region[k] - 1e-10 for k in (0, 1, 4))
                    and all(region[k] <= parent_region[k] + 1e-10 for k in (2, 3, 5)),
                    "Child outside parent bounding volume",
                )
            error = node["geometricError"]
            require(
                math.isfinite(error) and 0 <= error <= parent_error + 1e-8,
                "Invalid geometric error hierarchy",
            )
            if "content" in node:
                uri = node["content"]["uri"]
                require(
                    uri in name_set and uri.endswith(".b3dm"),
                    "Unresolved or external tile reference",
                )
                require(uri not in referenced, "A model tile is referenced twice")
                referenced.add(uri)
                triangles += check_b3dm(archive.read(uri), quick)
                if progress:
                    progress.update(
                        checked_models=f"{len(referenced):,}", triangles=f"{triangles:,}"
                    )
            for child in node.get("children", []):
                visit(child, region, error)

        visit(tileset["root"])
        require(
            referenced and referenced == {n for n in names if n.endswith(".b3dm")},
            "Unreferenced/missing model tiles",
        )
        if not quick:
            if progress:
                progress.phase("Checking archive CRCs", entries=f"{len(infos):,}")
            require(archive.testzip() is None, "Archive CRC check failed")
        return {
            "model_tiles": len(referenced),
            "triangles": triangles,
            "archive_entries": len(names),
            "status": "passed",
        }
