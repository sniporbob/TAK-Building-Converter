"""Input streaming, geographic checks, and atomic output helpers."""

import gzip
import hashlib
import json
import math
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(
        "utf-8"
    )


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        while block := source.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def validate_bbox(values):
    if len(values) != 4 or not all(math.isfinite(v) for v in values):
        raise ValueError("bbox must contain four finite numbers: WEST SOUTH EAST NORTH")
    west, south, east, north = values
    if not (-180 <= west < east <= 180 and -85.05112878 <= south < north <= 85.05112878):
        raise ValueError(
            "bbox must be ordered W S E N, within longitude ±180 and latitude ±85.05112878; split dateline regions"
        )
    return tuple(values)


def positive_float(value):
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise ValueError("value must be finite and positive")
    return result


@contextmanager
def new_output(path):
    """Work on the same filesystem; never truncate or replace an existing output."""
    path = Path(path).resolve()
    if path.exists():
        raise ValueError(f"Output already exists: {path}; choose a new name")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix="." + path.name + ".", suffix=".partial", dir=path.parent
    )
    os.close(fd)
    temporary = Path(temporary)
    try:
        yield temporary
        # link is an atomic no-clobber installation. The temporary is a sibling.
        os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
        for suffix in ("-journal", "-wal", "-shm"):
            Path(str(temporary) + suffix).unlink(missing_ok=True)


def write_json_new(path, data):
    with new_output(path) as temporary:
        temporary.write_text(
            json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8"
        )


def iter_features(path):
    import ijson

    try:
        yield from _iter_features(path)
    except (ijson.JSONError, EOFError) as error:
        raise ValueError(f"Malformed or truncated input {Path(path).name}: {error}") from error


def _iter_features(path):
    """Stream GeoJSONL, gzip GeoJSONL, or a GeoJSON FeatureCollection."""
    import ijson

    path = Path(path)
    opener = gzip.open if path.suffix.lower() == ".gz" else open
    name = path.name.lower().removesuffix(".gz")
    with opener(path, "rb") as source:
        if name.endswith((".geojsonl", ".jsonl", ".ndjson", ".csv")):
            for line_no, line in enumerate(source, 1):
                if not line.strip():
                    continue
                try:
                    feature = json.loads(line)
                    if not isinstance(feature, dict) or feature.get("type") != "Feature":
                        raise ValueError("expected a GeoJSON Feature per line")
                except (ValueError, TypeError) as error:
                    raise ValueError(f"{path.name}, line {line_no}: {error}") from error
                yield feature
        elif name.endswith((".geojson", ".json")):

            def guarded_events():
                collection = features = False
                for prefix, event, value in ijson.parse(source, use_float=True):
                    if prefix == "crs":
                        raise ValueError(
                            "Legacy GeoJSON CRS is unsupported; reproject to RFC 7946 WGS84 lon/lat"
                        )
                    if prefix == "type" and event == "string":
                        if value != "FeatureCollection":
                            raise ValueError(
                                ".geojson/.json input must be a FeatureCollection; use .geojsonl for individual Features"
                            )
                        collection = True
                    if prefix == "features" and event == "start_array":
                        features = True
                    yield prefix, event, value
                if not collection or not features:
                    raise ValueError("Expected a GeoJSON FeatureCollection with a features array")

            yield from ijson.items(guarded_events(), "features.item")
        else:
            raise ValueError(
                "Use .geojsonl, .jsonl, .ndjson, .csv.gz (Microsoft), or .geojson/.json; gzip is supported"
            )


def geographic_geometry(feature):
    """Validate coordinates before GEOS, reject dateline-spanning footprints."""
    from shapely.geometry import shape

    if not isinstance(feature, dict) or feature.get("type") != "Feature":
        raise ValueError("Input contains an object other than a GeoJSON Feature")
    geom = feature.get("geometry")
    if "crs" in feature or (isinstance(geom, dict) and "crs" in geom):
        raise ValueError("Legacy GeoJSON CRS is unsupported; use RFC 7946 WGS84 longitude/latitude")
    if not geom or geom.get("type") not in ("Polygon", "MultiPolygon"):
        return None
    rings = (
        geom["coordinates"]
        if geom["type"] == "Polygon"
        else [r for p in geom["coordinates"] for r in p]
    )
    for ring in rings:
        for point in ring:
            if len(point) < 2 or not all(math.isfinite(float(v)) for v in point[:2]):
                raise ValueError("Non-finite or missing footprint coordinates")
            if not (-180 <= point[0] <= 180 and -85.05112878 <= point[1] <= 85.05112878):
                raise ValueError(
                    "Footprints must use WGS84 longitude/latitude, within ±85.05112878 latitude"
                )
    result = shape(geom)
    if not result.is_empty and result.bounds[2] - result.bounds[0] > 180:
        raise ValueError("Footprint crosses the dateline; split it before conversion")
    return result


def geographic_tile(lon, lat, z):
    span = 180.0 / (1 << z)
    return min((2 << z) - 1, max(0, int((lon + 180) / span))), min(
        (1 << z) - 1, max(0, int((90 - lat) / span))
    )


def tile_bounds(z, x, y):
    span = 180.0 / (1 << z)
    return -180 + x * span, 90 - (y + 1) * span, -180 + (x + 1) * span, 90 - y * span
