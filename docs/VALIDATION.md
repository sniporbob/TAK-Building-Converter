# Validation and compatibility status

The source package includes automated regression tests and an environment checker. `release_validation.json` records the actual release checks and installed versions. GitHub Actions is configured for Ubuntu 22.04/Python 3.10 and Ubuntu 24.04/Python 3.12; that workflow is provided for the future repository and has not been run on GitHub from this workspace.

## Release checks

Version 1.4.1 changes the CPU-worker and source-download-thread defaults to four. Serial geometry/cache fixtures explicitly request one worker; existing full CLI checks exercise the new defaults. Recorded numerical/throughput integration results remain attributed to the versions and explicit settings under which they were produced.

Version 1.4.0 checks normalization/repair/MultiPolygon/duplicate equivalence, source ordering, reduced cache misses with unchanged sample counts, actual preparation process overlap, duplicate-outside counts, missing-ground error context and skip policy, coarse fallback when cropping is disabled, preparation worker override/validation, first-source height provenance and bounded activity diagnostics. Covered and partial-terrain integration cases preserve all model payloads and counts. All 594 original synthetic baked height arrays/nodata also remain unchanged. See [PERFORMANCE.md](PERFORMANCE.md) for the user-report diagnosis and measured scope.

Version 1.3.0 checks ordered multi-chunk filtering within one source partition, initialization of administrative polygons in CPU workers, genuinely overlapping source transfers under a thread limit, bounded prefetch and early closure, cache corruption rejection, preserved original line numbers on worker errors, truncated gzip rejection, metadata-only plan behavior, early concurrency validation and cancellation without partial cache installation. Real cached downtown and full Knox County outputs match their earlier file hashes and source receipts; measurements and limits are in [PERFORMANCE.md](PERFORMANCE.md).

Version 1.2.0 checks actual spawned workers, bounded input consumption, deterministic result ordering, parent-only passthrough of unpicklable data, worker exception propagation, early consumer shutdown, rejected worker counts, byte-identical serial/parallel model payloads, unchanged baked arrays/nodata/direct-copy tiles and atomic cleanup after failed model/bake jobs. Controlled scalability measurements and their limits are in [PERFORMANCE.md](PERFORMANCE.md).

Version 1.1.1 standardizes American English unit spelling in text and internal names. The existing 71 tests were rerun after the edit; integration and independent-validator records below were produced by the earlier releases identified there.

On 4 December 2026, version 1.4.1 passed **100 regression tests** under Python 3.12.16, including ten parallel/spatial preparation checks in addition to the prior 90 checks. Ruff checks, Python compilation and the dependency/RTree environment check passed.

Version 1.1.0 tests state/county name and FIPS equivalence, state-only selection, wrong-state and ambiguous county rejection, exclusion of raw user text from service SQL, rejected error/incomplete responses, identifier mismatch, offline misses/reuse, complete polygon filtering rather than bbox-only selection, bbox compatibility, plan behavior and CLI constraints. These tests use controlled responses; live-source checks are recorded separately below.

A broader county conversion exposed one nearly collinear roof triangle whose winding reversed after float32 position storage. Version 1.1.0 omits faces that collapse or reverse at the actual encoded precision, while keeping strict structural validation. A two-building fixture reproduces the original failure; the first outline is attributed Microsoft data and the second is a synthetic origin-setting rectangle.

Version 1.0.4 checks L-shaped coverage, a building crossing the outer edge, partial edge-tile nodata, exact shared edges, coarse overview exclusion and opt-out fallback. A rectangular building still requests exactly nine ground samples and one cached terrain tile read. Screening deliberately reuses foundation points rather than checking every raster sample inside a footprint. The real 1,027-footprint Knoxville sample over controlled synthetic terrain retained all nine b3dm payloads byte-for-byte from version 1.0.3, with the same 15,377 sample requests and terrain query count.

