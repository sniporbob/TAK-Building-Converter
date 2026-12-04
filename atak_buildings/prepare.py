"""Normalize building footprints into a disk-backed working database."""

import hashlib
import math
import re
import sqlite3
import time
from collections import Counter
from contextlib import closing, nullcontext
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from shapely import force_2d, from_wkb, make_valid, normalize, remove_repeated_points
from shapely.geometry import box
from shapely.geometry.polygon import orient

from .common import geographic_geometry, geographic_tile, iter_features, sha256_file
from .parallel import WorkerActivity, job_finished, job_started, ordered_map
from .terrain import ConstantGround, MissingGround, Terrain


@dataclass
class Settings:
    bbox: tuple | None = None
    height_property: str | None = None
    height_units: str = "meters"
    default_height: float = 8.0
    missing_height: str = "default"
    level_height: float = 3.0
    max_height: float = 1000.0
    missing_ground: str = "error"
    invalid_geometry: str = "repair"
    foundation: str = "max"
    skirt: float = 2.0
    tile_zoom: int = 14
    terrain_crop: bool = True
    workers: int = 4
    prepare_workers: int | None = None


NUMBER = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*(m|met(?:ers?|res)|ft|feet|'|foot)?\s*$", re.I
)


def meters(value, units="meters"):
    if isinstance(value, bool) or value is None:
        return None
    match = NUMBER.fullmatch(str(value))
    if not match:
        return None
    number, suffix = float(match[1]), (match[2] or "").lower()
    if not math.isfinite(number) or number < 0:
        return None
    scale = (
        0.3048 if suffix in ("ft", "feet", "'", "foot") or (not suffix and units == "feet") else 1
    )
    return number * scale


def height_info(properties, settings):
    names = (
        [settings.height_property]
        if settings.height_property
        else ["height", "render_height", "building:height"]
    )
    height, source = None, None
    for name in names:
        candidate = meters(properties.get(name), settings.height_units)
        if candidate is not None and candidate > 0:
            height, source = candidate, "property:" + name
            break
    if height is None and not settings.height_property:
        levels = meters(properties.get("building:levels"))
        if levels is not None and levels > 0:
            height, source = levels * settings.level_height, "levels-assumption"
    if height is None:
        if settings.missing_height == "skip":
            return None
        if settings.missing_height == "error":
            raise ValueError("Building has no usable height; choose --missing-height skip/default")
        height, source = settings.default_height, "default-assumption"
    if height > settings.max_height:
        raise ValueError(
            f"Height {height:g} m exceeds --max-height {settings.max_height:g}; inspect the property/units"
        )
    minimum = 0.0
    for name in ("min_height", "render_min_height", "building:min_height"):
        value = meters(properties.get(name), settings.height_units)
        if value is not None:
            minimum = value
            break
    if minimum >= height:
        raise ValueError(f"Building min_height {minimum:g} m must be below height {height:g} m")
    return height, minimum, source


def polygon_parts(geometry):
    if geometry.geom_type == "Polygon":
        yield geometry
    elif hasattr(geometry, "geoms"):
        for item in geometry.geoms:
            yield from polygon_parts(item)


_NORMAL_SETTINGS = None
_NORMAL_CLIP = None
_WORK_GROUND = None
_GROUND_SETTINGS = None
_GROUND_LAST_STATS = {}
_GROUND_SPEC = None


def _init_normalize(settings):
    global _NORMAL_SETTINGS, _NORMAL_CLIP
    _NORMAL_SETTINGS = settings
    _NORMAL_CLIP = box(*settings.bbox) if settings.bbox else None


