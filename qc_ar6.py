#!/usr/bin/env python
"""QC check for AR6 regional averages (CMIP6, CESM2-LE or CMIP7; tas or pr).

Checks per member:
  1. All 58 regions present; regions are missing only together (padding)
  2. No missing or repeated months inside the record
  3. Physical range
  4. tas only: regional means within ENSEMBLE_TOL of the ensemble median over the same months
With --recompute (CMIP6 only), one month of every member is also recomputed from the
original store with a mask built on that member's own grid. This is the only check that
finds an error shared by all members of a file.

Exit code 1 if anything is flagged.
"""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import regionmask
import xarray as xr

from cmip6_utils import open_member

DECODER = xr.coders.CFDatetimeCoder(use_cftime=True)
# K; kg m-2 s-1. CanESM5 ssp585 reaches 328 K in 2246, confirmed in the original store
RANGE = {"tas": (180.0, 335.0), "pr": (-1e-6, 6e-4)}
ENSEMBLE_TOL = 5.0       # K
MIN_MONTHS = 120         # shortest overlap used for the ensemble check
RECOMPUTE_TOL = {"tas": 1e-3, "pr": 1e-9}

ar6 = regionmask.defined_regions.ar6.all


def check_file(x, variable):
    """Return (member_id, problem) pairs for one file."""
    problems = []
    if x.sizes["region"] != len(ar6):
        problems.append(("all", f"{x.sizes['region']} regions, expected {len(ar6)}"))
    if not x.indexes["member_id"].is_unique:
        return problems + [("all", "duplicate member_id")]
    present = x.notnull().all("region")
    partial = (x.notnull().any("region") != present).any("time")
    lo, hi = RANGE[variable]
    low, high = x.min(["time", "region"]), x.max(["time", "region"])
    month = x.time.dt.year * 12 + x.time.dt.month
    span = month.where(present).max("time") - month.where(present).min("time") + 1
    gaps = present.sum("time") != span
    for m in x.member_id.values:
        one = {"member_id": m}
        if partial.sel(one):
            problems.append((m, "some regions missing"))
        if gaps.sel(one):
            problems.append((m, "missing or repeated months"))
        if low.sel(one) < lo or high.sel(one) > hi:
            problems.append((m, f"range [{float(low.sel(one)):.4g}, {float(high.sel(one)):.4g}]"))
    if variable == "tas" and x.sizes["member_id"] > 2:
        # Median over the members present in each month, then each member's mean departure
        enough = present.sum("member_id") > 2
        departure = (x - x.median("member_id")).where(enough)
        usable = departure.notnull().all("region").sum("time") >= MIN_MONTHS
        worst = abs(departure.mean("time")).max("region").where(usable)
        for m in x.member_id.where(worst > ENSEMBLE_TOL, drop=True).values:
            problems.append((m, f"regional mean {float(worst.sel(member_id=m)):.1f} K from ensemble median"))
    return problems


def recompute(store, variable):
    """Regional means for the middle month of one CMIP6 member, from the original store."""
    field = open_member(store)[variable]
    field = field.sel(time=field.time[field.sizes["time"] // 2]).load()
    weights = np.cos(np.deg2rad(field.lat))
    mask = ar6.mask_3D(field.lon, field.lat)
    return field.weighted(mask * weights).mean(["lat", "lon"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("dir", type=Path, nargs="?", default=Path(__file__).parent / "ar6_data")
    parser.add_argument("--source", nargs="+", help="Restrict to these source_ids")
    parser.add_argument("--recompute", action="store_true", help="Compare with the CMIP6 stores")
    args = parser.parse_args()

    flags, jobs, n_files, n_members = [], [], 0, 0
    if args.recompute:
        catalog = pd.read_csv("https://cmip6.storage.googleapis.com/pangeo-cmip6.csv")
        catalog = catalog[catalog["table_id"] == "Amon"].set_index(
            ["variable_id", "institution_id", "source_id", "experiment_id", "member_id"])["zstore"].sort_index()
    for path in sorted(args.dir.glob("*.nc")):
        with xr.open_dataset(path, decode_times=DECODER) as ds:
            source_id = ds.source_id.item()
            if args.source and source_id not in args.source:
                continue
            variable = "tas" if "tas" in ds else "pr"
            x = ds[variable].load()
            n_files += 1
            n_members += x.sizes["member_id"]
            flags += [f"{path.stem} {m}: {p}" for m, p in check_file(x, variable)]
            if args.recompute:
                for m in x.member_id.values:
                    key = (variable, ds.institution_id.item(), source_id, ds.experiment_id.item(), m)
                    if key not in catalog.index:
                        flags.append(f"{path.stem} {m}: not in the catalog, not recomputed")
                        continue
                    jobs.append((path.stem, m, variable, catalog.loc[[key]].iloc[0], x.sel(member_id=m)))

    print(f"{args.dir}: {n_files} files, {n_members} members")
    if jobs:
        with ThreadPoolExecutor(4) as pool:
            fresh = pool.map(lambda job: recompute(job[3], job[2]), jobs)
            for (stem, m, variable, _, archived), new in zip(jobs, fresh):
                worst = float(abs(new - archived.sel(time=new.time)).max("region", skipna=False))
                if not worst <= RECOMPUTE_TOL[variable]:
                    flags.append(f"{stem} {m}: differs from the original data by up to {worst:.4g}")
        print(f"Recomputed one month of {len(jobs)} members")
    print(f"Flags: {len(flags)}" if flags else "No flags — all members passed.")
    for flag in flags:
        print(f"  FLAG  {flag}")
    return 1 if flags or not n_files else 0


if __name__ == "__main__":
    sys.exit(main())
