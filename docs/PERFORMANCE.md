# Performance, CPU workers and status reporting

Version 1.0.2 addresses a large-terrain/NAS startup delay reported during the Knoxville example. The report described about ten minutes for a small building subset, low CPU usage, roughly 4 MiB/s of NAS traffic and little console output. The actual NAS was not available for direct profiling.

## Confirmed query problem

The previous terrain constructor used:

```sql
SELECT MIN(key),MAX(key) FROM tiles;
```

On the converter's `tiles(key INTEGER PRIMARY KEY, provider TEXT, tile BLOB)` schema, the reproduced SQLite query plan scans the table. SQLite documents a special indexed optimization for a **single** minimum/maximum aggregate. Combining both in this form prevented that shortcut in the tested SQLite version.

The fixed statement isolates the aggregates:

```sql
SELECT (SELECT MIN(key) FROM tiles), (SELECT MAX(key) FROM tiles);
```

Each subquery uses an indexed search. The outer plan may say `SCAN CONSTANT ROW`; this refers to its one output row, not a scan of the terrain table. The returned bounds are identical.

In a 100,000-row reproduction, the original used **700,011 SQLite virtual-machine instructions**, while the fixed statement used **37**. This verifies the difference in database work; it is not an end-to-end speedup ratio. See `release_validation.json` for the SQLite version, query plans and exact results.

A full entry scan does not necessarily transfer every PNG's complete contents: SQLite's page layout, overflow payloads and filesystem behavior determine the actual I/O. Even so, walking hundreds of thousands of entries over a network filesystem can be costly. This is a strong explanation for the observed waiting/traffic pattern. Without profiling the user's NAS, the precise fraction of the ten-minute run attributable to it is unknown.

Per-building sampling already computes a tile key and uses `SELECT tile FROM tiles WHERE key=?`, which uses the integer primary key. A decoded-tile cache avoids repeat reads while entries remain resident. Increasing the full terrain's geographic coverage should no longer impose a full-table startup scan; it can still affect index depth and filesystem caching.

## Status behavior

The default interval is five seconds. A phase transition prints immediately, and a small background thread prints elapsed time and the latest counters while the main processing thread runs or waits for I/O. The status thread never reads the database. It stops on completion, exceptions and Ctrl+C.

Phases include checking source receipts, opening terrain, preparing footprints/foundations, indexing prepared buildings, model encoding, archive finalization/validation, CRC checking and report writing. Baking also reports copying/modified tile counts and its final integrity check. The downloader reports index/partition work and scanned/retained footprint counts.

Status uses stderr. Standard output retains the existing result summaries. `--progress-interval 2` changes the interval; `0` disables periodic updates while retaining phase messages. `--quiet` suppresses progress. When an input count is unknown, no fabricated percentage or extra database count scan is performed.

## Reading the diagnostics

`ground.performance` in the report includes:

| Field | Meaning |
| --- | --- |
| `startup_seconds` | Read-only terrain opening, metadata checks, indexed zoom bounds and the initial tile check. |
| `range_query_seconds` | Time spent obtaining minimum/maximum tile keys. |
| `sample_requests` | Requested ground points, before possible zoom fallback. |
| `tile_queries` | SQL tile fetches, including queries for missing tiles. |
| `tile_cache_hits` / `tile_cache_misses` | Decoded-tile cache lookups; missing-tile results are cached too. |
| `tile_blob_bytes` | PNG bytes returned to Python, excluding SQLite/SMB/page/read-ahead overhead. |
| `tile_query_seconds` | Time in tile queries/fetches, including filesystem waits. |
| `tile_decode_seconds` / `tile_decodes` | PNG validation/decode work. |

Counters describe ground preparation, not the baker's later intentional full terrain copy. The companion `.report.json` also records elapsed conversion time. More cache entries may help widely scattered sampling; `--cache-tiles 256` uses about 128 MiB for height arrays per preparation process in 1.4.0, plus other process memory. The default remains 64 tiles per process.

## Validation limits

