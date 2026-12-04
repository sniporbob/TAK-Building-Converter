"""Read completed geographic TAK Terrain-RGB, in WGS84 ellipsoidal meters.

The Lidar Converter stores inclusive tile-edge samples (255 intervals).
This is deliberately not a Web Mercator imagery/MBTiles reader.
"""

import io
import json
import math
import sqlite3
import struct
import time
import zlib
from collections import OrderedDict
from contextlib import nullcontext
from pathlib import Path

import numpy as np
from PIL import Image

from .common import geographic_tile, json_bytes, tile_bounds

MIME = "application/vnd.mapbox-terrain-rgb"
# Two separate extrema lookups let SQLite use its MIN/MAX optimization.
# Combining both aggregates directly scans every row, costly on a NAS.
TILE_RANGE_SQL = "SELECT (SELECT MIN(key) FROM tiles), (SELECT MAX(key) FROM tiles)"


def tile_key(z, x, y):
    return (((z << z) + x) << z) + y


def decode_key(key):
    for z in range(29):
        if key < ((z + 1) << (2 * (z + 1))):
            x, y = (key >> z) - (z << z), key & ((1 << z) - 1)
            if 0 <= x < 2 << z and 0 <= y < 1 << z:
                return z, x, y
            break
    raise ValueError("Invalid geographic OSMDroid terrain key")


def png_chunk(kind, body):
    return (
        struct.pack(">I", len(body))
        + kind
        + body
        + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    )


def decode_tile(blob, z, x, y):
    if not blob.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Terrain tile is not a PNG")
    offset, metadata, ended = 8, None, False
    while offset + 12 <= len(blob):
        size = struct.unpack_from(">I", blob, offset)[0]
        kind = blob[offset + 4 : offset + 8]
        end = offset + size + 12
        if end > len(blob):
            raise ValueError("Truncated terrain PNG")
        body = blob[offset + 8 : end - 4]
        if zlib.crc32(kind + body) & 0xFFFFFFFF != struct.unpack_from(">I", blob, end - 4)[0]:
            raise ValueError("Terrain PNG checksum mismatch")
        if kind == b"tAKa":
            if metadata is not None:
                raise ValueError("Duplicate terrain metadata")
            metadata = json.loads(body)
        if kind == b"IEND":
            ended = end == len(blob)
            break
        offset = end
    if not ended or not isinstance(metadata, dict):
        raise ValueError("Incomplete PNG or missing tAKa terrain metadata")
    if metadata.get("srid") != 4326 or metadata.get("heights") != "ellipsoidal":
        raise ValueError(
            "Requires EPSG:4326 terrain with ellipsoidal heights; imagery and MSL terrain are unsupported"
        )
    if metadata.get("tileIndex") != {"z": z, "x": x, "y": y}:
        raise ValueError("PNG tile index does not match its SQLite key")
    with Image.open(io.BytesIO(blob)) as image:
        if image.mode != "RGBA" or image.size != (256, 256):
            raise ValueError("Expected a 256 × 256 RGBA terrain tile")
        rgba = np.array(image)
    rgb = rgba[:, :, :3].astype(np.uint32)
    height = -10000.0 + 0.1 * (rgb[:, :, 0] * 65536 + rgb[:, :, 1] * 256 + rgb[:, :, 2])
    height[rgba[:, :, 3] == 0] = np.nan
    return height, metadata


def encode_tile(height, metadata):
    valid = np.isfinite(height)
    if height.shape != (256, 256) or (
        valid.any() and (height[valid].min() < -10000 or height[valid].max() > 1667721.5)
    ):
        raise ValueError("Terrain array shape or height range is invalid")
    values = np.rint((np.where(valid, height, -10000) + 10000) * 10).astype(np.uint32)
    rgba = np.stack(
        ((values >> 16) & 255, (values >> 8) & 255, values & 255, np.where(valid, 255, 0)), axis=-1
    ).astype(np.uint8)
    raw = b"".join(b"\0" + row.tobytes() for row in rgba)
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 256, 256, 8, 6, 0, 0, 0))
        + png_chunk(b"tAKa", json_bytes(metadata))
        + png_chunk(b"IDAT", zlib.compress(raw, 6))
        + png_chunk(b"IEND", b"")
    )


