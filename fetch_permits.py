#!/usr/bin/env python3
"""
Fetch Seattle building permit applications for stacked flat projects in NR zones.

Primary filter: description contains "stacked dwelling" (Seattle SDCI's official term).
Zone verification: geocode each address and query the Seattle zoning GIS layer.
"""

import argparse
import json
import re
import sys
import time
import urllib.request
import urllib.parse
from datetime import datetime, timedelta, timezone

DATASET_ID = "76t5-zqzr"
BASE_URL = f"https://data.seattle.gov/resource/{DATASET_ID}.json"

# Zone prefixes that correspond to Neighborhood Residential areas.
# The current Seattle zoning layer still uses pre-One Seattle codes for most parcels.
# One Seattle NR codes (NR1/NR2/NR3) are included for parcels already reclassified.
NR_ZONE_PREFIXES = (
    "NR",                   # One Seattle (2025+) — layer returns "NR" (not NR1/NR2/NR3)
    "SF 5", "SF 7", "SF 9", # Pre-One Seattle: SF 5000, SF 7200, SF 9600
    "RSL",
)

WORD_TO_INT = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12,
}

# Additional positive signals beyond the primary "stacked dwelling" keyword
POSITIVE_SIGNALS = [
    "common garage", "shared garage", "garage below", "parking below",
    "tuck-under", "common stair", "shared stair", "common corridor",
    "elevator",
]

# If any of these appear in a description, it's probably not a stacked flat
EXCLUSION_SIGNALS = [
    "townhouse", "townhome", "town house",
    "rowhouse", "row house",
    "cottage cluster",
]


def parse_unit_count(description: str):
    """Extract the stacked dwelling unit count from a description string. Returns int or None."""
    desc = description.lower()

    # Pattern: (N) stacked or N stacked
    patterns = [
        r'\((\d+)\)\s+stacked\s+dwelling',
        r'(\d+)\s+stacked\s+dwelling',
        r'(\d+)\s+stacked\s+dwell',
    ]
    for pat in patterns:
        m = re.search(pat, desc)
        if m:
            return int(m.group(1))

    # Word numbers: "three stacked dwelling units"
    word_pat = r'(' + '|'.join(WORD_TO_INT.keys()) + r')\s+stacked\s+dwelling'
    m = re.search(word_pat, desc)
    if m:
        return WORD_TO_INT[m.group(1)]

    return None


def geocode_address(address: str, city: str = "Seattle, WA"):
    """Geocode an address using the Census TIGER geocoder. Returns (lat, lon) or None."""
    full_address = f"{address}, {city}"
    params = urllib.parse.urlencode({
        "address": full_address,
        "benchmark": "Public_AR_Current",
        "format": "json",
    })
    url = f"https://geocoding.geo.census.gov/geocoder/locations/onelineaddress?{params}"
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            data = json.loads(resp.read())
        matches = data.get("result", {}).get("addressMatches", [])
        if matches:
            coords = matches[0]["coordinates"]
            return float(coords["y"]), float(coords["x"])  # lat, lon
    except Exception:
        pass
    return None


def lookup_zone(lat: float, lon: float):
    """Query Seattle current zoning layer. Returns zone string or None."""
    params = urllib.parse.urlencode({
        "geometry": f"{lon},{lat}",
        "geometryType": "esriGeometryPoint",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "ZONING",
        "returnGeometry": "false",
        "f": "json",
    })
    url = (
        "https://services.arcgis.com/ZOyb2t4B0UYuYNYH/ArcGIS/rest/services/"
        f"Current_Land_Use_Zoning_Category_new/FeatureServer/0/query?{params}"
    )
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            data = json.loads(resp.read())
        features = data.get("features", [])
        if features:
            return features[0].get("attributes", {}).get("ZONING")
    except Exception:
        pass
    return None


def is_nr_zone(zone) -> bool:
    """Return True for zones that correspond to NR (Neighborhood Residential) areas.

    One Seattle NR zones (NR1/NR2/NR3) are still rolling out; the current official
    zoning layer uses predecessor codes SF 5000 / SF 7200 / SF 9600 / RSL.
    Both sets are accepted.
    """
    if not zone:
        return False
    z = zone.upper().strip()
    return any(z.startswith(prefix) for prefix in NR_ZONE_PREFIXES)


