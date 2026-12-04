"""Bounded, cached acquisition of Microsoft's global building footprints."""

import csv
import gzip
import hashlib
import json
import math
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from shapely import from_wkb, make_valid
from shapely.geometry import box
from shapely.prepared import prep

from . import __version__
from .common import (
    geographic_geometry,
    json_bytes,
    new_output,
    sha256_file,
    validate_bbox,
    write_json_new,
)
from .parallel import ordered_map

DEFAULT_INDEX_URL = "https://bfppub.blob.core.windows.net/%24web/2026-11-12/dataset-links.csv"
DATA_LICENSE = "CDLA-Permissive-2.0"
DATA_SOURCE = "https://github.com/microsoft/GlobalMLBuildingFootprints"
CHUNK_LINES = 1024
CHUNK_BYTES = 1024 * 1024
_FILTER_CONTEXT = None


def _check_cancel(event):
    if event is not None and event.is_set():
        raise CancelledError("Source download cancelled")


def quad_bounds(quadkey):
    if not quadkey or any(c not in "0123" for c in quadkey) or len(quadkey) > 23:
        raise ValueError("Invalid Microsoft quadkey in index")
    x = y = 0
    for digit in quadkey:
        x, y = 2 * x + (int(digit) & 1), 2 * y + (int(digit) >> 1)
    n = 2 ** len(quadkey)

    def latitude(v):
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * v / n))))

    return x / n * 360 - 180, latitude(y + 1), (x + 1) / n * 360 - 180, latitude(y)


def fetch_cached(
    url,
    directory,
    offline=False,
    timeout=60,
    retries=3,
    kind="partition",
    progress=None,
    validator=None,
    cancel_event=None,
):
    """Cache identity includes the complete URL; verify bytes on every cache reuse."""
    if not url.startswith("https://"):
        raise ValueError("Automatic downloads require HTTPS")
    _check_cancel(cancel_event)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(url.encode()).hexdigest()
    suffix = {"index": ".csv", "partition": ".csv.gz", "lookup": ".json", "boundary": ".geojson"}
    target = directory / (name + suffix[kind])
    receipt_path = Path(str(target) + ".json")
    if target.exists() and receipt_path.exists():
        if progress:
            progress.update(source_status="verifying cached checksum")
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        if receipt.get("url") == url and receipt.get("sha256") == sha256_file(target):
            _check_cancel(cancel_event)
            if validator:
                validator(target)
            return target, receipt
        raise ValueError(
            f"Cache checksum mismatch: {target}; remove that entry and its .json receipt, then retry"
        )
    if offline:
        raise ValueError(f"Not cached for --offline: {url}")
    if target.exists() or receipt_path.exists():
        raise ValueError(
            f"Incomplete cache entry: {target}; remove the entry and its .json receipt, then retry"
        )
    for attempt in range(retries + 1):
        _check_cancel(cancel_event)
        try:
            with new_output(target) as temporary:
                request = urllib.request.Request(
                    url,
                    headers={
                        "User-Agent": "ATAK-Building-Converter/" + __version__,
                        "Accept-Encoding": "identity",
                    },
                )
                with (
                    urllib.request.urlopen(request, timeout=timeout) as response,
                    temporary.open("wb") as output,
                ):
                    if not response.geturl().startswith("https://"):
                        raise ValueError("Refusing an HTTPS-to-HTTP redirect")
                    digest, size = hashlib.sha256(), 0
                    if progress:
                        progress.update(source_status="downloading", downloaded="0.0 MiB")
                    while block := response.read(1024 * 1024):
                        _check_cancel(cancel_event)
                        output.write(block)
                        digest.update(block)
                        size += len(block)
                        if progress:
                            progress.update(downloaded=f"{size / 1048576:.1f} MiB")
                    length = response.headers.get("Content-Length")
                    if length is not None and size != int(length):
                        raise OSError("Download length differs from Content-Length")
                if validator:
                    validator(temporary)
                _check_cancel(cancel_event)
            receipt = {"url": url, "sha256": digest.hexdigest(), "size_bytes": size}
            write_json_new(receipt_path, receipt)
            return target, receipt
        except (OSError, urllib.error.URLError) as error:
            if target.exists():
                # Never retry an ambiguous cache install.
                raise
            if attempt == retries:
                raise ValueError(
                    f"Download failed after {attempt + 1} attempts: {url}: {error}"
                ) from error
            delay = min(2**attempt, 8)
            if cancel_event is None:
                time.sleep(delay)
            elif cancel_event.wait(delay):
                _check_cancel(cancel_event)


