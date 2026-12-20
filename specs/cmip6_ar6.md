# Spec: cmip6_ar6.py

## 1. Purpose

Extract IPCC AR6 WGI regional averages of 2 m air temperature (`tas`, default)
or precipitation (`pr`, `--variable pr`) from CMIP6 monthly output, for every
model that provides the variable in Amon for the full 8-experiment suite,
retaining all available ensemble members. Computes latitude-weighted means over
all 58 AR6 reference regions (46 land + 12 ocean) and writes one multi-member
NetCDF per model/experiment, for regional climate-change diagnostics and (for
`tas`) validation against ATLAS precomputed aggregates (`test_ar6.py`,
`specs/test_ar6.md`).

## 2. Inputs

| File / source | Relevant columns | Filters applied |
|----------------|-------------------|------------------|
| `https://cmip6.storage.googleapis.com/pangeo-cmip6.csv` (remote catalog) | `institution_id`, `source_id`, `experiment_id`, `member_id`, `variable_id`, `table_id`, `zstore` | `variable_id == --variable`, `table_id == "Amon"`; then `get_valid_pairs` keeps only `(institution_id, source_id)` pairs with **all** `REQUIRED_EXPERIMENTS` for that variable in Amon, excluding `EXCLUDED_INSTITUTIONS` |
| `EXTRA_STORES` (in script) | same columns as the catalog | stores in the bucket but absent from the catalog; appended if not already listed (see §5) |
| Per-member zarr store at `row["zstore"]` (GCS, anonymous) | `tas` or `pr` `(time, lat, lon)`, `lon`, `lat` | opened via `open_member` (same as `cmip6_n34.py`, see `specs/cmip6_n34.md` §4) |
| `regionmask.defined_regions.ar6.all` | region polygons, `abbrevs`, `names` | all 58 regions (46 land + 12 ocean) |
| CLI arg `--variable` | `tas` (default) or `pr` | selects variable, output directory and filename prefix |
| CLI args `--institution`, `--source` | — | optionally restrict `valid_pairs` to one institution/source for targeted reruns |

## 3. Outputs

| File | Contents | Format |
|------|----------|--------|
| `ar6_data/ar6_{institution_id}_{source_id}_{experiment_id}.nc` | `tas(member_id, time, region)` — K; `region` coord (58, int index) carries non-dimension coords `abbrevs` (4-letter codes) and `names` (full names); scalar coords `experiment_id`, `source_id`, `institution_id` | NetCDF, `zlib=True` compression (`COMP`) |
| `ar6_pr_data/ar6_pr_{institution_id}_{source_id}_{experiment_id}.nc` | `pr(member_id, time, region)` — native kg m-2 s-1 (×86400 for mm/day), with a `units` attribute; same coords as above | NetCDF, `zlib=True` |
| `NOTES.md` (prepended entry) | Run summary: git hash, files written/skipped, dropped members, experiments with no members | markdown, via `append_run_summary` |
| stdout (typically piped to `run_ar6.log`) | Progress (`institution/source/experiment`, member ids), dropped-member list | text |

## 4. Algorithm

1. Load the pangeo-cmip6 catalog; append `EXTRA_STORES` rows whose `zstore` is not already present; filter to `variable_id == --variable`, `table_id == "Amon"`.
2. `get_valid_pairs(df_var)`: same logic as `cmip6_n34.py` but evaluated against availability of the selected variable in Amon (see `specs/cmip6_n34.md` §4 step 2).
3. If `--institution`/`--source` given, restrict `valid_pairs` accordingly.
4. `ar6 = regionmask.defined_regions.ar6.all` — 58 regions, ordered land-first (indices 0-45, the original `ar6.land` set) then ocean (indices 46-57: ARO, NPO, EPO, SPO, NAO, EAO, SAO, ARS, BOB, EIO, SIO, SOO).
5. For each `(institution_id, source_id)` pair:
   - For each `experiment_id` in `REQUIRED_EXPERIMENTS` (fixed order):
     - Skip if `(variable, source_id, experiment_id)` is in `EXCLUDED_DATA` (§5).
     - **Restart check**: skip (count in `n_existed`) if the output file already exists. Done before any member is read.
     - For each catalog row (= ensemble member) matching that experiment:
       1. `open_member(zstore)` — see `specs/cmip6_n34.md` §4 step 4a.
       2. Build the mask and weights from **this member's own coordinates** (see §6):
          - `mask3d = ar6.mask_3D(ds.lon, ds.lat)` → boolean `(region, lat, lon)`, 58 regions.
          - `lat_weights = cos(deg2rad(lat))`, dims `(lat,)`.
       3. **`ar6_averages(ds[variable], mask3d, lat_weights)`**:
          - `mask_f = mask3d.astype(float).chunk({"region": -1, "lat": -1, "lon": -1})` — explicit single-chunk over region/lat/lon (see §5, EC-Earth3 fix).
          - `numerator = xr.dot(field * lat_weights, mask_f, dims=["lat", "lon"])` → `(time, region)`.
          - `denominator = (lat_weights * mask_f).sum(["lat", "lon"])` → `(region,)`.
          - return `numerator / denominator` → `(time, region)`.
       4. `.compute()`; copy the source `units` attribute. If the resulting `(time, region)` array has any NaN, drop this member entirely and record `(institution_id, source_id, experiment_id, member_id)` in `dropped_members`.
       5. Otherwise assign `member_id` as a new scalar coord and `expand_dims("member_id")`; append to `member_list`.
     - If `member_list` is empty, record `(institution_id, source_id, experiment_id)` in `skipped_experiments` and continue (no output file).
     - `xr.concat(member_list, dim="member_id").to_dataset(name=variable)`.
     - Attach scalar coords `experiment_id`, `source_id`, `institution_id`.
     - `ds_out.encoding.update(COMP)` (`zlib=True`).
     - Write to `<filename>.tmp`, then `rename` to the final filename (atomic write).
