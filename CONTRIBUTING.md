# Contributing

Use Python 3.10+ and the environment described in the README. Run `python -m unittest discover -s tests -v` and `python tools/check_environment.py` before proposing changes. Keep stable script names, document every CLI option and preserve the separate licenses of code and source data.

For geometry or format changes, add a regression case that demonstrates a real failure: courtyard coverage, triangle winding, loader axis rotation, terrain-edge sampling, missing elevations, archive offsets or source receipt handling. See [docs/FORMAT.md](docs/FORMAT.md) and [docs/VALIDATION.md](docs/VALIDATION.md).

Device test reports are especially useful. Include ATAK version, phone model, dataset extent, model count/size, import route, tilted-view behavior and airplane-mode results. Desktop validation is not a substitute for an ATAK rendering test.
