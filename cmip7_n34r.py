#!/usr/bin/env python
"""Compute the relative Niño 3.4 index from CMIP7 monthly surface temperature on ESGF.

Relative Niño 3.4 = Niño 3.4 minus the tropical-mean (20°S-20°N, all longitudes,
ocean-only) surface temperature, as in cmip6_n34r.py: raw K, no climatology removed,
no variance rescaling. Output: n34, trop, n34r (member_id, time), one NetCDF per
model/experiment. Uses the same references and restart logic as cmip7_n34.py.
Run in the cmip7-arco environment.
"""

from pathlib import Path

import xarray as xr

from cmip6_utils import n34_average, ocean_mask, trop_average
from cmip7_n34 import BRANDED_NAME
from cmip7_utils import run


def reduce(ts):
    ts = ts.sortby("lat")
    # Built per member: a mask from another member's coordinates can silently misalign
    ocean = ocean_mask(ts.lon, ts.lat)
    # One compute() so the files are streamed once for both averages
    # skipna=False: missing cells give NaN, so the driver drops the member
    ds = xr.Dataset({"n34": n34_average(ts, skipna=False),
                     "trop": trop_average(ts, ocean, skipna=False)}).compute()
    ds["n34r"] = ds.n34 - ds.trop
    ds.n34.attrs = {"long_name": "Nino 3.4 surface temperature", "units": "K"}
    ds.trop.attrs = {"long_name": "Tropical-mean surface temperature", "units": "K",
                     "region": "20S-20N, all longitudes, ocean only"}
    ds.n34r.attrs = {"long_name": "Relative Nino 3.4 index (unscaled)", "units": "K",
                     "comment": "n34 - trop; no climatology removed, no variance rescaling"}
    return ds


if __name__ == "__main__":
    raise SystemExit(run("cmip7_n34r.py", __doc__, "n34r", "ts", BRANDED_NAME, "K", reduce,
                         Path(__file__).parent / "cmip7_n34r_data"))