6. Print the full `dropped_members` list and total count.
7. `append_run_summary(f"cmip6_ar6.py --variable {variable}", n_written, n_existed, dropped_members, skipped_experiments)`.

## 5. Constants & Scientific Rationale

| Name | Value | Why |
|------|-------|-----|
| Region set | `regionmask.defined_regions.ar6.all` — 58 regions (46 land + 12 ocean) | As of 2026-06-11, switched from `ar6.land` (46 regions) to cover ocean regions too; `tas` is global (2 m air temp over both land and ocean), so ocean regions are fully populated with no new NaN drops (NOTES.md, 2026-06-11). |
| Latitude weighting | `cos(deg2rad(lat))` | Standard area weighting for a regular lat-lon grid. |
| Variable: `tas` (not `ts`) | — | Chosen to match ATLAS's precomputed `CMIP6_tas_landsea` regional aggregates, used as the validation reference in `test_ar6.py` (mean \|diff\| 0.097 °C across all 58 regions). (`cmip6_n34.py` uses `ts` instead — see `specs/cmip6_n34.md`.) |
| `pr` units | native kg m-2 s-1, no conversion | Values stay as published; multiply by 86400 for mm/day. |
| `EXTRA_STORES`: NorESM2-LM ssp585 `pr` r1i1p1f1 | `.../Amon/pr/gn/v20191108/` | Absent from `pangeo-cmip6.csv`, so the model would fail the 8-experiment filter. Listed in Pangeo's `pangeo-cmip6-noQC.csv` with a medium-severity erratum (see Open item). Included by user decision (2026-12-18) after checks: complete 2015-2100; grid-cell monthly values match means of the model's daily `pr` (<1e-4 mm/day, except 2015-01, ≤0.05); vs ATLAS over 58 regions, mean \|diff\| 0.04 mm/day, mean corr 0.998. |
| `EXCLUDED_DATA`: `pr`, MCM-UA-1-0, 1pctCO2 | — | Published values ~8640× too large, consistent with cm/day mislabeled as kg m-2 s-1: dividing by 8640 gives a global mean of 2.58 mm/day in the first 50 years vs 2.54 in piControl. Excluded rather than rescaled by user decision (2026-12-18). Pangeo lists the store as "good". |
| `mask_f` rechunk: `{"region": -1, "lat": -1, "lon": -1}` before `xr.dot` | — | Fixes a dask `ZeroDivisionError` in the auto-chunker when `tas` has many time chunks (e.g. EC-Earth3, 16 time chunks). Forcing `mask_f` to a single chunk over region/lat/lon avoids the mismatched-chunking path. |
| `REQUIRED_EXPERIMENTS`, `EXCLUDED_INSTITUTIONS`, calendar standardization, `COMP` | shared with `cmip6_n34.py` | See `specs/cmip6_n34.md` §5 — identical rationale, defined once in `cmip6_utils.py`. |

## 6. Edge Cases & Error Handling

- **Mask/weights are rebuilt for every member**, never cached across a model. Members' stores can encode `lat`/`lon` slightly differently, and xarray's default keeps only matching labels, so a mask from another member silently drops grid rows. Depending on how many match, the result is zeros or plausible wrong values, and the NaN check does not see either. Cost of rebuilding <0.1 s per member.
- **Mismatched grids raise an error.** `cmip6_utils.py` sets `arithmetic_join="exact"` for every script that imports it (2026-12-20).
- **The error was real in `tas` for EC-Earth3 and EC-Earth3-Veg** (files made 2026-06-11, before the per-member mask). Of 387 members, 33 were 0 K everywhere (latitudes differ by up to 8e-6°) and 307 lacked the rows at ±84.6° (differences of 1e-13°): mean error -9.6 K in ARO, -4.6 K in EAN, -3.2 K in GIC, -0.1 K in NEN, largest monthly error 10.7 K. All 16 files were regenerated on 2026-12-20 and every member agrees with a one-month recomputation. The other 32 models' coordinates match exactly; `pr` was made with the per-member mask.
- **Ragged member records**: members of one file can cover different periods; `xr.concat` takes the union of times and pads with NaN (41 of 271 `pr` files are >1% NaN, up to 90% for IPSL-CM6A-LR abrupt-4xCO2). Members are NaN-free before concatenation, so these NaN are padding only. Choose a common period before averaging across members.
- **All-or-nothing NaN drop**: any NaN anywhere in a member's `(time, region)` array drops the *entire member* (no partial/per-region masking), logged in `dropped_members`.
- **Zero-member experiments**: recorded in `skipped_experiments`; no output file written — restart logic will re-attempt these on a future run (only existing-file experiments are skipped).
- **Restart granularity is per-(institution, source, experiment) file**, atomic via `.tmp` + `rename` — identical to `cmip6_n34.py` (see `specs/cmip6_n34.md` §6).
- **`region` is an integer index (0-57)**, not a label; `abbrevs`/`names` are non-dimension coordinates carried along so downstream code (e.g. `test_ar6.py`) can map index → AR6 region abbrev/name without a separate lookup table (confirmed sufficient — project memory, 2026-06-11).
- **A model's grid might not cover all 58 regions** (e.g., a model missing polar gridpoints) — `mask_3D` would still return 58 masks, some possibly all-`False`, giving `denominator = 0` and a NaN/inf for that region, which would trigger the all-or-nothing NaN drop for the member. Not observed for `tas` (global variable) as of the 2026-06-11 58-region run (0 dropped, 272 files written).