Version 1.0.3 embeds an opaque concrete-gray PNG and UV coordinates to address the white appearance reported on ATAK. Tests inspect the actual embedded pixels, alpha, texture references, neutral material factor and UV data; verify unchanged geometry when color changes; and reject a corrupted embedded PNG. Standards checks establish valid encoding, not the final appearance on the user's phone.

The textured Knoxville archive also passed independent Cesium 3D Tiles Validator 0.6.1 validation with zero errors, warnings or informational issues. All nine model tiles contain opaque `707070` pixels; their position, normal and batch-ID byte arrays and tileset root match the previous version. The exact validator result and texture/geometry checks are recorded in `release_validation.json`.

Version 1.0.2 removes a full terrain-table scan at startup, adds time-based status output during processing/I/O waits, and records ground I/O/cache diagnostics. A 100,000-row SQLite reproduction used 700,011 instructions for the old bounds query and 37 for its indexed replacement. A terrain-constructor regression test verifies bounded work on 30,000 extra entries. Blocked-operation tests verify that status continues while the main thread waits and stops after errors. See [PERFORMANCE.md](PERFORMANCE.md).

During version 1.0.2 validation, the 1,027-footprint Knoxville integration sample was rerun against the same synthetic terrain: all nine b3dm payloads and the tileset root were identical to the initial release. The baked copy's 594 terrain height arrays were also identical, and the downloader retained identical footprint contents. Local model conversion took approximately 2.4 seconds on the controlled synthetic dataset; this is not a measurement of the user's NAS or real lidar tile complexity. Version 1.0.3 intentionally changes material/UV/image payloads; the position, normal and batch-ID arrays remain unchanged.

Version 1.0.1 corrects the README's factor-of-ten spacing error and removes the unnecessary zoom-19 rebuild recommendation. An independent WGS84 geodesic calculation confirms approximately 0.971 × 1.195 m at zoom 16 and 0.121 × 0.149 m at zoom 19, near 36°N. The exact results are in `release_validation.json`, and [RESOLUTION.md](RESOLUTION.md) explains the calculation. Geometry generation, ground reading and baking algorithms are unchanged; the standards-validation receipts below are retained from version 1.0.0.

| Area | Checks |
| --- | --- |
| Heights | Numeric and suffixed units; null/-1/zero values; explicit fields; floor-count/default assumptions; maximum-height and minimum-height rejection. |
| Ground | Geographic tile-key limits; 0.1 m encoding; inclusive-edge 255-interval bilinear lookup; nodata/coarse fallback; missing ground; wrong datums; corrupt PNGs; unfinished input rejection. |
| Horizontal spacing | Actual zoom-16 tile span, meter-scale WGS84 expectations, zoom-19 centimeter-scale spacing, factor-of-two linear scaling and input bounds. |
| Footprints | Streaming GeoJSON/GeoJSONL/gzip; malformed JSON; late legacy CRS declarations; invalid/projected coordinates; MultiPolygon parts; repair; exact deduplication; whole-footprint bbox behavior. |
| Models | Known ECEF axis positions; inverse loader rotation; closed courtyard solids and outward winding; dense-cell subdivision; complete archive references; invalid index rejection. |
| Downloads and outputs | Microsoft quadkeys; bbox/country partition selection; verified offline cache reuse; corruption and truncation detection; matching source receipts; atomic failure and competing-writer behavior. |
| Baking | Original source bytes unchanged; raised roofs; courtyard/outside samples preserved; changes at every stored zoom; derivative rejected as original ground. |

## Real-footprint integration test

The Microsoft 12 November 2026 index and its UnitedStates quadkey `032003002` partition were downloaded successfully. Cropping to `-83.94 35.95 -83.92 35.97` produced **1,027 Knoxville footprints**: **928** with positive supplied height estimates and **99** using the documented 8 m assumption in the default-policy model run.

Conversion produced **9 b3dm model tiles**, **24,592 triangles** and **73,776 vertices**. Cesium's independent **3D Tiles Validator 0.6.1** validated the complete indexed `.3tz`, including embedded glTF, with **zero errors, warnings or informational issues**. It also reported a valid ZIP index. A second archive using the original-terrain reader and synthetic sloping terrain passed the same independent validation with zero issues. The exact reports are in `release_validation.json`.