def _normalize_chunk(items):
    started = job_started()
    settings, clip = _NORMAL_SETTINGS, _NORMAL_CLIP
    count, records = Counter(), []
    for name, feature_no, feature in items:
        count["input_features"] += 1
        try:
            geom = geographic_geometry(feature)
            if geom is None or geom.is_empty:
                count["non_polygon_or_empty"] += 1
                continue
            if clip and not box(*geom.bounds).intersects(clip):
                count["outside_bbox"] += 1
                continue
            geom = remove_repeated_points(force_2d(geom))
            if not geom.is_valid:
                if settings.invalid_geometry == "error":
                    raise ValueError("Invalid footprint; use --invalid-geometry repair or skip")
                if settings.invalid_geometry == "skip":
                    count["invalid_skipped"] += 1
                    continue
                geom = make_valid(geom)
                count["repaired_features"] += 1
            if clip and not geom.intersects(clip):
                count["outside_bbox"] += 1
                continue
            eligible = []
            for part in polygon_parts(geom):
                if part.is_empty or part.area <= 1e-16:
                    count["degenerate_parts"] += 1
                    continue
                if clip and not part.intersects(clip):
                    continue
                eligible.append(part)
            if not eligible:
                continue
            info = height_info(feature.get("properties") or {}, settings)
            if info is None:
                count["missing_height_skipped"] += 1
                continue
            height, minimum, source = info
            for part in eligible:
                part = orient(part, sign=1.0)
                digest = hashlib.sha256(
                    normalize(part).wkb + f"/{height:.12g}/{minimum:.12g}".encode()
                ).digest()
                representative = part.representative_point()
                lon, lat = representative.x, representative.y
                west, south, east, north = part.bounds
                tx, ty = geographic_tile(lon, lat, settings.tile_zoom)
                row = (
                    digest,
                    part.wkb,
                    west,
                    south,
                    east,
                    north,
                    lon,
                    lat,
                    None,
                    None,
                    None,
                    height,
                    minimum,
                    source,
                    str(feature.get("id", f"{name}:{feature_no}")),
                    tx,
                    ty,
                )
                records.append((row, name, feature_no))
        except (ValueError, TypeError, KeyError, OverflowError) as error:
            raise ValueError(f"{name}, feature {feature_no}: {error}") from error
    return dict(count), records, job_finished(started)


def _feature_jobs(paths, sources, progress, size=256):
    for path in paths:
        path = Path(path)
        activity = progress.activity(f"Hashing {path.name}") if progress else nullcontext()
        with activity:
            sources.append(
                {"name": path.name, "size_bytes": path.stat().st_size, "sha256": sha256_file(path)}
            )
        chunk = []
        for number, feature in enumerate(iter_features(path), 1):
            chunk.append((path.name, number, feature))
            if len(chunk) == size:
                yield chunk
                chunk = []
        if chunk:
            yield chunk


def _init_ground(spec, settings):
    global _WORK_GROUND, _GROUND_SETTINGS, _GROUND_LAST_STATS, _GROUND_SPEC
    _WORK_GROUND = None
    _GROUND_SETTINGS = settings
    _GROUND_SPEC = spec
    _GROUND_LAST_STATS = {}


def _open_worker_ground():
    global _WORK_GROUND, _GROUND_LAST_STATS
    spec = _GROUND_SPEC
    if spec[0] == "terrain":
        _, path, cache_tiles, expected_size, expected_mtime = spec
        _WORK_GROUND = Terrain(path, cache_tiles)
        if (_WORK_GROUND.stat.st_size, _WORK_GROUND.stat.st_mtime_ns) != (
            expected_size,
            expected_mtime,
        ):
            _WORK_GROUND.close()
            raise ValueError(
                "Terrain changed during preparation; keep the original SQLite unchanged"
            )
    else:
        _WORK_GROUND = ConstantGround(spec[1])
    # Include this process's one-time constructor reads in its first result.
    _GROUND_LAST_STATS = {key: 0 for key in getattr(_WORK_GROUND, "stats", {})}


def _ground_chunk(rows):
    global _GROUND_LAST_STATS
    started = job_started()
    if _WORK_GROUND is None:
        _open_worker_ground()
    ground, settings = _WORK_GROUND, _GROUND_SETTINGS
    crop = settings.terrain_crop and hasattr(ground, "sample_finest")
    sampler = ground.sample_finest if crop else ground.sample
    results = []
    for row in rows:
        try:
            part = from_wkb(row["geometry"])
            points = [(row["lon"], row["lat"])]
            for ring in [part.exterior, *part.interiors]:
                coords = list(ring.coords)
                if len(coords) > 50000:
                    raise ValueError(
                        "Footprint has more than 50,000 vertices in one ring; simplify it first"
                    )
                points.extend(coords[:-1])
                points.extend(
                    ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) for a, b in zip(coords[:-1], coords[1:])
                )
            try:
                samples = [sampler(x, y) for x, y in points]
            except MissingGround:
                if crop or settings.missing_ground == "skip":
                    results.append(
                        (
                            row["id"],
                            "outside_terrain_parts" if crop else "missing_ground_skipped",
                            None,
                            row["n"],
                            row["height_source"],
                        )
                    )
                    continue
                raise
            base = (
                max(samples)
                if settings.foundation == "max"
                else float(np.median(samples))
                if settings.foundation == "median"
                else samples[0]
            )
            bottom = base + row["minimum"] if row["minimum"] > 0 else min(samples) - settings.skirt
            results.append(
                (
                    row["id"],
                    None,
                    (base, bottom, base + row["height"]),
                    row["n"],
                    row["height_source"],
                )
            )
        except (ValueError, TypeError, KeyError, OverflowError) as error:
            raise ValueError(f"{row['name']}, feature {row['feature_no']}: {error}") from error
    stats = dict(getattr(ground, "stats", {}))
    delta = {key: value - _GROUND_LAST_STATS.get(key, 0) for key, value in stats.items()}
    _GROUND_LAST_STATS = stats
    return results, delta, sorted(getattr(ground, "used_zooms", [])), job_finished(started)