## 7. Synchronization Log

| Date | Code change | Spec updated |
|------|-------------|--------------|
| 2026-06-12 | — | Spec created (initial); reflects code as of commit `2538d4c` |

| 2026-12-19 | Added `--variable {tas,pr}` with `ar6_pr_data/` output; `EXTRA_STORES` and `EXCLUDED_DATA`; mask and weights rebuilt per member; restart check moved before download; `units` attribute written | §1–§6; added `pr` validation, open item and `pr` snippet |
| 2026-12-20 | No change in this script; strict coordinate matching in `cmip6_utils.py`. EC-Earth3 and EC-Earth3-Veg `tas` regenerated | §6 mask entry corrected; open items |

## `pr` validation (2026-12-18)

One-off check of `pr` against ATLAS `CMIP6_pr_landsea` (historical r1i1p1f1, 58
regions, 1,392 common months; those ATLAS files have no 1901-1949):

| Model | Mean \|diff\| (mm/day) | Mean \|diff\| (%) | Mean corr | Min corr | Largest regional diff |
|-------|------------------------|--------------------|-----------|----------|-----------------------|
| CanESM5 | 0.068 | 2.9 | 0.995 | 0.915 | 15% (WSAF) |
| MIROC6 | 0.052 | 2.0 | 0.999 | 0.984 | 21% (SAH) |

Full run: 271 files, 34 models, 1,982 members, 0 dropped.

## Open items

- **Old EC-Earth files are in `ar6_data_ecearth_bad/`**, and `ar6_data_46region_backup/` has the same error. Neither is used by any script. Decide whether to delete them.
- **Compression is not applied.** `ds_out.encoding.update(COMP)` has no effect; it must be set per variable, as in `cmip6_n34r.py`. Also in `cmip6_n34.py`. Values are unaffected.
- **NorESM2-LM ssp585 `pr` erratum text unknown.** Issue
  `45162463-ed81-3cf2-810f-90339d5b3916`: `errata.es-doc.org` did not resolve and
  `errata.ipsl.fr` does not hold the issue (2026-12-18). Decide whether to keep
  the store once the text can be read; until then, treat that file with caution.

## Verification Snippet

```python
import xarray as xr
from pathlib import Path

AR6_DIR = Path("ar6_data")
files = sorted(AR6_DIR.glob("*.nc"))
assert len(files) > 0, "no ar6 output files found"

ds = xr.open_dataset(files[0], decode_times=xr.coders.CFDatetimeCoder(use_cftime=True))

assert "tas" in ds.data_vars
assert set(ds.tas.dims) == {"member_id", "time", "region"}
assert ds.sizes["region"] == 58, f"expected 58 regions, got {ds.sizes['region']}"
# NaN are allowed only as padding for members with shorter records
assert not bool(ds.tas.isnull().all(["time", "region"]).any()), "all-NaN member in tas"

for c in ("abbrevs", "names", "experiment_id", "source_id", "institution_id"):
    assert c in ds.coords or c in ds, f"missing coord/var {c}"

lo, hi = float(ds.tas.min()), float(ds.tas.max())
assert 150.0 < lo and hi < 340.0, f"tas range [{lo}, {hi}] K implausible"

print(f"OK: {files[0].name}  regions={ds.sizes['region']}  "
      f"members={ds.member_id.values.tolist()}  tas range=[{lo:.1f}, {hi:.1f}] K")

pr_files = sorted(Path("ar6_pr_data").glob("*.nc"))
assert len(pr_files) == 271, f"expected 271 pr files, got {len(pr_files)}"
with xr.open_dataset(pr_files[0], decode_times=xr.coders.CFDatetimeCoder(use_cftime=True)) as dp:
    assert dp.pr.attrs["units"] == "kg m-2 s-1"
    assert dp.sizes["region"] == 58
    mmday = dp.pr * 86400
    assert float(mmday.min()) > -0.01 and float(mmday.max()) < 50.0
print("OK: pr")
```