def select_partitions(index_path, bbox, region=None, buffer=0.002):
    west, south, east, north = bbox
    buffered = box(
        max(-180, west - buffer),
        max(-85.05112878, south - buffer),
        min(180, east + buffer),
        min(85.05112878, north + buffer),
    )
    rows, seen = [], set()
    with open(index_path, "r", encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if not {"Location", "QuadKey", "Url"} <= set(reader.fieldnames or []):
            raise ValueError("Index CSV must have Location, QuadKey and Url columns")
        for row in reader:
            if region and row["Location"].lower() != region.lower():
                continue
            if not box(*quad_bounds(row["QuadKey"])).intersects(buffered):
                continue
            if row["Url"] not in seen:
                rows.append(row)
                seen.add(row["Url"])
    if not rows:
        raise ValueError("No Microsoft partitions intersect this bbox/region")
    return rows


def _init_filter(bbox, boundary_wkb):
    global _FILTER_CONTEXT
    _FILTER_CONTEXT = (
        box(*bbox),
        prep(from_wkb(boundary_wkb)) if boundary_wkb is not None else None,
    )


def _filter_chunk(job):
    quadkey, first_line, lines = job
    selected, administrative_area = _FILTER_CONTEXT
    output = bytearray()
    count = measured = 0
    row = {"QuadKey": quadkey}
    for line_no, line in enumerate(lines, first_line):
        if not line.strip():
            continue
        try:
            feature = json.loads(line)
            geometry = geographic_geometry(feature)
            if (
                geometry is None
                or geometry.is_empty
                or not box(*geometry.bounds).intersects(selected)
            ):
                continue
            # Bounding-box test includes invalid polygons; repair later in conversion.
            if geometry.is_valid and not geometry.intersects(selected):
                continue
            if administrative_area is not None:
                candidate = geometry if geometry.is_valid else make_valid(geometry)
                if not administrative_area.covers(candidate):
                    continue
            properties = feature.setdefault("properties", {})
            height = properties.get("height")
            if (
                isinstance(height, (int, float))
                and not isinstance(height, bool)
                and math.isfinite(height)
                and height > 0
            ):
                measured += 1
            output.extend(json_bytes(feature) + b"\n")
            count += 1
        except (ValueError, KeyError, TypeError) as error:
            raise ValueError(f"Partition {row['QuadKey']}, line {line_no}: {error}") from error
    return bytes(output), count, measured, len(lines)


class _SourceProgress:
    def __init__(self, progress, number, total, quadkey):
        self.progress = progress
        self.label = f"{number}/{total}"
        self.quadkey = quadkey

    def update(self, **values):
        self.progress.update(source_partition=self.label, quadkey=self.quadkey, **values)


def _source_files(rows, args, progress):
    """Prefetch a bounded number of distinct cache entries in index order."""
    stop = threading.Event()
    pending = deque()
    source = iter(enumerate(rows, 1))
    threads = args.download_threads
    with ThreadPoolExecutor(max_workers=threads, thread_name_prefix="building-source") as pool:

        def submit(number, row):
            feedback = (
                _SourceProgress(progress, number, len(rows), row["QuadKey"]) if progress else None
            )
            return pool.submit(
                fetch_cached,
                row["Url"],
                args.cache_dir,
                args.offline,
                args.timeout,
                args.retries,
                progress=feedback,
                cancel_event=stop,
            )

        try:
            exhausted = False
            while pending or not exhausted:
                while not exhausted and len(pending) < 2 * threads:
                    try:
                        number, row = next(source)
                    except StopIteration:
                        exhausted = True
                        break
                    pending.append((number, row, submit(number, row)))
                if pending:
                    number, row, future = pending.popleft()
                    path, receipt = future.result()
                    yield number, row, path, receipt
        finally:
            stop.set()
            for _, _, future in pending:
                future.cancel()


def _chunk_jobs(rows, args, receipts, progress):
    with closing(_source_files(rows, args, progress)) as sources:
        for number, row, cached, receipt in sources:
            if progress:
                progress.update(
                    partitions_ready=f"{number}/{len(rows)}", source_status="reading cached gzip"
                )
            receipts.append(
                dict(
                    receipt,
                    location=row["Location"],
                    quadkey=row["QuadKey"],
                    upload_date=row.get("UploadDate"),
                )
            )
            try:
                with gzip.open(cached, "rb") as source:
                    lines, size, first_line = [], 0, 1
                    for line_no, line in enumerate(source, 1):
                        lines.append(line)
                        size += len(line)
                        if len(lines) >= CHUNK_LINES or size >= CHUNK_BYTES:
                            yield row["QuadKey"], first_line, lines
                            lines, size, first_line = [], 0, line_no + 1
                    if lines:
                        yield row["QuadKey"], first_line, lines
            except (OSError, EOFError) as error:
                raise ValueError(
                    f"Partition {row['QuadKey']}: cannot read compressed source: {error}"
                ) from error


def download(args, progress=None):
    started = time.perf_counter()
    for name, maximum in [("workers", 64), ("download_threads", 16)]:
        value = getattr(args, name, 4)
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= maximum:
            raise ValueError(f"{name.replace('_', '-')} must be between 1 and {maximum}")
        setattr(args, name, value)
    output = Path(args.output)
    if output.suffix.lower() not in (".geojsonl", ".jsonl", ".ndjson"):
        raise ValueError("Download output must end in .geojsonl, .jsonl or .ndjson")
    sidecar = Path(str(output) + ".sources.json")
    if not args.plan and (output.exists() or sidecar.exists()):
        raise ValueError("Output or .sources.json already exists; choose a new output name")
    boundary = None
    boundary_receipt = None
    region = args.region
    if getattr(args, "state", None):
        from .admin import resolve_boundary

        if region and region.lower() != "unitedstates":
            raise ValueError("--state/--county requires Microsoft --region UnitedStates")
        if progress:
            progress.phase("Resolving US administrative boundary")
        boundary, boundary_receipt = resolve_boundary(
            args.state,
            args.county,
            args.cache_dir,
            args.offline,
            args.timeout,
            args.retries,
            progress=progress,
        )
        bbox = validate_bbox(boundary.bounds)
        region = "UnitedStates"
        print("Selected boundary:", boundary_receipt["display_name"], flush=True)
    else:
        if getattr(args, "county", None):
            raise ValueError("--county requires --state")
        bbox = validate_bbox(args.bbox)
    if progress:
        progress.phase("Loading building source index")
    if args.index_file:
        index = Path(args.index_file)
        index_receipt = {"name": index.name, "sha256": sha256_file(index)}
    else:
        index, index_receipt = fetch_cached(
            args.index_url,
            args.cache_dir,
            args.offline,
            args.timeout,
            args.retries,
            "index",
            progress,
        )
    rows = select_partitions(index, bbox, region, args.partition_buffer)
    print(
        f"Selected {len(rows):,} source partitions. Entire intersecting partitions must be downloaded; area filtering is local."
    )
    for row in rows:
        print(f"  {row['Location']} / {row['QuadKey']} / {row.get('Size', 'size unknown')}")
    if args.plan:
        return {"state": "plan", "partitions": len(rows)}
    count, measured, receipts = 0, 0, []
    manifest = {
        "source": DATA_SOURCE,
        "license": DATA_LICENSE,
        "license_url": "https://cdla.dev/permissive-2-0/",
        "attribution": "Building footprints and estimated heights © Microsoft. CDLA Permissive 2.0.",
        "bbox_wsen": bbox,
        "index": index_receipt,
        "partitions": receipts,
        "converter_version": __version__,
    }
    if boundary_receipt:
        manifest["administrative_boundary"] = boundary_receipt
        manifest["attribution"] += " Administrative boundary source: U.S. Census Bureau, TIGERweb."
    with new_output(output) as temporary:
        with temporary.open("wb") as destination:
            if progress:
                progress.phase(
                    "Downloading and filtering footprints",
                    workers=args.workers,
                    download_threads=args.download_threads,
                    rows_scanned=0,
                    footprints_kept=0,
                )
            scanned = chunks = 0
            filtering_started = time.perf_counter()
            with closing(
                ordered_map(
                    _filter_chunk,
                    _chunk_jobs(rows, args, receipts, progress),
                    args.workers,
                    initializer=_init_filter,
                    initargs=(bbox, boundary.wkb if boundary is not None else None),
                )
            ) as results:
                for payload, kept, supplied, read in results:
                    destination.write(payload)
                    count += kept
                    measured += supplied
                    scanned += read
                    chunks += 1
                    if progress:
                        progress.update(
                            rows_scanned=f"{scanned:,}",
                            footprints_kept=f"{count:,}",
                            chunks_filtered=f"{chunks:,}",
                        )
            manifest["phase_seconds"] = {
                "partition_download_and_filter": time.perf_counter() - filtering_started
            }
            manifest["parallel"] = {
                "workers": args.workers,
                "download_threads": args.download_threads,
                "filter_backend": "spawned processes" if args.workers > 1 else "serial",
                "maximum_pending_filter_chunks": 2 * args.workers if args.workers > 1 else 0,
                "maximum_pending_source_tasks": 2 * args.download_threads,
                "rows_scanned": scanned,
                "chunks_filtered": chunks,
                "chunk_line_limit": CHUNK_LINES,
                "chunk_target_bytes": CHUNK_BYTES,
                "output_order": "source index, then original line order",
            }
        if not count:
            raise ValueError("No building footprints remain in the requested area")
        if progress:
            progress.phase("Finalizing footprint download", footprints_kept=f"{count:,}")
        manifest.update(
            {
                "features": count,
                "features_with_positive_height": measured,
                "output_sha256": sha256_file(temporary),
                "output_size_bytes": temporary.stat().st_size,
                "elapsed_seconds": time.perf_counter() - started,
            }
        )
    write_json_new(sidecar, manifest)
    print(
        f"Saved {count:,} footprints; {measured:,} have positive source heights. Keep the .sources.json beside the footprints."
    )
    return manifest
