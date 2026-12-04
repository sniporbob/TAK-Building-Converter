"""Copy terrain into a new database, raising footprint samples to roof heights."""

import sqlite3
import time
from contextlib import closing
from pathlib import Path

import numpy as np
from shapely import from_wkb, intersects_xy

from . import __version__
from .common import json_bytes, new_output, tile_bounds
from .parallel import ordered_map
from .terrain import decode_key, decode_tile, encode_tile


def _bake_tile(job):
    key, z, x, y, blob, rows, title = job
    if not rows:
        return key, z, blob, 0
    west, south, east, north = tile_bounds(z, x, y)
    height = metadata = None
    changed = np.zeros((256, 256), dtype=bool)
    for row in rows:
        if height is None:
            height, metadata = decode_tile(blob, z, x, y)
        # Inclusive edge samples mirror the Lidar Converter's 255 intervals.
        i0 = max(0, int(np.ceil((row["west"] - west) / (east - west) * 255 - 1e-9)))
        i1 = min(255, int(np.floor((row["east"] - west) / (east - west) * 255 + 1e-9)))
        j0 = max(0, int(np.ceil((north - row["north"]) / (north - south) * 255 - 1e-9)))
        j1 = min(255, int(np.floor((north - row["south"]) / (north - south) * 255 + 1e-9)))
        if i0 > i1 or j0 > j1:
            continue
        lon, lat = np.meshgrid(
            west + np.arange(i0, i1 + 1) / 255 * (east - west),
            north - np.arange(j0, j1 + 1) / 255 * (north - south),
        )
        samples = height[j0 : j1 + 1, i0 : i1 + 1]
        mask = (
            intersects_xy(from_wkb(row["geometry"]), lon, lat)
            & np.isfinite(samples)
            & (samples < row["top"])
        )
        samples[mask] = row["top"]
        changed[j0 : j1 + 1, i0 : i1 + 1] |= mask
    raised = int(changed.sum())
    if raised:
        metadata["dataSource"] = title
        blob = encode_tile(height, metadata)
    return key, z, blob, raised


def _needs_bake(job):
    return bool(job[5])


def _tile_jobs(db, ground, title):
    for key, provider, blob in ground.db.execute(
        "SELECT key,provider,tile FROM tiles ORDER BY key"
    ):
        z, x, y = decode_key(key)
        west, south, east, north = tile_bounds(z, x, y)
        rows = db.execute(
            """SELECT b.* FROM footprints f JOIN buildings b ON f.id=b.id
            WHERE f.west<=? AND f.east>=? AND f.south<=? AND f.north>=?""",
            (east, west, north, south),
        )
        yield key, z, x, y, blob, [dict(row) for row in rows], title


def bake(db, ground, output, report, attribution, progress=None, workers=4):
    """Create a clean derivative, omitting the source converter's update state."""
    db.row_factory = sqlite3.Row
    title = Path(output).stem
    stats = {
        "copied_tiles": 0,
        "modified_tiles": 0,
        "raised_samples": 0,
        "raised_samples_by_zoom": {},
    }
    last_update = time.monotonic()
    if progress:
        progress.phase(
            "Copying terrain and baking roofs", copied_tiles=0, modified_tiles=0, workers=workers
        )
    with new_output(output) as temporary:
        destination = sqlite3.connect(temporary)
        try:
            destination.executescript("""
                PRAGMA journal_mode=DELETE;
                CREATE TABLE tiles (key INTEGER PRIMARY KEY, provider TEXT, tile BLOB);
                CREATE TABLE ATAK_catalog (key INTEGER PRIMARY KEY, access INTEGER, expiration INTEGER, size INTEGER);
                CREATE TABLE ATAK_metadata (key TEXT, value TEXT);
            """)
            began = time.perf_counter()
            with closing(
                ordered_map(
                    _bake_tile, _tile_jobs(db, ground, title), workers, should_submit=_needs_bake
                )
            ) as results:
                for key, z, blob, raised in results:
                    if raised:
                        stats["modified_tiles"] += 1
                        stats["raised_samples"] += raised
                        zoom_key = str(z)
                        stats["raised_samples_by_zoom"][zoom_key] = (
                            stats["raised_samples_by_zoom"].get(zoom_key, 0) + raised
                        )
                    destination.execute("INSERT INTO tiles VALUES (?,?,?)", (key, title, blob))
                    destination.execute(
                        "INSERT INTO ATAK_catalog VALUES (?,?,?,?)",
                        (key, 0, 9223372036854775807, len(blob)),
                    )
                    stats["copied_tiles"] += 1
                    if progress:
                        progress.update(
                            copied_tiles=f"{stats['copied_tiles']:,}",
                            modified_tiles=f"{stats['modified_tiles']:,}",
                        )
                    if stats["copied_tiles"] % 250 == 0:
                        destination.commit()
                    if progress is None and time.monotonic() - last_update > 5:
                        print(
                            f"Copied {stats['copied_tiles']:,} terrain tiles; modified {stats['modified_tiles']:,}",
                            flush=True,
                        )
                        last_update = time.monotonic()
            report.setdefault("phase_seconds", {})["terrain_copy_and_bake"] = (
                time.perf_counter() - began
            )
            if not stats["modified_tiles"]:
                raise ValueError(
                    "No terrain samples were raised; footprints may be smaller than the terrain sampling interval. Regenerate finer terrain or use .3tz."
                )
            report.update(
                {
                    "converter_version": __version__,
                    "format": "TAK Terrain-RGB with baked flat roofs",
                    "bake": stats,
                    "parallel": {
                        "workers": workers,
                        "backend": "spawned processes" if workers > 1 else "serial",
                        "parallel_stage": "intersecting terrain tile roof evaluation and PNG encoding",
                        "ground_sampling": "spatially grouped preparation workers; see preparation report",
                        "output_writer": "single parent process",
                        "tiles_without_footprint_candidates": "copied in parent without worker transfer",
                        "maximum_pending_jobs": 2 * workers if workers > 1 else 0,
                    },
                }
            )
            metadata = {
                k: v
                for k, v in ground.metadata.items()
                if k
                in (
                    "srid",
                    "content",
                    "mimeType",
                    "heights",
                    "minzoom",
                    "maxzoom",
                    "source_bounds_json",
                )
            }
            metadata.update(
                dataSource=title,
                terrain_buildings_manifest=json_bytes(report).decode(),
                terrain_buildings_attribution=attribution,
            )
            destination.executemany("INSERT INTO ATAK_metadata VALUES (?,?)", metadata.items())
            destination.commit()
            if progress:
                progress.phase(
                    "Checking baked database integrity",
                    copied_tiles=f"{stats['copied_tiles']:,}",
                    modified_tiles=f"{stats['modified_tiles']:,}",
                )
            if destination.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Baked terrain database integrity check failed")
        finally:
            destination.close()
    return report
