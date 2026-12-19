#!/usr/bin/env python
"""Compute IPCC AR6 regional averages of tas or pr (Amon) from CMIP6 on Google Cloud.

Select the variable with --variable (default tas). Values stay in the native
CMIP6 units: K for tas, kg m-2 s-1 for pr (multiply by 86400 for mm/day).

Output: one NetCDF per model/experiment with <variable>(member_id, time, region),
in ar6_data/ for tas and ar6_pr_data/ for pr.
"""

from pathlib import Path
import argparse
import numpy as np
import xarray as xr
import regionmask
import pandas as pd

from cmip6_utils import (
    REQUIRED_EXPERIMENTS, COMP,
    get_valid_pairs, open_member, append_run_summary,
)

# variable_id -> (output directory, filename prefix)
OUTPUTS = {
    "tas": ("ar6_data", "ar6"),
    "pr":  ("ar6_pr_data", "ar6_pr"),
}

# Stores present in the bucket but absent from pangeo-cmip6.csv.
# NorESM2-LM ssp585 pr: listed only in Pangeo's noQC catalog, with a medium-severity
# erratum (45162463-ed81-3cf2-810f-90339d5b3916) whose text could not be retrieved.
# Included because it matches monthly means of the model's daily pr and ATLAS (2026-12-18).
EXTRA_STORES = pd.DataFrame([{
    "activity_id": "ScenarioMIP", "institution_id": "NCC", "source_id": "NorESM2-LM",
    "experiment_id": "ssp585", "member_id": "r1i1p1f1", "table_id": "Amon",
    "variable_id": "pr", "grid_label": "gn", "version": 20191108,
    "zstore": "gs://cmip6/CMIP6/ScenarioMIP/NCC/NorESM2-LM/ssp585/r1i1p1f1/Amon/pr/gn/v20191108/",
}])

# (variable, source_id, experiment_id) not processed because the published data are bad.
# MCM-UA-1-0 1pctCO2 pr: values ~8640x too large, consistent with cm/day mislabeled
# as kg m-2 s-1.
EXCLUDED_DATA = {("pr", "MCM-UA-1-0", "1pctCO2")}

ar6 = regionmask.defined_regions.ar6.all  # 58 AR6 WGI reference regions (46 land + 12 ocean)


def ar6_averages(field, mask3d, lat_weights):
    """Latitude-weighted mean of field over each AR6 region.

    field:       DataArray (time, lat, lon)
    mask3d:      DataArray (region, lat, lon) boolean
    lat_weights: DataArray (lat,)
    Returns:     DataArray (time, region)
    """
    # Explicit chunks prevent dask auto-chunk failures on models with many time chunks
    mask_f = mask3d.astype(float).chunk({"region": -1, "lat": -1, "lon": -1})
    numerator   = xr.dot(field * lat_weights, mask_f, dims=["lat", "lon"])
    denominator = (lat_weights * mask_f).sum(["lat", "lon"])
    return numerator / denominator


parser = argparse.ArgumentParser()
parser.add_argument("--variable", choices=list(OUTPUTS), default="tas",
                    help="CMIP6 variable_id to average (default: tas)")
parser.add_argument("--institution", help="Restrict to one institution_id")
parser.add_argument("--source",      help="Restrict to one source_id")
args = parser.parse_args()

variable = args.variable
dirname, prefix = OUTPUTS[variable]
AR6_DIR = Path(__file__).parent / dirname
AR6_DIR.mkdir(exist_ok=True)

df = pd.read_csv("https://cmip6.storage.googleapis.com/pangeo-cmip6.csv")
print(f"Catalog rows: {len(df)}")
extra = EXTRA_STORES[~EXTRA_STORES["zstore"].isin(df["zstore"])]
df = pd.concat([df, extra], ignore_index=True)

df_var = df.query("variable_id == @variable & table_id == 'Amon'").copy()
valid_pairs = get_valid_pairs(df_var)
if args.institution:
    valid_pairs = valid_pairs[valid_pairs["institution_id"] == args.institution]
if args.source:
    valid_pairs = valid_pairs[valid_pairs["source_id"] == args.source]
print(f"Models: {len(valid_pairs)}")

dropped_members = []
skipped_experiments = []
n_written = 0
n_existed = 0

for institution_id, source_id in zip(valid_pairs["institution_id"], valid_pairs["source_id"]):
    print()
    df_wrk = df_var.query("institution_id == @institution_id & source_id == @source_id")
    exp_groups = {exp: grp for exp, grp in df_wrk.groupby("experiment_id")}

    for experiment_id in REQUIRED_EXPERIMENTS:
        print(f"Institution: {institution_id}, Source: {source_id}, Exp: {experiment_id}")
        if (variable, source_id, experiment_id) in EXCLUDED_DATA:
            print("  [EXCLUDED: bad published data, see EXCLUDED_DATA]")
            continue
        filename = AR6_DIR / f"{prefix}_{institution_id}_{source_id}_{experiment_id}.nc"
        # Checked before any member is read, so a restart does not re-download finished files
        if filename.exists():
            print("  [SKIP: file exists]")
            n_existed += 1
            continue
        member_list = []

        for _, row in exp_groups.get(experiment_id, df_wrk.iloc[0:0]).iterrows():
            member_id = row["member_id"]
            print(member_id, end=" ")

            ds = open_member(row["zstore"])

            # Built per member, not cached per model: members' stores can encode lat/lon
            # with ~1e-5 deg differences, and a mask from another member would then
            # silently misalign and give all-NaN output (see specs/cmip6_n34r.md).
            mask3d      = ar6.mask_3D(ds.lon, ds.lat)
            lat_weights = np.cos(np.deg2rad(ds.lat))

            ts_regional = ar6_averages(ds[variable], mask3d, lat_weights).compute()
            ts_regional.attrs["units"] = ds[variable].attrs["units"]

            if ts_regional.isnull().any():
                print("[DROPPED: missing data]", end=" ")
                dropped_members.append((institution_id, source_id, experiment_id, member_id))
                continue

            ts_regional = ts_regional.assign_coords(member_id=member_id).expand_dims("member_id")
            member_list.append(ts_regional)

        if not member_list:
            print("\n  [SKIPPED: no members]")
            skipped_experiments.append((institution_id, source_id, experiment_id))
            continue

        ds_out = xr.concat(member_list, dim="member_id").to_dataset(name=variable)
        ds_out["experiment_id"]  = experiment_id
        ds_out["source_id"]      = source_id
        ds_out["institution_id"] = institution_id

        ds_out.encoding.update(COMP)
        print()
        print(filename)
        ds_out.to_netcdf(filename.with_suffix(".tmp"))
        filename.with_suffix(".tmp").rename(filename)
        n_written += 1

print("\n--- Dropped members (missing data) ---")
for item in dropped_members:
    print("  %s  %s  %s  %s" % item)
print(f"Total dropped: {len(dropped_members)}")

append_run_summary(f"cmip6_ar6.py --variable {variable}", n_written, n_existed, dropped_members, skipped_experiments)