def fetch_permits(days: int) -> list[dict]:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime(
        "%Y-%m-%dT00:00:00"
    )
    base_where = (
        f"permittypedesc='New'"
        f" AND applieddate>='{cutoff}'"
        f" AND (statuscurrent='Application Completed'"
        f"  OR statuscurrent='Reviews In Process'"
        f"  OR statuscurrent='Corrections Required'"
        f"  OR statuscurrent='Pending'"
        f"  OR statuscurrent='Active')"
    )
    select = (
        "permitnum,originaladdress1,zoning,description,"
        "housingunitsadded,statuscurrent,applieddate,permitclass,link"
    )

    seen = {}
    for extra in ["", " AND (description like '%apartment%' OR description like '%apartments%')"]:
        params = urllib.parse.urlencode({
            "$where": base_where + extra,
            "$select": select,
            "$order": "applieddate DESC",
            "$limit": 1000,
        })
        req = urllib.request.Request(f"{BASE_URL}?{params}", headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            for p in json.loads(resp.read().decode()):
                seen[p.get("permitnum", "")] = p
    return list(seen.values())


def fmt_date(iso: str) -> str:
    return (iso or "")[:10] or "—"


def print_table(permits: list[dict]) -> None:
    COL = {"address": 32, "zone": 10, "units": 5, "permit": 14, "applied": 10, "status": 26, "kw": 10}

    header = (
        f"{'Address':<{COL['address']}}"
        f"  {'Zone':<{COL['zone']}}"
        f"  {'Units':<{COL['units']}}"
        f"  {'Permit #':<{COL['permit']}}"
        f"  {'Applied':<{COL['applied']}}"
        f"  {'Keyword':<{COL['kw']}}"
        f"  {'Status':<{COL['status']}}"
    )
    separator = "-" * min(len(header), 140)
    print(header)
    print(separator)

    for p in permits:
        address = (p.get("originaladdress1") or "—")[:COL["address"]]
        zone = (p.get("_zone_verified") or p.get("zoning") or "—")[:COL["zone"]]
        units = str(p.get("_unit_count") or p.get("housingunitsadded") or "?")
        all_permits = p.get("_all_permits") or [p.get("permitnum", "—")]
        if len(all_permits) > 1:
            permit_num = (all_permits[0] + f" +{len(all_permits)-1}")[:COL["permit"]]
        else:
            permit_num = (all_permits[0] or "—")[:COL["permit"]]
        applied = fmt_date(p.get("applieddate", ""))
        status = (p.get("statuscurrent") or "—")[:COL["status"]]
        kw = (p.get("_keyword") or "")[:COL["kw"]]
        description = (p.get("description") or "")[:90]

        print(
            f"{address:<{COL['address']}}"
            f"  {zone:<{COL['zone']}}"
            f"  {units:<{COL['units']}}"
            f"  {permit_num:<{COL['permit']}}"
            f"  {applied:<{COL['applied']}}"
            f"  {kw:<{COL['kw']}}"
            f"  {status:<{COL['status']}}"
        )
        if description:
            indent = " " * (COL["address"] + 2)
            print(f"{indent}desc: {description}")
        print()


def main():
    parser = argparse.ArgumentParser(
        description="Find new stacked flat permit applications in Seattle NR zones."
    )
    parser.add_argument("--days", type=int, default=30,
                        help="Lookback window in days (default: 30)")
    parser.add_argument("--min-units", type=int, default=3,
                        help="Minimum unit count to include (default: 3)")
    parser.add_argument("--skip-zone-check", action="store_true",
                        help="Skip GIS zone verification (faster, may include non-NR zones)")
    args = parser.parse_args()

    print(f"\nSearching Seattle new construction permits filed in the last {args.days} days...")
    print(f"Primary filter: 'stacked dwelling' OR 'apartment/apartments' in description\n")

    try:
        raw = fetch_permits(args.days)
    except Exception as e:
        print(f"Error fetching permits: {e}", file=sys.stderr)
        sys.exit(1)

    print(f"API returned {len(raw)} unique new construction permits in review.\n")

    # Step 1: Filter for stacked dwelling OR apartment keywords
    def keyword_match(p):
        desc = (p.get("description") or "").lower()
        if "stacked dwelling" in desc:
            return "stacked dwelling"
        if "apartment" in desc:
            return "apartment"
        return None

    stacked = [p for p in raw if keyword_match(p)]
    for p in stacked:
        p["_keyword"] = keyword_match(p)
    print(f"  → {len(stacked)} match 'stacked dwelling' or 'apartment/apartments'")

    # Step 2: Exclude townhouse/rowhouse/cottage
    excluded = []
    after_exclusion = []
    for p in stacked:
        desc_lower = (p.get("description") or "").lower()
        if any(sig in desc_lower for sig in EXCLUSION_SIGNALS):
            excluded.append(p)
        else:
            after_exclusion.append(p)
    if excluded:
        print(f"  → {len(excluded)} excluded (townhouse/rowhouse/cottage language)")

    # Step 3: Parse unit count and apply max filter
    unit_unknown = []
    unit_filtered = []
    candidates = []
    for p in after_exclusion:
        desc = p.get("description") or ""
        count = parse_unit_count(desc)
        if count is None:
            # Try the data field as fallback
            try:
                count = int(float(p.get("housingunitsadded") or 0)) or None
            except Exception:
                count = None

        p["_unit_count"] = count

        if count is None:
            unit_unknown.append(p)
            candidates.append(p)
        elif count >= args.min_units:
            candidates.append(p)
        else:
            unit_filtered.append(p)

    if unit_filtered:
        print(f"  → {len(unit_filtered)} excluded (<{args.min_units} units)")
    if unit_unknown:
        print(f"  → {len(unit_unknown)} with unknown unit count (included, verify manually)")

    print(f"  → {len(candidates)} candidates remaining\n")

    if not candidates:
        print("No stacked flat candidates found for this period.")
        return

    # Step 4: Tag extra positive signals from description
    for p in candidates:
        desc_lower = (p.get("description") or "").lower()
        p["_extra_signals"] = [s for s in POSITIVE_SIGNALS if s in desc_lower]

    # Step 5: Zone verification via GIS (unless skipped)
    if args.skip_zone_check:
        print("Zone check skipped (--skip-zone-check). Results may include non-NR zones.\n")
        confirmed_nr = candidates
        non_nr = []
        zone_failed = []
    else:
        print(f"Verifying zones via Seattle GIS (checking {len(candidates)} addresses)...\n")
        confirmed_nr = []
        non_nr = []
        zone_failed = []

        for p in candidates:
            address = p.get("originaladdress1", "")
            coords = geocode_address(address)
            if coords:
                zone = lookup_zone(*coords)
                p["_zone_verified"] = zone
                if is_nr_zone(zone):
                    confirmed_nr.append(p)
                else:
                    non_nr.append(p)
            else:
                p["_zone_verified"] = None
                zone_failed.append(p)
            time.sleep(0.2)  # be polite to Census geocoder

    # Step 6: Deduplicate by address — one project = one row
    def dedup_by_address(permits):
        seen = {}
        for p in sorted(permits, key=lambda x: x.get("applieddate", "")):
            addr = (p.get("originaladdress1") or "").upper().strip()
            if addr not in seen:
                seen[addr] = p
                p["_all_permits"] = [p.get("permitnum", "")]
            else:
                seen[addr]["_all_permits"].append(p.get("permitnum", ""))
        return list(seen.values())

    confirmed_nr = dedup_by_address(confirmed_nr)
    zone_failed = dedup_by_address(zone_failed)

    # Output
    print(f"Results: {len(confirmed_nr)} in NR zone"
          + (f"  |  {len(non_nr)} non-NR (excluded)" if non_nr else "")
          + (f"  |  {len(zone_failed)} zone lookup failed" if zone_failed else "")
          + "\n")

    if confirmed_nr:
        print("=== STACKED FLATS — NR ZONE CONFIRMED ===\n")
        print_table(sorted(confirmed_nr, key=lambda p: p.get("applieddate", ""), reverse=True))

    if zone_failed:
        print("=== ZONE LOOKUP FAILED — REVIEW MANUALLY ===\n")
        print_table(zone_failed)

    if non_nr:
        print(f"(Excluded {len(non_nr)} permits in non-NR zones: "
              + ", ".join(p.get("originaladdress1", "?") for p in non_nr[:5])
              + ("..." if len(non_nr) > 5 else "") + ")")


if __name__ == "__main__":
    main()
