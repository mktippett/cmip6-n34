# Spec: cmip7_ar6.py

## 1. Purpose

Compute averages of monthly 2 m air temperature (`tas`) or precipitation (`pr`) over the 58
IPCC AR6 WGI reference regions, and the global mean, from CMIP7 output on ESGF. The regional
definition is the one used for CMIP6 (`specs/cmip6_ar6.md`).

## 2. Inputs

| File / source | Relevant fields | Filters applied |
|---|---|---|
| ESGF STAC catalogs, NetCDF files and reference store | as in `specs/cmip7_n34.md` | Same selection rules, with the branded name in section 5. References go into the shared `cmip7_refs.icechunk/` |
| `regionmask.defined_regions.ar6.all` | region polygons, `abbrevs`, `names` | all 58 regions (46 land + 12 ocean) |
| CLI | `--variable {tas,pr}` (default `tas`) | Selects branded name, units, output directory and file prefix |
| CLI | `--source`, `--experiment`, `--member`, `--max-members`, `--connections`, `--time-limit`, `--dry-run`, `--outdir`, `--store` | as in `specs/cmip7_n34.md` |

Environment: `cmip7-arco`.

## 3. Outputs

| File | Contents | Format |
|---|---|---|
| `cmip7_ar6_data/ar6_{institution_id}_{source_id}_{experiment_id}.nc` | `tas(member_id, time, region)` and `tas_global(member_id, time)`, K; `abbrevs` and `names` on `region`; same member coordinates and scalars as the `cmip7_n34.py` files | NetCDF, zlib |
| `cmip7_ar6_pr_data/ar6_pr_{institution_id}_{source_id}_{experiment_id}.nc` | `pr` and `pr_global`, same dimensions, kg m-2 s-1 (×86400 for mm/day) | NetCDF, zlib |
| `members/*.nc` in each directory | One member each; the checkpoint for restarts | NetCDF, zlib |
| `NOTES.md` | Run summary (default output directory only) | markdown |

## 4. Algorithm

Search, grid selection, references, calendar, month and units checks, retries, checkpoints and
assembly are in `cmip7_utils.run` (`specs/cmip7_n34.md`, section 4). For each member:

1. Weights w = cos(latitude). Build the boolean region mask M(region, lat, lon) with `mask_3D` on that member's own grid; stop with an error unless all 58 regions have at least one cell.
2. Regional mean = Σ(x·w·M) / Σ(w·M) over lat and lon.
3. Global mean = Σ(x·w) / Σ(w) over lat and lon.
4. Compute both in one pass over the files. A missing cell makes the affected mean NaN.
5. Drop the member if any value is NaN.

## 5. Constants & Scientific Rationale

| Name | Value | Why |
|---|---|---|
| Regions, weighting, `tas` as the temperature field, native `pr` units | as in `cmip6_ar6.py` | Comparable with the CMIP6 averages |
| Branded names | `tas_tavg-h2m-hxy-u`, `pr_tavg-u-hxy-u` | CMIP7 equivalents of `Amon.tas` and `Amon.pr` |
| Global mean in the same pass | `tas_global`, `pr_global` | Adding it later would mean another full transfer. CMIP6 has no saved equivalent |
| Experiments, `--connections`, `--time-limit` | as in `cmip7_n34.py` | Shared driver |

## 6. Edge Cases & Error Handling

- **Mask built per member**, for the reason given in `specs/cmip6_n34r.md`, section 6.
- **Grid coverage.** On 2026-12-19 the regular grid of every model with `tas` resolved all 58 regions; the fewest cells in any region was 16 (CanESM5-1). For GFDL-ESM4p5 this was checked on its `ts` grid.
- **AWI-ESM3-4-2-veg-HR** publishes `pr` (one 1pctCO2 run) only on `g122`, which has no regular lat/lon, so it cannot be processed. Its `tas` is on `g129`, a regular grid, and is included. A run without `--source` would report it as failed.
- **Members of different length, GFDL request limit, one process at a time:** see `specs/cmip7_n34.md`, section 6.

## 7. Synchronization Log