class MissingGround(ValueError):
    pass


class Terrain:
    def __init__(self, path, cache_tiles=64, progress=None):
        started = time.perf_counter()
        self.path = Path(path).resolve()
        self.progress = progress
        self.stats = {
            "sample_requests": 0,
            "tile_cache_hits": 0,
            "tile_cache_misses": 0,
            "tile_queries": 0,
            "tile_blob_bytes": 0,
            "tile_decodes": 0,
            "tile_query_seconds": 0.0,
            "tile_decode_seconds": 0.0,
            "range_query_seconds": 0.0,
            "startup_seconds": 0.0,
        }
        self.db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        self.cache_tiles = cache_tiles
        self.cache = OrderedDict()
        self.used_zooms = set()
        self.db.execute("BEGIN")  # Keep one consistent read snapshot.
        try:
            self.metadata = dict(self.db.execute("SELECT key,value FROM ATAK_metadata"))
            if not (
                self.metadata.get("srid") == "4326"
                and self.metadata.get("content") == "terrain"
                and self.metadata.get("mimeType") == MIME
                and self.metadata.get("heights") == "hae"
            ):
                raise ValueError(
                    "Use a completed HAE terrain .sqlite from ATAK Lidar Converter; imagery/MBTiles/MSL are unsupported"
                )
            tables = {
                r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if "atak_terrain_job" in tables:
                job = self.db.execute("SELECT state FROM atak_terrain_job WHERE id=1").fetchone()
                if job and job[0] != "complete":
                    raise ValueError(
                        "Terrain conversion is unfinished; finish it before using the building converter"
                    )
            if "terrain_buildings_manifest" in self.metadata:
                raise ValueError(
                    "This terrain already contains baked buildings; use the original bare-earth terrain"
                )
            with self._activity("Reading terrain zoom range using indexed lookups"):
                began = time.perf_counter()
                first, last = self.db.execute(TILE_RANGE_SQL).fetchone()
                self.stats["range_query_seconds"] = time.perf_counter() - began
            if first is None:
                raise ValueError("Terrain database contains no tiles")
            self.min_zoom, self.max_zoom = decode_key(first)[0], decode_key(last)[0]
            self.stat = self.path.stat()
            self.tile(*decode_key(first))
            self.stats["startup_seconds"] = time.perf_counter() - started
            self._publish_stats()
        except Exception:
            self.close()
            raise

    def close(self):
        self.db.close()

    def _activity(self, description):
        return self.progress.activity(description) if self.progress else nullcontext()

    def _publish_stats(self):
        if self.progress:
            hits, misses = self.stats["tile_cache_hits"], self.stats["tile_cache_misses"]
            self.progress.update(
                ground_queries=f"{self.stats['tile_queries']:,}",
                tile_payload=f"{self.stats['tile_blob_bytes'] / 1048576:.1f} MiB",
                cache=f"{hits:,} hits/{misses:,} misses",
            )

    def tile(self, z, x, y):
        key = tile_key(z, x, y)
        if key in self.cache:
            self.stats["tile_cache_hits"] += 1
            if self.stats["tile_cache_hits"] % 256 == 0:
                self._publish_stats()
            value = self.cache.pop(key)
            self.cache[key] = value
            return value
        self.stats["tile_cache_misses"] += 1
        self.stats["tile_queries"] += 1
        self._publish_stats()
        with self._activity(f"Reading terrain tile {z}/{x}/{y}"):
            began = time.perf_counter()
            row = self.db.execute("SELECT tile FROM tiles WHERE key=?", (key,)).fetchone()
            self.stats["tile_query_seconds"] += time.perf_counter() - began
        value = None
        if row:
            self.stats["tile_blob_bytes"] += len(row[0])
            with self._activity(f"Decoding terrain tile {z}/{x}/{y}"):
                began = time.perf_counter()
                value = decode_tile(row[0], z, x, y)
                self.stats["tile_decode_seconds"] += time.perf_counter() - began
                self.stats["tile_decodes"] += 1
        self._publish_stats()
        self.cache[key] = value
        if len(self.cache) > self.cache_tiles:
            self.cache.popitem(last=False)
        return value

    def _point_tiles(self, lon, lat, z):
        """Also try the supported side when a point lies on a shared edge."""
        x, y = geographic_tile(lon, lat, z)
        span = 180 / (1 << z)
        xs, ys = [x], [y]
        qx, qy = (lon + 180) / span, (90 - lat) / span
        if x > 0 and abs(qx - round(qx)) < 1e-8:
            xs.append(x - 1)
        if y > 0 and abs(qy - round(qy)) < 1e-8:
            ys.append(y - 1)
        for tx in xs:
            for ty in ys:
                west, south, east, north = tile_bounds(z, tx, ty)
                if (
                    west - span * 1e-8 <= lon <= east + span * 1e-8
                    and south - span * 1e-8 <= lat <= north + span * 1e-8
                ):
                    yield tx, ty

    def _sample_tile(self, lon, lat, z, x, y):
        tile = self.tile(z, x, y)
        if tile is None:
            return None
        heights = tile[0]
        west, south, east, north = tile_bounds(z, x, y)
        u, v = (
            np.clip((lon - west) / (east - west) * 255, 0, 255),
            np.clip((north - lat) / (north - south) * 255, 0, 255),
        )
        i, j = min(254, int(u)), min(254, int(v))
        a, b = float(u - i), float(v - j)
        values = (heights[j, i], heights[j, i + 1], heights[j + 1, i], heights[j + 1, i + 1])
        weights = ((1 - a) * (1 - b), a * (1 - b), (1 - a) * b, a * b)
        if all(math.isfinite(h) for h, w in zip(values, weights) if w > 1e-12):
            return sum(h * w for h, w in zip(values, weights) if w > 1e-12)
        return None

    def sample(self, lon, lat, min_zoom=None):
        self.stats["sample_requests"] += 1
        floor = self.min_zoom if min_zoom is None else min_zoom
        for z in range(self.max_zoom, floor - 1, -1):
            for x, y in self._point_tiles(lon, lat, z):
                value = self._sample_tile(lon, lat, z, x, y)
                if value is not None:
                    self.used_zooms.add(z)
                    return value
        raise MissingGround(
            f"No valid terrain at {lon:.7f}, {lat:.7f}; expand/finish the terrain or use --missing-ground skip"
        )

    def sample_finest(self, lon, lat):
        """Reuse a foundation sample to screen the actual fine-data boundary.

        A coarse overview cannot substitute for missing fine terrain here.
        This adds no extra sample points or tile/database coverage scans.
        """
        return self.sample(lon, lat, min_zoom=self.max_zoom)

    def fingerprint(self):
        safe_metadata = {
            k: self.metadata[k]
            for k in ("srid", "content", "mimeType", "heights", "dataSource")
            if k in self.metadata
        }
        return {
            "name": self.path.name,
            "size_bytes": self.stat.st_size,
            "mtime_ns": self.stat.st_mtime_ns,
            "kind": "size/mtime/metadata (not a full file hash)",
            "metadata": safe_metadata,
            "minimum_zoom": self.min_zoom,
            "maximum_zoom": self.max_zoom,
            "sampled_zooms": sorted(self.used_zooms),
            "cache_tiles": self.cache_tiles,
            "performance": dict(self.stats),
        }


class ConstantGround:
    def __init__(self, height):
        if not math.isfinite(height) or not -10000 <= height <= 100000:
            raise ValueError(
                "--ground-hae must be finite WGS84 HAE meters, between -10000 and 100000"
            )
        self.height = height

    def sample(self, lon, lat):
        return self.height

    def fingerprint(self):
        return {
            "kind": "constant",
            "height_hae_m": self.height,
            "purpose": "flat test area; no terrain following",
        }

    def close(self):
        pass