These tests used real source footprints and height estimates. The ground was deliberately controlled: one run used an explicit constant **300 m HAE** plane, and another used a **synthetic sloped HAE Terrain-RGB SQLite** with 594 tiles at zooms 16–17. They do not demonstrate the real elevation of Knoxville or replace a test against the user's actual terrain.

Independently applying the loader's axis rotation and using PROJ/pyproj to transform all 73,776 constant-plane model vertices back from EPSG:4978 to EPSG:4979 gave a maximum horizontal error of about **0.000031 m** against original footprint vertices and maximum top/bottom height error of about **0.000021 m**. This verifies numerical placement and axis handling. It says nothing about the much larger survey/model errors in the source footprints, supplied height estimates or assumed heights.

The same 1,027 real footprints were baked into a copy of the synthetic sloped terrain. The tool copied **594 tiles**, modified **304**, and raised **3,521,168 samples** across both stored zooms. Synthetic tests separately verified unchanged original bytes, open courtyards, preserved outside elevations and all-zoom changes.

## Live administrative selection and partial terrain

Version 1.1.0 downloaded **196,040 Knox County, Tennessee footprints** from four Microsoft partitions, with **158,956 positive source height estimates**. Census TIGERweb resolved `TN`/`Knox` to county GEOID `47093`. Repeating the full county download as `Tennessee`/`47093` with `--offline` and HTTP calls explicitly forbidden produced identical footprint bytes.

Converting that full county file against the much smaller controlled downtown terrain retained **2,143 building parts**, skipped **193,897** outside the detailed terrain and generated **12 model tiles / 46,315 triangles** with valid archive structure. The complete CLI conversion passed in about 27 seconds on the local controlled dataset; this is not a measurement of the user's NAS. The terrain was synthetic, not actual Knox County ground. Exactly one unstable encoded triangle was omitted by the precision fix. The smaller 1,027-footprint sample still produced all nine b3dm payloads byte-for-byte identical to version 1.0.3. The broader county archive also passed independent Cesium 3D Tiles Validator 0.6.1 with zero errors, warnings or informational issues, including a valid ZIP index. Boundary URL/hash receipts, counts and validation results are in `release_validation.json`.

## What remains untested

**The user reported successful import and building geometry display for the Knoxville sample in ATAK 5.6.0.** The imported converter version was not specified; the reported appearance was white. Version 1.0.3 addresses that appearance with an embedded texture, but its gray rendering still requires phone confirmation. No explicit airplane-mode test, roof-height verification or statewide performance result has been reported. The published renderer source explains the compatibility strategy but is not a capture of the exact running ATAK binary.

The T.REX map itself could not be rendered in the research browser because that browser lacked WebGL2. The implementation uses a credited upstream Microsoft dataset; it does not claim a visual or feature-by-feature match to T.REX's merged layer.

No statewide phone performance, RAM ceiling or maximum practical archive size is claimed. No real satellite imagery/roof alignment test was performed. Missing and estimated building heights remain source-quality limitations. Start with a small local archive, follow the README device check and record results before publishing a claim of tested ATAK compatibility.

## Rerun checks

```bash
python tools/check_environment.py
python -m unittest discover -s tests -v
python -m compileall -q atak_buildings *.py tools tests
python check_output.py output/Knoxville_buildings.3tz
```

For an additional independent standards check, with Node/npm installed separately:

```bash
npm exec --yes --package 3d-tiles-validator@0.6.1 -- \
  3d-tiles-validator --tilesetFile output/Knoxville_buildings.3tz \
  --reportFile output/Knoxville_cesium_validation.json
```

Node/npm and Cesium's validator are optional developer tools. They are unnecessary for conversion and are not used on the phone. Inspect the report's `numErrors`/`numWarnings` values; process exit alone is not the whole validation result.