| Date | Code change | Spec updated |
|---|---|---|
| 2026-12-19 | Initial version | Spec created |
| 2026-12-22 | Segment-level retries in `cmip7_utils.py`; output identical | See `specs/cmip7_n34.md`; status |
| 2026-12-23 | Faster header reads in `cmip7_utils.py`; output identical for one saved `pr` member | See `specs/cmip7_n34.md`; status |
| 2026-12-25 | Assembly, catalog and read fixes in `cmip7_utils.py`; `tas` and `pr` output identical for CanESM5-1 `historical` r1 | See `specs/cmip7_n34.md`; CanESM5-1 open item |

## Validation (2026-12-19)

The averaging function was applied to CMIP6 `historical` r1i1p1f1 of CanESM5 and CESM2 and
compared with `ar6_data/` and `ar6_pr_data/`: 1,980 months, 58 regions, largest difference
4e-12 K for `tas` and 4e-19 kg m-2 s-1 for `pr`. No CMIP7 ATLAS reference is known, so the
CMIP7 averages themselves have not been compared with an independent source. The CMIP7
download path was tested on r1 of UKESM1-3-LL and CanESM6-0-MR, `historical` and `scen7-h`.

## Open items

- **Status (2026-12-27).** `tas` 312 members (15 models, 59 files), now including AWI-ESM3-4-2-veg-HR `1pctCO2` and MRI-ESM3-4 `historical` r4. `pr` 310 members (13 models, 57 files), with MRI-ESM3-4 `historical` r4 added on 2026-12-24. MRI-ESM3-4 `piControl` r1 was added to both on 2026-12-26, and `1pctCO2` and `abrupt-4xCO2` r1 on 2026-12-27, all computed from downloaded copies (see the open items in `specs/cmip7_n34.md`). ACCESS-ESM1-6 `piControl` r1 `pr`, which had failed repeatedly when its server closed connections, completed with segment-level retries and `--connections 2`.
- **UKCM2a-0-HH left out** because of its size; see the TODO in `specs/cmip7_n34.md`.
- **QC:** `qc_ar6.py` passes for `cmip7_ar6_data` and `cmip7_ar6_pr_data` (both 2026-12-27). Its `--recompute` check supports CMIP6 only.
- **CanESM5-1 `piControl` r1 `tas` is short (found 2026-12-22).** It covers 401 years (6500-01 to 6900-12); `pr` and the `n34` file cover 1,000 (to 7499-12). The ESGF catalogs list only those four `tas` files, so nothing failed on our side. To decide: ask CCCma about the missing years or use the common 401 years. If the files appear later under the same version (`v20190429`), `--dry-run` and `check_cmip7.py` report a changed file count (none on 2026-12-25); then delete the member's file in `cmip7_ar6_data/members/` and rerun.

## Verification Snippet

```python
import xarray as xr
from pathlib import Path

dec = xr.coders.CFDatetimeCoder(use_cftime=True)
checks = {  # directory: (variable, units, factor, min, max)
    "cmip7_ar6_data": ("tas", "K", 1, 150, 340),
    "cmip7_ar6_pr_data": ("pr", "kg m-2 s-1", 86400, -0.01, 50),
}
for d, (v, units, factor, lo, hi) in checks.items():
    files = sorted(Path(d).glob("*.nc"))
    for f in files:
        ds = xr.load_dataset(f, decode_times=dec)
        assert ds[v].dims == ("member_id", "time", "region"), f.name
        assert ds.sizes["region"] == 58 and {"abbrevs", "names"} <= set(ds.coords), f.name
        assert ds[v].attrs["units"] == units, f.name
        # NaN only as padding: whole months, the same ones in both variables
        missing = ds[v].isnull()
        assert bool((missing.any("region") == missing.all("region")).all()), f.name
        assert bool((missing.all("region") == ds[f"{v}_global"].isnull()).all()), f.name
        assert not bool(missing.all(["time", "region"]).any()), f"{f.name}: empty member"
        x = ds[v] * factor
        assert lo < float(x.min()) and float(x.max()) < hi, f.name
    print(f"{d}: {len(files)} files OK")
```
