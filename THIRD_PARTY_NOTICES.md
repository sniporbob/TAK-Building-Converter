# Source data and third-party notices

The converter code is MIT licensed. Downloaded footprints, supplied height estimates, imagery and terrain retain their own licenses. The software license does not relicense those datasets.

The default downloader uses [Microsoft Global ML Building Footprints](https://github.com/microsoft/GlobalMLBuildingFootprints), distributed under [CDLA Permissive 2.0](https://cdla.dev/permissive-2-0/). The full agreement is included in [docs/licenses/CDLA-Permissive-2.0.txt](docs/licenses/CDLA-Permissive-2.0.txt). Keep it available with redistributed source data. The downloader's `.sources.json` records attribution, the source index, partition URLs, dates and SHA-256 hashes. The converter checks that the receipt matches the input and embeds its credits and the agreement in the generated archive or baked database. Retain the adjacent receipt when moving downloaded footprints.

Optional US administrative selection uses boundary data from the [U.S. Census Bureau TIGERweb States and Counties service](https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/State_County/MapServer). Source attribution is retained in the footprint receipt and propagated into converted outputs. Boundary response URLs and SHA-256 hashes identify the exact cached files; the public service can change over time.

The older, separate Microsoft USBuildingFootprints release has a different license (ODbL). It is not the default downloader source. Do not assume its terms are identical to the global release.

Custom OpenStreetMap extracts normally require OpenStreetMap attribution and compliance with their applicable ODbL terms. Custom FEMA, state, local-government or third-party files need their own source notices. Pass `--attribution-file credits.txt` to embed additional license text and credits; repeat for multiple files. The converter does not infer licensing from property names.

Runtime libraries are installed separately: NumPy (BSD), Pillow (HPND and associated notices), Shapely (BSD; GEOS LGPL), mapbox-earcut (ISC), and ijson (BSD). Their packages carry their license files; their implementations are not copied into this repository. Python's SQLite module uses the system's SQLite library, whose core is public domain.

The independent release validation uses Cesium's [3D Tiles Validator](https://github.com/CesiumGS/3d-tiles-validator) and, where recorded, PROJ/pyproj for an independent ECEF comparison. These are development tools and are not runtime dependencies. ATAK source and format specifications were consulted to implement interoperability; no ATAK source code is bundled.

This is an independent community project, unaffiliated with T.REX ARMS, Microsoft, the U.S. Census Bureau, Cesium or the TAK Product Center.