def _ground_jobs(db, size=128):
    db.row_factory = sqlite3.Row
    query = db.execute("""SELECT b.*,o.name,o.feature_no,o.n,o.gx,o.gy
        FROM origins o JOIN buildings b ON b.id=o.id ORDER BY o.gx,o.gy,o.id""")
    chunk = []
    for row in query:
        if len(chunk) == size:
            yield chunk
            chunk = []
        chunk.append(dict(row))
    if chunk:
        yield chunk


def prepare(paths, ground, settings, work_path, progress=None):
    """Normalize in source order, sample in terrain order, retain source IDs/order."""
    global _WORK_GROUND, _GROUND_SETTINGS, _GROUND_LAST_STATS
    started = time.perf_counter()
    workers = settings.workers if settings.prepare_workers is None else settings.prepare_workers
    if not isinstance(workers, int) or isinstance(workers, bool) or not 1 <= workers <= 64:
        raise ValueError("prepare-workers must be between 1 and 64")
    db = sqlite3.connect(work_path)
    db.execute("PRAGMA journal_mode=OFF")
    db.execute("PRAGMA synchronous=OFF")
    db.execute("PRAGMA cache_size=-65536")
    db.executescript("""
        CREATE TABLE buildings (
            id INTEGER PRIMARY KEY, digest BLOB UNIQUE, geometry BLOB NOT NULL,
            west REAL, south REAL, east REAL, north REAL, lon REAL, lat REAL,
            base REAL, bottom REAL, top REAL, height REAL, minimum REAL,
            height_source TEXT, source_id TEXT, tx INTEGER, ty INTEGER);
        CREATE VIRTUAL TABLE footprints USING rtree(id,west,east,south,north);
        CREATE TABLE origins (id INTEGER PRIMARY KEY, name TEXT, feature_no INTEGER, n INTEGER, gx INTEGER, gy INTEGER);
    """)
    counts, sources, phase = Counter(), [], {}
    candidates = 0
    geometry_activity, ground_activity = WorkerActivity(), WorkerActivity()
    crop = settings.terrain_crop and hasattr(ground, "sample_finest")
    sort_zoom = ground.max_zoom if hasattr(ground, "max_zoom") else settings.tile_zoom
    if progress:
        progress.phase(
            "Preparing buildings",
            stage="normalizing geometry",
            workers=workers,
            features_read=0,
            candidate_parts=0,
        )
    try:
        began = time.perf_counter()
        with closing(
            ordered_map(
                _normalize_chunk,
                _feature_jobs(paths, sources, progress),
                workers,
                initializer=_init_normalize,
                initargs=(settings,),
            )
        ) as results:
            for count, records, activity in results:
                counts.update(count)
                geometry_activity.add(activity)
                existing = {}
                for offset in range(0, len(records), 512):
                    digests = [record[0][0] for record in records[offset : offset + 512]]
                    marks = ",".join("?" for _ in digests)
                    existing.update(
                        db.execute(
                            "SELECT digest,id FROM buildings WHERE digest IN (" + marks + ")",
                            digests,
                        )
                    )
                staged, footprints, origins, duplicates = [], [], [], Counter()
                for row, name, feature_no in records:
                    identifier = existing.get(row[0])
                    if identifier is not None:
                        duplicates[identifier] += 1
                        continue
                    candidates += 1
                    identifier = candidates
                    existing[row[0]] = identifier
                    staged.append((identifier, *row))
                    west, south, east, north = row[2:6]
                    gx, gy = geographic_tile(row[6], row[7], sort_zoom)
                    footprints.append((identifier, west, east, south, north))
                    origins.append((identifier, name, feature_no, 1, gx, gy))
                db.executemany(
                    "INSERT INTO buildings VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", staged
                )
                db.executemany("INSERT INTO footprints VALUES(?,?,?,?,?)", footprints)
                db.executemany("INSERT INTO origins VALUES(?,?,?,?,?,?)", origins)
                db.executemany(
                    "UPDATE origins SET n=n+? WHERE id=?",
                    [(n, identifier) for identifier, n in duplicates.items()],
                )
                if progress:
                    progress.update(
                        features_read=f"{counts['input_features']:,}",
                        candidate_parts=f"{candidates:,}",
                        processes_seen=len(geometry_activity.processes),
                    )
        phase["prepare_normalization"] = time.perf_counter() - began
        db.execute("CREATE INDEX sampling_groups ON origins(gx,gy,id)")
        db.commit()
        total = db.execute("SELECT COUNT(*) FROM buildings").fetchone()[0]
        if progress:
            progress.phase(
                "Sampling building foundations",
                workers=workers,
                completed=f"0/{total:,}",
                building_parts=0,
                outside_terrain=0,
            )
        began = time.perf_counter()
        if workers == 1:
            _WORK_GROUND, _GROUND_SETTINGS = ground, settings
            _GROUND_LAST_STATS = dict(getattr(ground, "stats", {}))
            initializer, initargs = None, ()
        else:
            if isinstance(ground, Terrain):
                spec = (
                    "terrain",
                    str(ground.path),
                    ground.cache_tiles,
                    ground.stat.st_size,
                    ground.stat.st_mtime_ns,
                )
            elif isinstance(ground, ConstantGround):
                spec = ("constant", ground.height)
            else:
                raise ValueError("Parallel preparation requires Terrain or ConstantGround")
            initializer, initargs = _init_ground, (spec, settings)
        completed = 0
        with closing(
            ordered_map(
                _ground_chunk, _ground_jobs(db), workers, initializer=initializer, initargs=initargs
            )
        ) as results:
            for rows, delta, zooms, activity in results:
                ground_activity.add(activity)
                if workers > 1 and hasattr(ground, "stats"):
                    for key, value in delta.items():
                        ground.stats[key] += value
                    ground.used_zooms.update(zooms)
                    ground._publish_stats()
                updates, deletes = [], []
                for identifier, skipped, levels, copies, height_source in rows:
                    completed += 1
                    if skipped:
                        counts[skipped] += copies
                        deletes.append((identifier,))
                    else:
                        updates.append((*levels, identifier))
                        counts["building_parts"] += 1
                        counts[height_source] += 1
                        if copies > 1:
                            counts["duplicate_parts"] += copies - 1
                db.executemany("DELETE FROM footprints WHERE id=?", deletes)
                db.executemany("DELETE FROM buildings WHERE id=?", deletes)
                db.executemany("UPDATE buildings SET base=?,bottom=?,top=? WHERE id=?", updates)
                if progress:
                    progress.update(
                        completed=f"{completed:,}/{total:,}",
                        building_parts=f"{counts['building_parts']:,}",
                        outside_terrain=f"{counts.get('outside_terrain_parts', 0):,}",
                        processes_seen=len(ground_activity.processes),
                    )
        phase["prepare_ground_sampling"] = time.perf_counter() - began
        if progress:
            progress.phase(
                "Indexing prepared buildings", building_parts=f"{counts['building_parts']:,}"
            )
        db.execute("CREATE INDEX tile_groups ON buildings(tx,ty,lon,lat)")
        db.commit()
        if not counts["building_parts"]:
            raise ValueError("No buildings remain after filtering, height and terrain checks")
        bounds = list(
            db.execute("SELECT MIN(west),MIN(south),MAX(east),MAX(north) FROM buildings").fetchone()
        )
        phase["preparation_total"] = time.perf_counter() - started
        fingerprint = ground.fingerprint()
        if isinstance(ground, Terrain):
            fingerprint["performance_scope"] = (
                "parent validation plus summed preparation worker operations; worker times can overlap"
                if workers > 1
                else "single parent process"
            )
            fingerprint["decoded_cache_tiles_per_process"] = ground.cache_tiles
            fingerprint["preparation_processes_requested"] = workers
        return db, {
            "counts": dict(counts),
            "bounds_wsen": bounds,
            "inputs": sources,
            "ground": fingerprint,
            "settings": vars(settings),
            "phase_seconds": phase,
            "terrain_boundary_filter": {
                "enabled": crop,
                "zoom": ground.max_zoom if crop else None,
                "samples": "existing representative point, perimeter vertices and edge midpoints",
                "exhaustive_interior_check": False,
            },
            "preparation": {
                "workers": workers,
                "terrain_order": "finest tile x/y; source IDs/order retained for output",
                "normalization": geometry_activity.report(phase["prepare_normalization"]),
                "ground_sampling": ground_activity.report(phase["prepare_ground_sampling"]),
            },
        }
    except BaseException:
        db.close()
        raise
    finally:
        _WORK_GROUND = None
