# Precision regression fixture

The first footprint in `precision_sliver.geojsonl` is a repaired Microsoft Global ML Building Footprints outline from Knox County, Tennessee, from the 12 November 2026 partition `032003002`. Building footprints and estimated heights © Microsoft, CDLA Permissive 2.0; the agreement is included at [CDLA-Permissive-2.0.txt](../../docs/licenses/CDLA-Permissive-2.0.txt). The second footprint is a synthetic rectangle used to establish the model tile's local origin.

Together they reproduce a nearly collinear roof triangle whose winding reverses after float32 position storage. This fixture tests numerical encoding, not actual terrain elevation or a surveyed building height.
