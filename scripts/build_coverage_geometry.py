"""Write the coverage map's town shapes, one TopoJSON file a state, from the Census Bureau's cartographic boundary files.

    python scripts/build_coverage_geometry.py ma ct ...            # states by postal code
    python scripts/build_coverage_geometry.py --all                # the six New England states

For each state it downloads the 1:500,000 county subdivision file (cb_<year>_<fips>_cousub_500k.zip, from
www2.census.gov), then with mapshaper:

- drops the subdivisions with no land (the water areas the Census files as "county subdivisions not defined");
- keys each shape by the state's and county subdivision's FIPS codes, 7 digits, which is how the public coverage
  files key a town (a town in two counties becomes one shape);
- projects to one Lambert conformal conic for New England, so every state's file sits in the same coordinates and the
  page can draw any set of them side by side;
- simplifies, keeping every shape, and writes TopoJSON in whole numbers to home/coverage/geometry/<st>.json.

Nothing in those files is edited by hand: run this again for a newer Census vintage (YEAR below). mapshaper comes
from npm (pinned in MAPSHAPER); the files are committed because the site's build (scripts/build_home.py) copies
home/ as written and shouldn't depend on the Census Bureau being reachable.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "home" / "coverage" / "geometry"
YEAR = 2025
MAPSHAPER = "mapshaper@0.8.24"
HOST = "https://www2.census.gov/geo/tiger/GENZ{year}/shp/cb_{year}_{fips}_cousub_500k.zip"
# One projection for every state, so the page can lay several side by side.
PROJECTION = "+proj=lcc +lat_1=41.2 +lat_2=45.3 +lat_0=43.5 +lon_0=-71.5 +datum=NAD83 +units=m"
SIMPLIFY = "6%"
QUANTIZATION = 4000

FIPS = {
    "al": "01", "ak": "02", "az": "04", "ar": "05", "ca": "06", "co": "08", "ct": "09", "de": "10", "dc": "11",
    "fl": "12", "ga": "13", "hi": "15", "id": "16", "il": "17", "in": "18", "ia": "19", "ks": "20", "ky": "21",
    "la": "22", "me": "23", "md": "24", "ma": "25", "mi": "26", "mn": "27", "ms": "28", "mo": "29", "mt": "30",
    "ne": "31", "nv": "32", "nh": "33", "nj": "34", "nm": "35", "ny": "36", "nc": "37", "nd": "38", "oh": "39",
    "ok": "40", "or": "41", "pa": "42", "ri": "44", "sc": "45", "sd": "46", "tn": "47", "tx": "48", "ut": "49",
    "vt": "50", "va": "51", "wa": "53", "wv": "54", "wi": "55", "wy": "56",
}
NEW_ENGLAND = ["ct", "ma", "me", "nh", "ri", "vt"]


def build(state: str, out: Path = OUT, year: int = YEAR) -> Path:
    fips = FIPS[state]
    url = HOST.format(year=year, fips=fips)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        zip_path = tmp / "in.zip"
        with urllib.request.urlopen(url, timeout=120) as response:
            zip_path.write_bytes(response.read())
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(tmp / "shp")
        shp = next((tmp / "shp").glob("*.shp"))
        out.mkdir(parents=True, exist_ok=True)
        target = out / f"{state}.json"
        subprocess.run(
            ["npx", "--yes", MAPSHAPER, str(shp),
             "-filter", "ALAND > 0",
             "-each", "id = STATEFP + COUSUBFP",
             "-dissolve", "id",
             "-proj", PROJECTION,
             "-simplify", SIMPLIFY, "keep-shapes",
             "-filter-fields", "id",
             "-o", str(target), "format=topojson", f"quantization={QUANTIZATION}", "id-field=id", "bbox", "force"],
            check=True)
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("states", nargs="*", help="postal codes, such as ma")
    parser.add_argument("--all", action="store_true", help="the six New England states")
    parser.add_argument("--year", type=int, default=YEAR)
    args = parser.parse_args()
    states = NEW_ENGLAND if args.all else [s.lower() for s in args.states]
    unknown = [s for s in states if s not in FIPS]
    if not states or unknown:
        print(f"Name states by postal code ({', '.join(unknown) or 'none given'}).", file=sys.stderr)
        return 2
    for state in states:
        path = build(state, year=args.year)
        print(f"{state}: {path.relative_to(ROOT)} ({path.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
