#!/usr/bin/env python
"""Compute IPCC AR6 regional averages of monthly tas or pr from CMIP7 on ESGF.

Select the variable with --variable (default tas). Same 58 regions and weighting as
cmip6_ar6.py; values stay in the published units: K for tas, kg m-2 s-1 for pr
(multiply by 86400 for mm/day). Output: <variable>(member_id, time, region) and the
global mean <variable>_global(member_id, time), one NetCDF per model/experiment, in
cmip7_ar6_data/ or cmip7_ar6_pr_data/. Uses the same reference store and restart logic
as cmip7_n34.py. Run in the cmip7-arco environment.
"""

import argparse
import sys
from pathlib import Path

import numpy as np
import regionmask
import xarray as xr

from cmip7_utils import run

# variable -> (branded name, units, output directory, filename prefix)
VARIABLES = {
    "tas": ("tas_tavg-h2m-hxy-u", "K", "cmip7_ar6_data", "ar6"),
    "pr": ("pr_tavg-u-hxy-u", "kg m-2 s-1", "cmip7_ar6_pr_data", "ar6_pr"),
}

AR6 = regionmask.defined_regions.ar6.all  # 58 AR6 WGI reference regions (46 land + 12 ocean)


def reduce(field):
    variable = field.name
    units = field.attrs["units"]
    weights = np.cos(np.deg2rad(field.lat))
    # Built per member: a mask from another member's coordinates can silently misalign
    mask = AR6.mask_3D(field.lon, field.lat)
    if mask.sizes["region"] != len(AR6):
        raise ValueError(f"grid resolves only {mask.sizes['region']} of {len(AR6)} regions")
    # skipna=False: missing cells give NaN, so the driver drops the member
    regional = field.weighted(mask * weights).mean(["lat", "lon"], skipna=False)
    total = field.weighted(weights).mean(["lat", "lon"], skipna=False)
    # One compute() so the files are streamed once for both averages
    ds = xr.Dataset({variable: regional.transpose("time", "region"),
                     f"{variable}_global": total}).compute()
    ds[variable].attrs = {"long_name": f"AR6 regional mean {variable}", "units": units}
    ds[f"{variable}_global"].attrs = {"long_name": f"Global mean {variable}", "units": units}
    return ds


if __name__ == "__main__":
    # --variable is taken out here; the shared driver parses the other options
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--variable", choices=list(VARIABLES), default="tas")
    args, sys.argv[1:] = parser.parse_known_args()
    branded_name, units, dirname, prefix = VARIABLES[args.variable]
    raise SystemExit(run(f"cmip7_ar6.py --variable {args.variable}", __doc__, prefix,
                         args.variable, branded_name, units, reduce,
                         Path(__file__).parent / dirname))
