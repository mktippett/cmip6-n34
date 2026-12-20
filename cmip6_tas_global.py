#!/usr/bin/env python
"""Compute CMIP6 global-mean tas from the AR6 regional averages in ar6_data/.

The 58 AR6 regions do not overlap and cover the globe except for a few cells (at most
0.01% of the area), so the global mean is the mean of the regional averages weighted by
region area on the model's own grid. ar6_data/ does not store the grid, so it is read from
one member per model on Google Cloud (coordinates only). Run cmip6_ar6.py first.

Output: tas_global(member_id, time) in K, one NetCDF per model/experiment, in
tas_global_data/. Existing files are overwritten, so they always match ar6_data/.
Members with impossible regional values (e.g. 0 K) are dropped and listed.
"""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
import regionmask
import xarray as xr

from cmip6_utils import COMP, append_run_summary, open_member

HERE = Path(__file__).parent
AR6_DIR = HERE / "ar6_data"
OUT_DIR = HERE / "tas_global_data"
MAX_GAP = 2e-4  # largest fraction of the global area allowed outside all regions
TAS_MIN = 150.0  # K; a member with any lower regional value is dropped as corrupt

ar6 = regionmask.defined_regions.ar6.all  # same 58 regions as cmip6_ar6.py


def region_areas(lon, lat):
    """Sum of cos(latitude) over the cells of each region; checks coverage."""
    mask = ar6.mask_3D(lon, lat)
    if mask.sizes["region"] != len(ar6):
        raise ValueError(f"grid resolves only {mask.sizes['region']} of {len(ar6)} regions")
    n_regions = mask.sum("region")
    if (n_regions > 1).any():
        raise ValueError("regions overlap")
    weights = np.cos(np.deg2rad(lat))
    gap = float((n_regions == 0).weighted(weights).mean())
    if gap > MAX_GAP:
        raise ValueError(f"{gap:.1e} of the global area is outside all regions")
    return (mask * weights).sum(["lat", "lon"]), gap


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", help="Restrict to one source_id")
    args = parser.parse_args()
    OUT_DIR.mkdir(exist_ok=True)

    catalog = pd.read_csv("https://cmip6.storage.googleapis.com/pangeo-cmip6.csv")
    catalog = catalog.query("variable_id == 'tas' & table_id == 'Amon'")
    models = (catalog[["institution_id", "source_id"]].drop_duplicates()
              .sort_values(["institution_id", "source_id"]))
    if args.source:
        models = models[models["source_id"] == args.source]

    n_written = 0
    dropped, skipped = [], []
    for institution_id, source_id in models.itertuples(index=False):
        files = sorted(AR6_DIR.glob(f"ar6_{institution_id}_{source_id}_*.nc"))
        if not files:
            continue  # not in the AR6 archive
        stores = catalog.query("institution_id == @institution_id & source_id == @source_id"
                               " & experiment_id == 'historical'")
        grid = open_member(stores["zstore"].iloc[0])
        areas, gap = region_areas(grid.lon.load(), grid.lat.load())

        for path in files:
            ds = xr.load_dataset(path, decode_times=xr.coders.CFDatetimeCoder(use_cftime=True))
            if not (ds.abbrevs == areas.abbrevs).all():
                raise ValueError(f"{path.name}: regions differ from the current region set")
            corrupt = (ds.tas < TAS_MIN).any(["time", "region"])
            experiment_id = ds.experiment_id.item()
            for member_id in ds.member_id.where(corrupt, drop=True).values:
                dropped.append((institution_id, source_id, experiment_id, member_id))
            target = OUT_DIR / path.name.replace("ar6_", "tas_global_", 1)
            if corrupt.all():
                skipped.append((institution_id, source_id, experiment_id))
                target.unlink(missing_ok=True)  # would no longer match ar6_data/
                continue
            ds = ds.sel(member_id=~corrupt).dropna("time", how="all", subset=["tas"])
            # skipna=False: months outside a member's record stay NaN
            mean = ds.tas.weighted(areas).mean("region", skipna=False)
            mean = mean.reset_coords(drop=True)
            mean.attrs = {"long_name": "Global mean 2 m air temperature", "units": "K",
                          "comment": "area-weighted mean of the 58 AR6 regional averages"}
            out = mean.to_dataset(name="tas_global")
            for name in ("experiment_id", "source_id", "institution_id"):
                out[name] = ds[name]
            out.to_netcdf(target.with_suffix(".tmp"), encoding={"tas_global": COMP})
            target.with_suffix(".tmp").rename(target)
            n_written += 1
        print(f"{institution_id} {source_id}: {len(files)} files, uncovered area {gap:.1e}", flush=True)

    print(f"Files written: {n_written}")
    print(f"Dropped members (impossible values in ar6_data/): {len(dropped)}")
    for item in dropped:
        print("  " + " ".join(item))
    append_run_summary("cmip6_tas_global.py" + (f" --source {args.source}" if args.source else ""),
                       n_written, 0, dropped, skipped)


if __name__ == "__main__":
    main()