The startup regression test opens a terrain-shaped 30,000-entry database under a SQLite instruction budget that would abort a full scan. Tests also verify identical bounds, cache metrics, live status while the main thread is blocked, quiet/phase-only modes and thread shutdown after errors. The real 1,027-footprint Knoxville dataset was regenerated against the same controlled synthetic terrain used for the original release; every b3dm model tile was byte-for-byte identical.

These tests establish the removed scan, status behavior and preserved output geometry. Local integration timings are not promises for NAS storage or real high-entropy lidar tiles. No performance result from the user's actual NAS or physical ATAK rendering test is claimed.

Primary references: [SQLite MIN/MAX optimization](https://sqlite.org/optoverview.html#the_min_max_optimization), [EXPLAIN QUERY PLAN](https://sqlite.org/eqp.html).

## CPU worker processes (1.2.0)

`--workers N` parallelizes model mesh encoding and roof evaluation/PNG encoding during terrain baking. Python 3.10–3.12 normally serializes Python bytecode through the GIL, so CPU work uses spawned processes. In 1.2.0 the parent kept source parsing, geometry normalization, foundation sampling, terrain caching, all database access, archive validation and final writes; 1.4.0 extends workers to the preparation stages described below. The downloader was serial in 1.2.0; version 1.3.0 adds the separate pipeline described below. A bounded queue of at most `2 × workers` jobs prevents eager submission of an entire statewide dataset. Results are written in input order. No model-tile sorting, source-ID ordering or per-tile footprint order changes with worker count.

Measurements below are single controlled runs on a host exposing nine CPUs, with local files. They are not a forecast for the user's 16-core server/NAS. The larger model workload contains sixteen translated copies of the 1,027-footprint Knoxville input (16,432 parts) and an explicit constant 300 m HAE plane. Its 139 model tiles include 393,472 triangles. The smaller model and baking runs use the original 1,027 real footprints over controlled synthetic sloped terrain.

| Workload | Workers | Whole conversion | Parallel stage |
| --- | --- | --- | --- |
| 16,432-part model | 1 | 19.53 s | 17.48 s |
| 16,432-part model | 4 | 8.67 s | 6.31 s |
| 16,432-part model | 8 | 5.43 s | 3.40 s |
| 1,027-part model | 1 | 2.25 s | 1.08 s |
| 1,027-part model | 4 | 2.00 s | 0.72 s |
| 594-tile synthetic bake | 1 | 2.88 s | 1.72 s |
| 594-tile synthetic bake | 4 | 2.18 s | 0.97 s |

Model-stage times include pool startup, task/result transfer and writing model payloads; the bake-stage times include source reads, spatial queries, worker work and tile writes. Whole-conversion time also includes preparation, finalization and validation. Profiler instrumentation was not active for this table. Cache state, scheduling and storage can change results, so small differences should not be treated as precise repeatable ratios.

All 139 large-model b3dm payloads and all nine small-model payloads match their serial equivalents byte-for-byte, with identical tileset roots. All 594 baked height arrays, including nodata, match the earlier serial implementation. Both baking runs modified 304 tiles and raised 3,521,168 samples. This confirms numerical equivalence on the controlled inputs; the user's physical-device baking check remains outstanding.

Start with 4 or 8 workers on a 16-core system and compare reports. In versions 1.2–1.3, extra mesh workers could not accelerate `Preparing buildings`; 1.4.0 addresses that stage separately. If NAS traffic dominates, copying the original terrain locally for processing may help more; the baker still intentionally reads and copies the whole source terrain. Each worker adds interpreter/library and job-buffer memory. Small jobs may be faster with one worker. The default was one through 1.4.0; version 1.4.1 uses four CPU workers. Use `--workers 1` for small jobs where startup overhead dominates; linear scaling is not promised.

Primary references: [Python threading and the GIL](https://docs.python.org/3.10/library/threading.html), [ProcessPoolExecutor](https://docs.python.org/3.10/library/concurrent.futures.html#processpoolexecutor).

## Downloader pipeline (1.3.0)

The original downloader handled one gzip partition at a time: read/decompress, parse each JSON record, build/check its geometry and write any retained feature. A busy CPU core after network transfer was expected. Running whole partitions in separate processes would leave tiny requests selecting one partition serial, so filtering now uses bounded chunks from that single stream.

`--workers N` runs JSON parsing, geographic validation, bbox/administrative filtering and retained-feature serialization in spawned processes. Each process initializes the bbox and prepared Census geometry once. `--download-threads N` concurrently fetches/verifies separate source files in a bounded prefetch queue. The parent handles gzip decompression, source receipts, ordered chunk assembly and the final output file. This retains byte-for-byte output determinism and avoids loading a statewide collection into memory. One exceptional giant source line can exceed the normal chunk byte target, but queued chunk count remains bounded.

Version 1.4.1 defaults to four CPU workers and four download threads (both were one through 1.4.0). Source acquisition can overlap filtering of a preceding file. Start with 4 or 8 workers and 2 or 4 download threads on a 16-core server, then compare reports. Extra threads do not increase an individual source transfer's bandwidth, and parent gzip processing, storage and network limits eventually bound throughput. Index and Census resolution remain ahead of the pipeline and benefit from their existing verified cache.

| Cached real-source workload | CPU workers | Download threads | Elapsed |
| --- | --- | --- | --- |
| Downtown bbox, v1.2.0 baseline | 1 | 1 | 12.14 s |
| Same downtown bbox, v1.3.0 | 4 | 1 | 3.48 s |
| Same downtown bbox, v1.3.0 | 8 | 1 | 2.54 s |
| Full Knox County, v1.3.0 | 8 | 4 | 6.78 s |

These single-run measurements used nine available CPUs, a local filesystem, the existing Microsoft 12 November 2026 partitions and `--offline`. They measure cached acquisition/filtering, not HTTP transfer speed or the user's NAS. The baseline invokes the saved v1.2.0 code against the same cached source. Cache state and scheduling can affect timings. The downtown output contains the same 1,027 footprints (928 positive heights) and SHA-256 `ed3d7cdb54ccb97bdb3fca6b9d5b9ce5ac1599ba63db400b06762f3a09498511`. Full-county output retains 196,040 footprints (158,956 positive heights), the previous file hash and identical partition receipts.

Tests use real spawned filtering processes and a controlled HTTP-response transport to verify overlapping source downloads, the configured concurrency limit, stable index/line order, bounded prefetch, offline operation, prepared polygon selection, rejected cache corruption, original source line numbers on worker errors, rejected truncated gzip data and cancellation cleanup. HTTP calls are not made by filtering workers. The final source file is installed only after all filtering succeeds. Completed verified cache files survive a failed job; partial source transfers are removed. Cancellation of an active HTTP operation may wait for its current read/open timeout.

## Parallel and spatial foundation preparation (1.4.0)

The user-supplied v1.2.0 report showed 196,040 retained buildings with `--workers 8`. Total conversion was 844.13 s, while the parallel mesh-encoding phase was 94.07 s. It recorded 207,620 terrain PNG decodes taking 425.33 s, versus 27.07 s in tile queries, with 6.38 GB of PNG payload delivered to Python. About 750 s was outside the mesh phase. That points to the still-serial preparation/decode path as the dominant limitation in that run; it does not demonstrate an NAS bandwidth bottleneck. The old report recorded the requested worker setting but no worker PID or overlap measurements, so it cannot independently establish mesh concurrency.

Version 1.4.0 separates preparation into source-ordered normalization/staging and spatially ordered foundation sampling. Both stages can use worker processes. The parent preserves exact duplicate policy, original source IDs/order and all working/output database writes. Nearby footprint parts are sampled together by finest terrain-tile x/y, with unchanged representative/vertex/midpoint locations. Each active foundation worker lazily opens a read-only terrain reader and its own cache. No full scan of the source terrain or footprint-interior sampling is introduced.

`--prepare-workers` defaults to the main `--workers` count and can be reduced independently when concurrent terrain reads or memory become limiting. Each stage has its own pool, which closes before the next starts. Geometry chunks contain up to 256 input features and ground chunks up to 128 candidate parts; queues hold at most twice the relevant worker count. Single exceptionally complex features remain an intrinsic memory limit. The working database stages normalized eligible candidates, batches SQL writes and uses a 64 MiB page cache. The original source terrain remains read-only.

### Controlled comparisons

Both versions used eight mesh workers. All files were local on a host exposing nine CPUs. The covered case interleaves sixteen shifted copies of the 1,027 real Knoxville footprints with matching repeated synthetic sloped terrain (9,504 tiles at zooms 16/17). All 16,432 parts are retained. The partial case submits the full real county file to a small downtown synthetic terrain area, so most parts are excluded; it is explicitly not a full-county terrain/model benchmark.

| Case | v1.3.0 total | v1.4.0 total | Terrain decodes before → after | Output |
| --- | --- | --- | --- | --- |
| 16,432 retained parts, matching synthetic terrain | 30.23 s | 7.15 s | 23,157 → 7,083 | 144 identical b3dm payloads and matching tileset root |
| 196,040 county inputs over partial terrain | 27.77 s | 12.78 s | 2,938 → 812 | 2,143 retained; 193,897 excluded; 12 identical b3dm payloads |

In the covered case, normalization took 0.90 s and foundation sampling 2.25 s; all preparation including indexing took 3.18 s. Ground telemetry observed eight overlapping jobs and about 5.98 CPU cores of cumulative worker-job CPU time per second of stage wall time. Mesh telemetry also observed eight overlapping jobs, with about 6.56 CPU cores in jobs. These measures show actual concurrent worker activity on this host. They exclude some process-startup/parent work and do not imply all workers are fully busy continuously.

The repeated-footprint terrain is synthetic and has different entropy/cache behavior from the user's USGS terrain. These single-run timings do not predict how far the user's 14-minute run will improve. The full-county partial-coverage case must not be presented as generating all 196,040 buildings in 12.78 s. All 594 baked height arrays/nodata from the original small synthetic integration also match the prior release after preparation was changed.

### Diagnose another run

`phase_seconds` now separates `prepare_normalization`, `prepare_ground_sampling`, `preparation_total`, `model_encoding` and final `archive_validation`. `preparation.normalization`, `preparation.ground_sampling` and `parallel.activity` report processes seen, jobs, CPU seconds, CPU/wall-time ratio and observed job overlap. Overlap uses the first 256 completed-job intervals to keep diagnostics bounded. A process moving between CPU cores is not itself evidence of parallel work; multiple worker PIDs with overlapping jobs and cumulative worker CPU time greater than wall time are more useful evidence.

`ground.performance` sums parent validation and active worker operations. Worker decode/query/startup times can overlap and therefore are not directly subtractable from total wall time. Source payload bytes remain PNG bytes returned to Python rather than actual SMB traffic. Cache entries apply per preparation process: 64 tiles are about 32 MiB each, or about 256 MiB across eight full worker caches, before parent/interpreter/work-buffer memory. Keep terrain unchanged, and use a fast local working directory. Lower preparation concurrency when storage, memory or a small workload makes more workers unhelpful.

## Four-worker defaults (1.4.1)

The downloader, model converter and baker now default to four CPU worker processes. Preparation follows the main worker count unless `--prepare-workers` is supplied. Source acquisition also defaults to four concurrent download/cache-check threads; with one selected partition, only one source transfer is available. These limits are independent. More transfers can overlap latency for multi-partition areas, while server/network/storage bandwidth still limits total throughput.

Use `--workers 1` to keep CPU work serial, `--prepare-workers 1` to restrict only geometry/foundation preparation, and `--download-threads 1` to allow only one source transfer at a time. All numerical comparisons above retain their explicitly recorded worker/thread counts; their historical timings were not rerun for this defaults-only release.
