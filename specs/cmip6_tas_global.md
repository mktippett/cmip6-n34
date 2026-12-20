# Spec: cmip6_tas_global.py

## 1. Purpose

Compute the CMIP6 global-mean 2 m air temperature (`tas`) for every member in `ar6_data/`,
from the saved AR6 regional averages, without reading the global fields again.

## 2. Inputs

| File / source | Relevant fields | Filters applied |
|---|---|---|
| `ar6_data/*.nc` (from `cmip6_ar6.py`) | `tas(member_id, time, region)`, `abbrevs`, `experiment_id`, `source_id`, `institution_id` | members with any value below `TAS_MIN` dropped |
| Pangeo CMIP6 catalog and one `historical` store per model | `lat`, `lon` only | `variable_id == tas`, `table_id == Amon` |
| CLI | `--source` | Restrict to one model |

## 3. Outputs

| File | Contents | Format |
|---|---|---|
| `tas_global_data/tas_global_{institution_id}_{source_id}_{experiment_id}.nc` | `tas_global(member_id, time)`, K; same scalars as the AR6 files | NetCDF, zlib |
| `NOTES.md` | Run summary, with dropped members | markdown |

Existing files are always overwritten.

## 4. Algorithm

For each model:

1. Read the grid from its first `historical` store and build the 58-region mask. Stop if a region has no cells, regions overlap, or more than `MAX_GAP` of the global area is outside all regions.
2. Region area A_r = Σ cos(latitude) over the cells of region r.
3. For each AR6 file, drop members with any regional value below `TAS_MIN`, and remove months with no data in any remaining member.
4. Global mean = Σ_r(A_r · tas_r) / Σ_r(A_r). Months outside a member's record stay NaN.

## 5. Constants & Scientific Rationale

| Name | Value | Why |
|---|---|---|
| Area weights | cos(latitude) on the model's own grid | Same weights as in the regional averages, so the result equals the direct mean over all covered cells |
| `MAX_GAP` | 2e-4 | The regions do not overlap, but a few cells fall in none. The largest gap over 34 models is 1.0e-4 of the area (FGOALS-g3) |
| `TAS_MIN` | 150 K | Engineering check for corrupt input, added after members of 0 K were found (`specs/cmip6_ar6.md`, section 6) |

## 6. Edge Cases & Error Handling

- **One grid per model.** Checked on 2026-12-20: in each model, the first and last members of every experiment have the same grid within 1e-3°.
- **`TAS_MIN` finds only gross errors.** It missed the members whose averages lacked two rows. Run `qc_ar6.py --recompute` after regenerating `ar6_data/`, then rerun this script.

## 7. Synchronization Log

| Date | Code change | Spec updated |
|---|---|---|
| 2026-12-20 | Initial version | Spec created |

## Validation (2026-12-20)

Compared with the cos(latitude) mean of the original global field, one `historical` member per
model, 1985-2014, all 34 models: the largest monthly difference is 0.0021 K (IPSL-CM6A-LR).
Models without gaps agree to rounding error.

## Open items

- Should also work for `lens2_ar6_data/` (not tested). CMIP7 does not need it: `cmip7_ar6.py` saves `tas_global`.

## Verification Snippet

```python
import xarray as xr
from pathlib import Path

dec = xr.coders.CFDatetimeCoder(use_cftime=True)
files = sorted(Path("tas_global_data").glob("*.nc"))
assert len(files) == len(list(Path("ar6_data").glob("*.nc"))) == 272
for f in files:
    x = xr.load_dataset(f, decode_times=dec).tas_global
    assert x.dims == ("member_id", "time") and bool(x.notnull().any("time").all()), f.name
    assert 280 < float(x.min()) and float(x.max()) < 310, f.name
print(f"OK: {len(files)} files")
```
