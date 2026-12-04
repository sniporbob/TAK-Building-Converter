"""Spatial tiling and a standards-compliant indexed 3TZ archive."""

import hashlib
import sqlite3
import struct
import time
import zipfile
from contextlib import closing
from pathlib import Path

from . import __version__
from .common import json_bytes, new_output, tile_bounds
from .mesh import build_b3dm
from .parallel import WorkerActivity, job_finished, job_started, ordered_map

INDEX_NAME = "@3dtilesIndex1@"


class Archive:
    def __init__(self, path):
        self.zip = zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED, allowZip64=True)
        self.entries = []

    def add(self, name, content):
        info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_STORED
        info.external_attr = 0o100644 << 16
        self.zip.writestr(info, content)
        written = self.zip.getinfo(name)
        self.entries.append(
            (
                hashlib.md5(name.encode("utf-8"), usedforsecurity=False).digest(),
                written.header_offset,
            )
        )

    def finish(self):
        self.entries.sort(key=lambda pair: struct.unpack("<QQ", pair[0]))
        index = b"".join(digest + struct.pack("<Q", offset) for digest, offset in self.entries)
        self.add(INDEX_NAME, index)
        self.zip.close()

    def close(self):
        self.zip.close()


def leaf_groups(db, tile_zoom, limit):
    db.row_factory = sqlite3.Row
    groups = list(
        db.execute("SELECT tx,ty,COUNT(*) AS n FROM buildings GROUP BY tx,ty ORDER BY tx,ty")
    )

    def visit(tx, ty, z, x, y, clause, args):
        west, south, east, north = tile_bounds(z, x, y)
        count = db.execute("SELECT COUNT(*) FROM buildings WHERE " + clause, args).fetchone()[0]
        if not count:
            return
        if count <= limit:
            rows = list(
                db.execute("SELECT * FROM buildings WHERE " + clause + " ORDER BY id", args)
            )
            yield z, x, y, rows
        elif z < 22:
            for dx in range(2):
                for dy in range(2):
                    extra = (" AND lon>=?" if dx else " AND lon<?") + (
                        " AND lat<=?" if dy else " AND lat>?"
                    )
                    yield from visit(
                        tx,
                        ty,
                        z + 1,
                        2 * x + dx,
                        2 * y + dy,
                        clause + extra,
                        (*args, (west + east) / 2, (south + north) / 2),
                    )
        else:
            raise ValueError(
                "Too many coincident building parts at zoom 22; inspect overlaps or increase --buildings-per-tile"
            )

    for tx, ty, _ in groups:
        yield from visit(tx, ty, tile_zoom, tx, ty, "tx=? AND ty=?", (tx, ty))


def merge_region(regions):
    return [
        min(r[0] for r in regions),
        min(r[1] for r in regions),
        max(r[2] for r in regions),
        max(r[3] for r in regions),
        min(r[4] for r in regions),
        max(r[5] for r in regions),
    ]


def make_tree(leaves):
    tree = {}
    for z, x, y, node in leaves:
        branch = tree
        for level in range(z + 1):
            key = (x >> (z - level), y >> (z - level))
            child = branch.setdefault(key, {})
            if level == z:
                child["leaf"] = node
            else:
                branch = child.setdefault("branches", {})

    def finalize(data):
        if "leaf" in data:
            return data["leaf"]
        children = [finalize(child) for _, child in sorted(data["branches"].items())]
        region = merge_region([c["boundingVolume"]["region"] for c in children])
        span = max(region[2] - region[0], region[3] - region[1]) * 6378137
        return {
            "boundingVolume": {"region": region},
            "geometricError": max(1.0, span / 4, max(c["geometricError"] for c in children)),
            "refine": "ADD",
            "children": children,
        }

    root = finalize({"branches": tree})
    return root


def _encode_leaf(job):
    started = job_started()
    z, x, y, rows, color = job
    blob, region, triangle_count = build_b3dm(rows, color)
    return z, x, y, blob, region, triangle_count, len(rows), job_finished(started)


