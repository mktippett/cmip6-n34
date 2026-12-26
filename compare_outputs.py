"""Compare two directories of NetCDF files for structural and numerical agreement.

Members are matched by member_id, so their order may differ. Other coordinates, and the
positions of missing values, must be identical. Tolerances are absolute, in the
variable's units (see TOLERANCES); --tol sets one value for all variables.
"""

import argparse
import sys
from pathlib import Path

import numpy as np
import xarray as xr

DECODER = xr.coders.CFDatetimeCoder(use_cftime=True)
TOLERANCE = 1e-6  # temperatures in K or degC
TOLERANCES = {"pr": 1e-9, "pr_global": 1e-9}  # kg m-2 s-1; typical values are near 3e-5


def compare_variable(ref, new, tol):
    """Return a description of the first difference found, or None."""
    if ref.dims != new.dims:
        return f"dims {ref.dims} vs {new.dims}"
    if "member_id" in ref.dims:
        if sorted(ref.member_id.values) != sorted(new.member_id.values):
            return "different members"
        new = new.sel(member_id=ref.member_id)
    if ref.shape != new.shape:
        return f"shape {ref.shape} vs {new.shape}"
    for dim in ref.dims:
        if dim in ref.coords and not np.array_equal(ref[dim].values, new[dim].values):
            return f"coordinate {dim} differs"
    if not np.issubdtype(ref.dtype, np.floating):
        return None if np.array_equal(ref.values, new.values) else "values differ"
    if not np.array_equal(ref.isnull().values, new.isnull().values):
        return "missing values in different places"
    diff = float(abs(ref - new).max())  # NaN only if every value is missing in both
    return f"max diff {diff:.2e} > tol {tol:.2e}" if diff > tol else None


def compare_dirs(ref_dir, new_dir, tol=None):
    ref_dir, new_dir = Path(ref_dir), Path(new_dir)
    ref_files = {f.name for f in ref_dir.glob("*.nc")}
    new_files = {f.name for f in new_dir.glob("*.nc")}
    missing, extra, common = ref_files - new_files, new_files - ref_files, ref_files & new_files

    print(f"Reference : {len(ref_files)} files  ({ref_dir})")
    print(f"New       : {len(new_files)} files  ({new_dir})")
    print(f"Common    : {len(common)}   Missing: {len(missing)}   Extra: {len(extra)}")
    if missing:
        print(f"  MISSING: {sorted(missing)}")
    if extra:
        print(f"  EXTRA:   {sorted(extra)}")

    failures = []
    for name in sorted(common):
        with xr.open_dataset(ref_dir / name, decode_times=DECODER) as ref, \
                xr.open_dataset(new_dir / name, decode_times=DECODER) as new:
            for var in ref.data_vars:
                limit = TOLERANCES.get(var, TOLERANCE) if tol is None else tol
                problem = (compare_variable(ref[var], new[var], limit) if var in new.data_vars
                           else "missing from new")
                if problem:
                    failures.append(f"{name}/{var}: {problem}")

    print()
    if failures:
        print(f"FAILURES ({len(failures)}):")
        for f in failures:
            print(f"  {f}")
    elif common:
        print(f"All {len(common)} common files match within "
              + ("the default tolerances." if tol is None else f"tol={tol:.0e}."))
    else:
        print("No common files to compare.")
    return bool(common) and not failures and not missing


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ref_dir")
    parser.add_argument("new_dir")
    parser.add_argument("--tol", type=float, help="Absolute tolerance for all variables")
    args = parser.parse_args()
    sys.exit(0 if compare_dirs(args.ref_dir, args.new_dir, args.tol) else 1)
