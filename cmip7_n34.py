#!/usr/bin/env python
"""Compute the Niño 3.4 index from CMIP7 monthly surface temperature on ESGF.

References to the ESGF files go into a local virtual Zarr store; the index is then
computed by streaming. Each member is saved as soon as it is done, so reruns process
only new or updated members. Output: n34(member_id, time) in K, one NetCDF per
model/experiment. Run in the cmip7-arco environment.
"""

from pathlib import Path

from cmip6_utils import n34_average
from cmip7_utils import run

BRANDED_NAME = "ts_tavg-u-hxy-u"  # all-surface monthly mean (CMIP6 Amon.ts)


def reduce(ts):
    # skipna=False: missing cells give NaN, so the driver drops the member
    n34 = n34_average(ts, skipna=False).compute()
    n34.attrs = {"long_name": "Nino 3.4 surface temperature", "units": "K"}
    return n34.to_dataset(name="n34")


if __name__ == "__main__":
    raise SystemExit(run("cmip7_n34.py", __doc__, "n34", "ts", BRANDED_NAME, "K", reduce,
                         Path(__file__).parent / "cmip7_n34_data"))
