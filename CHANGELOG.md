# Changelog

## 1.4.1

Changed default CPU workers from one to four for downloading, geometry/foundation preparation, model encoding and terrain baking. Changed the default source-download thread limit to four as well. Preparation still follows `--workers` unless overridden. Existing worker/thread overrides remain available. Updated CLI help and documentation; numerical/cache fixtures now explicitly select serial execution where that behavior is under test.

## 1.4.0

Extended worker processes to geometry normalization and foundation sampling/terrain PNG decoding, the dominant serial stages identified in a user-supplied 196,040-building report. Stage candidates in source order, sample nearby footprints in terrain-tile order and retain source order/IDs for output. Batch working-database writes and preserve duplicate/terrain-crop counts. Preparation workers use independent read-only terrain connections and caches; `--prepare-workers` optionally overrides their count. Added per-stage timings and observed worker PID/CPU/overlap diagnostics, plus ten preparation/cache/fidelity tests. Controlled comparisons retain identical model payloads and baked elevations.

## 1.3.0

Added downloader `--workers N` for ordered chunk-based JSON/geometry filtering, including single-partition requests, plus independent `--download-threads N` for bounded source prefetch/cache checks. Each CPU worker initializes its own prepared administrative boundary once; the parent decompresses gzip streams and writes output in original source/line order. Added source/chunk progress, receipt timings/counters, cancellation-aware downloads and ten cache/concurrency/filter/error regression checks. Cached real-source tests retain byte-identical downtown and full-county footprint files and unchanged partition receipts.

## 1.2.0

Added optional `--workers N` CPU processes to model mesh encoding and terrain tile roof baking, with a serial default. Spawned workers receive data rather than SQLite connections; the parent retains ground sampling, a single terrain cache and all final writes. A bounded ordered queue preserves model payload/order determinism and limits in-flight work. Terrain tiles without footprint candidates bypass workers. Added worker/stage diagnostics, nine process/output/failure regression checks and controlled 1/4/8-worker benchmarks. Building geometry, foundation rules and baked elevation results are unchanged.

## 1.1.1

Standardized American English unit spelling throughout documentation, CLI help, comments, docstrings, internal names and tests, including meter, centimeter and related forms. Existing supported input unit suffixes remain accepted. Conversion calculations and output formats are unchanged.

## 1.1.0

Follow-on release to 1.0.4: added `--state` and optional `--county` to the building downloader, using cached Census TIGERweb boundaries. Accepts official names, state postal abbreviations and FIPS identifiers; keeps whole footprints inside the actual administrative polygon and records boundary provenance/attribution. Verified cached boundaries and Microsoft partitions can be reused with `--offline`. Bbox downloads retain their previous behavior, and local conversion/baking retain the 1.0.4 boundary-screening implementation. Added thirteen selector/cache/filter/error regression tests. The broader live county test also exposed a near-collinear roof sliver that reversed winding after float32 position storage; unrepresentable faces are now omitted before packaging, with a minimal numerical regression fixture. Structural validation remains strict.

## 1.0.4

Added automatic screening against nonrectangular terrain coverage for model conversion and baking. The existing foundation samples at the finest stored zoom determine whether each whole polygon part is retained; unsupported parts are counted and skipped, without extra sample points, an interior sweep or a full terrain-table scan. Coarse overviews cannot extend the accepted boundary. Added `--no-terrain-crop` to restore the previous fallback/error policy and seven boundary/performance regression tests.

## 1.0.3

Added embedded solid-color PNG textures and UV coordinates for ATAK renderers that display factor-only materials as white. Default appearance is opaque concrete gray (`707070`); `--color` remains configurable. Position/normal/batch geometry arrays are unchanged. Added embedded-image validation and appearance regression checks. Recorded user confirmation that the original Knoxville archive imported and displayed building geometry in ATAK 5.6.0; the updated gray appearance remains pending device confirmation.

## 1.0.2

Fixed a full-table scan when opening terrain: zoom-range detection now uses two indexed extrema lookups. Added phase/status output every five seconds, including during I/O waits, with configurable interval/quiet mode across the downloader, model converter, baker and checker. Reports include terrain query/cache/decode metrics. Added startup complexity and blocked-operation progress regression tests. Ground interpolation, foundation choices and model geometry are unchanged.

## 1.0.1

Corrected the building README's horizontal terrain sample spacing, which was overstated by a factor of ten. Zoom 16 is about 0.97 × 1.20 m near 36°N; zoom 19 is about 0.12 × 0.15 m. Removed the unnecessary zoom-19 rebuild recommendation, added a reproducible spacing calculator and numerical regression checks. Geometry generation, terrain reading and baking algorithms are unchanged.

## 1.0.0

Initial public release: cached Microsoft footprint/height downloads by bounding box, disk-backed footprint normalization, georeferenced opaque 3D buildings in indexed `.3tz` archives, original-terrain sampling, optional roof baking into a new terrain database, source attribution, output checks and regression tests.
