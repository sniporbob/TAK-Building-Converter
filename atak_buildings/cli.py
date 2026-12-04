"""Shared conversion options and source attribution."""

import json
import math
from pathlib import Path

from . import __version__
from .common import sha256_file, validate_bbox
from .prepare import Settings
from .progress import add_progress_options


def add_options(p):
    add_progress_options(p)
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument(
        "--workers",
        type=int,
        default=4,
        help="CPU processes for preparation and model encoding/roof baking (default: 4; range 1–64)",
    )
    p.add_argument(
        "--prepare-workers",
        type=int,
        help="Override preparation processes only (default: follow --workers)",
    )
    p.add_argument(
        "--bbox",
        nargs=4,
        type=float,
        metavar=("WEST", "SOUTH", "EAST", "NORTH"),
        help="Keep whole footprints intersecting this WGS84 bbox",
    )
    p.add_argument(
        "--height-property",
        help="Use this exact top-height field; disables automatic field/levels selection",
    )
    p.add_argument(
        "--height-units",
        choices=("meters", "feet"),
        default="meters",
        help="Units of bare numeric height fields (default: meters); suffixes override this",
    )
    p.add_argument(
        "--missing-height",
        choices=("default", "skip", "error"),
        default="default",
        help="Policy for absent, null, -1 or unusable heights (default: default)",
    )
    p.add_argument(
        "--default-height",
        type=float,
        default=8,
        help="Assumed building height, meters (default: 8)",
    )
    p.add_argument(
        "--level-height",
        type=float,
        default=3,
        help="Assumed meters per building:levels (default: 3)",
    )
    p.add_argument(
        "--max-height",
        type=float,
        default=1000,
        help="Reject greater heights instead of silently clamping (default: 1000 m)",
    )
    p.add_argument(
        "--missing-ground",
        choices=("error", "skip"),
        default="error",
        help="Missing-ground policy with --no-terrain-crop (default: error)",
    )
    p.add_argument(
        "--no-terrain-crop",
        dest="terrain_crop",
        action="store_false",
        help="Disable automatic boundary screening with existing foundation samples",
    )
    p.add_argument(
        "--invalid-geometry",
        choices=("repair", "skip", "error"),
        default="repair",
        help="Policy for invalid polygon geometry (default: repair)",
    )
    p.add_argument(
        "--foundation",
        choices=("max", "median", "center"),
        default="max",
        help="Ground reference from sampled perimeter/center heights (default: max)",
    )
    p.add_argument(
        "--work-dir",
        help="Parent directory for temporary working SQLite; default: system temporary directory",
    )
    p.add_argument(
        "--attribution-file",
        action="append",
        default=[],
        help="UTF-8 source credits/license file to embed; repeatable",
    )
    p.add_argument(
        "--plan",
        action="store_true",
        help="Prepare/count buildings and check ground coverage without creating the output",
    )


def settings_from_args(args):
    if not 1 <= args.workers <= 64:
        raise ValueError("workers must be between 1 and 64")
    if args.prepare_workers is not None and not 1 <= args.prepare_workers <= 64:
        raise ValueError("prepare-workers must be between 1 and 64")
    if args.bbox:
        validate_bbox(args.bbox)
    for name in ("default_height", "level_height", "max_height"):
        if not math.isfinite(getattr(args, name)) or getattr(args, name) <= 0:
            raise ValueError(name.replace("_", "-") + " must be finite and positive")
    if args.default_height > args.max_height:
        raise ValueError("default-height exceeds max-height")
    result = Settings(
        **{
            key: getattr(args, key)
            for key in (
                "bbox",
                "height_property",
                "height_units",
                "default_height",
                "missing_height",
                "level_height",
                "max_height",
                "missing_ground",
                "invalid_geometry",
                "foundation",
                "terrain_crop",
                "workers",
                "prepare_workers",
            )
        }
    )
    return result


def attribution_for(inputs, extra_files):
    texts = [
        "Generated with ATAK Building Converter "
        + __version__
        + ". Software: MIT; source datasets retain their own licenses."
    ]
    sources = []
    for path in inputs:
        path = Path(path)
        sidecar = Path(str(path) + ".sources.json")
        if sidecar.exists():
            data = json.loads(sidecar.read_text(encoding="utf-8"))
            if data.get("output_sha256") != sha256_file(path):
                raise ValueError(
                    f"Source receipt does not match {path.name}; retain the correct receipt or supply independent attribution"
                )
            texts.append(data.get("attribution", "Source: " + str(data.get("source", path.name))))
            sources.append(data)
            if data.get("license") == "CDLA-Permissive-2.0":
                license_path = (
                    Path(__file__).resolve().parent.parent / "docs/licenses/CDLA-Permissive-2.0.txt"
                )
                texts.append(license_path.read_text(encoding="utf-8"))
        else:
            texts.append(
                f"User-supplied footprints: {path.name}. Retain the applicable source license and attribution."
            )
    for path in extra_files:
        texts.append(Path(path).read_text(encoding="utf-8"))
    return "\n\n".join(dict.fromkeys(texts)) + "\n", sources
