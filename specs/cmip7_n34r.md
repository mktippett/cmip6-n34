# Spec: cmip7_n34r.py

## 1. Purpose

Extract the relative Niño 3.4 index, the Niño 3.4 surface temperature (`ts`) minus the
tropical-mean (20°S-20°N, ocean-only) surface temperature, from CMIP7 monthly output on
ESGF. The definition is the one used for CMIP6 (`specs/cmip6_n34r.md`): raw K, no
climatology removed, no variance rescaling.

## 2. Inputs

| File / source | Relevant fields | Filters applied |
|---|---|---|
| ESGF STAC catalogs, NetCDF files and reference store | as in `specs/cmip7_n34.md` | Same dataset selection, and the same references: `cmip7_n34.py` and this script share `cmip7_refs.icechunk/` |
| CLI | `--source`, `--experiment`, `--member`, `--max-members`, `--connections`, `--time-limit`, `--dry-run`, `--outdir`, `--store` | as in `specs/cmip7_n34.md` |

Environment: `cmip7-arco`.

## 3. Outputs

| File | Contents | Format |
|---|---|---|
| `cmip7_n34r_data/n34r_{institution_id}_{source_id}_{experiment_id}.nc` | `n34`, `trop`, `n34r` (member_id, time), K; same member coordinates and scalars as the `cmip7_n34.py` files | NetCDF, zlib |
| `cmip7_n34r_data/members/*.nc` | One member each; the checkpoint for restarts | NetCDF, zlib |
| `NOTES.md` | Run summary (default output directory only) | markdown |

## 4. Algorithm

Search, grid selection, references, calendar, month checks, retries, checkpoints and
assembly are in `cmip7_utils.run` (`specs/cmip7_n34.md`, section 4). For each member:

1. Sort `ts` by latitude and build the ocean mask on that member's own grid (`ocean_mask`).
2. `n34` = mean over 190-240°E, 5°S-5°N with weights cos(latitude), unmasked (`n34_average`).
3. `trop` = mean over 20°S-20°N, all longitudes, with weights cos(latitude) × ocean (`trop_average`).
4. Compute both in one pass over the files.
5. `n34r = n34 - trop`.
6. Drop the member if any of the three series has a NaN. A missing cell in the box, or a missing ocean cell in the tropical band, makes that month NaN (`skipna=False`); missing land cells do not matter.

## 5. Constants & Scientific Rationale

| Name | Value | Why |
|---|---|---|
| Niño 3.4 box, tropical band, ocean mask, `ts` as the source field, no rescaling | as in `cmip6_n34r.py` | Comparable with the CMIP6 index; evidence in `specs/cmip6_n34r.md`, section 5. That evidence is from CMIP6 models and has not been repeated for CMIP7 |
| `BRANDED_NAME` | `ts_tavg-u-hxy-u`, imported from `cmip7_n34.py` | The two indices must use the same datasets |

## 6. Edge Cases & Error Handling

- **Mask built per member.** A mask built from another member's coordinates can misalign and give all-NaN results without an error; see `specs/cmip6_n34r.md`, section 6.
- **Streams `ts` again.** `cmip7_n34.py` saved only the Niño 3.4 series, so the tropical mean needs a second transfer.
- **Joins, GFDL request limit, members of different length, one process at a time:** see `specs/cmip7_n34.md`, section 6.

## 7. Synchronization Log

| Date | Code change | Spec updated |
|---|---|---|
| 2026-12-19 | Initial version. Tested on r1 of ACCESS-ESM1-6, CanESM6-0-MR and UKESM1-3-LL, `historical` and `scen7-h`: `n34` identical to `cmip7_n34_data/` | Spec created |
| 2026-12-22 | Segment-level retries in `cmip7_utils.py`; output identical | See `specs/cmip7_n34.md`; status |
| 2026-12-23 | Faster header reads in `cmip7_utils.py`; output identical for one saved member | See `specs/cmip7_n34.md`; status |
| 2026-12-25 | Missing cells drop the member; assembly, catalog and read fixes in `cmip7_utils.py`. Output identical for CanESM5-1 `historical` r1 | Section 4; see `specs/cmip7_n34.md`; its section 6 records the check of members saved earlier |

## Open items

- **Status (2026-12-27).** 311 members, 14 models, 58 files, now including AWI-ESM3-4-2-veg-HR `1pctCO2`, MRI-ESM3-4 `historical` r4 and MRI-ESM3-4 `piControl`, `1pctCO2` and `abrupt-4xCO2` r1 (these three computed from downloaded copies; see the open items in `specs/cmip7_n34.md`). On 2026-12-22 all 306 members passed the snippet below, with `n34` identical to `cmip7_n34_data/`; the AWI and MRI members were checked separately (complete, no missing values, `n34` identical).
- **UKCM2a-0-HH was left out**, as for `cmip7_n34.py`.
- **No QC script for these files.** `qc_cmip7_n34.py` checks only `n34`. Decide whether to extend it or add a separate script with the bounds in `qc_n34r.py`.

## Verification Snippet

```python
import xarray as xr
from pathlib import Path

dec = xr.coders.CFDatetimeCoder(use_cftime=True)
files = sorted(Path("cmip7_n34r_data").glob("n34r_*.nc"))
assert files, "no output files"
for f in files:
    ds = xr.load_dataset(f, decode_times=dec)
    for v in ("n34", "trop", "n34r"):
        assert set(ds[v].dims) == {"member_id", "time"}
        assert bool(ds[v].notnull().any("time").all()), f"{f.name}: empty member"
    assert float(abs(ds.n34r - (ds.n34 - ds.trop)).max()) < 1e-4, f.name
    assert 250 < float(ds.trop.min()) and float(ds.trop.max()) < 315, f.name
    old_path = Path("cmip7_n34_data") / f.name.replace("n34r_", "n34_", 1)
    if old_path.exists():
        old = xr.load_dataset(old_path, decode_times=dec)
        new, old = xr.align(ds.n34, old.n34, join="inner")
        assert new.size and float(abs(new - old).max()) < 1e-4, f"{f.name}: n34 differs"
print(f"OK: {len(files)} files")
```
