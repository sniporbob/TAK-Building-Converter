# Horizontal terrain spacing correction

The Lidar Converter README's zoom-16 estimate of roughly **1.0 × 1.2 m near Tennessee is correct**. The initial Building Converter README overstated horizontal distances by a factor of ten: its 12 m at zoom 16 and 1.5 m at zoom 19 should have been approximately 1.2 m and 0.15 m north–south.

The error was in the documentation and resulting recommendation. The converter's geographic tile bounds, ground sampler, meshes and roof-baking code already used the actual coordinate grid.

## Derivation from the converter

The companion Lidar Converter defines a tile span as `180 / (1 << z)` degrees. Its `assemble_tile` function uses `numpy.linspace(left, right, 256)` and the equivalent latitude array. Both endpoints are included, so each tile contains 255 sample intervals per side:

```text
degrees per sample interval = 180 / (2^z × 255)
```

At zoom 16, a tile spans `0.00274658203125°`. The sample interval is about `0.0000107709099265°`. Near 36°N, a degree of latitude is about 110,959 m and a degree of longitude about 90,164 m on WGS84. Multiplying yields approximately **1.195 m north–south** and **0.971 m east–west**. A complete tile spans about 305 m north–south, not 3,050 m.

| Stored terrain zoom | East–west at 36°N | North–south at 36°N |
| --- | --- | --- |
| 14 | 3.885 m | 4.781 m |
| 15 | 1.942 m | 2.390 m |
| 16 | 0.971 m | 1.195 m |
| 17 | 0.486 m | 0.598 m |
| 18 | 0.243 m | 0.299 m |
| 19 | 0.121 m | 0.149 m |

Each additional zoom halves linear spacing and roughly quadruples finest-level tile counts over the same area. Zoom 19 therefore needs about 64 times as many finest-level tiles as zoom 16. Total file size need not scale by exactly that factor because coverage, compression and stored zoom ranges vary.

## Reproduce

```bash
python tools/check_resolution.py --latitude 36 --zoom 16 17 19
python tools/check_resolution.py --latitude 36 --zoom 16 17 19 --json
```

This utility uses WGS84 meridional and prime-vertical radii to calculate the local metric. It requires only Python's standard library and the project's version module. The regression checks use the actual grid bounds and independent fixed meter-scale expectations. The correction was also checked with pyproj's WGS84 geodesic distances; exact values are recorded in `release_validation.json`.

These numbers describe **horizontal spacing**, not vertical encoding precision or source accuracy. Terrain-RGB's 0.1 m height increment does not change horizontal spacing. The 1 m source DEM remains the source of real elevation detail; generating a 0.15 m output grid cannot invent new detail.

The geographic grid is consistent with the two-hemisphere level-zero layout in the [TMS global-geodetic profile](https://wiki.osgeo.org/wiki/Tile_Map_Service_Specification#global-geodetic). This converter's inclusive-endpoint convention determines the use of 255 rather than imagery's usual 256 intervals; that distinction changes spacing by about 0.4%, not by a factor of ten.

## Practical result

Existing zoom-16 Lidar Converter terrain already has approximately meter-scale sampling near Tennessee. Use it as the initial ground/baking input. A zoom-19 rebuild is unnecessary to fix the earlier README claim. Separate `.3tz` geometry remains useful for vertical walls, courtyards and independent model visibility.
