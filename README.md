# TAK Building Converter

Download building footprints and estimated heights, then convert them into **opaque 3D buildings in one offline `.3tz` archive** for ATAK. Building bases use the elevations in your completed **DEM-2-TAK terrain `.sqlite`**, so the two projects share the same ground and WGS84 height reference. An optional tool bakes the roofs into a new terrain `.sqlite` instead.

<img src=https://github.com/sniporbob/TAK-Building-Converter/blob/main/images/ReadmeImage.png>

Version **1.4.1**. Version can be checked with `python buildings_to_atak.py --version`.

## What data is this?

The default source is [Microsoft Global ML Building Footprints](https://github.com/microsoft/GlobalMLBuildingFootprints): geographic footprint polygons, with estimated above-ground height in meters where available.

A footprint and a height become a flat-roof solid with walls. These are **2.5D extrusions**, not detailed roof meshes, window models or photogrammetry. Microsoft heights are model estimates. Some are absent, `null` or `-1`; defaults use an explicitly recorded **8 m assumption** for those buildings. `--missing-height skip` excludes them, and `--missing-height error` stops instead. Reports distinguish supplied height properties, estimates from floor counts and default assumptions.

Custom WGS84 GeoJSON/GeoJSONL footprints are also supported, including Polygon/MultiPolygon geometry and courtyards. OSM and local-government extracts can fill gaps after appropriate preparation. Overlapping datasets are not automatically conflated: only exact duplicate polygon parts with the same height/minimum height are removed.

The downloader uses Microsoft's **12 November 2026 snapshot**, with an overridable index URL for later releases. The current global dataset is CDLA Permissive 2.0; the older separate USBuildingFootprints release uses a different license. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Code is MIT licensed; data keeps its own terms.

## 1. Install on Ubuntu 22.04 or 24.04

Run these commands from a local downloaded/cloned project directory:

```bash
sudo apt update
sudo apt install python3-venv ca-certificates
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --only-binary=:all: -r requirements.txt
python tools/check_environment.py
```

Activate the environment again in later terminal sessions with `source .venv/bin/activate`.

Python **3.10+** is required. Dependencies are NumPy, Pillow, Shapely, mapbox-earcut and ijson. SQLite with RTree support is included in normal Ubuntu Python packages. GDAL, Blender, Cesium accounts, paid APIs, a TAK server and ATAK plugins are unnecessary for this converter. Other operating systems may work but are not documented/tested here.

## 2. Prepare the ground terrain

Use a **completed, original bare-earth `.sqlite`** from DEM-2-TAK. The reader requires geographic EPSG:4326 Terrain-RGB tiles with WGS84 **ellipsoidal HAE** heights in meters. It rejects imagery, ordinary MBTiles, MSL/orthometric terrain, unfinished conversions and terrain already enhanced by this project's baking tool.

Ground elevations are sampled directly from the finished SQLite. There is no new geoid conversion and no need to carry over the DEM-2-TAK project's Python/GDAL environment. The source is opened read-only.

**A nonrectangular area is supported automatically.** You can, for example, download one broad building bbox covering East Tennessee, including neighboring North Carolina. The model converter and baker reuse their existing foundation samples to skip polygon parts outside the terrain coverage area; those parts are counted as `outside_terrain_parts` in the report and progress output. Footprints are kept whole; buildings crossing the sampled terrain edge are omitted rather than cut into partial structures. Coarse overview tiles do not extend the accepted boundary beyond the detailed terrain.

 Screening checks the representative point, existing perimeter vertices and edge midpoints, so it suits contiguous terrain with irregular outer edges. It is not an exhaustive test of every point inside a footprint.

`--no-terrain-crop` restores the previous sampling behavior, including coarser fallback and the `--missing-ground error` default; combine it with `--missing-ground skip` to omit parts still lacking usable ground at any stored level. Automatic cropping has no effect on a diagnostic `--ground-hae` plane.

Default building foundations use the highest ground sampled at the representative interior point, perimeter vertices and edge midpoints. Ordinary walls extend below the lowest sampled ground by a 2 m skirt. `--foundation median` or `center` changes the roof's reference elevation when the highest sample is unrepresentative. These samples approximate the foundation; they do not reconstruct a surveyed floor slab or every terrain peak inside a large footprint.

For a flat diagnostic area only, `--ground-hae 300` supplies a constant **300 m WGS84 HAE** reference. It does not follow terrain and must not be confused with 300 m MSL. Normal use should supply `--terrain`.

## 3. Download footprints

Example: a small area of Knoxville, with coordinates ordered **west south east north**:

```bash
mkdir -p data terrain output
python download_buildings.py data/Knoxville.geojsonl \
  --bbox -83.94 35.95 -83.92 35.97 --region UnitedStates --plan
python download_buildings.py data/Knoxville.geojsonl \
  --bbox -83.94 35.95 -83.92 35.97 --region UnitedStates
```

The plan lists intersecting source partitions and their advertised sizes. It downloads/caches the small CSV index, then stops before downloading footprint partitions. Microsoft partitions can be tens of megabytes even for a tiny requested area: the whole compressed partition is downloaded and cropping happens locally.

The download writes `Knoxville.geojsonl` plus `Knoxville.geojsonl.sources.json`. Keep those together. The receipt records sources, hashes, dates, attribution and height availability. Completed source downloads are cached under `.cache/buildings/`; interrupted downloads are restarted, while completed cached partitions are reused and hash-checked. `--offline` uses cached sources only, meaning the model and baking converters make no web-service requests.

The default partition-selection buffer is 0.002 degrees, to catch ordinary footprints near source partition boundaries; the output itself still uses the requested bbox. This is not an exhaustive guarantee for exceptional structures extending farther from their assigned source partition. Increase `--partition-buffer` if working near such boundaries.

For larger regions, it is recommended to choose manageable town/county areas and separate output names for each. The downloader's `--region UnitedStates` filters the source country; `--state TN` applies the actual state boundary. A broad bbox may include neighboring states, which the terrain-screening step can then omit where ground data is absent.

### Select a US state and county instead

```bash
python download_buildings.py data/Knox_County.geojsonl \
  --state TN --county Knox --plan
python download_buildings.py data/Knox_County.geojsonl \
  --state TN --county Knox
python buildings_to_atak.py data/Knox_County.geojsonl output/Knox_County.3tz \
  --terrain terrain/East_TN.sqlite
```

`--state Tennessee --county "Knox County"` and `--state 47 --county 093` select the same area. County names are resolved within the specified state; a complete five-digit county FIPS such as `47093` also works. Matching is case-insensitive and uses official names rather than guessing misspellings. Quote names containing spaces. `--state TN` without a county selects the whole state. Use either `--bbox` or `--state`; `--county` requires `--state`. These selectors belong to the downloader; model conversion and baking continue to accept local footprint files.

Boundaries come from the [U.S. Census Bureau TIGERweb States and Counties service](https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/State_County/MapServer). Partition selection uses the boundary's bounding box; local filtering keeps complete footprints fully inside the actual state/county polygon, including its edge. A footprint crossing that administrative edge is omitted, without cutting walls into it. Terrain screening then applies independently during conversion, so an entire county can be downloaded even when the terrain covers only part of it.

Census lookups and geometry are cached under `--cache-dir` along with source download checksums. `--plan` fetches/caches the required boundary and index, but no building partitions. `--offline` can reuse those verified files after an initial online run; missing entries cause a clear error. The source receipt records the resolved name/FIPS, boundary response URLs and hashes, and Census attribution. Cached boundaries remain at the first downloaded version. Use a fresh cache directory, or delete the contents of the current directly, to obtain current service data. State/county areas crossing the dateline or outside the supported latitude range require separately prepared bbox extracts.

### Download and filter with more cores

```bash
python download_buildings.py data/Knox_County.geojsonl \
  --state TN --county Knox --workers 8 --download-threads 4
```

`--workers` controls CPU processes that parse JSON, validate/filter footprints and serialize the retained output. `--download-threads` separately limits simultaneous partition downloads or cache checks. Both default to **4**; start with 8 workers and 4 download threads on a 16-core system. The same settings work with `--bbox` and `--offline`. Use `--workers 1 --download-threads 1` when serial CPU filtering and a single transfer are preferred.

 The `.sources.json` records worker/thread settings, elapsed/stage times, scanned rows and completed chunks. Active network reads may need to finish or reach `--timeout` after cancellation; incomplete final output is removed and completed cache entries remain reusable.

## 4. Build the offline 3D archive

Assuming your completed terrain is `terrain/East_TN.sqlite`:

```bash
python buildings_to_atak.py data/Knoxville.geojsonl output/Knoxville_buildings.3tz \
  --terrain terrain/East_TN.sqlite --plan
python buildings_to_atak.py data/Knoxville.geojsonl output/Knoxville_buildings.3tz \
  --terrain terrain/East_TN.sqlite
python check_output.py output/Knoxville_buildings.3tz
```

The model archive contains all geometry and georeferencing, source attribution and a conversion manifest. The adjacent `.report.json` is for your desktop review; only the **`.3tz`** needs copying to the phone for the buildings. Continue using the **same original terrain `.sqlite`** in ATAK. Download imagery separately if desired.

Buildings default to opaque medium/dark **concrete gray (`707070`)**. The color is stored as a tiny embedded PNG texture with texture coordinates, because a published ATAK renderer substitutes white when a model has no texture. This avoids relying only on the material color factor. The texture stays inside each GLB/b3dm; there are no sidecar images or additional phone files. It supplies solid color, not photographs or surface grain. Use `--color 5A5A5A` for a darker gray or another `RRGGBB` value for a custom color.

Existing output/report files are never overwritten. Use a new name to rebuild. There is no partial-model resume No final model is built until generation and structural validation finish. The final installation uses a no-overwrite hard link. If a NAS/filesystem does not support hard links, write locally and copy the completed file afterward. Temporary working SQLite files default to the system temp directory; use `--work-dir` to choose a disk with enough space.

### Progress and Performance Reports

Progress is enabled by default: immediate phase messages and an update every **5 seconds**, including while the processing thread waits for filesystem I/O. Messages go to stderr and include elapsed time, the current phase, available counts and the active terrain read/decode operation. Model encoding shows completed building parts out of the known total. Source parsing and terrain copying show counts without inventing a percentage or performing an extra full scan to count rows.

Use `--progress-interval 2` for updates every two seconds, `--progress-interval 0` for phase messages only, or `--quiet` to suppress progress while keeping results and errors. These options work with the downloader, model converter, baker and output checker. The small status thread prints cached counters; the status thread does not access SQLite. Model encoding and roof baking can use worker processes as described below.

The conversion report's `ground.performance` records startup/range-query time, terrain tile queries, cache hits/misses, tile decode time and total fetched tile-blob bytes. `tile_blob_bytes` counts PNG payload bytes delivered to Python, not Ethernet/SMB traffic; SQLite page reads, filesystem read-ahead and protocol overhead are additional. If sampling still makes many repeated reads, `--cache-tiles 256` allows roughly 128 MiB of decoded height arrays instead of the default 32 MiB; other process memory is additional. This is optional, and does not replace the startup fix.

The report separates `prepare_normalization`, `prepare_ground_sampling`, `preparation_total`, `model_encoding` and final `archive_validation` timings. `preparation` and `parallel.activity` record worker PIDs, CPU seconds and observed overlapping jobs. This distinguishes genuine concurrent work from one process moving between CPU cores. Ground I/O/decode counters are summed across parent validation and preparation workers; their times may overlap and are not directly subtractable from wall time.

The downloader's gzip/JSON/geometry filtering and model generation currently use one processing core. Idle CPU while waiting for a NAS is different from a compute-bound stage. See [docs/PERFORMANCE.md](docs/PERFORMANCE.md) for the reproduced query-plan issue and validation limits.

### Use more CPU cores

The model converter and baker accept `--workers N` (default **4**, range 1–64). For an 8-worker model conversion:

```bash
python buildings_to_atak.py data/Knox_County.geojsonl output/Knox_County_fast.3tz \
  --terrain terrain/East_TN.sqlite --workers 8
```

The baker uses the same flag: `python bake_buildings.py data/Knox_County.geojsonl terrain/East_TN.sqlite output/East_TN_roofs.sqlite --workers 8`.

Model/bake `--plan` can use preparation workers but creates no final model or baked output.

Start with 8 workers on a 16-core machine. `--prepare-workers N` overrides only the geometry/foundation stages; for example, `--workers 8 --prepare-workers 2` keeps preparation to two processes while retaining eight mesh/baking workers. The default is to follow `--workers`, whose default is four. Working SQLite staging includes eligible footprints that may later be cropped out; keep `--work-dir` on fast local storage with adequate space.

`--cache-tiles` is now **per preparation process**: 64 decoded tiles use about 32 MiB per process, so eight full caches use about 256 MiB, plus the parent's cache, interpreter/geometry memory and a roughly 64 MiB working-database cache. More workers can increase concurrent source reads and memory use. Queues remain bounded to two jobs per worker.

### Import and device check

1. Copy `Knoxville_buildings.3tz` into the phone's `atak` folder, or another folder accessible from ATAK's file picker. Keep the existing terrain installed/enabled. Do not unzip the `.3tz` file.
2. In ATAK, open **Import Manager**, choose the local file option and import the `.3tz` itself. Selecting to use the file in place makes it easy to delete for future updates or for performance reasons.
3. Look for the imported dataset in the **3D Models** section of Overlay Manager. It should be enabled. If not, enable it, zoom to the downloaded area and tilt the map into 3D.
4. Geometry will still display without a server or network connection.

It is recommended to do this with the small Knoxville example or another small familiar area first.

If models appear buried or floating, confirm that ATAK is using the original matching terrain and inspect `--foundation`. If the dataset imports but does not appear, verify its checkbox, zoom/location and map tilt. Keep the `.report.json` and `check_output.py` result for a bug report. The converter does not automatically generate roof imagery or texture separate 3D models.

## 5. Optional: bake buildings into terrain

```bash
python bake_buildings.py data/Knoxville.geojsonl terrain/East_TN.sqlite \
  output/East_TN_with_buildings.sqlite --plan
python bake_buildings.py data/Knoxville.geojsonl terrain/East_TN.sqlite \
  output/East_TN_with_buildings.sqlite
```

This creates a **new** terrain database. It raises existing samples inside footprints to the computed flat roof elevation, keeps higher terrain, preserves missing-data masks and retains courtyard holes. All stored zooms are processed; outside footprints, elevation samples retain their original values. The original SQLite is unchanged. The derivative omits the DEM-2-TAK converter's incremental-update state; regenerate it from the original if source terrain/buildings change. Baking intentionally reads and copies the full original terrain coverage, even when the building subset is small. A large source on a NAS will still require substantial network traffic.

On the phone, move or delete the prior terrain (hopefully the prior terrain was imported with the option to use the file in place). Then, import the new `.sqlite` as terrain, preferably with the option to use it in place. It is not necessary to simultaneously enable the separate 3D buildings over the baked roofs. Satellite imagery can drape onto the raised roofs and slopes, but walls may stretch, satellite views may be oblique, and genuine facade photographs are not created.

**Resolution and roof edges.** Baking preserves existing terrain tiles; it does not create finer zooms. Near 36°N in Tennessee, zoom 16 sample spacing is about **0.97 m east–west × 1.20 m north–south**, consistent with the DEM-2-TAK converter README and a practical match for 1 m source DEMs. Use your existing zoom-16 terrain for the initial baking test. Footprints smaller than the sample spacing can be missed, and interpolation still makes roof edges into short ramps. Separate `.3tz` geometry will represent vertical walls independently of the terrain raster.

Model `--tile-zoom` controls spatial grouping of building geometry; it does not set a raster sample spacing for the models.

Baked buildings also become part of the elevation surface used by terrain-dependent tools. This is a visual surface model, not a substitute for a verified obstacle database. Raster terrain cannot represent overhangs, bridges/open lower floors or vertical faces; `min_height` openings are filled when baked.

## All command options

Arguments are local paths unless a URL is explicitly requested. All scripts accept `-h`/`--help` and `--version`. Numeric heights are above the sampled foundation, in meters unless configured otherwise; **absolute roof altitudes are not valid height inputs**. Any Z coordinates in footprint geometry are ignored.

The downloader, model converter, baker and output checker also accept:

| Option | Default | Purpose / example |
| --- | --- | --- |
| `--progress-interval SECONDS` | `5` | Time between status updates, e.g. `--progress-interval 2`; `0` keeps phase messages only. |
| `--quiet` | Off | Suppress progress messages; keep results and errors. |

### Downloader

Form: `python download_buildings.py OUTPUT.geojsonl (--bbox WEST SOUTH EAST NORTH | --state STATE [--county COUNTY]) [OPTIONS]`.

| Argument / option | Default | Purpose / example |
| --- | --- | --- |
| `OUTPUT` | Required | New `.geojsonl`, `.jsonl` or `.ndjson`; companion `.sources.json` is written. |
| `--bbox W S E N` | Required unless `--state` | Geographic crop, e.g. `--bbox -83.94 35.95 -83.92 35.97`; retains whole intersecting footprints. |
| `--state NAME` | Required unless `--bbox` | US state name, postal abbreviation or FIPS, e.g. `--state TN`; state alone selects the whole state. |
| `--county NAME` | Whole selected state | County name or three-/five-digit FIPS within `--state`, e.g. `--county Knox` or `--county 47093`. |
| `--workers N` | `4` | CPU processes for chunked JSON/geometry filtering, 1–64; helps even with one source partition. |
| `--download-threads N` | `4` | Concurrent partition downloads/cache checks, 1–16; independent of CPU workers. |
| `--region NAME` | All locations for bbox; `UnitedStates` for state/county | Exact Microsoft Location value, with no spaces; state/county selectors reject other countries. |
| `--cache-dir PATH` | `.cache/buildings` | Reusable, verified index/partition/boundary downloads; e.g. `--cache-dir /mnt/data/building-cache`. |
| `--index-url URL` | Microsoft 2026-11-12 index | Override with a newer HTTPS `dataset-links.csv` linked by Microsoft. Cache keys include the URL. |
| `--index-file FILE` | None | Use an existing local index CSV; overrides `--index-url`. |
| `--partition-buffer DEG` | `0.002` | Expand partition selection only; range 0–1 degrees, e.g. `--partition-buffer 0.01`. |
| `--plan` | Off | List matching partitions/sizes and cache the index plus any requested boundary; do not download footprints or write output. |
| `--offline` | Off | Use existing local index and verified cached partitions/boundaries; network is disabled for this command. |
| `--timeout SEC` | `60` | Positive per-operation network timeout; e.g. `--timeout 120`. |
| `--retries N` | `3` | Retries after a failed download; 0–10, e.g. `--retries 0`. |

### Model converter

Form: `python buildings_to_atak.py INPUT [INPUT ...] OUTPUT.3tz --terrain GROUND.sqlite [OPTIONS]`.

| Argument / option | Default | Purpose / example |
| --- | --- | --- |
| `INPUT` | Required | One or more WGS84 GeoJSON/GeoJSONL files; gzip supported. |
| `OUTPUT` | Required | New `.3tz`; companion `.report.json` is written. |
| `--terrain FILE` | Required unless `--ground-hae` | Completed original HAE terrain; e.g. `--terrain terrain/East_TN.sqlite`. |
| `--ground-hae METERS` | None | Constant ellipsoidal height for a flat diagnostic area; mutually exclusive with `--terrain`. |
| `--tile-zoom Z` | `14` | Initial geographic model partition zoom, 8–20; e.g. `--tile-zoom 15`. Dense groups subdivide to at most 22. |
| `--buildings-per-tile N` | `512` | Maximum polygon parts in a leaf, 1–10000; e.g. `--buildings-per-tile 256`. |
| `--color RRGGBB` | `707070` | Opaque sRGB concrete gray, embedded as a tiny texture; e.g. darker `--color 5A5A5A`. |
| `--skirt METERS` | `2` | Extend ordinary walls below sampled ground; e.g. `--skirt 3`. Does not lower elevated `min_height` parts. |
| `--cache-tiles N` | `64` | Decoded terrain cache **per preparation process**, about 32 MiB each at default; other process/work-buffer memory is additional. |

Both the model converter and baking tool support these options:

| Option | Default | Purpose / example |
| --- | --- | --- |
| `--workers N` | `4` | CPU processes for geometry/foundation preparation and model encoding or tile roof baking; 1–64. Final writes stay in the parent. |
| `--prepare-workers N` | Follow `--workers` | Override preparation processes only, 1–64; e.g. `--workers 8 --prepare-workers 2` to limit concurrent terrain reads. |
| `--bbox W S E N` | All footprints | Keep complete intersecting polygon parts, without cutting artificial walls along the bbox. |
| `--height-property NAME` | Automatic | Select an exact top-height property, e.g. `--height-property roof_height`; disables automatic property/floor-count fallback. |
| `--height-units UNIT` | `meters` | Bare numeric height/minimum-height units: `meters` or `feet`; explicit `m`/`ft` suffixes override the choice. |
| `--missing-height POLICY` | `default` | `default`, `skip` or `error`; absent/null/-1/zero/unusable top heights are treated as missing. |
| `--default-height METERS` | `8` | Height assumption when policy is `default`; e.g. `--default-height 6`. Always in meters. |
| `--level-height METERS` | `3` | Meters per `building:levels`, e.g. `--level-height 3.2`. Always an assumption. |
| `--max-height METERS` | `1000` | Reject higher values; no silent clamping. Inspect units/fields before increasing. |
| `--no-terrain-crop` | Off | Disable automatic screening against the finest terrain boundary; restore coarser fallback and the missing-ground policy below. |
| `--missing-ground POLICY` | `error` | `error` or `skip` when automatic cropping is disabled; default cropping already skips parts with unsupported samples. |
| `--invalid-geometry POLICY` | `repair` | `repair`, `skip` or `error`; repaired/omitted features are counted. |
| `--foundation MODE` | `max` | `max`, `median` or `center`; selects the building's ground reference. |
| `--work-dir PATH` | System temp | Parent for a temporary working SQLite; e.g. `--work-dir /mnt/fastdisk/tmp`. Must exist. |
| `--attribution-file FILE` | None | Embed extra UTF-8 source credits/license text; repeatable. Microsoft receipts are handled automatically. |
| `--plan` | Off | Read/normalize inputs, sample terrain and print counts; no final model/terrain output. Requires working disk space. |

Automatic height order is `height`, `render_height`, `building:height`, then `building:levels × level-height`. Minimum height uses the first usable `min_height`, `render_min_height` or `building:min_height`. Heights must be positive and minimum height must be below the top height. Composite/ambiguous strings such as `10;12` are not parsed as measurements.

### Baking and output checking

Form: `python bake_buildings.py INPUT GROUND.sqlite OUTPUT.sqlite [OPTIONS]`. Baking accepts one input file, all shared options above, and `--cache-tiles N` (default 64). It has no model tile/color/skirt options and does not change terrain zooms.

Form: `python check_output.py ARCHIVE.3tz [--quick]`. The default checks model references, 3TZ indexing, b3dm/GLB headers, geometry buffers, normals, batch IDs and ZIP CRCs. `--quick` skips the triangle-normal and full ZIP CRC scans. This is a structural checker, not an ATAK renderer.

Source format details, scaling limits and implementation references are in [docs/FORMAT.md](docs/FORMAT.md). Test coverage and the exact release validation status are in [docs/VALIDATION.md](docs/VALIDATION.md) and `release_validation.json`.

## Typical full usage

Use `data/` for downloaded footprints and their source receipts, `terrain/` for the completed original terrain SQLite, and `output/` for generated phone files. Put your existing terrain at `terrain/East_TN.sqlite`, then run:

```bash
mkdir -p data terrain output
python download_buildings.py data/Knoxville.geojsonl \
  --bbox -83.94 35.95 -83.92 35.97 --region UnitedStates
python buildings_to_atak.py data/Knoxville.geojsonl output/Knoxville_buildings.3tz \
  --terrain terrain/East_TN.sqlite
python check_output.py output/Knoxville_buildings.3tz
```

Copy **`output/Knoxville_buildings.3tz`** to the phone's **`atak` folder** and import it through ATAK Import Manager. Keep **`East_TN.sqlite`** installed as terrain (copy/import it too if needed). The footprints, source receipts, reports, Python files and download cache stay on the computer. Enable the models, tilt the map and verify them in airplane mode.
