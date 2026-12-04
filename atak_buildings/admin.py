"""Resolve US administrative names to cached Census TIGERweb polygons."""

import json
from pathlib import Path
from urllib.parse import urlencode

from shapely import make_valid

from .common import geographic_geometry, validate_bbox
from .download import fetch_cached

SERVICE = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/State_County/MapServer"
STATE_FIELDS = "STATE,GEOID,STUSAB,NAME,BASENAME"
COUNTY_FIELDS = "STATE,COUNTY,GEOID,NAME,BASENAME"


def query_url(layer, where, fields, geometry=False):
    params = {
        "where": where,
        "outFields": fields,
        "returnGeometry": "true" if geometry else "false",
    }
    if geometry:
        params["outSR"] = "4326"
    params["f"] = "geojson" if geometry else "json"
    return f"{SERVICE}/{layer}/query?" + urlencode(params)


def read_response(path):
    if Path(path).stat().st_size > 64 * 1024 * 1024:
        raise ValueError("Census response exceeds 64 MiB; use a smaller area/bbox")
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid Census response: expected a JSON object")
    if data.get("error"):
        raise ValueError(f"Census query failed: {data['error']}")
    if data.get("exceededTransferLimit"):
        raise ValueError("Census query returned an incomplete result")
    if not isinstance(data.get("features"), list) or not data["features"]:
        raise ValueError("Census query returned no boundary records")
    return data


def normalized(value):
    return " ".join(str(value).casefold().split())


def choose_record(features, value, state=None):
    label = "county" if state else "state"
    entered = normalized(value)
    matches = []
    for feature in features:
        attrs = feature.get("attributes")
        if not isinstance(attrs, dict):
            raise ValueError("Census lookup is missing record attributes")
        identifiers = [attrs.get("NAME", ""), attrs.get("BASENAME", ""), attrs.get("GEOID", "")]
        identifiers.append(attrs.get("COUNTY" if state else "STUSAB", ""))
        numeric = (
            entered.zfill(3 if state else 2) if entered.isascii() and entered.isdigit() else entered
        )
        if entered in {normalized(x) for x in identifiers if x} or numeric == attrs.get(
            "COUNTY" if state else "STATE"
        ):
            if state and attrs.get("STATE") != state:
                continue
            matches.append(attrs)
    if len(matches) != 1:
        if matches:
            choices = ", ".join(f"{m['NAME']} ({m['GEOID']})" for m in matches)
            raise ValueError(
                f"Ambiguous {label} {value!r}; use a full official name or FIPS: {choices}"
            )
        raise ValueError(
            f"Unknown {label} {value!r}"
            + (f" in state FIPS {state}" if state else "")
            + "; use an official name or FIPS"
        )
    result = matches[0]
    geoid = result.get("GEOID", "")
    length = 5 if state else 2
    if (
        not isinstance(geoid, str)
        or len(geoid) != length
        or not geoid.isascii()
        or not geoid.isdigit()
    ):
        raise ValueError("Census lookup has an invalid GEOID")
    if result.get("STATE") != (state or geoid) or (
        state and geoid != state + result.get("COUNTY", "")
    ):
        raise ValueError("Census lookup has inconsistent state/county identifiers")
    return result


def resolve_boundary(state, county, cache_dir, offline=False, timeout=60, retries=3, progress=None):
    """Names are matched locally; only validated numeric FIPS enters service SQL."""
    receipts = []

    def query(layer, where, fields, geometry=False):
        url = query_url(layer, where, fields, geometry)
        path, receipt = fetch_cached(
            url,
            Path(cache_dir) / "boundaries",
            offline,
            timeout,
            retries,
            "boundary" if geometry else "lookup",
            progress,
            validator=read_response,
        )
        receipts.append(receipt)
        return read_response(path)

    states = query(0, "1=1", STATE_FIELDS)
    chosen_state = choose_record(states["features"], state)
    chosen, layer, fields = chosen_state, 0, STATE_FIELDS
    if county is not None:
        counties = query(1, f"STATE='{chosen_state['STATE']}'", COUNTY_FIELDS)
        chosen = choose_record(counties["features"], county, state=chosen_state["STATE"])
        layer, fields = 1, COUNTY_FIELDS
    result = query(layer, f"GEOID='{chosen['GEOID']}'", fields, geometry=True)
    if result.get("type") != "FeatureCollection" or len(result["features"]) != 1:
        raise ValueError("Census boundary query must return exactly one GeoJSON feature")
    feature = result["features"][0]
    if (feature.get("properties") or {}).get("GEOID") != chosen["GEOID"]:
        raise ValueError("Census boundary GEOID does not match the selected area")
    geometry = geographic_geometry(feature)
    if geometry is None or geometry.is_empty:
        raise ValueError("Census boundary is empty or not a polygon")
    repaired = not geometry.is_valid
    if repaired:
        geometry = make_valid(geometry)
    if geometry.geom_type not in ("Polygon", "MultiPolygon") or geometry.is_empty:
        raise ValueError("Census boundary could not be repaired as a polygon")
    validate_bbox(geometry.bounds)
    display = chosen["NAME"]
    if county is not None:
        display += ", " + chosen_state["NAME"]
    return geometry, {
        "source": "U.S. Census Bureau, TIGERweb",
        "service_url": SERVICE,
        "display_name": display,
        "state_name": chosen_state["NAME"],
        "state_fips": chosen_state["STATE"],
        "county_name": chosen["NAME"] if county is not None else None,
        "county_fips": chosen["COUNTY"] if county is not None else None,
        "geoid": chosen["GEOID"],
        "selection": "whole footprints fully covered by administrative polygon",
        "geometry_repaired": repaired,
        "vintage": "current service at first cache download; retained with verified URL/hash",
        "responses": receipts,
    }