def write_archive(
    db,
    output,
    report,
    settings,
    buildings_per_tile=512,
    color=(112, 112, 112),
    attribution="",
    progress=None,
):
    leaves, triangles, exported, last_update = [], 0, 0, time.monotonic()
    activity = WorkerActivity()
    if progress:
        progress.phase(
            "Building 3D models",
            completed=f"0/{report['counts']['building_parts']:,}",
            model_tiles=0,
            workers=settings.workers,
        )
    with new_output(output) as temporary:
        archive = Archive(temporary)
        try:
            jobs = (
                (z, x, y, [dict(row) for row in rows], color)
                for z, x, y, rows in leaf_groups(db, settings.tile_zoom, buildings_per_tile)
            )
            began = time.perf_counter()
            with closing(ordered_map(_encode_leaf, jobs, settings.workers)) as results:
                for z, x, y, blob, region, triangle_count, building_count, worker_record in results:
                    activity.add(worker_record)
                    name = f"tiles/{z}/{x}/{y}.b3dm"
                    archive.add(name, blob)
                    triangles += triangle_count
                    exported += building_count
                    leaves.append(
                        (
                            z,
                            x,
                            y,
                            {
                                "boundingVolume": {"region": region},
                                "geometricError": 0,
                                "content": {"uri": name},
                            },
                        )
                    )
                    if progress:
                        progress.update(
                            completed=f"{exported:,}/{report['counts']['building_parts']:,}",
                            model_tiles=f"{len(leaves):,}",
                            triangles=f"{triangles:,}",
                            processes_seen=len(activity.processes),
                        )
                    elif time.monotonic() - last_update > 5:
                        print(
                            f"Encoded {len(leaves):,} model tiles; {triangles:,} triangles",
                            flush=True,
                        )
                        last_update = time.monotonic()
            report.setdefault("phase_seconds", {})["model_encoding"] = time.perf_counter() - began
            if exported != report["counts"]["building_parts"]:
                raise ValueError("Tiling did not account for every prepared building part")
            if progress:
                progress.phase(
                    "Finalizing model archive",
                    model_tiles=f"{len(leaves):,}",
                    triangles=f"{triangles:,}",
                )
            root = make_tree(leaves)
            tileset = {
                "asset": {"version": "1.0"},
                "geometricError": root["geometricError"],
                "root": root,
                "extras": {
                    "name": Path(output).stem,
                    "generator": "ATAK Building Converter " + __version__,
                },
            }
            report.update(
                {
                    "converter_version": __version__,
                    "format": "3D Tiles 1.0 / b3dm / glTF 2.0 / indexed 3TZ",
                    "model_tiles": len(leaves),
                    "triangles": triangles,
                    "color_srgb": list(color),
                    "color_encoding": "embedded opaque 2x2 sRGB PNG, TEXCOORD_0 and white material factor",
                    "validation": "structural checks run by converter; phone rendering requires a device test",
                    "parallel": {
                        "workers": settings.workers,
                        "backend": "spawned processes" if settings.workers > 1 else "serial",
                        "parallel_stage": "model mesh encoding",
                        "ground_sampling": "spatially grouped preparation workers; see preparation report",
                        "output_writer": "single parent process",
                        "maximum_pending_jobs": 2 * settings.workers if settings.workers > 1 else 0,
                        "activity": activity.report(report["phase_seconds"]["model_encoding"]),
                    },
                }
            )
            archive.add("tileset.json", json_bytes(tileset))
            archive.add("manifest.json", json_bytes(report))
            archive.add("ATTRIBUTION.txt", attribution.encode("utf-8"))
            archive.add(
                "README.txt",
                b"Import this .3tz through ATAK Import Manager. Enable it under 3D Models / Overlay Manager and tilt the map.\nUse the same original bare-earth terrain used for conversion. No network connection is needed.\nThese are flat-roof footprint extrusions. Some heights may be assumptions; read manifest.json.\n",
            )
            archive.finish()
            from .validate import check_archive

            if progress:
                progress.phase("Validating model archive")
            began = time.perf_counter()
            check_archive(temporary, progress=progress)
            report["phase_seconds"]["archive_validation"] = time.perf_counter() - began
        finally:
            archive.close()
    return report
